"""The package record alone must never qualify an FTS5 backport."""
import copy
import datetime
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import build_patched_sqlite as build
import review_image
from tests.test_scout_exception_policy import regression_report


def match(number, native):
    finding = 'CVE-2026-' + str(number)
    location = '/lib/apk/db/installed'
    return {
        'vulnerability': {'id': finding, 'namespace': 'nvd:cpe',
                          'severity': 'High' if number in (154739, 154740) else 'Medium',
                          'fix': {'state': '', 'versions': []}},
        'artifact': {'name': 'sqlite-libs', 'type': 'apk', 'version': '3.55.0-r0',
                     'metadataType': 'ApkMetadata', 'metadata': {'Arch': native},
                     'locations': [{'path': location, 'accessPath': location,
                                    'annotations': {'evidence': 'primary'}}],
                     'purl': 'pkg:apk/alpine/sqlite-libs@3.55.0-r0?arch=' + native +
                             '&distro=alpine-3.24&upstream=sqlite'},
        'matchDetails': [{'type': 'cpe-match', 'matcher': 'apk-matcher',
                          'searchedBy': {'namespace': 'nvd:cpe',
                              'cpes': ['cpe:2.3:a:sqlite:sqlite:3.55.0:*:*:*:*:*:*:*'],
                              'package': {'name': 'sqlite', 'version': '3.55.0-r0'}},
                          'found': {'vulnerabilityID': finding, 'versionConstraint': '<= 3.55.0 (unknown)',
                                    'cpes': ['cpe:2.3:a:sqlite:sqlite:*:*:*:*:*:*:*:*']}}],
    }


class SQLiteReviewTests(unittest.TestCase):
    def test_upstream_hardening_does_not_expand_scanner_reviews(self):
        patch = json.loads((ROOT / build.PATCH_PATH).read_bytes())
        changes = patch['patches']
        commits = [change['commit'] for change in changes]
        self.assertEqual(len(commits), len(set(commits)))
        self.assertEqual(len({change['fossil_commit'] for change in changes}), len(commits))
        for change in changes:
            self.assertTrue(change['edits'])
            for edit in change['edits']:
                self.assertTrue(edit['path'].startswith('ext/fts5/'))
        policy = review_image.reviewed_policy(ROOT)['grype_backport_reviews']
        mapped = {finding: [change['commit'] for change in changes if finding in change['advisories']]
                  for finding in {item for change in changes for item in change['advisories']}}
        self.assertEqual(mapped, {finding: rule['commits'] for finding, rule in policy.items()
                                  if rule['component'] == 'sqlite'})
        for index, change in enumerate(changes):
            if not change['advisories']:
                remaining = changes[:index] + changes[index + 1:]
                with self.subTest(commit=change['commit']), self.assertRaisesRegex(ValueError, 'metadata'):
                    build.apply_backports(b'', {**patch, 'patches': remaining})

    def test_backports_require_exact_package_and_native_evidence(self):
        for arch, native in [('amd64', 'x86_64'), ('arm64', 'aarch64')]:
            policy = review_image.reviewed_policy(ROOT)
            manifest = build.expected_manifest(arch)
            proof = {'build_lock': build.reviewed_spec(), 'build_lock_sha256': manifest['build_lock_sha256'],
                     'manifest': manifest, 'manifest_sha256': build.digest(build.json_bytes(manifest)),
                     'library': {'path': build.VENDOR_LIBRARY, 'sha256': manifest['library']['sha256']}}
            matches = [match(n, native) for n in (152923, 154739, 154740, 154741, 154742)]
            config = 'a' * 64

            def assess(rows, replacement=proof, day='2026-12-30', binding='sha256:' + config):
                report = {'source': {'type': 'image', 'target': {'os': 'linux', 'architecture': arch,
                          'imageID': 'sha256:' + config}}, 'matches': rows}
                return review_image.assess(report, {'runs': [{'results': []}]},
                    regression_report(policy, arch), policy, arch, datetime.date.fromisoformat(day),
                    inventory={'sqlite_replacement': replacement}, root=ROOT,
                    layers={'architecture': arch, 'config_sha256': config}, expected_image_config=binding)

            self.assertEqual(len(assess(matches)['accepted_fixed']), 5)
            self.assertEqual(len(assess(matches, None)['blocked']), 5)
            self.assertEqual(len(assess(matches, binding=None)['blocked']), 5)
            self.assertEqual(len(assess(matches, day='2026-12-29')['blocked']), 5)
            self.assertEqual(len(assess(matches, day='2027-01-13')['accepted_fixed']), 5)
            self.assertEqual(len(assess(matches, day='2027-01-14')['blocked']), 5)
            self.assertEqual(len(assess(matches * 2)['blocked']), 5)
            for field in ('library', 'manifest'):
                changed = copy.deepcopy(proof)
                changed[field]['sha256' if field == 'library' else 'qualified'] = False
                self.assertEqual(len(assess(matches, changed)['blocked']), 5)
            changed = copy.deepcopy(matches)
            changed[0]['vulnerability']['fix']['state'] = 'fixed'
            changed[1]['artifact']['version'] = '3.55.0-r1'
            changed[2]['matchDetails'][0]['matcher'] = 'other'
            changed[3]['artifact']['metadata']['Arch'] = 'other'
            changed[4]['vulnerability']['severity'] = 'High'
            self.assertEqual(len(assess(changed)['blocked']), 5)
            policy['grype_backport_reviews']['CVE-2026-154740']['commits'].pop()
            self.assertEqual([x['id'] for x in assess(matches)['blocked']], ['CVE-2026-154740'])

    def test_partial_or_ambiguous_source_edits_fail_closed(self):
        patch = json.loads((ROOT / build.PATCH_PATH).read_bytes())
        first = patch['patches'][0]['edits'][0]['before'].encode()
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            build.apply_backports(first * 2, patch)
        patch['patches'].pop()
        with self.assertRaisesRegex(ValueError, 'metadata'):
            build.apply_backports(first, patch)
