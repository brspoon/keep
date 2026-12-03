"""Check exact signed OpenSSL APKs in a disposable copy of published Keep."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from dhi_python_packages import KEY_NAME, KEY_SHA256
from inspect_candidate import download

APK_VERSION = '3.5.10-r2'
PACKAGE_MANAGER = 'alpine:3.24@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6'
PINS = {
    'amd64': {
        'apk_arch': 'x86_64',
        'keep': '70b55596c17deb59004134b086e40b5849c8cf047eb831bfecf9881223e6897c',
        'packages': {
            'openssl': '0aa5feea870c316c1c00df248bc771ebead978d7612160488423bcea492ff9c1',
            'libssl3': '49e9e28ac94489e2dcede10009cda925968012796f7f11ce71fba0632845b2f2',
            'libcrypto3': 'f3a2a938e7b76fdbd65e035c5937dc709c77a3d697119020cdc01f4192dbad13',
        },
        'ssl': '6e6a00b51686355fa3620b7b2df1ff2218884447a736de844d75b1819b5d8e23',
        'crypto': 'b296f607ff913c3f9cd5978e118460a4f5fc1692468e968633bda1d05759b3d5',
    },
    'arm64': {
        'apk_arch': 'aarch64',
        'keep': '75b440717dcb600d04f32a5554c304ae916583fcc9c50c95ac3166b9fc74b1b6',
        'packages': {
            'openssl': '81eb7f94c3ca80e9351a184af58b81a7d533d183e4b007127e4e0e2538fccda7',
            'libssl3': 'fcad01049bef3f01fd672978907f2930eba3a700bdc28f41606c2b8f43d3c026',
            'libcrypto3': '9653f2202c0502ef50b49f2d3fd2387d1ad74c647c733749cd79cc309496f378',
        },
        'ssl': '3f3037df05f350630360acecfd1b2dabd51cf1cbd312d8439e26e205404138f1',
        'crypto': '5d824f4b4ce2289a459e1c6d9f9e8f44aadfdc9379ee3d54f23c4503c9aea652',
    },
}


def main():
    arch = os.environ['REVIEW_ARCH']
    pins = PINS[arch]
    image = 'keep-openssl-diagnostic'
    with tempfile.TemporaryDirectory(prefix='keep-openssl-diagnostic-') as directory:
        root = Path(directory)
        keys = root / 'keys'
        keys.mkdir()
        download(keys, KEY_NAME, f'https://dhi.io/keyring/{KEY_NAME}', KEY_SHA256)
        packages = []
        for name, checksum in pins['packages'].items():
            filename = f'{name}-{APK_VERSION}.apk'
            repository = f"https://dhi.io/apk/alpine/v3.24/main/{pins['apk_arch']}"
            download(root, filename, f'{repository}/{filename}', checksum)
            packages.append(f'/inputs/{filename}')
        command = ['/sbin/apk', 'add', '--no-network', '--repositories-file', '/dev/null',
                   '--keys-dir', '/inputs/keys', '--no-cache', '--upgrade', *packages]
        (root / 'Dockerfile').write_text(
            f'FROM {PACKAGE_MANAGER} AS package-manager\n'
            f"FROM brspoon/keep@sha256:{pins['keep']}\n"
            'USER 0\n'
            'RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk '
            '--mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 '
            '--mount=type=bind,source=.,target=/inputs '
            + json.dumps(command) + '\nUSER 10001:10001\n'
        )
        subprocess.run(['docker', 'build', '--progress=plain', '--platform', f'linux/{arch}',
                        '--tag', image, str(root)], check=True)
    probe = """
import hashlib
import json
from pathlib import Path
from runtime_dependency_checks import exercise_openssl, exercise_python_tls, verify_loaded_library
import sys

version = exercise_openssl('3.5.10')
exercise_python_tls()
assert hashlib.sha256(b'abc').hexdigest() == 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
maps = Path('/proc/self/maps').read_text()
for library, expected in zip(('libssl', 'libcrypto'), sys.argv[1:]):
    verify_loaded_library(Path(f'/usr/lib/{library}.so.3'), library + '.so', maps, expected)
print(json.dumps({'runtime_version': version, 'tls_passed': True, 'mapped_hashes_verified': True}))
"""
    with Path(f'vendor-openssl-runtime-{arch}.json').open('w') as report:
        subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--read-only',
                        '--tmpfs', '/tmp', '-v', f'{Path("scripts").resolve()}:/review:ro',
                        '-e', 'PYTHONPATH=/review', '--entrypoint', '/usr/bin/python3.14',
                        image, '-B', '-c', probe, pins['ssl'], pins['crypto']],
                       stdout=report, check=True)


if __name__ == '__main__':
    main()
