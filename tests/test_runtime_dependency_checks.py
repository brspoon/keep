import copy
import hashlib
import io
import json
import os
from pathlib import Path
import pyexpat
import ssl
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import alpine_expat_sources
from scripts import alpine_musl_sources
from scripts import dhi_python_packages
from scripts import dhi_certificate_packages
from scripts import build_patched_expat
from scripts import runtime_dependency_checks as checks
from tests.certificate_trust_fixture import trust_report
from tests.native_dependency_fixture import certificate_failure_reports, dependency_report, musl_failure_reports


ROOT = Path(__file__).resolve().parents[1]


def write_synthetic_dependency_locks(root):
    """Use explicit temporary output identities without changing reviewed files."""
    root = Path(root)
    (root / 'docs').mkdir(parents=True, exist_ok=True)
    (root / 'docs/python-socket-build.json').write_bytes((ROOT / 'docs/python-socket-build.json').read_bytes())
    (root / 'docs/openssl-build.json').write_bytes((ROOT / 'docs/openssl-build.json').read_bytes())
    (root / 'docs/os-package-sources.json').write_bytes((ROOT / 'docs/os-package-sources.json').read_bytes())
    spec = copy.deepcopy(build_patched_expat.reviewed_spec(ROOT))
    spec['expected_library_sha256'] = {'amd64': 'a' * 64, 'arm64': 'b' * 64}
    spec['compiler_sha256'] = {'amd64': 'c' * 64, 'arm64': 'd' * 64}
    (root / 'docs/expat-build.json').write_bytes(build_patched_expat.json_bytes(spec))
    build_sqlite = checks.sqlite_builder()
    spec = copy.deepcopy(build_sqlite.immutable_spec())
    spec['build_script_sha256'] = hashlib.sha256(Path(build_sqlite.__file__).read_bytes()).hexdigest()
    for field, values in (
            ('expected_library_sha256', {'amd64': '1' * 64, 'arm64': '2' * 64}),
            ('compiler_sha256', {'amd64': '3' * 64, 'arm64': '4' * 64}),
            ('expected_vendor_library_sha256', {'amd64': '5' * 64, 'arm64': '6' * 64})):
        spec[field] = values
    (root / 'docs/sqlite-build.json').write_bytes(build_sqlite.json_bytes(spec))
    return root


class ExpatInstallManifestTests(unittest.TestCase):
    def manifest(self, arch='amd64'):
        return alpine_expat_sources.build_security_manifest(arch, root=None)

    def test_each_reviewed_native_package_identity_passes(self):
        for arch in ('amd64', 'arm64'):
            with self.subTest(arch=arch):
                manifest = self.manifest(arch)
                self.assertEqual(checks.validate_expat_manifest(manifest, arch), manifest)

    def test_wrong_version_architecture_build_and_library_are_rejected(self):
        for field in ('schema', 'architecture', 'version', 'package_version', 'build_commit'):
            with self.subTest(field=field):
                manifest = self.manifest()
                manifest[field] = 'unreviewed'
                with self.assertRaises(ValueError):
                    checks.validate_expat_manifest(manifest, 'amd64')
        for field in ('path', 'soname', 'sha256'):
            with self.subTest(library_field=field):
                manifest = self.manifest()
                manifest['library'][field] = 'unreviewed'
                with self.assertRaises(ValueError):
                    checks.validate_expat_manifest(manifest, 'amd64')
        with self.assertRaises(ValueError):
            checks.validate_expat_manifest(self.manifest(), 'arm64')

    def test_missing_package_bad_hash_and_unverified_signature_are_rejected(self):
        invalid = []
        for value in (None, [], self.manifest()['packages'][:1]):
            manifest = self.manifest()
            manifest['packages'] = value
            invalid.append(manifest)
        for field, value in (('name', 'unrelated'), ('version', '2.8.5-r0'),
                             ('signature_verified', False), ('signature_verified', 1),
                             ('apk_sha256', 'short'), ('pkginfo_sha256', None),
                             ('signing_key_sha256', 'A' * 64)):
            manifest = self.manifest()
            manifest['packages'][0][field] = value
            invalid.append(manifest)
        manifest = self.manifest()
        manifest['source_manifest_sha256'] = 'invalid'
        invalid.append(manifest)
        for manifest in invalid:
            with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                checks.validate_expat_manifest(manifest, 'amd64')

    def test_install_manifest_hash_binds_exact_bytes_and_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'EXPAT_SECURITY.json'
            body = (json.dumps(self.manifest(), sort_keys=True, indent=2) + '\n').encode()
            path.write_bytes(body)
            manifest, digest = checks.read_expat_manifest(path, 'amd64')
            self.assertEqual(manifest, self.manifest())
            self.assertEqual(digest, hashlib.sha256(body).hexdigest())
            alias = path.with_name('alias.json')
            alias.symlink_to(path.name)
            with self.assertRaisesRegex(ValueError, 'regular file'):
                checks.read_expat_manifest(alias, 'amd64')

    def test_well_formed_but_unreviewed_package_and_source_hashes_are_rejected(self):
        for field in ('apk_sha256', 'pkginfo_sha256', 'signing_key_sha256'):
            with self.subTest(field=field):
                manifest = self.manifest()
                manifest['packages'][0][field] = 'a' * 64
                with self.assertRaisesRegex(ValueError, 'exact signed package'):
                    checks.validate_expat_manifest(manifest, 'amd64')
        manifest = self.manifest()
        manifest['source_manifest_sha256'] = 'a' * 64
        with self.assertRaisesRegex(ValueError, 'exact signed package'):
            checks.validate_expat_manifest(manifest, 'amd64')


class ExpatReplacementManifestTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = write_synthetic_dependency_locks(self.temporary.name)
        self.lock = self.root / 'docs/expat-build.json'
        self.path = self.root / 'EXPAT_PATCHED_SECURITY.json'

    def write_manifest(self, arch='amd64', **changes):
        manifest = {**build_patched_expat.expected_manifest(arch, self.root), **changes}
        self.path.write_bytes(build_patched_expat.json_bytes(manifest))
        return manifest

    def test_both_reviewed_replacement_manifests_bind_original_canonical_bytes(self):
        for arch in ('amd64', 'arm64'):
            manifest = self.write_manifest(arch)
            with self.subTest(arch=arch):
                self.assertEqual(checks.read_expat_replacement(arch, self.path, self.lock),
                                 (manifest, hashlib.sha256(self.path.read_bytes()).hexdigest()))

    def test_missing_linked_noncanonical_and_changed_replacement_manifests_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'bounded regular file'):
            checks.read_expat_replacement('amd64', self.path, self.lock)
        manifest = self.write_manifest()
        alias = self.path.with_name('alias.json')
        alias.symlink_to(self.path.name)
        with self.assertRaisesRegex(ValueError, 'bounded regular file'):
            checks.read_expat_replacement('amd64', alias, self.lock)
        self.path.write_bytes(build_patched_expat.json_bytes(manifest) + b'\n')
        with self.assertRaisesRegex(ValueError, 'canonical JSON bytes'):
            checks.read_expat_replacement('amd64', self.path, self.lock)
        manifest['library']['sha256'] = '0' * 64
        self.path.write_bytes(build_patched_expat.json_bytes(manifest))
        with self.assertRaisesRegex(ValueError, 'differs from reviewed build'):
            checks.read_expat_replacement('amd64', self.path, self.lock)

    def test_preparation_and_nullable_pins_for_either_architecture_cannot_qualify(self):
        self.write_manifest(qualified=False, purpose='preparation-only')
        with self.assertRaisesRegex(ValueError, 'preparation or unqualified'):
            checks.read_expat_replacement('amd64', self.path, self.lock)
        self.write_manifest()
        original = self.lock.read_bytes()
        for field in ('expected_library_sha256', 'compiler_sha256'):
            for arch in ('amd64', 'arm64'):
                spec = json.loads(original)
                spec[field][arch] = None
                self.lock.write_bytes(build_patched_expat.json_bytes(spec))
                with self.subTest(field=field, arch=arch), self.assertRaisesRegex(ValueError, 'preparation is not qualified'):
                    checks.read_expat_replacement('amd64', self.path, self.lock)
        self.lock.write_bytes(original)

    def test_default_fixture_uses_current_reviewed_pins_or_rejects_the_unqualified_lock(self):
        spec = build_patched_expat.reviewed_spec(ROOT)
        unqualified = any(value is None for field in ('expected_library_sha256', 'compiler_sha256')
                          for value in spec[field].values())
        sqlite_spec = checks.sqlite_builder().reviewed_spec(ROOT)
        unqualified = unqualified or any(value is None for field in
            ('expected_library_sha256', 'compiler_sha256', 'expected_vendor_library_sha256')
            for value in sqlite_spec[field].values())
        for arch in ('amd64', 'arm64'):
            with self.subTest(arch=arch):
                if unqualified:
                    with self.assertRaisesRegex(ValueError, 'preparation is not qualified'):
                        dependency_report(arch)
                else:
                    report = dependency_report(arch)
                    self.assertEqual(checks.validate_report(report, arch, ROOT), report)
                    self.assertEqual(report['expat_build_manifest'],
                                     build_patched_expat.expected_manifest(arch, ROOT))
                    self.assertEqual(report['sqlite_build_manifest'],
                                     checks.sqlite_builder().expected_manifest(arch, ROOT))


class PythonInstallManifestTests(unittest.TestCase):
    def manifest(self, arch='amd64'):
        return dhi_python_packages.build_security_manifest(arch, root=None)

    def test_both_exact_signed_package_cohorts_are_required(self):
        for arch in ('amd64', 'arm64'):
            with self.subTest(arch=arch):
                manifest = self.manifest(arch)
                self.assertEqual(checks.validate_python_manifest(manifest, arch), manifest)
        for field, value in (('schema', 'other'), ('architecture', 'arm64'),
                             ('version', '3.14.7'), ('package_version', '3.14.7-r2'),
                             ('build_commit', 'a' * 40), ('source_manifest_sha256', 'a' * 64)):
            manifest = self.manifest()
            manifest[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'exact signed packages'):
                checks.validate_python_manifest(manifest, 'amd64')

    def test_package_signature_source_alias_and_each_runtime_hash_are_exact(self):
        invalid = [None, {}, {**self.manifest(), 'unexpected': True}]
        for name in ('executable', 'library', 'abi_library', 'ssl_extension'):
            for field, value in (('path', '/vendor/file'), ('sha256', 'a' * 64)):
                manifest = self.manifest()
                manifest[name][field] = value
                invalid.append(manifest)
        for field, value in (('name', 'other'), ('version', '3.14.7-r2'),
                             ('signature_verified', False), ('signature_verified', 1),
                             ('apk_sha256', 'a' * 64), ('pkginfo_sha256', 'a' * 64),
                             ('signing_key_sha256', 'a' * 64)):
            manifest = self.manifest()
            manifest['packages'][0][field] = value
            invalid.append(manifest)
        manifest = self.manifest()
        manifest['packages'].pop()
        invalid.append(manifest)
        manifest = self.manifest()
        manifest['aliases']['/usr/bin/python'] = 'vendor-python'
        invalid.append(manifest)
        for manifest in invalid:
            with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                checks.validate_python_manifest(manifest, 'amd64')

    def test_original_install_bytes_and_regular_file_are_required(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'PYTHON_SECURITY.json'
            body = (json.dumps(self.manifest(), sort_keys=True, indent=2) + '\n').encode()
            path.write_bytes(body)
            manifest, digest = checks.read_python_manifest(path, 'amd64')
            self.assertEqual(manifest, self.manifest())
            self.assertEqual(digest, hashlib.sha256(body).hexdigest())
            alias = path.with_name('alias.json')
            alias.symlink_to(path.name)
            with self.assertRaisesRegex(ValueError, 'regular file'):
                checks.read_python_manifest(alias, 'amd64')
            path.write_bytes(b' ' * (128 * 1024 + 1))
            with self.assertRaisesRegex(ValueError, 'too large'):
                checks.read_python_manifest(path, 'amd64')


class MuslInstallManifestTests(unittest.TestCase):
    def manifest(self, arch='amd64'):
        return alpine_musl_sources.build_security_manifest(arch, root=None)

    def test_both_exact_native_manifests_and_original_bytes_are_required(self):
        for arch in ('amd64', 'arm64'):
            manifest = self.manifest(arch)
            self.assertEqual(checks.validate_musl_manifest(manifest, arch), manifest)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'MUSL_SECURITY.json'
                body = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode()
                path.write_bytes(body)
                self.assertEqual(checks.read_musl_manifest(path, arch),
                                 (manifest, hashlib.sha256(body).hexdigest()))
                alias = path.with_name('alias.json')
                alias.symlink_to(path.name)
                with self.assertRaisesRegex(ValueError, 'regular file'):
                    checks.read_musl_manifest(alias, arch)
                path.write_bytes(b' ' * (128 * 1024 + 1))
                with self.assertRaisesRegex(ValueError, 'too large'):
                    checks.read_musl_manifest(path, arch)

    def test_package_source_loader_alias_and_build_only_records_are_exact(self):
        invalid = [None, {}, self.manifest('arm64')]
        for field, value in (('schema', 'old'), ('package_version', '1.2.6-r2'),
                             ('source_manifest_sha256', 'a' * 64),
                             ('dev_payload_inventory_sha256', 'b' * 64),
                             ('aliases', {}), ('build_only_packages', [])):
            invalid.append({**self.manifest(), field: value})
        for group in ('packages', 'build_only_packages'):
            for field, value in (('signature_verified', False), ('signature_verified', 1),
                                 ('apk_sha256', 'a' * 64), ('pkginfo_sha256', 'b' * 64),
                                 ('signing_key_sha256', 'c' * 64)):
                manifest = self.manifest()
                manifest[group][0][field] = value
                invalid.append(manifest)
        manifest = self.manifest()
        manifest['library']['sha256'] = 'd' * 64
        invalid.append(manifest)
        for manifest in invalid:
            with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                checks.validate_musl_manifest(manifest, 'amd64')


class LoadedLibraryIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.library = self.root / 'libexpat.so.1.14.0'
        self.library.write_bytes(b'reviewed signed package library fixture')
        self.digest = hashlib.sha256(self.library.read_bytes()).hexdigest()

    def mapping(self, path=None, *, inode=None, device=None):
        path = self.library if path is None else Path(path)
        entry = path.stat()
        device = (os.major(entry.st_dev), os.minor(entry.st_dev)) if device is None else device
        inode = entry.st_ino if inode is None else inode
        return f'7f100000-7f101000 r-xp 00000000 {device[0]:02x}:{device[1]:02x} {inode} {path}\n'

    def verify(self, text, digest=None):
        return checks.verify_loaded_library(self.library, 'libexpat.so', text,
                                            self.digest if digest is None else digest)

    def test_all_mapped_segments_and_valid_alias_match_the_canonical_file(self):
        alias = self.library.with_name('libexpat.so.1')
        alias.symlink_to(self.library.name)
        identity = self.verify(self.mapping() + self.mapping(alias))
        self.assertEqual(identity['path'], str(self.library))
        self.assertEqual(identity['sha256'], self.digest)
        self.assertEqual(identity['inode'], self.library.stat().st_ino)

    def test_matching_explicit_copy_does_not_accept_default_vendor_binding(self):
        vendor = self.root / 'vendor' / 'libexpat.so.1.13.0'
        vendor.parent.mkdir()
        vendor.write_bytes(b'unreviewed vendor library fixture')
        with self.assertRaisesRegex(ValueError, 'unexpected library'):
            self.verify(self.mapping(vendor))
        with self.assertRaisesRegex(ValueError, 'unexpected library'):
            self.verify(self.mapping() + self.mapping(vendor))

    def test_missing_mapping_wrong_inode_wrong_device_and_deleted_library_fail(self):
        cases = ('', self.mapping(inode=self.library.stat().st_ino + 1),
                 self.mapping(device=(255, 255)), self.mapping().rstrip() + ' (deleted)\n',
                 self.mapping(inode=0))
        for text in cases:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.verify(text)

    def test_wrong_file_hash_or_noncanonical_install_target_fails(self):
        with self.assertRaisesRegex(ValueError, 'package hash'):
            self.verify(self.mapping(), 'f' * 64)
        alias = self.library.with_name('libexpat.so.1')
        alias.symlink_to(self.library.name)
        with self.assertRaisesRegex(ValueError, 'canonical path'):
            checks.verify_loaded_library(alias, 'libexpat.so', self.mapping(), self.digest)

    def test_expat_check_requires_the_installed_soname_alias_and_mapped_replacement_bytes(self):
        alias = self.library.with_name('libexpat.so.1')
        alias.symlink_to(self.library.name)
        maps = self.root / 'maps'
        maps.write_text(self.mapping())
        manifest = {'library': {'sha256': self.digest}, 'source_manifest_sha256': 'a' * 64}
        replacement = {'library': {'sha256': self.digest}}
        probes = checks.expat_security.expected_report()
        with patch.object(checks, 'EXPAT_LIBRARY', self.library), \
             patch.object(checks, 'EXPAT_ALIAS', alias), \
             patch.object(checks, 'exercise_expat', return_value='2.11.0'), \
             patch.object(checks, 'read_expat_manifest', return_value=(manifest, 'b' * 64)), \
             patch.object(checks, 'read_expat_replacement', return_value=(replacement, 'c' * 64)) as proof, \
             patch.object(checks.expat_security, 'exercise_expat_security', return_value=probes) as security:
            result = checks.check_expat('amd64', self.root / 'install.json', maps)
            self.assertEqual(result['libraries']['expat']['sha256'], self.digest)
            self.assertEqual(result['install_manifest_sha256'], 'b' * 64)
            self.assertEqual(result['build_manifest'], replacement)
            self.assertEqual(result['build_manifest_sha256'], 'c' * 64)
            self.assertEqual(result['security_probes'], probes)
            security.assert_called_once()
            security.reset_mock()
            alias.unlink()
            alias.write_bytes(self.library.read_bytes())
            with self.assertRaisesRegex(ValueError, 'SONAME alias'):
                checks.check_expat('amd64', self.root / 'install.json', maps)
            security.assert_not_called()
            alias.unlink()
            alias.symlink_to(self.library.name)
            replacement['library']['sha256'] = 'f' * 64
            with self.assertRaisesRegex(ValueError, 'package hash'):
                checks.check_expat('amd64', self.root / 'install.json', maps)
            security.assert_not_called()
            proof.side_effect = ValueError('missing replacement manifest')
            with self.assertRaisesRegex(ValueError, 'missing replacement manifest'):
                checks.check_expat('amd64', self.root / 'install.json', maps)
            security.assert_not_called()

    def test_expat_security_probe_failure_blocks_the_runtime_check(self):
        alias = self.library.with_name('libexpat.so.1')
        alias.symlink_to(self.library.name)
        maps = self.root / 'maps'
        maps.write_text(self.mapping())
        manifest = {'source_manifest_sha256': 'a' * 64}
        replacement = {'library': {'sha256': self.digest}}
        with patch.object(checks, 'EXPAT_LIBRARY', self.library), \
             patch.object(checks, 'EXPAT_ALIAS', alias), \
             patch.object(checks, 'exercise_expat', return_value='2.11.0'), \
             patch.object(checks, 'read_expat_manifest', return_value=(manifest, 'b' * 64)), \
             patch.object(checks, 'read_expat_replacement', return_value=(replacement, 'c' * 64)), \
             patch.object(checks.expat_security, 'exercise_expat_security',
                          side_effect=ValueError('Expat preflight probe failed')):
            with self.assertRaisesRegex(ValueError, 'preflight probe failed'):
                checks.check_expat('amd64', self.root / 'install.json', maps)

    def test_openssl_check_requires_both_canonical_mapped_libraries(self):
        ssl_library = self.root / 'libssl.so.3'
        crypto_library = self.root / 'libcrypto.so.3'
        ssl_library.write_bytes(b'normal ssl library fixture')
        crypto_library.write_bytes(b'normal crypto library fixture')
        maps = self.root / 'maps'
        maps.write_text(self.mapping(ssl_library) + self.mapping(crypto_library))
        with patch.object(checks, 'SSL_LIBRARY', ssl_library), \
             patch.object(checks, 'CRYPTO_LIBRARY', crypto_library), \
             patch.object(checks, 'openssl_runtime_manifest', return_value={'native': {'files': {
                 'usr/lib/libssl.so.3': hashlib.sha256(ssl_library.read_bytes()).hexdigest(),
                 'usr/lib/libcrypto.so.3': hashlib.sha256(crypto_library.read_bytes()).hexdigest()}}}), \
             patch.object(checks, 'exercise_openssl', return_value='3.5.10'), \
             patch.object(checks.certificate_trust, 'qualify_trust', return_value=trust_report('amd64')) as trust:
            result = checks.check_openssl('amd64', maps)
            trust.assert_called_once_with('amd64', checks.TLS_CERTIFICATE,
                                          checks.TLS_PRIVATE_KEY, checks.memory_tls_handshake)
            self.assertEqual(result['certificate_trust'], trust_report('amd64'))
            self.assertEqual(set(result['libraries']), {'ssl', 'crypto'})
            self.assertEqual(result['libraries']['crypto']['sha256'],
                             hashlib.sha256(crypto_library.read_bytes()).hexdigest())
            maps.write_text(self.mapping(ssl_library))
            with self.assertRaisesRegex(ValueError, 'did not map libcrypto'):
                checks.check_openssl('amd64', maps)

    def test_hashing_rejects_a_changed_file_identity(self):
        before = self.library.stat()
        # Return another real inode for the second stat rather than mocking hashes.
        other = self.library.with_name('other')
        other.write_bytes(self.library.read_bytes())
        after = other.stat()
        with patch.object(Path, 'stat', side_effect=(before, after)):
            with self.assertRaisesRegex(ValueError, 'changed while hashing'):
                checks.file_identity(self.library)


class LoadedMuslIdentityTests(unittest.TestCase):
    mapping = LoadedLibraryIdentityTests.mapping

    def setUp(self):
        LoadedLibraryIdentityTests.setUp(self)
        self.library = self.root / 'ld-musl-x86_64.so.1'
        self.library.write_bytes(b'reviewed fixed musl loader fixture')
        self.digest = hashlib.sha256(self.library.read_bytes()).hexdigest()
        self.alias = self.root / 'libc.musl-x86_64.so.1'
        self.alias.symlink_to(self.library.name)
        self.manifest = {'library': {'path': str(self.library), 'sha256': self.digest},
                         'aliases': {str(self.alias): self.library.name},
                         'source_manifest_sha256': 'a' * 64}

    def verify(self, text, digest=None):
        manifest = copy.deepcopy(self.manifest)
        if digest is not None:
            manifest['library']['sha256'] = digest
        return checks.verify_musl_files(manifest, text)

    def test_default_loader_and_exact_libc_alias_share_one_signed_inode(self):
        result = self.verify(self.mapping() + self.mapping(self.alias))
        self.assertEqual(result['sha256'], self.digest)
        self.assertEqual(result['inode'], self.library.stat().st_ino)
        self.alias.unlink()
        self.alias.symlink_to('./' + self.library.name)
        with self.assertRaisesRegex(ValueError, 'libc alias'):
            self.verify(self.mapping())

    def test_other_arch_libc_deleted_and_matching_copies_are_rejected(self):
        for name in ('ld-musl-aarch64.so.1', 'libc.musl-aarch64.so.1', 'libc.so.6'):
            other = self.root / name
            other.write_bytes(self.library.read_bytes())
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'unreviewed'):
                self.verify(self.mapping() + self.mapping(other))
        with self.assertRaisesRegex(ValueError, 'deleted'):
            self.verify(self.mapping().rstrip() + ' (deleted)\n')
        copy_path = self.root / 'other' / self.library.name
        copy_path.parent.mkdir()
        copy_path.write_bytes(self.library.read_bytes())
        with self.assertRaisesRegex(ValueError, 'unexpected library'):
            self.verify(self.mapping(copy_path))

    def test_missing_mapping_wrong_hash_inode_or_device_fail(self):
        for text in ('', self.mapping(inode=self.library.stat().st_ino + 1),
                     self.mapping(device=(255, 255))):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.verify(text)
        with self.assertRaisesRegex(ValueError, 'package hash'):
            self.verify(self.mapping(), 'f' * 64)

    def test_c_probes_follow_complete_installed_and_default_loader_verification(self):
        maps = self.root / 'maps'
        maps.write_text(self.mapping())
        with patch.object(checks, 'read_musl_manifest', return_value=(self.manifest, 'b' * 64)), \
             patch.object(checks, 'musl_packages') as packages, \
             patch.object(checks, 'exercise_musl_regex') as regex, \
             patch.object(checks, 'exercise_musl_compatibility') as compatibility:
            result = checks.check_musl('amd64', self.root / 'install.json', maps)
            packages.return_value.verify_installed.assert_called_once_with('amd64', self.manifest)
            self.assertEqual(result['aliases'], self.manifest['aliases'])
            self.assertEqual(result['probes'], checks.MUSL_PROBES)
            self.assertEqual(result['install_manifest_sha256'], 'b' * 64)
            regex.assert_called_once()
            compatibility.assert_called_once()
            regex.reset_mock()
            compatibility.reset_mock()
            maps.write_text(self.mapping(inode=self.library.stat().st_ino + 1))
            with self.assertRaisesRegex(ValueError, 'inode'):
                checks.check_musl('amd64', self.root / 'install.json', maps)
            regex.assert_not_called()
            compatibility.assert_not_called()
            maps.write_text(self.mapping())
            packages.return_value.verify_installed.side_effect = ValueError('bad installed package')
            with self.assertRaisesRegex(ValueError, 'bad installed package'):
                checks.check_musl('amd64', self.root / 'install.json', maps)
            regex.assert_not_called()
            compatibility.assert_not_called()


class LoadedPythonIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.manifest = PythonInstallManifestTests().manifest()
        for name, filename in (('executable', 'python3.14'), ('library', 'libpython3.14.so.1.0'),
                               ('abi_library', 'libpython3.so'), ('ssl_extension', '_ssl.fixture.so')):
            path = self.root / filename
            path.write_bytes(('signed ' + name + ' fixture').encode())
            self.manifest[name]['path'] = str(path)
            self.manifest[name]['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.python3 = self.root / 'python3'
        self.python3.symlink_to('python3.14')
        self.python = self.root / 'python'
        self.python.symlink_to('python3')
        self.venv = self.root / 'venv-python'
        self.venv.symlink_to('python')
        self.process = self.root / 'proc-exe'
        self.process.symlink_to('python3.14')
        self.manifest['aliases'] = {str(self.python): 'python3', str(self.python3): 'python3.14'}

    def mapping(self, name, **changes):
        path = Path(self.manifest[name]['path'])
        metadata = path.stat()
        device = changes.get('device', (os.major(metadata.st_dev), os.minor(metadata.st_dev)))
        inode = changes.get('inode', metadata.st_ino)
        return f'7f100000-7f101000 r-xp 00000000 {device[0]:02x}:{device[1]:02x} {inode} {path}\n'

    def maps(self):
        return self.mapping('library') + self.mapping('ssl_extension')

    def verify(self, maps=None, executable=None):
        import _ssl
        with patch.object(_ssl, '__file__', self.manifest['ssl_extension']['path'], create=True):
            return checks.verify_python_files(self.manifest, self.maps() if maps is None else maps,
                                               self.venv if executable is None else executable, self.process)

    def test_venv_alias_process_binary_and_both_default_library_mappings_match(self):
        result = self.verify()
        self.assertEqual(set(result['libraries']), {'python', 'python_ssl'})
        for name in ('executable', 'abi_library'):
            self.assertEqual(result['files'][name]['sha256'], self.manifest[name]['sha256'])
        self.assertEqual(result['aliases'], self.manifest['aliases'])
        self.assertEqual(self.verify(self.maps() + self.mapping('abi_library')), result)

    def test_wrong_interpreter_alias_or_process_binary_is_rejected(self):
        other = self.root / 'vendor-python'
        other.write_bytes(b'vendor interpreter')
        for alias in (self.venv, self.process, self.python, self.python3):
            target = alias.readlink()
            alias.unlink()
            alias.symlink_to(other.name)
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                self.verify()
            alias.unlink()
            alias.symlink_to(target)
        self.python.unlink()
        self.python.write_bytes(Path(self.manifest['executable']['path']).read_bytes())
        with self.assertRaisesRegex(ValueError, 'executable alias'):
            self.verify(executable=Path(self.manifest['executable']['path']))

    def test_every_python_runtime_hash_and_default_binding_is_required(self):
        for name in ('executable', 'library', 'abi_library', 'ssl_extension'):
            path = Path(self.manifest[name]['path'])
            original = path.read_bytes()
            path.write_bytes(original + b'changed')
            with self.subTest(file=name), self.assertRaises(ValueError):
                self.verify()
            path.write_bytes(original)
        for name in ('library', 'ssl_extension'):
            maps = self.maps().replace(self.mapping(name), '')
            with self.subTest(mapping=name), self.assertRaisesRegex(ValueError, 'did not map'):
                self.verify(maps)

    def test_old_python_library_or_extension_mapping_and_deleted_mapping_are_rejected(self):
        old = self.root / 'libpython3.13.so.1.0'
        old.write_bytes(b'old Python library')
        metadata = old.stat()
        line = (f'7f100000-7f101000 r-xp 00000000 {os.major(metadata.st_dev):02x}:'
                f'{os.minor(metadata.st_dev):02x} {metadata.st_ino} {old}\n')
        with self.assertRaisesRegex(ValueError, 'unreviewed Python library'):
            self.verify(self.maps() + line)
        for name in ('library', 'ssl_extension'):
            original = self.mapping(name)
            for changed in (self.mapping(name, inode=metadata.st_ino),
                            self.mapping(name, device=(255, 255)),
                            original.rstrip() + ' (deleted)\n'):
                with self.subTest(name=name, changed=changed), self.assertRaises(ValueError):
                    self.verify(self.maps().replace(original, changed))
        import _ssl
        with patch.object(_ssl, '__file__', str(old), create=True):
            with self.assertRaisesRegex(ValueError, 'unreviewed Python extension'):
                checks.verify_python_files(self.manifest, self.maps(), self.venv, self.process)

    def test_python_gate_requires_complete_installed_package_and_tls_qualification(self):
        import _ssl
        maps = self.root / 'maps'
        maps.write_text(self.maps())
        packages = checks.python_packages()
        with patch.object(checks, 'read_python_manifest', return_value=(self.manifest, 'c' * 64)), \
             patch.object(sys, 'executable', str(self.venv)), \
             patch.object(checks, 'PROC_EXECUTABLE_PATH', self.process), \
             patch.object(_ssl, '__file__', self.manifest['ssl_extension']['path'], create=True), \
             patch.object(packages, 'verify_installed', return_value=self.manifest) as installed, \
             patch.object(checks, 'check_socket_runtime', return_value={'library': {}}), \
             patch.object(checks, 'check_hashlib_runtime', return_value=({}, {})), \
             patch.object(checks, 'exercise_python', return_value={
                 'version': '3.14.11', 'tls_probes': dict(checks.PYTHON_TLS_PROBES)}) as probes:
            result = checks.check_python('amd64', self.root / 'manifest.json', maps)
            self.assertEqual(result['tls_probes'], checks.PYTHON_TLS_PROBES)
            self.assertEqual(result['install_manifest_sha256'], 'c' * 64)
            installed.assert_called_once_with(packages.reviewed_spec(), 'amd64', self.manifest)
            probes.assert_called_once()
            installed.side_effect = ValueError('installed package mismatch')
            probes.reset_mock()
            with self.assertRaisesRegex(ValueError, 'installed package mismatch'):
                checks.check_python('amd64', self.root / 'manifest.json', maps)
            probes.assert_not_called()


class BenignFunctionalChecksTests(unittest.TestCase):
    def test_ordinary_libc_consumers_work_without_external_network(self):
        checks.exercise_musl_compatibility()

    def test_child_process_timeout_or_bad_result_does_not_pass(self):
        with patch.object(checks.subprocess, 'run',
                          side_effect=checks.subprocess.TimeoutExpired('python', 10)):
            with self.assertRaises(checks.subprocess.TimeoutExpired):
                checks.exercise_musl_compatibility()
        child = checks.subprocess.CompletedProcess([], 0, 'wrong\n', '')
        with patch.object(checks.subprocess, 'run', return_value=child):
            with self.assertRaisesRegex(ValueError, 'process execution'):
                checks.exercise_musl_compatibility()

    @unittest.skipUnless(sys.platform == 'linux' and any(Path('/lib').glob('ld-musl-*.so.1')),
                         'Real C regex probes require the fixed native musl image')
    def test_fixed_native_libc_runs_benign_regex_and_compatibility_probes(self):
        # check_musl proves signed package and mapped loader bytes first.
        report = checks.check_musl(checks.architecture())
        self.assertEqual(report['probes'], checks.MUSL_PROBES)

    def test_normal_and_malformed_xml_are_checked_with_the_real_parser(self):
        with patch.object(pyexpat, 'EXPAT_VERSION', 'expat_2.11.0'), \
             patch.object(pyexpat, 'version_info', (2, 11, 0)):
            self.assertEqual(checks.exercise_expat(), '2.11.0')
        with patch.object(pyexpat, 'EXPAT_VERSION', 'expat_2.8.5'):
            with self.assertRaisesRegex(ValueError, 'pyexpat version'):
                checks.exercise_expat()

    def test_default_ca_trust_and_in_memory_tls_object_work_without_network(self):
        with patch.object(ssl, 'OPENSSL_VERSION', 'OpenSSL 3.5.10 fixture'), \
             patch.object(ssl, 'OPENSSL_VERSION_INFO', (3, 5, 0, 10, 0)):
            self.assertEqual(checks.exercise_openssl(), '3.5.10')
        with patch.object(ssl, 'OPENSSL_VERSION', 'OpenSSL 3.5.8 fixture'):
            with self.assertRaisesRegex(ValueError, 'ssl version'):
                checks.exercise_openssl()

    def test_client_tls_message_tracing_is_disabled(self):
        context = ssl.create_default_context()
        context._msg_callback = lambda *args: None
        with (patch.object(ssl, 'OPENSSL_VERSION', 'OpenSSL 3.5.10 fixture'),
              patch.object(ssl, 'OPENSSL_VERSION_INFO', (3, 5, 0, 10, 0)),
              patch.object(ssl, 'create_default_context', return_value=context),
              self.assertRaisesRegex(ValueError, 'message callback')):
            checks.exercise_openssl()

    def test_openssl_numeric_version_must_match_the_reviewed_release(self):
        with patch.object(ssl, 'OPENSSL_VERSION', 'OpenSSL 3.5.10 fixture'):
            for version in ((3, 5, 0, 8, 0), (3, 5, 10, 0, 0), (3, 5, 0, 10, 15)):
                with self.subTest(version=version), \
                     patch.object(ssl, 'OPENSSL_VERSION_INFO', version):
                    with self.assertRaisesRegex(ValueError, 'ssl version'):
                        checks.exercise_openssl()

    def fixed_wrap_bio(self, context, *args, **kwargs):
        if context.check_hostname and not kwargs.get('server_hostname'):
            raise ValueError('check_hostname requires server_hostname')
        return self.original_wrap_bio(context, *args, **kwargs)

    def test_hostname_rejection_and_real_sni_switch_handshake_without_network(self):
        # Local Python may predate the upstream guard; model only that entry
        # rejection while exercising the real certificate, callback and BIOs.
        self.original_wrap_bio = ssl.SSLContext.wrap_bio
        with patch.object(ssl.SSLContext, 'wrap_bio',
                          lambda context, *args, **kwargs: self.fixed_wrap_bio(context, *args, **kwargs)), \
             patch.object(checks, 'exercise_python_spki', return_value=True):
            self.assertEqual(checks.exercise_python_tls(), checks.PYTHON_TLS_PROBES)

    def test_spki_probe_requires_the_exact_rejection_and_fixture(self):
        for code in (28, 20):
            error = ssl.SSLCertVerificationError('fixture')
            error.verify_code = code
            with patch.object(checks, 'memory_tls_handshake', side_effect=error):
                if code == 28:
                    self.assertTrue(checks.exercise_python_spki())
                else:
                    with self.assertRaisesRegex(ValueError, 'unrelated reason'):
                        checks.exercise_python_spki()
        with patch.object(checks, 'memory_tls_handshake'):
            with self.assertRaisesRegex(ValueError, 'accepted the distrusted'):
                checks.exercise_python_spki()
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'distrusted.zip'
            fixture.write_bytes(b'tampered')
            with patch.object(checks, 'SPKI_FIXTURE', fixture):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    checks.exercise_python_spki()

    def test_a_missing_hostname_guard_blocks_before_sni_or_handshake(self):
        original = ssl.SSLContext.wrap_bio

        def unchecked(context, *args, **kwargs):
            previous = context.check_hostname
            context.check_hostname = False
            try:
                return original(context, *args, **kwargs)
            finally:
                context.check_hostname = previous

        with patch.object(ssl.SSLContext, 'wrap_bio', unchecked), \
             patch.object(checks, 'memory_tls_handshake') as handshake:
            with self.assertRaisesRegex(ValueError, 'absent server_hostname'):
                checks.exercise_python_tls()
        handshake.assert_not_called()

    def test_tls_control_rejects_a_wrong_peer_hostname_with_real_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key = Path(directory) / 'certificate.pem', Path(directory) / 'key.pem'
            certificate.write_text(checks.TLS_CERTIFICATE)
            key.write_text(checks.TLS_PRIVATE_KEY)
            server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_context.load_cert_chain(certificate, key)
            client_context = ssl.create_default_context(cadata=checks.TLS_CERTIFICATE)
            client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
            client = client_context.wrap_bio(client_in, client_out, server_hostname='wrong.invalid')
            server = server_context.wrap_bio(server_in, server_out, server_side=True)
            with self.assertRaises(ssl.SSLCertVerificationError):
                checks.memory_tls_handshake(client, server, client_in, client_out, server_in, server_out)

    def test_python_version_gate_precedes_tls_checks(self):
        from collections import namedtuple
        version = namedtuple('Version', 'major minor micro releaselevel serial')
        with patch.object(sys, 'version_info', version(3, 14, 7, 'final', 0)), \
             patch.object(checks, 'exercise_python_tls') as tls:
            with self.assertRaisesRegex(ValueError, 'ordinary Python version'):
                checks.exercise_python()
            tls.assert_not_called()
        with patch.object(sys, 'version_info', version(3, 14, 11, 'final', 0)), \
             patch.object(checks.platform, 'python_implementation', return_value='CPython'), \
             patch.object(sys, 'abiflags', ''), \
             patch.object(checks, 'exercise_python_tls', return_value=dict(checks.PYTHON_TLS_PROBES)):
            self.assertEqual(checks.exercise_python(),
                             {'version': '3.14.11', 'tls_probes': checks.PYTHON_TLS_PROBES})

    @unittest.skipUnless(sys.version_info[:3] == (3, 14, 11), 'Requires the reviewed native Python')
    def test_reviewed_native_python_runs_the_unmodified_tls_probes(self):
        self.assertEqual(checks.exercise_python(),
                         {'version': '3.14.11', 'tls_probes': checks.PYTHON_TLS_PROBES})


class LoadedSQLiteIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.library = self.root / 'libsqlite3.so.3.55.0'
        self.library.write_bytes(b'reviewed SQLite native library fixture')
        self.alias = self.root / 'libsqlite3.so.0'
        self.alias.symlink_to(self.library.name)
        self.manifest = {'library': {'path': str(self.library), 'soname': self.alias.name,
                                    'sha256': hashlib.sha256(self.library.read_bytes()).hexdigest()}}

    def mapping(self, path=None, inode=None):
        path = path or self.library
        entry = path.stat()
        return (f'7f100000-7f101000 r-xp 00000000 {os.major(entry.st_dev):02x}:'
                f'{os.minor(entry.st_dev):02x} {entry.st_ino if inode is None else inode} {path}\n')

    def test_only_reviewed_alias_canonical_file_and_mapped_inode_are_accepted(self):
        result = checks.verify_sqlite_files(self.manifest, self.mapping() + self.mapping(self.alias))
        self.assertEqual(result['sha256'], self.manifest['library']['sha256'])
        self.assertEqual(result['inode'], self.library.stat().st_ino)
        for maps in ('', self.mapping(inode=self.library.stat().st_ino + 1),
                     self.mapping().rstrip() + ' (deleted)\n'):
            with self.subTest(maps=maps), self.assertRaises(ValueError):
                checks.verify_sqlite_files(self.manifest, maps)

    def test_obsolete_siblings_wrong_alias_and_a_second_mapped_library_fail(self):
        old = self.root / 'libsqlite3.so.3.53.4'; old.write_bytes(b'obsolete vendor library')
        with self.assertRaisesRegex(ValueError, 'obsolete or unreviewed'):
            checks.verify_sqlite_files(self.manifest, self.mapping())
        old.unlink()
        outside = self.root / 'outside'; outside.mkdir()
        alternate = outside / 'libsqlite3.so.0'; alternate.write_bytes(b'alternate')
        with self.assertRaisesRegex(ValueError, 'unexpected library'):
            checks.verify_sqlite_files(self.manifest, self.mapping() + self.mapping(alternate))
        self.alias.unlink(); self.alias.symlink_to(alternate)
        with self.assertRaisesRegex(ValueError, 'SONAME alias'):
            checks.verify_sqlite_files(self.manifest, self.mapping())

    def test_changed_bytes_or_regular_alias_cannot_pass(self):
        changed = copy.deepcopy(self.manifest); changed['library']['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'package hash'):
            checks.verify_sqlite_files(changed, self.mapping())
        self.alias.unlink(); self.alias.write_bytes(self.library.read_bytes())
        with self.assertRaisesRegex(ValueError, 'SONAME alias'):
            checks.verify_sqlite_files(self.manifest, self.mapping())

    def test_runtime_binding_requires_actual_source_id_options_and_successful_probes(self):
        with closing(sqlite3.connect(':memory:')) as database:
            version, source_id = database.execute('SELECT sqlite_version(), sqlite_source_id()').fetchone()
            options = [row[0] for row in database.execute('PRAGMA compile_options')]
        limits = {'schema': 10000000, 'trigger_steps': 65000}
        self.manifest.update(upstream_version=version, source_id=source_id, required_compile_options=options,
                             required_limit_defaults=limits)
        build = SimpleNamespace(read_build_manifest=Mock(return_value=self.manifest),
            json_bytes=lambda value: (json.dumps(value, sort_keys=True) + '\n').encode())
        maps = self.root / 'maps'; maps.write_text(self.mapping())
        with patch.object(checks, 'sqlite_builder', return_value=build), \
                patch.object(checks, 'SQLITE_VERSION', version), patch.dict(os.environ, {}, clear=True), \
                patch.object(checks, 'sqlite_limit_defaults', return_value=limits), \
                patch.object(checks.sqlite_security, 'exercise_sqlite_security',
                             return_value=checks.sqlite_security.expected_report()) as probes:
            result = checks.check_sqlite('amd64', self.root / 'manifest.json', maps, self.root / 'lock.json')
            self.assertEqual(result['source_id'], source_id)
            self.assertEqual(result['compile_options'], options)
            self.assertEqual(result['limit_defaults'], limits)
            self.assertEqual(result['libraries']['sqlite']['sha256'], self.manifest['library']['sha256'])
            probes.assert_called_once_with(expected_version=version, expected_source_id=source_id)
            probes.reset_mock()
            for field, value in (('source_id', 'unreviewed'), ('upstream_version', '3.53.4'),
                                 ('required_compile_options', options[:-1]), ('required_limit_defaults', {})):
                original = self.manifest[field]; self.manifest[field] = value
                with self.subTest(field=field), self.assertRaises(ValueError):
                    checks.check_sqlite('amd64', self.root / 'manifest.json', maps, self.root / 'lock.json')
                probes.assert_not_called(); self.manifest[field] = original
            probes.side_effect = ValueError('SQLite probe failed')
            with self.assertRaisesRegex(ValueError, 'SQLite probe failed'):
                checks.check_sqlite('amd64', self.root / 'manifest.json', maps, self.root / 'lock.json')

    def test_loader_override_blocks_direct_check_before_reading_a_manifest(self):
        for name in ('LD_LIBRARY_PATH', 'LD_PRELOAD'):
            with patch.dict(os.environ, {name: ''}, clear=True), \
                    patch.object(checks, 'sqlite_builder') as build, self.assertRaises(ValueError):
                checks.check_sqlite('amd64')
            build.assert_not_called()

    def test_new_public_limit_categories_are_read_from_the_connection(self):
        database = Mock()
        database.getlimit.side_effect = {13: 10000000, 14: 65000}.__getitem__
        self.assertEqual(checks.sqlite_limit_defaults(database), {'schema': 10000000, 'trigger_steps': 65000})
        self.assertEqual([call.args[0] for call in database.getlimit.call_args_list], [13, 14])


class RuntimeReportTests(unittest.TestCase):
    def results(self):
        def library(name):
            return {'path': '/usr/lib/' + name, 'sha256': 'b' * 64,
                    'device': '0:1', 'inode': 123}
        python = dhi_python_packages.build_security_manifest('arm64', root=None)
        musl = alpine_musl_sources.build_security_manifest('arm64', root=None)
        with tempfile.TemporaryDirectory() as directory:
            root = write_synthetic_dependency_locks(directory)
            replacement = build_patched_expat.expected_manifest('arm64', root)
            valid = dependency_report('arm64', root=root)
        return (
            {'version': '2.11.0', 'libraries': {'expat': library('libexpat.so.1.14.0')},
             'source_manifest_sha256': 'c' * 64, 'install_manifest_sha256': 'd' * 64,
             'build_manifest': replacement,
             'build_manifest_sha256': hashlib.sha256(build_patched_expat.json_bytes(replacement)).hexdigest(),
             'security_probes': checks.expat_security.expected_report()},
            {'version': '3.5.10', 'certificate_trust': trust_report('arm64'),
             'build_manifest': valid['openssl_build_manifest'],
             'build_manifest_sha256': valid['openssl_build_manifest_sha256'],
             'libraries': {'ssl': library('libssl.so.3'),
                                            'crypto': library('libcrypto.so.3')}},
            {'version': '3.14.11',
             'libraries': {'python': library('libpython3.14.so.1.0'),
                           'python_ssl': library('_ssl.fixture.so')},
             'files': {'executable': library('python3.14'), 'abi_library': library('libpython3.so')},
             'aliases': python['aliases'], 'tls_probes': dict(checks.PYTHON_TLS_PROBES),
             **{key: valid[key] for key in
                ('socket_manifest', 'socket_manifest_sha256', 'socket_probes', 'hashlib_probes')},
             'source_manifest_sha256': 'e' * 64, 'install_manifest_sha256': 'f' * 64},
            {'version': '1.2.6-r5', 'libraries': {'musl': library('ld-musl-aarch64.so.1')},
             'aliases': musl['aliases'], 'probes': dict(checks.MUSL_PROBES),
             'source_manifest_sha256': 'a' * 64, 'install_manifest_sha256': 'b' * 64},
            {'version': '3.55.0', 'source_id': valid['sqlite_source_id'],
             'compile_options': valid['sqlite_compile_options'],
             'limit_defaults': valid['sqlite_limit_defaults'],
             'libraries': {'sqlite': valid['loaded_libraries']['sqlite']},
             'build_manifest': valid['sqlite_build_manifest'],
             'build_manifest_sha256': valid['sqlite_build_manifest_sha256'],
             'security_probes': valid['sqlite_security_probes']},
        )

    def test_report_binds_both_versions_loaded_hashes_and_source_install_manifests(self):
        expat, openssl, python, musl, sqlite = self.results()
        with patch.object(checks, 'architecture', return_value='arm64'), \
             patch.dict(os.environ, {}, clear=True), \
             patch.object(checks, 'check_expat', return_value=expat), \
             patch.object(checks, 'check_openssl', return_value=openssl), \
             patch.object(checks, 'check_python', return_value=python), \
             patch.object(checks, 'check_musl', return_value=musl), \
             patch.object(checks, 'check_sqlite', return_value=sqlite):
            report = checks.qualify_runtime()
        self.assertEqual(report, {
            'schema': 9, 'arch': 'arm64', 'success': True, 'tests': 5, 'failures': 0,
            'errors': [], 'versions': {'expat': '2.11.0', 'openssl': '3.5.10', 'python': '3.14.11',
                                      'musl': '1.2.6-r5', 'sqlite': '3.55.0'},
            'loaded_libraries': {**expat['libraries'], **openssl['libraries'], **python['libraries'],
                                 **musl['libraries'], **sqlite['libraries']},
            'expat_source_manifest_sha256': 'c' * 64,
            'expat_install_manifest_sha256': 'd' * 64,
            'expat_build_manifest': expat['build_manifest'],
            'expat_build_manifest_sha256': expat['build_manifest_sha256'],
            'expat_security_probes': expat['security_probes'],
            'python_source_manifest_sha256': 'e' * 64,
            'python_install_manifest_sha256': 'f' * 64,
            'python_files': python['files'], 'python_aliases': python['aliases'],
            'python_tls_probes': python['tls_probes'],
            **{key: python[key] for key in ('socket_manifest', 'socket_manifest_sha256', 'socket_probes', 'hashlib_probes')},
            'musl_source_manifest_sha256': 'a' * 64,
            'musl_install_manifest_sha256': 'b' * 64,
            'musl_aliases': musl['aliases'], 'musl_probes': musl['probes'],
            'certificate_trust': openssl['certificate_trust'],
            'openssl_build_manifest': openssl['build_manifest'],
            'openssl_build_manifest_sha256': openssl['build_manifest_sha256'],
            'sqlite_source_id': sqlite['source_id'], 'sqlite_compile_options': sqlite['compile_options'],
            'sqlite_limit_defaults': sqlite['limit_defaults'],
            'sqlite_build_manifest': sqlite['build_manifest'],
            'sqlite_build_manifest_sha256': sqlite['build_manifest_sha256'],
            'sqlite_security_probes': sqlite['security_probes'],
        })

    def test_dependency_failure_is_reported_and_the_other_check_still_runs(self):
        _, openssl, python, musl, sqlite = self.results()
        with patch.object(checks, 'architecture', return_value='amd64'), \
             patch.dict(os.environ, {}, clear=True), \
             patch.object(checks, 'check_expat', side_effect=ValueError('wrong binding')), \
             patch.object(checks, 'check_openssl', return_value=openssl) as ssl_check, \
             patch.object(checks, 'check_python', return_value=python) as python_check, \
             patch.object(checks, 'check_musl', return_value=musl) as musl_check, \
             patch.object(checks, 'check_sqlite', return_value=sqlite) as sqlite_check:
            report = checks.qualify_runtime()
        self.assertFalse(report['success'])
        self.assertEqual(report['tests'], 5)
        self.assertEqual(report['failures'], 1)
        self.assertEqual(report['errors'], [{'check': 'expat', 'message': 'wrong binding'}])
        self.assertEqual(report['versions'], {'openssl': '3.5.10', 'python': '3.14.11', 'musl': '1.2.6-r5',
                                            'sqlite': '3.55.0'})
        ssl_check.assert_called_once()
        python_check.assert_called_once()
        musl_check.assert_called_once()
        sqlite_check.assert_called_once()

    def test_loader_overrides_block_qualification_before_importing_dependencies(self):
        for name in ('LD_LIBRARY_PATH', 'LD_PRELOAD'):
            with self.subTest(name=name), \
                 patch.object(checks, 'architecture', return_value='amd64'), \
                 patch.dict(os.environ, {name: '/unexpected'}, clear=True), \
                 patch.object(checks, 'check_expat') as expat, \
                 patch.object(checks, 'check_openssl') as openssl, \
                 patch.object(checks, 'check_python') as python, \
                 patch.object(checks, 'check_musl') as musl, \
                 patch.object(checks, 'check_sqlite') as sqlite:
                report = checks.qualify_runtime()
                self.assertFalse(report['success'])
                self.assertEqual(report['tests'], 0)
                self.assertEqual(report['errors'][0]['check'], 'environment')
                expat.assert_not_called()
                openssl.assert_not_called()
                python.assert_not_called()
                musl.assert_not_called()
                sqlite.assert_not_called()

    def test_report_cli_emits_failure_json_and_returns_nonzero(self):
        report = {'success': False, 'errors': [{'check': 'expat', 'message': 'wrong binding'}]}
        output = io.StringIO()
        with patch.object(checks, 'qualify_runtime', return_value=report), redirect_stdout(output):
            self.assertEqual(checks.main(['--report']), 1)
        self.assertEqual(json.loads(output.getvalue()), report)


class RetainedDependencyReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = write_synthetic_dependency_locks(self.temporary.name)
        self.manifest = ExpatInstallManifestTests().manifest()
        self.python = PythonInstallManifestTests().manifest()
        self.musl = alpine_musl_sources.build_security_manifest('amd64', root=None)
        self.report = dependency_report('amd64', root=self.root)

    def validate(self, report):
        return checks.validate_report(report, 'amd64', root=self.root)

    def copy_build_lock(self, root):
        destination = Path(root) / 'docs/expat-build.json'
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((self.root / 'docs/expat-build.json').read_bytes())
        (destination.parent / 'openssl-build.json').write_bytes((ROOT / 'docs/openssl-build.json').read_bytes())
        (destination.parent / 'python-socket-build.json').write_bytes((ROOT / 'docs/python-socket-build.json').read_bytes())
        (destination.parent / 'sqlite-build.json').write_bytes((self.root / 'docs/sqlite-build.json').read_bytes())

    def test_original_native_report_replays_without_runtime_filesystem(self):
        with patch.object(checks, 'file_identity', side_effect=AssertionError('runtime access')), \
             patch.object(checks, 'check_expat', side_effect=AssertionError('runtime import')), \
             patch.object(checks, 'check_openssl', side_effect=AssertionError('runtime import')), \
             patch.object(checks, 'check_python', side_effect=AssertionError('runtime import')), \
             patch.object(checks, 'check_musl', side_effect=AssertionError('runtime import')), \
             patch.object(checks, 'check_sqlite', side_effect=AssertionError('runtime import')):
            for arch in ('amd64', 'arm64'):
                report = dependency_report(arch, root=self.root)
                with self.subTest(arch=arch):
                    self.assertEqual(checks.validate_report(report, arch, root=self.root), report)

    def test_replacement_manifest_hash_and_actual_loaded_hash_are_separate_obligations(self):
        for field in ('expat_build_manifest', 'expat_build_manifest_sha256', 'expat_security_probes'):
            report = copy.deepcopy(self.report)
            del report[field]
            with self.subTest(missing=field), self.assertRaisesRegex(ValueError, 'report schema'):
                self.validate(report)
        invalid = []
        report = copy.deepcopy(self.report)
        report['expat_build_manifest'] = None
        invalid.append((report, 'preparation or unqualified'))
        report = copy.deepcopy(self.report)
        report['expat_build_manifest']['library']['sha256'] = '0' * 64
        report['expat_build_manifest_sha256'] = hashlib.sha256(
            build_patched_expat.json_bytes(report['expat_build_manifest'])).hexdigest()
        report['loaded_libraries']['expat']['sha256'] = '0' * 64
        invalid.append((report, 'differs from reviewed build'))
        report = copy.deepcopy(self.report)
        report['expat_build_manifest_sha256'] = '0' * 64
        invalid.append((report, 'replacement manifest hash differs'))
        report = copy.deepcopy(self.report)
        report['loaded_libraries']['expat']['sha256'] = self.manifest['library']['sha256']
        invalid.append((report, 'Expat hash differs from the reviewed replacement'))
        for report, message in invalid:
            original = copy.deepcopy(report)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.validate(report)
            self.assertEqual(report, original)

    def test_preparation_receipt_cannot_pass_with_a_matching_self_recorded_hash(self):
        report = copy.deepcopy(self.report)
        report['expat_build_manifest'].update(qualified=False, purpose='preparation-only')
        report['expat_build_manifest_sha256'] = hashlib.sha256(
            build_patched_expat.json_bytes(report['expat_build_manifest'])).hexdigest()
        with self.assertRaisesRegex(ValueError, 'preparation or unqualified'):
            self.validate(report)

    def test_sqlite_build_source_options_loaded_bytes_and_each_probe_are_separate_obligations(self):
        for field in ('sqlite_source_id', 'sqlite_compile_options', 'sqlite_limit_defaults', 'sqlite_build_manifest',
                      'sqlite_build_manifest_sha256', 'sqlite_security_probes'):
            report = copy.deepcopy(self.report); del report[field]
            with self.subTest(missing=field), self.assertRaisesRegex(ValueError, 'report schema'):
                self.validate(report)
        mutations = [('sqlite_source_id', 'unreviewed'), ('sqlite_compile_options', []),
                     ('sqlite_limit_defaults', {}),
                     ('sqlite_build_manifest_sha256', '0' * 64), ('sqlite_security_probes', {})]
        for field in checks.sqlite_security.PROBES:
            mutations.append(('sqlite_security_probes', {**checks.sqlite_security.expected_report(), field: False}))
            mutations.append(('sqlite_security_probes', {**checks.sqlite_security.expected_report(), field: 1}))
        for field, value in mutations:
            report = copy.deepcopy(self.report); report[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.validate(report)
        report = copy.deepcopy(self.report); report['loaded_libraries']['sqlite']['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'SQLite loaded-library hash'):
            self.validate(report)
        report = copy.deepcopy(self.report)
        report['sqlite_build_manifest']['library']['sha256'] = '0' * 64
        report['sqlite_build_manifest_sha256'] = hashlib.sha256(
            checks.sqlite_builder().json_bytes(report['sqlite_build_manifest'])).hexdigest()
        report['loaded_libraries']['sqlite']['sha256'] = '0' * 64
        with self.assertRaises(ValueError): self.validate(report)

    def test_sqlite_preparation_cannot_qualify_and_nullable_native_pin_stays_blocked(self):
        report = copy.deepcopy(self.report)
        report['sqlite_build_manifest'].update(qualified=False, purpose='preparation-only')
        report['sqlite_build_manifest_sha256'] = hashlib.sha256(
            checks.sqlite_builder().json_bytes(report['sqlite_build_manifest'])).hexdigest()
        with self.assertRaises(ValueError): self.validate(report)
        path = self.root / 'docs/sqlite-build.json'
        original = path.read_bytes()
        for field in ('expected_library_sha256', 'compiler_sha256', 'expected_vendor_library_sha256'):
            spec = json.loads(original); spec[field]['arm64'] = None
            path.write_bytes(checks.sqlite_builder().json_bytes(spec))
            with self.subTest(field=field), self.assertRaises(ValueError): self.validate(self.report)
        path.write_bytes(original)

    def test_missing_failed_or_mistyped_expat_probes_block_the_complete_retained_validator(self):
        invalid = [None, {}, {**self.report['expat_security_probes'], 'unexpected': True}]
        for field, value in (('passed', False), ('tests', True), ('ordinary_xml', False),
                             ('bounded_entity_control', False), ('entity_preflight_rejection', False),
                             ('amplification_reset', False), ('allocation_reset', False),
                             ('preflight_emitted_characters', 1), ('reset_rejections', 0),
                             ('allocation_reset_cycles', True), ('maximum_input_bytes', 1)):
            invalid.append({**self.report['expat_security_probes'], field: value})
        for probes in invalid:
            report = {**self.report, 'expat_security_probes': probes}
            with self.subTest(probes=probes), self.assertRaisesRegex(
                    ValueError, 'Expat security-probe report'):
                self.validate(report)

    def test_replay_uses_the_build_lock_in_the_requested_root_and_rejects_null_pins(self):
        original = (self.root / 'docs/expat-build.json').read_bytes()
        for field, value, message in (
                ('expected_library_sha256', '0' * 64, 'differs from reviewed build'),
                ('compiler_sha256', '0' * 64, 'differs from reviewed build'),
                ('expected_library_sha256', None, 'preparation is not qualified')):
            spec = json.loads(original)
            spec[field]['arm64'] = value
            (self.root / 'docs/expat-build.json').write_bytes(build_patched_expat.json_bytes(spec))
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, message):
                self.validate(self.report)
        (self.root / 'docs/expat-build.json').write_bytes(original)
        (self.root / 'docs/expat-build.json').unlink()
        with self.assertRaisesRegex(ValueError, 'bounded regular file'):
            self.validate(self.report)

    def test_replay_derives_both_manifest_hashes_from_the_real_reviewed_source_map(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = root / 'docs/os-package-sources.json'
            lock.parent.mkdir()
            self.copy_build_lock(root)
            spec = alpine_expat_sources.reviewed_spec()
            lock.write_text(json.dumps({'origins': [spec, dhi_python_packages.reviewed_spec(),
                                                   dhi_certificate_packages.reviewed_spec(),
                                                   alpine_musl_sources.reviewed_spec()]}))
            self.assertEqual(checks.validate_report(self.report, 'amd64', root), self.report)
            spec['recipe']['sha256'] = 'a' * 64
            lock.write_text(json.dumps({'origins': [spec, dhi_python_packages.reviewed_spec(),
                                                   dhi_certificate_packages.reviewed_spec(),
                                                   alpine_musl_sources.reviewed_spec()]}))
            with self.assertRaisesRegex(ValueError, 'exact reviewed Alpine origin'):
                checks.validate_report(self.report, 'amd64', root)

    def test_failed_wrong_arch_incomplete_and_invalid_report_fields_are_rejected(self):
        invalid = [None, {}, {**self.report, 'unexpected': True}]
        for key, value in (('schema', True), ('schema', 1), ('schema', 3), ('arch', 'arm64'), ('success', 1),
                           ('tests', True), ('tests', 2), ('tests', 3), ('failures', False), ('failures', 1),
                           ('errors', [{}]), ('versions', {'expat': '2.11.0', 'openssl': '3.5.8'}),
                           ('expat_source_manifest_sha256', 'b' * 64),
                           ('expat_install_manifest_sha256', 'b' * 64),
                           ('python_source_manifest_sha256', 'b' * 64),
                           ('python_install_manifest_sha256', 'b' * 64),
                           ('musl_source_manifest_sha256', 'b' * 64),
                           ('musl_install_manifest_sha256', 'b' * 64),
                           ('musl_aliases', {}), ('musl_probes', {}),
                           ('musl_probes', {**checks.MUSL_PROBES, 'regex_length_limit': 1}),
                           ('musl_probes', {**checks.MUSL_PROBES, 'process_exec': False}),
                           ('python_tls_probes', {}),
                           ('python_tls_probes', {**checks.PYTHON_TLS_PROBES,
                                                  'wrap_bio_requires_hostname': 1}),
                           ('python_aliases', {'/usr/bin/python': 'other'})):
            invalid.append({**self.report, key: value})
        for report in invalid:
            with self.subTest(report=report), self.assertRaises(ValueError):
                self.validate(report)

    def test_musl_loaded_hash_and_original_source_lock_must_match(self):
        for failure, report, message in musl_failure_reports('amd64', root=self.root):
            original = copy.deepcopy(report)
            with self.subTest(failure=failure), self.assertRaisesRegex(ValueError, message):
                self.validate(report)
            self.assertEqual(report, original)
        report = copy.deepcopy(self.report)
        report['loaded_libraries']['musl']['sha256'] = 'a' * 64
        with self.assertRaisesRegex(ValueError, 'musl loaded-library hash'):
            self.validate(report)
        for field in ('musl_probes', 'musl_aliases', 'musl_source_manifest_sha256',
                      'musl_install_manifest_sha256'):
            report = copy.deepcopy(self.report)
            del report[field]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'report schema'):
                self.validate(report)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = root / 'docs/os-package-sources.json'
            lock.parent.mkdir()
            self.copy_build_lock(root)
            spec = alpine_musl_sources.reviewed_spec()
            spec['recipe']['sha256'] = 'a' * 64
            lock.write_text(json.dumps({'origins': [alpine_expat_sources.reviewed_spec(),
                dhi_python_packages.reviewed_spec(), dhi_certificate_packages.reviewed_spec(), spec]}))
            with self.assertRaisesRegex(ValueError, 'exact reviewed Alpine origin'):
                checks.validate_report(self.report, 'amd64', root)

    def test_missing_or_invalid_certificate_proof_blocks_retained_native_reports(self):
        missing = copy.deepcopy(self.report)
        del missing['certificate_trust']
        with self.assertRaisesRegex(ValueError, 'report schema'):
            self.validate(missing)
        for failure, report, message in certificate_failure_reports('amd64', root=self.root):
            original = copy.deepcopy(report)
            with self.subTest(failure=failure), self.assertRaisesRegex(ValueError, message):
                self.validate(report)
            self.assertEqual(report, original)

    def test_vendor_substitution_missing_libraries_and_invalid_identities_are_rejected(self):
        invalid = []
        for name in ('expat', 'ssl', 'crypto', 'python', 'python_ssl', 'musl', 'sqlite'):
            report = copy.deepcopy(self.report)
            del report['loaded_libraries'][name]
            invalid.append(report)
            for field, value in (('path', '/lib/vendor-' + name + '.so'), ('sha256', 'bad'),
                                 ('device', 'invalid'), ('inode', True), ('inode', 0)):
                report = copy.deepcopy(self.report)
                report['loaded_libraries'][name][field] = value
                invalid.append(report)
        report = copy.deepcopy(self.report)
        report['loaded_libraries']['expat']['sha256'] = 'b' * 64
        invalid.append(report)
        for report in invalid:
            with self.subTest(report=report), self.assertRaises(ValueError):
                self.validate(report)

    def test_python_file_hashes_and_original_package_source_lock_must_match(self):
        for name in ('executable', 'abi_library'):
            for field, value in (('path', '/vendor/python'), ('sha256', 'a' * 64),
                                 ('inode', True), ('device', 'invalid')):
                report = copy.deepcopy(self.report)
                report['python_files'][name][field] = value
                with self.subTest(name=name, field=field), self.assertRaises(ValueError):
                    self.validate(report)
        for name in ('python', 'python_ssl'):
            report = copy.deepcopy(self.report)
            report['loaded_libraries'][name]['sha256'] = 'a' * 64
            with self.subTest(library=name), self.assertRaisesRegex(ValueError, 'Python loaded-library hash'):
                self.validate(report)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = root / 'docs/os-package-sources.json'
            lock.parent.mkdir()
            self.copy_build_lock(root)
            spec = dhi_python_packages.reviewed_spec()
            spec['recipe']['sha256'] = 'a' * 64
            lock.write_text(json.dumps({'origins': [alpine_expat_sources.reviewed_spec(), spec,
                                                   dhi_certificate_packages.reviewed_spec(),
                                                   alpine_musl_sources.reviewed_spec()]}))
            with self.assertRaisesRegex(ValueError, 'exact reviewed DHI origin'):
                checks.validate_report(self.report, 'amd64', root)


class SystemSQLiteQualificationTests(unittest.TestCase):
    def setUp(self):
        environment = {key: value for key, value in os.environ.items()
                       if key not in {'LD_LIBRARY_PATH', 'LD_PRELOAD'}}
        self.enterContext(patch.dict(os.environ, environment, clear=True))

    def test_system_sqlite_mode_checks_the_library_without_requiring_venv_packages(self):
        result = {'version': '3.55.0', 'libraries': {'sqlite': {'sha256': 'a' * 64}}}
        output = io.StringIO()
        with patch.object(checks, 'architecture', return_value='amd64'), \
             patch.object(checks, 'check_sqlite', return_value=result) as sqlite, \
             patch.object(checks, 'qualify_runtime') as complete, redirect_stdout(output):
            self.assertEqual(checks.main(['--sqlite-only']), 0)
        sqlite.assert_called_once_with('amd64')
        complete.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['sqlite'], result)

    def test_system_sqlite_mode_cannot_pass_with_a_failed_binding_or_loader_override(self):
        for overrides in ({}, {'LD_PRELOAD': '/alternate'}):
            with self.subTest(overrides=overrides), patch.dict(os.environ, overrides), \
                 patch.object(checks, 'architecture', return_value='amd64'), \
                 patch.object(checks, 'check_sqlite', side_effect=ValueError('wrong library')), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(checks.main(['--sqlite-only']), 1)


if __name__ == '__main__':
    unittest.main()
