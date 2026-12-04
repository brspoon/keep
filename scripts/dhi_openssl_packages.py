"""Prepare the exact Docker OpenSSL packages for offline apk installation."""
from pathlib import Path

if __package__:
    from . import dhi_python_packages as dhi
else:
    import dhi_python_packages as dhi

VERSION = '3.5.10'
APK_VERSION = VERSION + '-r2'
PACKAGE_SHA256 = {'amd64': {'openssl': '0aa5feea870c316c1c00df248bc771ebead978d7612160488423bcea492ff9c1',
           'libssl3': '49e9e28ac94489e2dcede10009cda925968012796f7f11ce71fba0632845b2f2',
           'libcrypto3': 'f3a2a938e7b76fdbd65e035c5937dc709c77a3d697119020cdc01f4192dbad13'},
 'arm64': {'openssl': '81eb7f94c3ca80e9351a184af58b81a7d533d183e4b007127e4e0e2538fccda7',
           'libssl3': 'fcad01049bef3f01fd672978907f2930eba3a700bdc28f41606c2b8f43d3c026',
           'libcrypto3': '9653f2202c0502ef50b49f2d3fd2387d1ad74c647c733749cd79cc309496f378'}}
LIBRARY_SHA256 = {'amd64': {'ssl': '6e6a00b51686355fa3620b7b2df1ff2218884447a736de844d75b1819b5d8e23',
           'crypto': 'b296f607ff913c3f9cd5978e118460a4f5fc1692468e968633bda1d05759b3d5'},
 'arm64': {'ssl': '3f3037df05f350630360acecfd1b2dabd51cf1cbd312d8439e26e205404138f1',
           'crypto': '5d824f4b4ce2289a459e1c6d9f9e8f44aadfdc9379ee3d54f23c4503c9aea652'}}

def package_files(architecture):
    return {f'{name}-{APK_VERSION}.apk': digest
            for name, digest in PACKAGE_SHA256[architecture].items()}


def prepare_packages(architecture, root, fetch=dhi.download):
    root = Path(root)
    if root.is_symlink() or root.exists() and any(root.iterdir()):
        raise ValueError('OpenSSL package output must be empty without symlinks')
    repository = f'https://dhi.io/apk/alpine/v3.24/main/{dhi.ARCHES[architecture]}'
    key = dhi.checked(fetch('https://dhi.io/keyring/' + dhi.KEY_NAME),
                      dhi.KEY_SHA256, 'DHI signing key')
    keys = root / 'keys'
    keys.mkdir(parents=True)
    (keys / dhi.KEY_NAME).write_bytes(key)
    for filename, digest in package_files(architecture).items():
        body = dhi.checked(fetch(f'{repository}/{filename}'), digest, filename)
        (root / filename).write_bytes(body)

def runtime_manifest(architecture):
    return {
        'schema': 'keep-vendor-openssl-v1',
        'architecture': architecture,
        'apk_version': APK_VERSION,
        'packages': package_files(architecture),
        'native': {'files': {f'usr/lib/lib{name}.so.3': digest
                             for name, digest in LIBRARY_SHA256[architecture].items()}},
    }
