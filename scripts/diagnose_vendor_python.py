"""Install the exact signed Python upgrade in a disposable CI image."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from dhi_python_packages import ARCHES, KEY_NAME, KEY_SHA256, checked, download

VERSION = '3.14.10-r5'
PACKAGE_MANAGER = 'alpine:3.24@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6'
KEEP = {
    'amd64': '70b55596c17deb59004134b086e40b5849c8cf047eb831bfecf9881223e6897c',
    'arm64': '75b440717dcb600d04f32a5554c304ae916583fcc9c50c95ac3166b9fc74b1b6',
}
HASHES = {'amd64': {'pyc-3.14': 'bedb6e523fb6c440d7a1187bc47075522cf231f1c09bef3a2e5187268bc9945a',
           'python-3.14': '96c80264aadda2ec695ffd10bd52cc47ccad3bff2ef3b59587ea3d640d953b45',
           'python-3.14-pyc': 'd09e4736399d72b7cfcb20606424bdbf5bd7430bfb913465cf395286012f4607',
           'python-3.14-pycache-pyc0': '9726d680740ffeeae81727d8146bb483016b5b3e6fcc2c98f1959ea3e2981966'},
 'arm64': {'pyc-3.14': 'bedb6e523fb6c440d7a1187bc47075522cf231f1c09bef3a2e5187268bc9945a',
           'python-3.14': '2f711ee63798b08725aff9b8152210822ee775a9a58f8d29f8ee09f97568369e',
           'python-3.14-pyc': 'd09e4736399d72b7cfcb20606424bdbf5bd7430bfb913465cf395286012f4607',
           'python-3.14-pycache-pyc0': 'c15e7694bf7b7c0e2dd9a3f0ac04a982dd64efc24d1c1ed6f3051e4515f20018'}}


def main():
    arch = os.environ['REVIEW_ARCH']
    image = 'keep-python-diagnostic'
    with tempfile.TemporaryDirectory(prefix='keep-python-r5-') as directory:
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
expected = {'version': '3.14.10-r5', 'build_commit': 'd290c042f8ae009640a6c069bbfd6e0918c542d2'}
if packages != dict.fromkeys(names, expected) or sys.version_info[:3] != (3, 14, 10):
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
