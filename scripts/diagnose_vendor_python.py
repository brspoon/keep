"""Install the exact signed Python upgrade in a disposable CI image."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from dhi_python_packages import ARCHES, KEY_NAME, KEY_SHA256, checked, download

VERSION = '3.14.11-r0'
PACKAGE_MANAGER = 'alpine:3.24@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6'
KEEP = {
    'amd64': 'e7f5ad5207209a200362785d1d5220916189e2d5ac6a752e5e1d73209fc6cd7f',
    'arm64': '685f7141a4bbc686424fa95e90bebe7ed8bc81ac92d5c355ffe4d574aba2d4da',
}
HASHES = {'amd64': {'pyc-3.14': '5123d71a7943ac51fa1521a0f16abd1a8f02bec2a05e92e4804eb83017511745',
           'python-3.14': 'd27b1c9dab819b82aae80595f4acb85d865e17d13c43ec002728e29216c9150e',
           'python-3.14-pyc': '14ee9377076758d6620e610131610ec9cf71308240ff20233b5d694dddc1d3b1',
           'python-3.14-pycache-pyc0': '53a67fffea86e30584eb8552874a10a634a1b62a0655f9e1d5a771d362c4e402'},
 'arm64': {'pyc-3.14': '5123d71a7943ac51fa1521a0f16abd1a8f02bec2a05e92e4804eb83017511745',
           'python-3.14': 'c3a2d58bf17e20c05f7e162853152bb5c07306e9c2b34ff0d95055a2a7063694',
           'python-3.14-pyc': '14ee9377076758d6620e610131610ec9cf71308240ff20233b5d694dddc1d3b1',
           'python-3.14-pycache-pyc0': '0c4c1d4bb6c52d05eb82557b83c7c2669a9712bacc74d9199f2edc7c14fac341'}}


def main():
    arch = os.environ['REVIEW_ARCH']
    image = 'keep-python-diagnostic'
    with tempfile.TemporaryDirectory(prefix='keep-python-31411-') as directory:
        root = Path(directory)
        keys = root / 'keys'
        keys.mkdir()
        (keys / KEY_NAME).write_bytes(checked(download(f'https://dhi.io/keyring/{KEY_NAME}'),
                                             KEY_SHA256, KEY_NAME))
        names = []
        for name, digest in HASHES[arch].items():
            filename = f'{name}-{VERSION}.apk'
            url = f'https://dhi.io/apk/alpine/v3.24/main/{ARCHES[arch]}/{filename}'
            (root / filename).write_bytes(checked(download(url), digest, filename))
            names.append(f'/inputs/{filename}')
        install = ['/sbin/apk', 'add', '--no-network', '--repositories-file', '/dev/null',
                   '--keys-dir', '/inputs/keys', '--no-cache', '--upgrade', *names]
        (root / 'Dockerfile').write_text(
            f'FROM {PACKAGE_MANAGER} AS package-manager\n'
            f'FROM brspoon/keep@sha256:{KEEP[arch]}\n'
            'USER 0\n'
            'RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk '
            '--mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 '
            '--mount=type=bind,source=.,target=/inputs '
            + json.dumps(install) + '\nUSER 10001:10001\n')
        subprocess.run(['docker', 'build', '--platform', f'linux/{arch}', '-t', image, str(root)], check=True)
    probe = """
import http.client, json, socket, sys
from pathlib import Path
names = {'pyc-3.14', 'python-3.14', 'python-3.14-pyc', 'python-3.14-pycache-pyc0'}
packages = {}
for section in Path('/lib/apk/db/installed').read_text().split('\\n\\n'):
    fields = dict(line.split(':', 1) for line in section.splitlines()
                  if line.startswith(('P:', 'V:', 'c:')))
    if fields.get('P') in names:
        packages[fields['P']] = {'version': fields['V'], 'build_commit': fields['c']}
expected = {'version': '3.14.11-r0', 'build_commit': '4b4864764e6b0104a746b24e1b0f89d69e843a2d'}
if packages != dict.fromkeys(names, expected) or sys.version_info[:3] != (3, 14, 11):
    raise RuntimeError('Unexpected Python runtime cohort')
print(json.dumps({'packages': packages, 'http_module': http.client.__file__,
                  'socket_module': socket.__file__}))
"""
    with Path(f'vendor-python-runtime-{arch}.json').open('w') as report:
        subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--read-only',
                        '--entrypoint', '/usr/bin/python3.14', image, '-I', '-B', '-c', probe],
                       stdout=report, check=True)


if __name__ == '__main__':
    main()
