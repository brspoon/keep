"""Signed sqlite installation and matching sources stay bound to exact inputs."""
from contextlib import ExitStack
import copy
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from scripts import alpine_sqlite_sources as sources


def archive(entries, links=None, directories=()):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as package:
        for name in directories:
            member = tarfile.TarInfo(name)
            member.type = tarfile.DIRTYPE
            package.addfile(member)
        for name, body in entries:
            member = tarfile.TarInfo(name)
            member.size = len(body)
            package.addfile(member, io.BytesIO(body))
        for name, target in (links or {}).items():
            member = tarfile.TarInfo(name)
            member.type, member.linkname = tarfile.SYMTYPE, target
            package.addfile(member)
    return stream.getvalue()


@unittest.skipUnless(shutil.which('openssl'), 'Alpine APK verification requires OpenSSL')
class AlpineSQLiteSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key_directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.key_directory.cleanup)
        cls.private = Path(cls.key_directory.name) / 'test-signing.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt',
                        'rsa_keygen_bits:2048', '-out', str(cls.private)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        cls.key = subprocess.check_output(['openssl', 'pkey', '-in', str(cls.private), '-pubout'])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        keys = copy.deepcopy(sources.KEYS)
        for key in keys.values():
            key['sha256'] = hashlib.sha256(self.key).hexdigest()
        self.stack.enter_context(patch.object(sources, 'KEYS', keys))
        self.bodies, binaries, metadata_hashes, libraries = {}, {}, {}, {}
        for arch in sources.ARCHES:
            self.bodies['https://alpinelinux.org/keys/' + keys[arch]['name']] = self.key
            libraries[arch] = hashlib.sha256(('ordinary test library ' + arch).encode()).hexdigest()
            body, metadata = self.apk(arch)
            self.bodies[self.url(arch)] = body
            binaries[arch] = hashlib.sha256(body).hexdigest()
            metadata_hashes[arch] = hashlib.sha256(metadata).hexdigest()
        self.stack.enter_context(patch.object(sources, 'BINARY_SHA256', binaries))
        self.stack.enter_context(patch.object(sources, 'PKGINFO_SHA256', metadata_hashes))
        self.stack.enter_context(patch.object(sources, 'LIBRARY_SHA256', libraries))
        self.license_body = b'Complete sqlite copyright, license terms and disclaimer'
        upstream = archive([('sqlite-autoconf-3550000/sqlite3.c', b'ordinary preferred source')])
        preferred = io.BytesIO()
        with zipfile.ZipFile(preferred, 'w') as package:
            package.writestr('sqlite-src-3550000/LICENSE.md', self.license_body)
        self.preferred = preferred.getvalue()
        self.stack.enter_context(patch.object(sources, 'SOURCE_SHA256', hashlib.sha256(upstream).hexdigest()))
        self.stack.enter_context(patch.object(sources, 'SOURCE_SHA512', hashlib.sha512(upstream).hexdigest()))
        self.stack.enter_context(patch.object(sources, 'PREFERRED_SOURCE_SHA256', hashlib.sha256(self.preferred).hexdigest()))
        self.stack.enter_context(patch.object(sources, 'PREFERRED_SOURCE_SHA512', hashlib.sha512(self.preferred).hexdigest()))
        self.stack.enter_context(patch.object(sources, 'LICENSE_SHA256', hashlib.sha256(self.license_body).hexdigest()))
        self.stack.enter_context(patch.object(sources, 'AMALGAMATION_SHA256', hashlib.sha256(b'ordinary preferred source').hexdigest()))
        self.patches = {name: name.encode() for name in sources.RECIPE_PATCHES}
        hashes = {name: hashlib.sha512(body).hexdigest() for name, body in self.patches.items()}
        self.stack.enter_context(patch.object(sources, 'RECIPE_PATCHES', hashes))
        self.recipe = self.make_recipe()
        self.recipes = self.make_recipes()
        self.stack.enter_context(patch.object(sources, 'APKBUILD_SHA256', hashlib.sha256(self.recipe).hexdigest()))
        self.stack.enter_context(patch.object(sources, 'APORTS_SHA256', hashlib.sha256(self.recipes).hexdigest()))
        self.bodies.update({sources.APORTS_URL: self.recipes, sources.SOURCE_URL: upstream, sources.PREFERRED_SOURCE_URL: self.preferred})
        self.package_spec = sources.reviewed_spec()

    @staticmethod
    def url(arch):
        return f'https://dl-cdn.alpinelinux.org/alpine/edge/main/{sources.ARCHES[arch]}/sqlite-libs-3.55.0-r1.apk'

    def apk(self, arch, *, changes=None, library=None, alias='libsqlite3.so.3.55.0', signer=None,
            dependencies=None, provides=None, extra_payload=(), control_extra=(),
            duplicate_field=None, payload_override=None):
        library = library if library is not None else ('ordinary test library ' + arch).encode()
        payload = payload_override or archive(
            [(sources.LIBRARY_PATH, library), *extra_payload],
            {sources.ALIAS_PATH: alias}, directories=('usr', 'usr/lib'))
        data = gzip.compress(payload, mtime=0)
        native = sources.ARCHES[arch]
        fields = {'pkgname': 'sqlite-libs', 'pkgver': sources.VERSION, 'origin': 'sqlite', 'arch': native,
                  'commit': sources.BUILD_COMMIT, 'license': 'blessing', 'url': 'https://www.sqlite.org/',
                  'datahash': hashlib.sha256(data).hexdigest()}
        fields.update(changes or {})
        dependencies = dependencies if dependencies is not None else ['so:libc.musl-' + native + '.so.1']
        provides = provides if provides is not None else ['so:libsqlite3.so.0=3.55.0']
        metadata = (''.join(key + ' = ' + value + '\n' for key, value in fields.items())
                    + ''.join('depend = ' + value + '\n' for value in dependencies)
                    + ''.join('provides = ' + value + '\n' for value in provides)
                    + (duplicate_field + ' = ' + fields[duplicate_field] + '\n' if duplicate_field else '')).encode()
        control = gzip.compress(archive([('.PKGINFO', metadata), *control_extra]), mtime=0)
        signature = subprocess.run(['openssl', 'dgst', '-sha1', '-sign', str(self.private)],
                                   input=control, check=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE).stdout
        signature_name = '.SIGN.RSA.' + (signer or sources.KEYS[arch]['name'])
        signed = gzip.compress(archive([(signature_name, signature)]), mtime=0)
        return signed + control + data, metadata

    def make_recipe(self):
        return ('pkgname=sqlite\npkgver=3.55.0\npkgrel=1\nlicense="blessing"\n'
                'source="https://www.sqlite.org/2026/sqlite-autoconf-$_ver.tar.gz\n'
                '\thttps://www.sqlite.org/2026/sqlite-src-$_ver.zip\n\tCVE-2026-154740.patch\n\tCVE-2026-154739.patch\n\t"\n'
                f'sha512sums="\n{sources.SOURCE_SHA512}  sqlite-autoconf-3550000.tar.gz\n'
                f'{sources.PREFERRED_SOURCE_SHA512}  sqlite-src-3550000.zip\n'
                + ''.join(f'{digest}  {name}\n' for name, digest in sources.RECIPE_PATCHES.items())
                + '"\n').encode()

    def make_recipes(self, recipe=None):
        prefix = sources.APORTS_PREFIX + '/main/sqlite/'
        return archive([(prefix + 'APKBUILD', self.recipe if recipe is None else recipe),
                        *((prefix + name, data) for name, data in self.patches.items()),
                        (sources.APORTS_PREFIX + '/README.md', b'whole pinned build context')])

    @staticmethod
    def inventory():
        return {'os_packages': [{'name': 'sqlite-libs', 'version': sources.VERSION, 'origin': 'sqlite',
                                 'license': 'blessing', 'build_commit': sources.BUILD_COMMIT,
                                 'url': 'https://www.sqlite.org/'}]}

    def collect(self, directory, arch='amd64', inventory=None, package_spec=None):
        return sources.collect_sources(self.package_spec if package_spec is None else package_spec,
                                       arch, self.inventory() if inventory is None else inventory,
                                       directory, fetch=self.bodies.__getitem__)

    def replace_apk(self, arch='amd64', **kwargs):
        body, metadata = self.apk(arch, **kwargs)
        self.bodies[self.url(arch)] = body
        sources.BINARY_SHA256[arch] = hashlib.sha256(body).hexdigest()
        sources.PKGINFO_SHA256[arch] = hashlib.sha256(metadata).hexdigest()
        self.package_spec = sources.reviewed_spec()
        return body

    def test_both_architectures_retain_signed_packages_full_recipes_source_and_license(self):
        for arch in sources.ARCHES:
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as directory:
                result = self.collect(directory, arch)
                self.assertFalse(result['provider_oci_binding'])
                self.assertIsNone(result['source_image_digest'])
                self.assertEqual(result['binding_method'], 'signed-alpine-packages')
                self.assertEqual([row['pkgname'] for row in result['package_inputs']], ['sqlite-libs'])
                self.assertTrue(result['package_inputs'][0]['signature_verified'])
                for row in result['files']:
                    self.assertEqual(hashlib.sha256((Path(directory) / row['path']).read_bytes()).hexdigest(), row['sha256'])
                self.assertEqual((Path(directory) / f'aports-{sources.BUILD_COMMIT}.tar.gz').read_bytes(), self.recipes)
                self.assertEqual((Path(directory) / 'SQLite-LICENSE.md').read_bytes(), self.license_body)
                for name, body in self.patches.items():
                    self.assertEqual((Path(directory) / 'context/main/sqlite' / name).read_bytes(), body)
                installation = json.loads((Path(directory) / 'SQLITE_SECURITY.json').read_text())
                self.assertEqual(installation, sources.security_manifest(self.package_spec, arch))
                self.assertEqual(result['source_manifest_sha256'], installation['source_manifest_sha256'])
                self.assertEqual(result['installation_manifest_sha256'], hashlib.sha256((Path(directory) / 'SQLITE_SECURITY.json').read_bytes()).hexdigest())

    def test_prepare_packages_fetches_only_signed_native_installation_inputs(self):
        for arch in sources.ARCHES:
            fetched = []
            def fetch(url):
                fetched.append(url)
                return self.bodies[url]
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as directory:
                result = sources.prepare_packages(self.package_spec, arch, directory, fetch=fetch)
                self.assertEqual(set(fetched), {self.url(arch), self.package_spec['signing_keys'][arch]['url']})
                self.assertEqual(result['package_version'], '3.55.0-r1')
                self.assertEqual(result['version'], '3.55.0')
                self.assertEqual(result['library']['sha256'], sources.LIBRARY_SHA256[arch])
                self.assertEqual((Path(directory) / 'source-lock.json').read_bytes(), sources.source_lock_bytes(self.package_spec))

    def test_reviewed_source_map_and_offline_manifest_are_exact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'docs').mkdir()
            mapping = {'origins': [self.package_spec]}
            path = root / 'docs/os-package-sources.json'
            path.write_text(json.dumps(mapping))
            self.assertEqual(sources.build_security_manifest('amd64', root), sources.security_manifest(self.package_spec, 'amd64'))
            mapping['origins'][0]['version'] = '1.3.2-r1'
            path.write_text(json.dumps(mapping))
            with self.assertRaisesRegex(ValueError, 'source map'):
                sources.build_security_manifest('amd64', root)

    def test_outer_apk_and_key_hashes_reject_changed_bytes(self):
        for target in (self.url('amd64'), self.package_spec['signing_keys']['amd64']['url']):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                original = self.bodies[target]
                self.bodies[target] = original + b'changed'
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    self.collect(directory)
                self.bodies[target] = original

    def test_bad_signature_is_rejected_even_with_repinned_outer_hash(self):
        original = self.bodies[self.url('amd64')]
        parts = sources.gzip_parts(original)
        signs = sources.tar_entries(parts[0][1])
        name = next(iter(signs))
        signature = bytearray(signs[name]['body'])
        signature[0] ^= 1
        corrupted = gzip.compress(archive([(name, bytes(signature))]), mtime=0) + parts[1][0] + parts[2][0]
        self.bodies[self.url('amd64')] = corrupted
        sources.BINARY_SHA256['amd64'] = hashlib.sha256(corrupted).hexdigest()
        self.package_spec = sources.reviewed_spec()
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'signature verification'):
            self.collect(directory)

    def test_unsigned_control_substitution_is_rejected(self):
        original = sources.gzip_parts(self.bodies[self.url('amd64')])
        replaced = sources.gzip_parts(self.apk('amd64', changes={'arch': 'aarch64'})[0])
        body = original[0][0] + replaced[1][0] + original[2][0]
        self.bodies[self.url('amd64')] = body
        sources.BINARY_SHA256['amd64'] = hashlib.sha256(body).hexdigest()
        self.package_spec = sources.reviewed_spec()
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'signature verification'):
            self.collect(directory)

    def test_signed_control_datahash_rejects_payload_substitution(self):
        original = sources.gzip_parts(self.bodies[self.url('amd64')])
        replaced = sources.gzip_parts(self.apk('amd64', library=b'different library')[0])
        body = original[0][0] + original[1][0] + replaced[2][0]
        self.bodies[self.url('amd64')] = body
        sources.BINARY_SHA256['amd64'] = hashlib.sha256(body).hexdigest()
        self.package_spec = sources.reviewed_spec()
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'payload hash'):
            self.collect(directory)

    def test_signed_wrong_package_architecture_build_license_or_version_is_rejected(self):
        changes = {'pkgname': 'other', 'pkgver': '1.3.2-r1', 'origin': 'other',
                   'arch': 'aarch64', 'commit': '0' * 40, 'license': 'other', 'url': 'https://example.invalid/'}
        for field, value in changes.items():
            self.replace_apk(changes={field: value})
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'identity'):
                self.collect(directory)

    def test_duplicate_signed_metadata_is_rejected(self):
        self.replace_apk(duplicate_field='pkgver')
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'identity'):
            self.collect(directory)

    def test_signed_metadata_hash_is_checked_independently(self):
        self.replace_apk()
        sources.PKGINFO_SHA256['amd64'] = '0' * 64
        self.package_spec = sources.reviewed_spec()
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'metadata checksum'):
            self.collect(directory)

    def test_signed_unreviewed_dependencies_and_provisions_are_rejected(self):
        for kwargs in ({'dependencies': []}, {'dependencies': ['so:libc.musl-x86_64.so.1', 'other']},
                       {'provides': ['so:libz.so.2=3.55.0']}, {'provides': ['so:libsqlite3.so.0=3.55.0'] * 2}):
            self.replace_apk(**kwargs)
            with self.subTest(kwargs=kwargs), tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'dependency|SONAME'):
                self.collect(directory)

    def test_library_bytes_alias_and_extra_payload_are_rejected(self):
        for kwargs in ({'library': b'unreviewed library'}, {'alias': '../../other/library'},
                       {'extra_payload': [('usr/lib/libz.so.2', b'extra library')]}):
            self.replace_apk(**kwargs)
            with self.subTest(kwargs=kwargs), tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'library|payload'):
                self.collect(directory)

    def test_control_lifecycle_script_is_rejected(self):
        self.replace_apk(control_extra=[('.post-install', b'unreviewed script')])
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'only regular package metadata'):
            self.collect(directory)

    def test_wrong_signing_key_name_is_rejected(self):
        self.replace_apk(signer='unreviewed.rsa.pub')
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'signing key name'):
            self.collect(directory)

    def test_duplicate_or_unsafe_archive_members_are_rejected(self):
        for payload in (archive([(sources.LIBRARY_PATH, b'a'), (sources.LIBRARY_PATH, b'b')]),
                        archive([('../escape', b'unsafe')])):
            self.replace_apk(payload_override=payload)
            with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
                self.collect(directory)

    def test_library_parent_symlinks_are_rejected(self):
        payload = archive([(sources.LIBRARY_PATH, b'ordinary test library amd64')],
                          {sources.ALIAS_PATH: 'libsqlite3.so.3.55.0', 'usr': '/other'},
                          directories=('usr/lib',))
        self.replace_apk(payload_override=payload)
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'parents must be directories'):
            self.collect(directory)

    def test_wrong_runtime_package_or_duplicate_is_rejected_before_download(self):
        original = self.inventory()
        cases = [{'os_packages': []}, {'os_packages': original['os_packages'] * 2}]
        for field, value in {'version': '1.3.2-r1', 'origin': 'other', 'license': 'other',
                             'build_commit': '0' * 40, 'url': 'https://example.invalid/'}.items():
            changed = copy.deepcopy(original)
            changed['os_packages'][0][field] = value
            cases.append(changed)
        for inventory in cases:
            with self.subTest(inventory=inventory), tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'runtime'):
                self.collect(directory, inventory=inventory)

    def test_wrong_reviewed_spec_and_unsupported_architecture_are_rejected(self):
        changed = copy.deepcopy(self.package_spec)
        changed['upstream_release']['commit'] = '0' * 40
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'source map'):
            self.collect(directory, package_spec=changed)
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'architecture'):
            self.collect(directory, arch='ppc64le')

    def test_recipe_identity_and_source_checksum_are_exact(self):
        for original, replacement in ((b'pkgrel=1', b'pkgrel=0'),
                                      (b'CVE-2026-154740.patch', b'missing.patch'),
                                      (sources.RECIPE_PATCHES['CVE-2026-154739.patch'].encode(), b'0' * 128),
                                      (sources.SOURCE_SHA512.encode(), b'0' * 128),
                                      (sources.PREFERRED_SOURCE_SHA512.encode(), b'0' * 128)):
            changed = self.recipe.replace(original, replacement)
            with self.subTest(original=original), self.assertRaises(ValueError):
                sources.recipe_identity(changed)

    def test_missing_or_changed_vendor_patch_stops_collection(self):
        for name in sources.RECIPE_PATCHES:
            for missing in (True, False):
                with self.subTest(name=name, missing=missing), patch.dict(self.patches):
                    if missing:
                        del self.patches[name]
                    else:
                        self.patches[name] = b'changed'
                    recipes = self.make_recipes()
                    self.bodies[sources.APORTS_URL] = recipes
                    with patch.object(sources, 'APORTS_SHA256', hashlib.sha256(recipes).hexdigest()):
                        self.package_spec = sources.reviewed_spec()
                        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
                            self.collect(directory)

    def test_changed_aports_or_source_archive_is_rejected(self):
        for url in (sources.APORTS_URL, sources.SOURCE_URL, sources.PREFERRED_SOURCE_URL):
            original = self.bodies[url]
            self.bodies[url] += b'changed'
            with self.subTest(url=url), tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'checksum'):
                self.collect(directory)
            self.bodies[url] = original

    def test_integrated_fix_hash_is_independent_of_outer_source_hash(self):
        changed = archive([('sqlite-autoconf-3550000/sqlite3.c', b'changed preferred source')])
        with patch.object(sources, 'SOURCE_SHA256', hashlib.sha256(changed).hexdigest()), \
                patch.object(sources, 'SOURCE_SHA512', hashlib.sha512(changed).hexdigest()):
            recipe = self.make_recipe()
            context = self.make_recipes(recipe=recipe)
            with patch.object(sources, 'APKBUILD_SHA256', hashlib.sha256(recipe).hexdigest()), \
                    patch.object(sources, 'APORTS_SHA256', hashlib.sha256(context).hexdigest()):
                self.bodies[sources.APORTS_URL] = context
                self.bodies[sources.SOURCE_URL] = changed
                self.package_spec = sources.reviewed_spec()
                with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'official amalgamation checksum'):
                    self.collect(directory)

    def test_license_hash_is_independent_of_outer_source_hash(self):
        with patch.object(sources, 'LICENSE_SHA256', '0' * 64):
            self.package_spec = sources.reviewed_spec()
            with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'full notice checksum'):
                self.collect(directory)

    def test_nonempty_or_symlink_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'existing').write_text('preserved')
            with self.assertRaisesRegex(ValueError, 'empty'):
                self.collect(root)
            link = root / 'link'
            link.symlink_to(root, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'symlinks'):
                self.collect(link)

    def test_source_acquisition_keeps_vendor_signature_distinct_from_custom_library(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        from scripts import collect_package_sources as collection
        with patch.dict(sys.modules, {'alpine_sqlite_sources': sources}), \
                patch.object(collection, 'verify_sqlite_replacement') as verify, \
                patch.object(sources, 'download', self.bodies.__getitem__):
            # Default arguments retain their original callable; replace the
            # collector only to supply this fixture's bounded download map.
            collect = sources.collect_sources
            def checked_collect(spec, arch, inventory, output):
                return collect(spec, arch, inventory, output, fetch=self.bodies.__getitem__)
            with patch.object(sources, 'collect_sources', side_effect=checked_collect):
                with tempfile.TemporaryDirectory() as directory:
                    result = collection.acquire_origin(self.package_spec, 'amd64', directory,
                        None, runtime_inventory=self.inventory())
            verify.assert_called_once_with(self.inventory(), 'amd64')
            self.assertTrue(result['vendor_apk_signature_verified'])
            self.assertTrue(result['runtime_build_verified'])
            self.assertFalse(result['apk_binary_match_verified'])
            self.assertFalse(result['provider_oci_binding'])

    def test_amalgamation_requires_one_bounded_regular_member(self):
        name = 'sqlite-autoconf-3550000/sqlite3.c'
        for body in (archive([(name, b'ordinary preferred source')] * 2),
                     archive([], links={name: 'elsewhere'}), archive([('other', b'ordinary')])):
            with self.subTest(body_sha256=hashlib.sha256(body).hexdigest()), self.assertRaises(ValueError):
                sources.amalgamation(body)

    def test_preferred_license_cannot_be_a_symlink(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as package:
            row = zipfile.ZipInfo('sqlite-src-3550000/LICENSE.md')
            row.create_system = 3
            row.external_attr = 0o120777 << 16
            package.writestr(row, self.license_body)
        with self.assertRaisesRegex(ValueError, 'Invalid SQLite full notice'):
            sources.preferred_license(output.getvalue())


if __name__ == '__main__':
    unittest.main()
