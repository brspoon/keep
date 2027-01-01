import copy
import datetime
import json
from pathlib import Path
import unittest

from scripts import build_patched_openssl as build
from scripts import review_image
from scripts.scout_exception_policy import OPENSSL_FINDINGS, OPENSSL_SOURCE_BINDINGS, finding_decision, canonical_scout_finding


ROOT = Path(__file__).resolve().parents[1]


class OpenSSLReviewTests(unittest.TestCase):
    def test_advisory_fixes_are_bound_to_the_native_build(self):
        patches = json.loads((ROOT / 'scripts/openssl_security_patches.json').read_bytes())['patches']
        self.assertEqual([row['commit'] for row in patches], list(build.COMMITS))
        self.assertEqual({row['cve']: row['commit'] for row in patches if row['cve']}, {
            'CVE-2026-107495': 'f89bf3e87a0927178b054f1de40df9b84c83b2f2',
            'CVE-2026-120664': '7b8b76968ed09e0d9b9e4a920f269c4b639953f9',
            'CVE-2026-133887': '1de0360563458bbcef1f0411bef00824f04601e1',
            'CVE-2026-136763': '03ac1828829ae7f5cc5a382cf91856ec474dd3b0',
            'CVE-2026-72896': '9174ab1d126ac2b10b38c9ca825fa7330f4250f1',
            'CVE-2026-95690': 'efa1372d949a1ceb61063aa4cd9fb89caeca1257',
        })

    def setUp(self):
        # These tests exercise finding decisions, not the checkout integrity gate.
        self.policy = json.loads((ROOT / 'docs/image-exceptions.json').read_text())
        for finding in OPENSSL_FINDINGS:
            self.policy['scout_exceptions'][finding] = {
                'status': 'fixed_false_positive', 'evidence': 'Historical OpenSSL overlay fixture',
                'type': 'apk', 'package': 'openssl', 'version': '3.5.9-r0',
                'distribution': 'alpine', 'distribution_version': '3.24',
                'severity': 'MEDIUM' if finding == 'CVE-2026-88822' else 'HIGH',
                'purl': 'pkg:apk/alpine/openssl@3.5.9-r0?os_name=alpine&os_version=3.24',
                'affected_version': '<3.5.9-r1', 'fixed_version': '3.5.9-r1',
                'source_bindings': {name: self.policy['reviewed_sources'][name]
                                    for name in OPENSSL_SOURCE_BINDINGS},
                'review': {'reviewed_on': '2026-11-30', 'deadline': '2026-12-09',
                           'approval': 'Synthetic historical approval',
                           'remove_when': 'Vendor fix verified'},
            }
        review_image.exception_deadlines(self.policy)
        spec = build.reviewed_spec(ROOT)
        self.inventory = {}
        self.config = 'a' * 64
        self.layers = {'config_sha256': self.config}
        self.today = datetime.date(2026, 11, 30)
        for arch in ('amd64', 'arm64'):
            manifest = build.expected_manifest(arch)
            self.inventory[arch] = {'openssl_replacement': {
                'build_lock': spec, 'build_lock_sha256': build.digest(build.json_bytes(spec)),
                'manifest': manifest, 'manifest_sha256': build.digest(build.json_bytes(manifest)),
                'files': {name: {'path': '/' + name, 'sha256': checksum}
                          for name, checksum in spec['native'][arch]['files'].items()}}}

    def test_grype_certificate_finding_requires_exact_native_backports(self):
        from tests.test_scout_exception_policy import regression_report

        policy = review_image.reviewed_policy(ROOT)
        finding = 'CVE-2026-120664'
        version = '3.5.10-r2'
        location = '/lib/apk/db/installed'
        constraint = ('>= 1.0.2, < 1.0.2zu||>= 1.1.1, < 1.1.1zl||>= 3.0.0, < 3.0.25||'
                      '>= 3.5.0, < 3.5.11||>= 4.0.0, < 4.0.5||>= 4.1.0, < 4.1.2 (unknown)')
        for arch, native in [('amd64', 'x86_64'), ('arm64', 'aarch64')]:
            matches = []
            for package in ('openssl', 'libcrypto3', 'libssl3'):
                purl = f'pkg:apk/alpine/{package}@{version}?arch={native}&distro=alpine-3.24'
                matches.append({
                    'vulnerability': {'id': finding, 'namespace': 'nvd:cpe', 'severity': 'High',
                                      'fix': {'state': 'unknown', 'versions': []}},
                    'artifact': {'name': package, 'type': 'apk', 'version': version,
                                 'metadataType': 'ApkMetadata', 'metadata': {'Arch': native},
                                 'locations': [{'path': location, 'accessPath': location,
                                                'annotations': {'evidence': 'primary'}}],
                                 'purl': purl if package == 'openssl' else purl + '&upstream=openssl'},
                    'matchDetails': [{
                        'type': 'cpe-match', 'matcher': 'apk-matcher',
                        'searchedBy': {'namespace': 'nvd:cpe',
                                       'cpes': ['cpe:2.3:a:openssl:openssl:3.5.10:*:*:*:*:*:*:*'],
                                       'package': {'name': 'openssl', 'version': version}},
                        'found': {'vulnerabilityID': finding, 'versionConstraint': constraint,
                                  'cpes': ['cpe:2.3:a:openssl:openssl:*:*:*:*:*:*:*:*']}}],
                })

            def assess(rows, proof=self.inventory[arch], day='2027-01-13', binding='sha256:' + self.config):
                report = {'source': {'type': 'image', 'target': {'os': 'linux', 'architecture': arch,
                          'imageID': 'sha256:' + self.config}}, 'matches': rows}
                return review_image.assess(
                    report, {'runs': [{'results': []}]}, regression_report(policy, arch),
                    policy, arch, datetime.date.fromisoformat(day), inventory=proof, root=ROOT,
                    layers={'architecture': arch, **self.layers}, expected_image_config=binding)

            self.assertEqual(len(assess(matches)['accepted_fixed']), 3)
            self.assertEqual(len(assess(matches, None)['blocked']), 3)
            self.assertEqual(len(assess(matches, binding=None)['blocked']), 3)
            self.assertEqual(len(assess(matches, day='2027-01-14')['blocked']), 3)
            self.assertEqual(len(assess(matches * 2)['blocked']), 3)
            for field in ('files', 'manifest'):
                bad = copy.deepcopy(self.inventory[arch])
                record = bad['openssl_replacement'][field]
                if field == 'files':
                    record[build.FILES[0]]['sha256'] = '0' * 64
                else:
                    record['upstream_tests'] = False
                self.assertEqual(len(assess(matches, bad)['blocked']), 3)
            changed = copy.deepcopy(matches)
            changed[0]['vulnerability']['fix']['state'] = 'fixed'
            changed[1]['artifact']['version'] = '3.5.10-r1'
            changed[2]['matchDetails'][0]['matcher'] = 'other'
            self.assertEqual(len(assess(changed)['blocked']), 3)
            changed = copy.deepcopy(matches)
            for row in changed:
                row['vulnerability']['id'] = 'CVE-2026-95690'
            self.assertEqual(len(assess(changed)['blocked']), 3)

    def finding(self, identifier):
        rule = self.policy['scout_exceptions'][identifier]
        return {'id': identifier, **{name: rule[name] for name in (
            'severity', 'purl', 'affected_version', 'fixed_version')}}

    def decision(self, finding, arch='amd64', **kwargs):
        context = {'inventory': self.inventory[arch], 'layers': self.layers, 'arch': arch,
                   'root': ROOT, 'image_config_sha256': self.config}
        context.update(kwargs)
        return finding_decision(finding, self.policy, self.today, **context)

    def test_all_exact_findings_require_both_architectures_complete_native_proof(self):
        for arch in ('amd64', 'arm64'):
            for identifier in sorted(OPENSSL_FINDINGS):
                with self.subTest(arch=arch, identifier=identifier):
                    finding = self.finding(identifier)
                    self.assertIsNone(self.decision(finding, arch))
                    self.assertEqual(self.decision(finding, arch, inventory=None),
                                     'invalid_openssl_replacement_proof')
                    self.assertEqual(self.decision(finding, arch, layers=None),
                                     'missing_openssl_image_binding')

    def test_medium_scout_pair_is_limited_to_the_approved_openssl_finding(self):
        finding = self.finding('CVE-2026-88822')
        properties = {'cvssV3_severity': 'MEDIUM', 'purls': [finding['purl']],
                      'affected_version': finding['affected_version'],
                      'fixed_version': finding['fixed_version']}
        run = {'tool': {'driver': {'rules': [{'id': finding['id'], 'properties': properties}]}}}
        result = {'ruleId': finding['id'], 'ruleIndex': 0, 'kind': 'fail', 'level': 'warning'}
        self.assertEqual(canonical_scout_finding(run, result), finding)
        self.assertIsNone(canonical_scout_finding(run, {**result, 'level': 'error'}))
        for identifier in OPENSSL_FINDINGS - {'CVE-2026-88822'}:
            changed = copy.deepcopy(run)
            changed['tool']['driver']['rules'][0]['id'] = identifier
            self.assertIsNone(canonical_scout_finding(changed, {**result, 'ruleId': identifier}))

    def test_metadata_severity_and_threshold_changes_remain_blocked(self):
        finding = self.finding('CVE-2026-88822')
        for field, value in (('severity', 'LOW'), ('purl', finding['purl'].replace('-r0', '-r1')),
                             ('fixed_version', '3.5.10-r0'), ('affected_version', '<3.5.10')):
            with self.subTest(field=field):
                self.assertEqual(self.decision({**finding, field: value}), 'exception_mismatch')

    def test_changed_payload_or_receipt_cannot_reuse_the_approval(self):
        finding = self.finding('CVE-2026-95691')
        for field in ('files', 'manifest', 'manifest_sha256', 'build_lock', 'build_lock_sha256'):
            inventory = copy.deepcopy(self.inventory['amd64'])
            replacement = inventory['openssl_replacement']
            if field == 'files':
                replacement[field]['usr/lib/libcrypto.so.3']['sha256'] = '0' * 64
            elif field == 'manifest':
                replacement[field]['upstream_tests'] = False
            elif field == 'build_lock':
                replacement[field]['native']['amd64']['files']['usr/lib/libssl.so.3'] = '0' * 64
            else:
                replacement[field] = '0' * 64
            with self.subTest(field=field):
                self.assertEqual(self.decision(finding, inventory=inventory),
                                 'invalid_openssl_replacement_proof')

    def test_config_identity_and_deadline_are_not_inferred(self):
        finding = self.finding('CVE-2026-107496')
        self.assertEqual(self.decision(finding, image_config_sha256='b' * 64),
                         'missing_openssl_image_binding')
        self.today = datetime.date(2026, 12, 10)
        self.assertEqual(self.decision(finding), 'exception_expired')


if __name__ == '__main__':
    unittest.main()
