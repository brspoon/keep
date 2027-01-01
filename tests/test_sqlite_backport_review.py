"""The package record alone must never qualify a SQLite backport."""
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
        'artifact': {'name': 'sqlite-libs', 'type': 'apk', 'version': '3.55.0-r1',
                     'metadataType': 'ApkMetadata', 'metadata': {'Arch': native},
                     'locations': [{'path': location, 'accessPath': location,
                                    'annotations': {'evidence': 'primary'}}],
                     'purl': 'pkg:apk/alpine/sqlite-libs@3.55.0-r1?arch=' + native +
                             '&distro=alpine-3.24&upstream=sqlite'},
        'matchDetails': [{'type': 'cpe-match', 'matcher': 'apk-matcher',
                          'searchedBy': {'namespace': 'nvd:cpe',
                              'cpes': ['cpe:2.3:a:sqlite:sqlite:3.55.0:*:*:*:*:*:*:*'],
                              'package': {'name': 'sqlite', 'version': '3.55.0-r1'}},
                          'found': {'vulnerabilityID': finding, 'versionConstraint': '<= 3.55.0 (unknown)',
                                    'cpes': ['cpe:2.3:a:sqlite:sqlite:*:*:*:*:*:*:*:*']}}],
    }


class SQLiteReviewTests(unittest.TestCase):
    def test_locking_sorting_and_recovery_fixes_remain_bound_to_their_sources(self):
        changes = json.loads((ROOT / build.PATCH_PATH).read_bytes())['patches']
        paths = {c['commit']: {edit['path'] for edit in c['edits']} for c in changes}
        for commit, source in (
            ('ded758b7594b5180e31a9ed75823cd527c475d2e', 'src/expr.c'),
            ('e886c70c579e9dbd33339dd80e9cf192d76c4681', 'src/expr.c'),
            ('e886c70c579e9dbd33339dd80e9cf192d76c4681', 'src/select.c'),
            ('3273491cf16ddbf3202ea3719b832b62741a6cd4', 'ext/fts5/fts5_expr.c'),
            ('3273491cf16ddbf3202ea3719b832b62741a6cd4', 'ext/fts5/fts5_index.c'),
            ('3f88284fe6169dd172020f25d9e429aff49ed228', 'src/pager.c'),
            ('3f88284fe6169dd172020f25d9e429aff49ed228', 'src/pager.h'),
            ('0afe1dadf889febb13407b3bd959503f976bbc2f', 'src/select.c'),
            ('ad7e236b4ce94f315ffb04037a70b5d533b3656a', 'ext/fts5/fts5_index.c'),
            ('b1b913a4ec31aeb45640b94bdff9409dcc457843', 'src/where.c'),
            ('6230f180ee1593512ae31c55c0effc487bbbc3ab', 'src/whereexpr.c'),
            ('cb28ed859db05209b0edaaa90fae808b525c1feb', 'src/os_unix.c'),
            ('2a027e28b79326843b37d41d62a767d0275a8962', 'src/vdbesort.c'),
            ('b99c7b6b82f5e628a6617c1c37ddef41fa53cd14', 'src/btree.c'),
            ('534d945ddbd5f51d67d070be11fae55804546566', 'src/pager.c'),
            ('3e50b3e1c40cf9cb8ed81749234eac0a6afcbcf6', 'src/vtab.c'),
            ('50213e0d8dda34b37a3b9597b7b56b5e356756b3', 'ext/fts5/fts5_index.c'),
            ('096bf342327e3789a0fce4a043e6291449303791', 'src/pager.c'),
            ('6b6d055621ce45d7e774b13c5511a08b1d6c8a2b', 'ext/fts3/fts3_snippet.c'),
            ('974f0c66d7ff5829d1e9dbb3c33f6a3dac7457bd', 'src/auth.c'),
            ('5bd24afc454e50be2722441aab4a74e5cddd5ab2', 'ext/rtree/geopoly.c'),
            ('3ecd3abd86aaed03ecb90b7155a79737064a5735', 'src/wal.c'),
            ('d30fb6519c578b377b473c1430ab1aa448e1b826', 'src/wal.c'),
        ):
            with self.subTest(commit=commit):
                self.assertIn(source, paths[commit])

    def test_upstream_hardening_does_not_expand_scanner_reviews(self):
        patch = json.loads((ROOT / build.PATCH_PATH).read_bytes())
        changes = patch['patches']
        commits = [change['commit'] for change in changes]
        self.assertEqual(len(commits), len(set(commits)))
        self.assertEqual(len({change['fossil_commit'] for change in changes}), len(commits))
        self.assertEqual(len(changes), 143)
        for change in changes:
            self.assertTrue(change['edits'])
            for edit in change['edits']:
                path = Path(edit['path'])
                self.assertNotIn('..', path.parts)
                self.assertIn(path.suffix, ('.c', '.h'))
                self.assertIn(str(path.parent), ('src', 'ext/fts3', 'ext/fts5', 'ext/rtree', 'ext/session'))
        self.assertTrue(all(not c['advisories'] for c in changes[5:]))
        policy = review_image.reviewed_policy(ROOT)['grype_backport_reviews']
        mapped = {finding: [change['commit'] for change in changes if finding in change['advisories']]
                  for finding in {item for change in changes for item in change['advisories']}}
        # Keep the FTS5 fixes and follow-up pinned after retiring their scanner reviews.
        self.assertEqual(mapped.pop('CVE-2026-154739'), ['2f98790dd224128726c92a5771334d50fbab5f3a'])
        self.assertEqual(mapped.pop('CVE-2026-154740'), [
            '2e21a28e8d6f579abceae3e995797a866e83356e',
            '152da2a6123ffc311ffdf24a843fe0f3360a43c0',
        ])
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
            matches = [match(n, native) for n in (152923, 154741, 154742)]
            config = 'a' * 64

            def assess(rows, replacement=proof, day='2026-12-30', binding='sha256:' + config):
                report = {'source': {'type': 'image', 'target': {'os': 'linux', 'architecture': arch,
                          'imageID': 'sha256:' + config}}, 'matches': rows}
                return review_image.assess(report, {'runs': [{'results': []}]},
                    regression_report(policy, arch), policy, arch, datetime.date.fromisoformat(day),
                    inventory={'sqlite_replacement': replacement}, root=ROOT,
                    layers={'architecture': arch, 'config_sha256': config}, expected_image_config=binding)

            retired = [match(n, native) for n in (154739, 154740)]
            self.assertEqual({x['id'] for x in assess(matches + retired)['blocked']},
                             {'CVE-2026-154739', 'CVE-2026-154740'})
            self.assertEqual(len(assess(matches)['accepted_fixed']), len(matches))
            self.assertEqual(len(assess(matches, None)['blocked']), len(matches))
            self.assertEqual(len(assess(matches, binding=None)['blocked']), len(matches))
            self.assertEqual(len(assess(matches, day='2026-12-29')['blocked']), len(matches))
            self.assertEqual(len(assess(matches, day='2027-01-13')['accepted_fixed']), len(matches))
            self.assertEqual(len(assess(matches, day='2027-01-14')['blocked']), len(matches))
            self.assertEqual(len(assess(matches * 2)['blocked']), len(matches))
            old_package = json.loads(json.dumps(matches).replace('3.55.0-r1', '3.55.0-r0'))
            self.assertEqual(len(assess(old_package)['blocked']), len(matches))
            for field in ('library', 'manifest'):
                changed = copy.deepcopy(proof)
                changed[field]['sha256' if field == 'library' else 'qualified'] = False
                self.assertEqual(len(assess(matches, changed)['blocked']), len(matches))
            for path, value in [
                (('vulnerability', 'fix', 'state'), 'fixed'),
                (('artifact', 'version'), '3.55.0-r0'),
                (('matchDetails', 0, 'matcher'), 'other'),
                (('artifact', 'metadata', 'Arch'), 'other'),
                (('vulnerability', 'severity'), 'High'),
            ]:
                with self.subTest(arch=arch, path=path):
                    changed = copy.deepcopy(matches)
                    for row in changed:
                        target = row
                        for key in path[:-1]:
                            target = target[key]
                        target[path[-1]] = value
                    self.assertEqual(len(assess(changed)['blocked']), len(matches))
            policy['grype_backport_reviews']['CVE-2026-154742']['commits'] = ['a' * 40]
            self.assertEqual([x['id'] for x in assess(matches)['blocked']], ['CVE-2026-154742'])

    def test_partial_or_ambiguous_source_edits_fail_closed(self):
        patch = json.loads((ROOT / build.PATCH_PATH).read_bytes())
        first = patch['patches'][0]['edits'][0]['before'].encode()
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            build.apply_backports(first * 2, patch)
        patch['patches'].pop()
        with self.assertRaisesRegex(ValueError, 'metadata'):
            build.apply_backports(first, patch)
