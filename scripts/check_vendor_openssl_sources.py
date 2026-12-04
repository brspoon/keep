"""Check the public source inputs and signed APK build identity for the vendor candidate."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

import dhi_openssl_packages as openssl
import dhi_python_packages as dhi


def check(architecture, lock):
    if lock['package_version'] != openssl.APK_VERSION:
        raise ValueError('OpenSSL source candidate version mismatch')
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        openssl.prepare_packages(architecture, root)
        key = (root / 'keys' / dhi.KEY_NAME).read_bytes()
        for filename in openssl.package_files(architecture):
            signature, control, payload = dhi.gzip_parts((root / filename).read_bytes())
            signature = dhi.tar_entries(signature[1])['.SIGN.RSA.' + dhi.KEY_NAME]['body']
            dhi.verify_rsa(signature, control[0], key)
            info = dhi.metadata_fields(dhi.tar_entries(control[1])['.PKGINFO']['body'])
            expected = {
                'pkgname': filename.removesuffix(f'-{openssl.APK_VERSION}.apk'),
                'pkgver': openssl.APK_VERSION,
                'arch': dhi.ARCHES[architecture],
                'origin': 'openssl',
                'license': 'Apache-2.0',
                'commit': lock['package_build_commit'],
                'datahash': hashlib.sha256(payload[0]).hexdigest(),
            }
            if any(info.get(name) != [value] for name, value in expected.items()):
                raise ValueError(f'Unexpected signed APK metadata: {filename}')
    materials = {name: dhi.checked(dhi.download(record['url']), record['sha256'], name)
                 for name, record in lock['materials'].items()}
    recipe = materials['APKBUILD'].decode()
    checksum_section = recipe.split('sha512sums="\n', 1)[1].split('"', 1)[0]
    for name in ('auxv.patch', f'openssl-{openssl.VERSION}.tar.gz'):
        if f'{hashlib.sha512(materials[name]).hexdigest()}  {name}' not in checksum_section.splitlines():
            raise ValueError(f'Alpine recipe checksum mismatch: {name}')
    return {'architecture': architecture, **lock, 'signed_provider_source_binding_verified': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('architecture', choices=dhi.ARCHES)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    lock = json.loads((root / 'docs/openssl-vendor-source-candidate.json').read_text())
    print(json.dumps(check(args.architecture, lock), indent=2, sort_keys=True))
