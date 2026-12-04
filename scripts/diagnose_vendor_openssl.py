"""Build the Keep vendor OpenSSL candidate and check the mapped libraries."""
import os
from pathlib import Path
import subprocess

from dhi_openssl_packages import LIBRARY_SHA256


def main():
    arch = os.environ['REVIEW_ARCH']
    libraries = LIBRARY_SHA256[arch]
    image = 'keep-openssl-diagnostic'
    subprocess.run(['docker', 'build', '--progress=plain', '--platform', f'linux/{arch}',
                    '--build-arg', 'KEEP_VENDOR_OPENSSL=1', '--tag', image, '.'], check=True)
    probe = """
import hashlib
import json
import os
from pathlib import Path
import posixpath
import tarfile
from image_distribution import installed_os_packages
from runtime_dependency_checks import exercise_openssl, exercise_python_tls, openssl_runtime_manifest, verify_loaded_library
import sys

receipt = openssl_runtime_manifest(sys.argv[3])
if receipt.get('schema') != 'keep-vendor-openssl-v1':
    raise RuntimeError('Expected the vendor OpenSSL receipt')
version = exercise_openssl('3.5.10')
exercise_python_tls()
assert hashlib.sha256(b'abc').hexdigest() == 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
maps = Path('/proc/self/maps').read_text()
for library, expected in zip(('libssl', 'libcrypto'), sys.argv[1:]):
    verify_loaded_library(Path(f'/usr/lib/{library}.so.3'), library + '.so', maps, expected)
if sys.platform != 'linux' or os.name != 'posix' or tarfile.os.path is not posixpath:
    raise RuntimeError('Expected the POSIX tarfile path implementation in the Keep runtime')
print(json.dumps({'runtime_version': version, 'tls_passed': True, 'mapped_hashes_verified': True,
                  'openssl_receipt': receipt,
                  'openssl_packages': [row for row in installed_os_packages(
                      Path('/lib/apk/db/installed').read_bytes()) if row['origin'] == 'openssl'],
                  'python_platform': sys.platform, 'tarfile_path_module': tarfile.os.path.__name__,
                  'tarfile_sha256': hashlib.sha256(Path(tarfile.__file__).read_bytes()).hexdigest()}))
"""
    with Path(f'vendor-openssl-runtime-{arch}.json').open('w') as report:
        subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--read-only',
                        '--tmpfs', '/tmp', '-v', f'{Path("scripts").resolve()}:/review:ro',
                        '-e', 'PYTHONPATH=/review', '--entrypoint', '/usr/bin/python3.14',
                        image, '-B', '-c', probe, libraries['ssl'], libraries['crypto'], arch],
                       stdout=report, check=True)


if __name__ == '__main__':
    main()
