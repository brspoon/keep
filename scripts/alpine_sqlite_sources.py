#!/usr/bin/env python3
"""Verify signed Alpine sqlite APKs and retain their exact matching sources.

The packages are bound to Alpine signatures and reviewed bytes, without claiming
a Docker package-build or source-image attestation. Sources are never executed.
"""
import argparse
import hashlib
import io
import zipfile
import tarfile
import stat
import json
from pathlib import Path
import platform
import re

if __package__:
    from .alpine_expat_sources import (
        checked, download, empty_output, gzip_parts, read_member, retain, tar_entries,
        verify_rsa, safe_name, signed_input,
    )
else:
    from alpine_expat_sources import (
        checked, download, empty_output, gzip_parts, read_member, retain, tar_entries,
        verify_rsa, safe_name, signed_input,
    )


VERSION = '3.55.0-r1'
UPSTREAM_VERSION = '3.55.0'
UPSTREAM_COMMIT = '65ceee7c97b1ec3db2c2e76a78f3c254abc1d473'
AMALGAMATION_SHA256 = 'd16663a4682aed21b2e595c68d94758b94c1efba655636093cf18f12b4c1df5a'
BUILD_COMMIT = 'e36b4644865da1757126fdcbaed294cf9bc1b747'
APORTS_URL = ('https://gitlab.alpinelinux.org/api/v4/projects/alpine%2Faports/'
              f'repository/archive.tar.gz?sha={BUILD_COMMIT}')
APORTS_PREFIX = f'aports-{BUILD_COMMIT}-{BUILD_COMMIT}'
APORTS_SHA256 = '5ca796f53968a0ad0afe4a25169dc08d661a914f89639078611bd5ae324dad95'
APKBUILD_URL = ('https://gitlab.alpinelinux.org/api/v4/projects/alpine%2Faports/'
                f'repository/files/main%2Fsqlite%2FAPKBUILD/raw?ref={BUILD_COMMIT}')
APKBUILD_SHA256 = 'a72576c6c094c18d21e585cb4349087610c4aa6f4dcae3a8cb2213b8beaf3cd1'
RECIPE_PATCHES = {
    'CVE-2026-154740.patch': '785ce2eb8064c463f4827c4fa9c2b23cdd10b2f4cfe71c12586dd026e8b30ea677bf78e4ca272ba116cde4e1f00b168b28ceea40c1428824cf2e3bdcbeb8c19c',
    'CVE-2026-154739.patch': '1f6af0037762adbb4158c79f6f31324c5e44ae583dcd5d64f547c983a055885e00a16b6da141364783aad27f3fda63465916637b98570aa46c835a5ff901b834',
}
SOURCE_URL = 'https://www.sqlite.org/2026/sqlite-autoconf-3550000.tar.gz'
SOURCE_SHA256 = '1d9c4569215c99f8e8e1c4a8aa405a89105de45bb1ce010a6bfba9dfa74049e8'
SOURCE_SHA512 = '442141e24bd3b0eac045c876faaefede5033b2e8517aaf3bc66e57cf0b391c3688c891dd27756040a738892d759500a5f2effca45ed84c768ca0f768d4249867'
PREFERRED_SOURCE_URL = 'https://www.sqlite.org/2026/sqlite-src-3550000.zip'
PREFERRED_SOURCE_SHA256 = '253298b330bb5c78035db3334610b7aad3f03f92f6079a667ab22d58e3c91a8f'
PREFERRED_SOURCE_SHA512 = 'baa5202363cce1f38c90f9671487191c173e95e3dd0bcf2dacb5238cf1bc031d1846d9ad6a80f368dddbd06bf61ee7f409e284cd63fdc368d402a27145f50bf9'
LICENSE_SHA256 = 'c9053892d578840a196d588ff68baa9bc0f5240eb215fb9cf91cd6b0b3209305'
ARCHES = {'amd64': 'x86_64', 'arm64': 'aarch64'}
KEYS = {
    'amd64': {'name': 'alpine-devel@lists.alpinelinux.org-6165ee59.rsa.pub',
              'sha256': '207e4696d3c05f7cb05966aee557307151f1f00217af4143c1bcaf33b8df733f'},
    'arm64': {'name': 'alpine-devel@lists.alpinelinux.org-616ae350.rsa.pub',
              'sha256': 'd11f6b21c61b4274e182eb888883a8ba8acdbf820dcc7a6d82a7d9fc2fd2836d'},
}
BINARY_SHA256 = {
    'amd64': 'f779ff6e3ce601a0a774c91500027fa02040f48ce9e2cc38de9f5881fa8d1548',
    'arm64': '3b100e4254783125436b4490837215af43132ed20ee6b0f218c18a93f6e4a3b0',
}
LIBRARY_SHA256 = {
    'amd64': 'b66eb82365757123cbb723cd5d9d929b856a7552a3e630347fd58b862a15dde7',
    'arm64': 'a8d034fce8fe21463102e5ae77684dee34df5c7f68e6792b8d42457a8c6eda3b',
}
PKGINFO_SHA256 = {
    'amd64': '0a77ca71812f160cc55bb2700f20fddce915c64347043e5ab585f87f7be90c85',
    'arm64': 'b26c655febf490a8df5dc0649c2bc604d9632f7f24bab9a79761be702795e7dc',
}
ROOT = Path(__file__).resolve().parents[1]
LIBRARY_PATH = 'usr/lib/libsqlite3.so.3.55.0'
ALIAS_PATH = 'usr/lib/libsqlite3.so.0'


def reviewed_spec(root=None):
    """Return only the exact source/package identity reviewed for both arches."""
    spec = {
        'origin': 'sqlite', 'version': VERSION, 'source_method': 'alpine-signed-sqlite-v1',
        'recipe': {'path': 'main/sqlite/APKBUILD', 'revision': BUILD_COMMIT,
                   'url': APKBUILD_URL, 'sha256': APKBUILD_SHA256,
                   'archive_url': APORTS_URL, 'archive_sha256': APORTS_SHA256},
        'source': {'url': SOURCE_URL, 'sha256': SOURCE_SHA256, 'sha512': SOURCE_SHA512,
                   'amalgamation_sha256': AMALGAMATION_SHA256},
        'preferred_source': {'url': PREFERRED_SOURCE_URL, 'sha256': PREFERRED_SOURCE_SHA256,
                             'sha512': PREFERRED_SOURCE_SHA512,
                             'license_path': 'sqlite-src-3550000/LICENSE.md',
                             'license_sha256': LICENSE_SHA256},
        'upstream_release': {'commit': UPSTREAM_COMMIT, 'version': UPSTREAM_VERSION},
        'signing_keys': {arch: {**key, 'url': 'https://alpinelinux.org/keys/' + key['name']}
                         for arch, key in KEYS.items()},
        'packages': [{'name': 'sqlite-libs', 'version': VERSION, 'license': 'blessing',
                      'build_commit': BUILD_COMMIT,
                      'binaries': {arch: {
                          'url': f'https://dl-cdn.alpinelinux.org/alpine/edge/main/{native}/sqlite-libs-{VERSION}.apk',
                          'sha256': BINARY_SHA256[arch],
                          'pkginfo_sha256': PKGINFO_SHA256[arch],
                          'library_sha256': LIBRARY_SHA256[arch]}
                          for arch, native in ARCHES.items()}}],
    }
    if root is not None:
        lock = json.loads((Path(root) / 'docs/os-package-sources.json').read_text())
        rows = [row for row in lock['origins'] if row.get('origin') == 'sqlite']
        if rows != [spec]:
            raise ValueError('sqlite source map differs from the exact reviewed Alpine origin')
        return rows[0]
    return spec


def source_lock_bytes(package_spec):
    if package_spec != reviewed_spec():
        raise ValueError('sqlite source map differs from the exact reviewed Alpine origin')
    return (json.dumps(package_spec, sort_keys=True, indent=2) + '\n').encode()


def package_identity(metadata, architecture, payload_hash):
    if len(metadata) > 65536:
        raise ValueError('sqlite APK metadata exceeds size limit')
    fields = {}
    for line in metadata.decode('utf-8').splitlines():
        if ' = ' in line:
            key, value = line.split(' = ', 1)
            fields.setdefault(key, []).append(value)
    expected = {'pkgname': 'sqlite-libs', 'pkgver': VERSION, 'origin': 'sqlite',
                'arch': ARCHES[architecture], 'commit': BUILD_COMMIT,
                'license': 'blessing', 'url': 'https://www.sqlite.org/', 'datahash': payload_hash}
    if any(fields.get(key) != [value] for key, value in expected.items()):
        raise ValueError('sqlite APK package identity, license or payload hash mismatch')
    for field, values in (
            ('depend', {'so:libc.musl-' + ARCHES[architecture] + '.so.1'}),
            ('provides', {'so:libsqlite3.so.0=3.55.0'})):
        actual = fields.get(field, [])
        if len(actual) != len(values) or set(actual) != values:
            raise ValueError('sqlite APK dependency or SONAME provision mismatch')
    return expected


def verify_apk(body, architecture, key):
    if architecture not in ARCHES:
        raise ValueError('Unsupported sqlite architecture')
    checked(body, 'sha256', BINARY_SHA256[architecture], 'sqlite APK')
    checked(key, 'sha256', KEYS[architecture]['sha256'], 'Alpine signing key')
    parts = gzip_parts(body)
    signs = tar_entries(parts[0][1])
    signature_name = '.SIGN.RSA.' + KEYS[architecture]['name']
    if set(signs) != {signature_name} or signs[signature_name]['body'] is None:
        raise ValueError('sqlite APK signing key name mismatch')
    verify_rsa(signs[signature_name]['body'], parts[1][0], key)
    controls = tar_entries(parts[1][1])
    if set(controls) != {'.PKGINFO'} or controls['.PKGINFO']['body'] is None:
        raise ValueError('sqlite APK requires only regular package metadata')
    metadata = controls['.PKGINFO']['body']
    checked(metadata, 'sha256', PKGINFO_SHA256[architecture], 'sqlite APK metadata')
    identity = package_identity(metadata, architecture, hashlib.sha256(parts[2][0]).hexdigest())
    payload = tar_entries(parts[2][1])
    if set(payload) != {'usr', 'usr/lib', LIBRARY_PATH, ALIAS_PATH}:
        raise ValueError('sqlite APK contains unexpected payload entries')
    if not all(payload[path]['member'].isdir() for path in ('usr', 'usr/lib')):
        raise ValueError('sqlite APK library parents must be directories')
    library, alias = payload[LIBRARY_PATH], payload[ALIAS_PATH]['member']
    if (library['body'] is None or not alias.issym()
            or alias.linkname != 'libsqlite3.so.3.55.0'):
        raise ValueError('sqlite APK canonical library or SONAME alias mismatch')
    checked(library['body'], 'sha256', LIBRARY_SHA256[architecture], 'sqlite runtime library')
    return metadata, {**identity, 'apk_sha256': hashlib.sha256(body).hexdigest(),
                      'pkginfo_sha256': hashlib.sha256(metadata).hexdigest(),
                      'signature_verified': True, 'signing_key_sha256': KEYS[architecture]['sha256'],
                      'library_sha256': LIBRARY_SHA256[architecture]}


def recipe_identity(body):
    text = body.decode('utf-8')
    for key, value in {'pkgname': 'sqlite', 'pkgver': UPSTREAM_VERSION,
                       'pkgrel': '1', 'license': '"blessing"'}.items():
        if re.findall(r'^' + key + r'=([^\n]+)$', text, re.M) != [value]:
            raise ValueError('SQLite APKBUILD identity mismatch')
    declaration = ('source="https://www.sqlite.org/2026/sqlite-autoconf-$_ver.tar.gz\n'
                   '\thttps://www.sqlite.org/2026/sqlite-src-$_ver.zip\n'
                   + ''.join(f'\t{name}\n' for name in RECIPE_PATCHES) + '\t"')
    if text.count(declaration) != 1 or len(re.findall(r'^source=', text, re.M)) != 1:
        raise ValueError('SQLite APKBUILD source declaration mismatch')
    sums = SOURCE_SHA512 + '  sqlite-autoconf-3550000.tar.gz\n' + PREFERRED_SOURCE_SHA512 + '  sqlite-src-3550000.zip'
    sums += ''.join(f'\n{digest}  {name}' for name, digest in RECIPE_PATCHES.items())
    if re.findall(r'^sha512sums="\n([^"]+)\n"$', text, re.M) != [sums]:
        raise ValueError('SQLite APKBUILD source checksum mismatch')


def amalgamation(body):
    with tarfile.open(fileobj=io.BytesIO(body), mode='r:*') as archive:
        matches, total = [], 0
        for count, member in enumerate(archive, 1):
            safe_name(member.name)
            total += member.size
            if count > 250000 or total > 512 * 1024 * 1024:
                raise ValueError('SQLite source archive exceeds inventory limit')
            if member.name == 'sqlite-autoconf-3550000/sqlite3.c':
                if not member.isfile() or not 0 < member.size <= 16 * 1024 * 1024:
                    raise ValueError('SQLite amalgamation must be a bounded regular file')
                matches.append(member)
        if len(matches) != 1:
            raise ValueError('Require one exact SQLite amalgamation')
        return checked(archive.extractfile(matches[0]).read(), 'sha256',
                       AMALGAMATION_SHA256, 'SQLite official amalgamation')


def preferred_license(body):
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or len(names) > 20000:
            raise ValueError('Ambiguous SQLite preferred source archive')
        row = archive.getinfo('sqlite-src-3550000/LICENSE.md')
        if (row.is_dir() or stat.S_ISLNK(row.external_attr >> 16)
                or row.flag_bits & 1 or not 0 < row.file_size <= 128 * 1024):
            raise ValueError('Invalid SQLite full notice')
        return checked(archive.read(row), 'sha256', LICENSE_SHA256, 'SQLite full notice')


def security_manifest(package_spec, architecture):
    lock = source_lock_bytes(package_spec)
    if architecture not in ARCHES:
        raise ValueError('Unsupported sqlite architecture')
    return {
        'schema': 'keep-sqlite-package-security-v1', 'architecture': architecture,
        'version': UPSTREAM_VERSION, 'package_version': VERSION,
        'build_commit': BUILD_COMMIT, 'upstream_commit': UPSTREAM_COMMIT,
        'archive_sha256': SOURCE_SHA256,
        'source_manifest_sha256': hashlib.sha256(lock).hexdigest(),
        'library': {'path': '/' + LIBRARY_PATH, 'soname': 'libsqlite3.so.0',
                    'sha256': LIBRARY_SHA256[architecture]},
        'packages': [{'name': 'sqlite-libs', 'version': VERSION,
                      'apk_sha256': BINARY_SHA256[architecture],
                      'pkginfo_sha256': PKGINFO_SHA256[architecture],
                      'signature_verified': True,
                      'signing_key_sha256': KEYS[architecture]['sha256']}],
    }


def build_security_manifest(architecture, root=ROOT):
    """Derive expected installation proof without downloads or runtime access."""
    return security_manifest(reviewed_spec(root), architecture)


def prepare(root, package_spec, architecture, fetch, records):
    lock = source_lock_bytes(package_spec)
    if architecture not in ARCHES:
        raise ValueError('Unsupported sqlite architecture')
    retain(root, records, 'source-lock.json', lock, 'reviewed-source-lock:sqlite', 'reviewed-source-lock')
    signing = package_spec['signing_keys'][architecture]
    key = signed_input(fetch, signing, 'Alpine signing key')
    retain(root, records, 'keys/' + signing['name'], key, signing['url'], 'alpine-signing-key')
    binary = package_spec['packages'][0]['binaries'][architecture]
    body = signed_input(fetch, binary, 'sqlite APK')
    metadata, identity = verify_apk(body, architecture, key)
    filename = 'sqlite-libs-' + VERSION + '.apk'
    retain(root, records, filename, body, binary['url'], 'signed-alpine-binary-evidence')
    retain(root, records, filename + '.PKGINFO', metadata, binary['url'], 'package-build-identity')
    installation = security_manifest(package_spec, architecture)
    retain(root, records, 'SQLITE_SECURITY.json',
           (json.dumps(installation, sort_keys=True, indent=2) + '\n').encode(),
           'verified-alpine-packages:sqlite', 'runtime-installation-manifest')
    return installation, [identity]


def prepare_packages(package_spec, architecture, output_root, fetch=download):
    """Prepare exact signed APK/key and manifest for an offline mounted install."""
    return prepare(empty_output(output_root), package_spec, architecture, fetch, [])[0]


def collect_sources(package_spec, architecture, runtime_inventory, output_root, fetch=download):
    source_lock_bytes(package_spec)
    if architecture not in ARCHES:
        raise ValueError('Unsupported sqlite architecture')
    rows = [row for row in runtime_inventory.get('os_packages', []) if row.get('name') == 'sqlite-libs']
    expected = {'version': VERSION, 'origin': 'sqlite', 'license': 'blessing',
                'build_commit': BUILD_COMMIT, 'url': 'https://www.sqlite.org/'}
    if len(rows) != 1 or any(rows[0].get(key) != value for key, value in expected.items()):
        raise ValueError('Actual runtime sqlite package identity mismatch')
    root, records = empty_output(output_root), []
    installation, packages = prepare(root, package_spec, architecture, fetch, records)
    recipes = checked(fetch(APORTS_URL), 'sha256', APORTS_SHA256, 'Complete sqlite aports context')
    prefix = APORTS_PREFIX + '/main/sqlite/'
    recipe = checked(read_member(recipes, prefix + 'APKBUILD'), 'sha256', APKBUILD_SHA256, 'sqlite APKBUILD')
    recipe_identity(recipe)
    retain(root, records, f'aports-{BUILD_COMMIT}.tar.gz', recipes, APORTS_URL, 'complete-alpine-build-recipes')
    retain(root, records, 'context/main/sqlite/APKBUILD', recipe, APKBUILD_URL, 'matching-apk-build-script', prefix + 'APKBUILD')
    for name, digest in RECIPE_PATCHES.items():
        patch = checked(read_member(recipes, prefix + name), 'sha512', digest, 'SQLite recipe patch')
        retain(root, records, 'context/main/sqlite/' + name, patch, APORTS_URL,
               'matching-apk-build-patch', prefix + name)
    source = checked(fetch(SOURCE_URL), 'sha256', SOURCE_SHA256, 'sqlite source')
    checked(source, 'sha512', SOURCE_SHA512, 'sqlite recipe source')
    amalgamation(source)
    retain(root, records, 'sqlite-autoconf-3550000.tar.gz', source, SOURCE_URL, 'upstream-source')
    preferred = checked(fetch(PREFERRED_SOURCE_URL), 'sha256', PREFERRED_SOURCE_SHA256,
                        'SQLite preferred source')
    checked(preferred, 'sha512', PREFERRED_SOURCE_SHA512, 'SQLite recipe preferred source')
    retain(root, records, 'sqlite-src-3550000.zip', preferred, PREFERRED_SOURCE_URL, 'upstream-source')
    retain(root, records, 'SQLite-LICENSE.md', preferred_license(preferred), PREFERRED_SOURCE_URL,
           'upstream-notice', 'sqlite-src-3550000/LICENSE.md')
    retain(root, records, 'runtime-sqlite-identity.json',
           (json.dumps({'os_packages': rows}, indent=2) + '\n').encode(),
           'verified-candidate-runtime:/lib/apk/db/installed', 'runtime-package-build-identity')
    manifest = {
        'schema': 1, 'origin': 'sqlite', 'version': VERSION, 'architecture': architecture,
        'build_commit': BUILD_COMMIT, 'provider_oci_binding': False, 'source_image_digest': None,
        'binding_method': 'signed-alpine-packages', 'package_inputs': packages,
        'source_manifest_sha256': installation['source_manifest_sha256'],
        'installation_manifest_sha256': hashlib.sha256((root / 'SQLITE_SECURITY.json').read_bytes()).hexdigest(),
        'files': records, 'upstream_signature_verified': False,
        'coverage': 'Exact Alpine-signed sqlite APK, RSA verification key, native installed package identity, '
                    'complete pinned aports context, checksum-matching amalgamation and preferred '
                    'sqlite source and full license. The vendor signature does not cover the custom runtime rebuild. No separate upstream OpenPGP verification or Docker '
                    'package-build or source-image attestation is claimed.',
    }
    (root / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--map', help='Reviewed OS source map; optional only for exact package preparation')
    parser.add_argument('--architecture', choices=ARCHES,
                        default={'x86_64': 'amd64', 'aarch64': 'arm64'}.get(platform.machine()))
    parser.add_argument('--prepare-packages', action='store_true')
    parser.add_argument('--runtime-inventory')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    spec = reviewed_spec()
    if args.map:
        rows = [row for row in json.loads(Path(args.map).read_text())['origins'] if row.get('origin') == 'sqlite']
        if len(rows) != 1:
            parser.error('Require one exact sqlite origin in the reviewed source map')
        spec = rows[0]
    if args.prepare_packages:
        result = prepare_packages(spec, args.architecture, args.output)
    else:
        if not args.map or not args.runtime_inventory:
            parser.error('Source collection requires --map and --runtime-inventory')
        result = collect_sources(spec, args.architecture,
                                 json.loads(Path(args.runtime_inventory).read_text()), args.output)
    print(json.dumps({'architecture': args.architecture, 'version': VERSION,
                      'source_manifest_sha256': result['source_manifest_sha256']}))


if __name__ == '__main__':
    main()
