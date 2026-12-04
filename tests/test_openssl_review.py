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
