"""Qualify ordinary Expat, OpenSSL, Python, musl and SQLite native loading.

Run without network or loader overrides. These checks are separate from the
ten security-patch probe groups and exercise ordinary dependency behavior.
"""
import argparse
import ctypes
from contextlib import closing
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import weakref
import zipfile
import io

if __package__:
    from . import dhi_openssl_packages as vendor_openssl
    from . import certificate_trust_checks as certificate_trust
    from . import build_patched_expat as patched_expat
    from . import expat_security_checks as expat_security
    from . import sqlite_security_checks as sqlite_security
else:
    import dhi_openssl_packages as vendor_openssl
    import certificate_trust_checks as certificate_trust
    import build_patched_expat as patched_expat
    import expat_security_checks as expat_security
    import sqlite_security_checks as sqlite_security


EXPAT_VERSION = '2.11.0'
EXPAT_VENDOR_VERSION = '2.11.0'
EXPAT_PACKAGE_VERSION = '2.11.0-r0'
EXPAT_BUILD_COMMIT = '17a850105cb64f89503b8f0735b3330a65830387'
EXPAT_LIBRARY = Path('/usr/lib/libexpat.so.1.14.0')
EXPAT_VENDOR_LIBRARY = Path('/usr/lib/libexpat.so.1.14.0')
EXPAT_ALIAS = Path('/usr/lib/libexpat.so.1')
EXPAT_LIBRARY_SHA256 = {
    'amd64': 'bb7f2d4fb34a539e72e92de0dac9c4a58f2d8767e5b0b158208cc7cbdd6a2b82',
    'arm64': 'e2ae906a0287caeacf90f69835369ac050de22d343ed836ae139ff0cb9b54453',
}
OPENSSL_VERSION = '3.5.10'
SSL_LIBRARY = Path('/usr/lib/libssl.so.3')
CRYPTO_LIBRARY = Path('/usr/lib/libcrypto.so.3')
MANIFEST_PATH = Path('/app/EXPAT_SECURITY.json')
EXPAT_PATCHED_MANIFEST_PATH = Path('/app/EXPAT_PATCHED_SECURITY.json')
EXPAT_BUILD_PATH = Path('/app/EXPAT_BUILD.json')
PYTHON_MANIFEST_PATH = Path('/app/PYTHON_SECURITY.json')
MUSL_MANIFEST_PATH = Path('/app/MUSL_SECURITY.json')
SQLITE_MANIFEST_PATH = Path('/app/SQLITE_PATCHED_SECURITY.json')
SQLITE_BUILD_PATH = Path('/app/SQLITE_BUILD.json')
SQLITE_VERSION = '3.55.0'
PROC_EXECUTABLE_PATH = Path('/proc/self/exe')
PYTHON_VERSION = '3.14.11'
PYTHON_TLS_PROBES = {'wrap_bio_requires_hostname': True,
                     'sni_context_switch_handshake': True,
                     'tls_memory_bio_handshake': True,
                     'distrusted_spki_rejection': True}
MUSL_PACKAGE_VERSION = '1.2.6-r5'
MUSL_PROBES = dict.fromkeys((
    'regex_compile_match', 'regex_no_match', 'regex_invalid_rejected',
    'regex_length_limit', 'sqlite_transaction', 'thread_local_storage',
    'process_exec', 'numeric_name_resolution', 'native_stdlib'), True)
MAPS_PATH = Path('/proc/self/maps')
SHA256 = re.compile(r'[0-9a-f]{64}')
ROOT = Path(__file__).resolve().parents[1]

# Public, synthetic test credentials used only for this isolated in-memory exchange.
TLS_CERTIFICATE = """-----BEGIN CERTIFICATE-----
MIIC5jCCAc6gAwIBAgIJAIgoF6HuoP8/MA0GCSqGSIb3DQEBCwUAMB8xHTAbBgNV
BAMMFGtlZXAtcnVudGltZS5pbnZhbGlkMCAXDTI2MTAwNzE1MzEwNFoYDzIxMjYw
OTEzMTUzMTA0WjAfMR0wGwYDVQQDDBRrZWVwLXJ1bnRpbWUuaW52YWxpZDCCASIw
DQYJKoZIhvcNAQEBBQADggEPADCCAQoCggEBAKeH8opUPIPTPEYQxfio5Rf/dKSV
SVsVqTG26DLtI2at5yMZnqjJ2dYHETNcb03/B9pbkO+To1nkrP/lUNe+w7mtYtdw
eEqz/Vr0Jv1JQ3hiPDAD5SIO8KeDIxOS8Rwn3YCxPXqKVX4f0FIsr1rSnESV0aCA
dGzoIKgBvbHtRzLILhALldPy14r+egPUqdQvAEKt1dGBTlHa2cBUnaMLQosGOsr/
+DEy2BqpK7eJKEaLTf/6vaE1WgwarNHv0P2yy2Y+nem1+p3wYvckuhhSc0pYzokM
T4xCs3DME3zskNoDtzWukuuCWcRZ7jNezy2lIqwukF6Kt97BB0IBdK33IG8CAwEA
AaMjMCEwHwYDVR0RBBgwFoIUa2VlcC1ydW50aW1lLmludmFsaWQwDQYJKoZIhvcN
AQELBQADggEBAGE26u57z6JhYh2k/pzFoY53S/Aa78/wPsIQ0gO0hlC4scc+eUTQ
ACVdgDniIijM9bHKS6oskDjUTKnDgCofGC8XobHWM8ZzAsgYMmlIFRf/r2Zv/Vw6
ySSb/71YIBo2bpxFFCCNAMnNqexqSI+nECaAcsm9XWGDfAobzT4CXQTtZ343Jmkd
VMDI7n0p5oy3zil+tk1wBsIHjnR8y7BvXS8+XYcuk2T/WFcBGFfyYe5yYGF7QdIy
G7EkXN5Hi8LCTpS3/AzsJDZQWtgcARyt8hH5ScHeOXAMTp2wOJ3MrzDsMPSgBoiL
kaMYLFtCbCkknrzp1TAc1NdlKtZv1VBryTo=
-----END CERTIFICATE-----
"""
TLS_PRIVATE_KEY = """-----BEGIN PRIVATE KEY-----
MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCnh/KKVDyD0zxG
EMX4qOUX/3SklUlbFakxtugy7SNmrecjGZ6oydnWBxEzXG9N/wfaW5Dvk6NZ5Kz/
5VDXvsO5rWLXcHhKs/1a9Cb9SUN4YjwwA+UiDvCngyMTkvEcJ92AsT16ilV+H9BS
LK9a0pxEldGggHRs6CCoAb2x7UcyyC4QC5XT8teK/noD1KnULwBCrdXRgU5R2tnA
VJ2jC0KLBjrK//gxMtgaqSu3iShGi03/+r2hNVoMGqzR79D9sstmPp3ptfqd8GL3
JLoYUnNKWM6JDE+MQrNwzBN87JDaA7c1rpLrglnEWe4zXs8tpSKsLpBeirfewQdC
AXSt9yBvAgMBAAECggEAWtr5iFeCsiNe7sit9Nrz033w7kkgDUvEBHgjmWrN5iOt
1HVSfEtr3gzbITWiD3Sd96ftBGDXGCtSPz1ICJkmYI5NqnUOZ8URQ8BhXL/c3W65
IXkbTMs5bD9MSJNKO3DLSb3Vj51yHAJ44ffl6aWKpg9yLk871MxW2YaIL/R0xm61
HEAEhvWkXbbhj4H1/nITne70JkIaRMDuf2XMmQ70NmK0xlQ5rAR2R4LJLU0CRzQe
JEEbQL+2AQKgk0SXTef62tgPuI/HxkQ6RBL257Z+dFVz/LKqKQ3+EYbqeUzuzII+
hNOMEd4KaWCE3Vc7Irt3vjgODhOkfc5frxaFLKaRwQKBgQDPKRabpK5jRWlFobGv
Ap9+A9pn1UWi8eMiqQR0Y7RsSGnGeGLhjpz8lGGWKA1QLZSfVwCLxSUbhj79nISI
c6I+FSGNvhUpklIUUiR7uoh4BwVbYNlKuaSCqJ/mpYM5l85hh05s6DVs67SDwOp4
2t2mMoMa3M0nWA+QEwail43hsQKBgQDPBxK0YguofxDwSSk03qtIOFMtS7/kxkut
AT3lHh+VLlJUa+cIJDR9GMLrSXUTmuX2UyBB85wHmpymIktqDqwgN9b2Q83f4fjb
Ng4uW2M51aD6VkrLzsyj4qDcEXv7GKfHZ6E2Lhkxa60iqmA5RIrSP3G4Rnp9DcvN
bt3dHRyMHwKBgFY7ND31fuGzsu5ZMC05WkqKMA+opyP8rB9xW3lXR3MLcXw8AG0D
gDVjTnvCkEgfsQ3imUeU+K1MZEwNKt3hxFczVJQ723NChQgQaT9XlhbgVUqENe70
95Wru2O24bjHiBDw0aRjxFlig/GUDAXilQDpZcl4v6zw6wl94fUsQNMBAoGBAIik
qnvUms1D0PJH16LFtVedlYi4Dpf5KcmuoCOxljbos/50mbCN9Pb8eOrDOTsPaekD
RK9DEyERs4MT76K4vHMnaAJzDldO1uoY65M9TmjFz9JrUkLi477nvjSCdcpto4/B
nm4cTxSHdWcD/S7PRrEunuh53C7eBD47hsSCim0RAoGBAI6vaNbQwMV2um+8euYy
dpzYl5KnRdEKCyhNwZzo376YQZoUbmDtBAtWodkYcbnrIT/4h4Wut4HqS8NoZh6Y
YLQeoTVw9u/Utd061CsjmwVWipiKSo+qjow0Mr0xTl9FOkSdRMAiSln3aof31vZB
OlpnQIaYvKn08om0LYJGfV/c
-----END PRIVATE KEY-----
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def architecture():
    require(platform.system() == 'Linux', 'Native Linux qualification is required')
    machine = platform.machine()
    require(machine in ('x86_64', 'aarch64'), 'Unreviewed native architecture')
    return {'x86_64': 'amd64', 'aarch64': 'arm64'}[machine]


def validate_expat_manifest(manifest, arch):
    """Bind the install record to the exact reviewed signed package payload."""
    require(arch in EXPAT_LIBRARY_SHA256, 'Unreviewed Expat architecture')
    require(isinstance(manifest, dict), 'Invalid Expat install manifest')
    expected = {
        'schema': 'keep-expat-security-v1', 'architecture': arch,
        'version': EXPAT_VENDOR_VERSION, 'package_version': EXPAT_PACKAGE_VERSION,
        'build_commit': EXPAT_BUILD_COMMIT,
    }
    require(all(manifest.get(key) == value for key, value in expected.items()),
            'Expat install identity differs from the reviewed packages')
    require(manifest.get('library') == {
        'path': str(EXPAT_VENDOR_LIBRARY), 'soname': 'libexpat.so.1',
        'sha256': EXPAT_LIBRARY_SHA256[arch],
    }, 'Expat installed library differs from the reviewed signed package')
    source_hash = manifest.get('source_manifest_sha256')
    require(isinstance(source_hash, str) and SHA256.fullmatch(source_hash),
            'Missing or invalid Expat source manifest hash')
    packages = manifest.get('packages')
    require(isinstance(packages, list) and len(packages) == 2
            and all(isinstance(row, dict) for row in packages),
            'Require both signed Expat package records')
    require(all(isinstance(row.get('name'), str) for row in packages)
            and {row['name'] for row in packages} == {'expat', 'libexpat'},
            'Expat package names differ')
    for row in packages:
        require(row.get('version') == EXPAT_PACKAGE_VERSION
                and row.get('signature_verified') is True,
                'Expat package version or signature verification differs')
        for name in ('apk_sha256', 'pkginfo_sha256', 'signing_key_sha256'):
            value = row.get(name)
            require(isinstance(value, str) and SHA256.fullmatch(value),
                    'Missing or invalid Expat package ' + name)
    require(manifest == expected_expat_manifest(arch, None),
            'Expat install manifest differs from the exact signed package and source records')
    return manifest


def read_expat_manifest(path, arch):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(),
            'Expat install manifest must be a regular file')
    require(path.stat().st_size <= 128 * 1024, 'Expat install manifest is too large')
    body = path.read_bytes()
    require(len(body) <= 128 * 1024, 'Expat install manifest is too large')
    return validate_expat_manifest(json.loads(body), arch), hashlib.sha256(body).hexdigest()


def python_packages():
    if __package__:
        from . import dhi_python_packages
    else:
        import dhi_python_packages
    return dhi_python_packages


def expected_python_manifest(arch, root):
    return python_packages().build_security_manifest(
        arch, root=Path(root) if root is not None else None)


def validate_python_manifest(manifest, arch):
    require(isinstance(manifest, dict) and manifest == expected_python_manifest(arch, None)
            and all(row.get('signature_verified') is True for row in manifest['packages']),
            'Python install manifest differs from the exact signed packages and source records')
    return manifest


def read_python_manifest(path, arch):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(),
            'Python install manifest must be a regular file')
    require(path.stat().st_size <= 128 * 1024, 'Python install manifest is too large')
    body = path.read_bytes()
    require(len(body) <= 128 * 1024, 'Python install manifest is too large')
    return validate_python_manifest(json.loads(body), arch), hashlib.sha256(body).hexdigest()


def musl_packages():
    if __package__:
        from . import alpine_musl_sources
    else:
        import alpine_musl_sources
    return alpine_musl_sources


def expected_musl_manifest(arch, root):
    return musl_packages().build_security_manifest(
        arch, root=Path(root) if root is not None else None)


def validate_musl_manifest(manifest, arch):
    require(isinstance(manifest, dict) and manifest == expected_musl_manifest(arch, None)
            and all(row.get('signature_verified') is True
                    for row in manifest['packages'] + manifest['build_only_packages']),
            'musl install manifest differs from the exact signed packages and source records')
    return manifest


def read_musl_manifest(path, arch):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(),
            'musl install manifest must be a regular file')
    require(path.stat().st_size <= 128 * 1024, 'musl install manifest is too large')
    body = path.read_bytes()
    require(len(body) <= 128 * 1024, 'musl install manifest is too large')
    return validate_musl_manifest(json.loads(body), arch), hashlib.sha256(body).hexdigest()


def library_mappings(maps_text, prefix):
    """Read kernel file identities for every mapping of a dependency family."""
    mappings = []
    for line in maps_text.splitlines():
        fields = line.split(None, 5)
        if len(fields) != 6:
            continue
        path = fields[5]
        name = Path(path.removesuffix(' (deleted)')).name
        if name != prefix and not name.startswith(prefix + '.'):
            continue
        require(not path.endswith(' (deleted)'), 'Loaded library was deleted: ' + path)
        require(path.startswith('/'), 'Loaded library path is not absolute')
        require(re.fullmatch(r'[0-9a-fA-F]+:[0-9a-fA-F]+', fields[3]) is not None
                and fields[4].isdigit(), 'Invalid loaded library file identity')
        major, minor = (int(part, 16) for part in fields[3].split(':'))
        inode = int(fields[4])
        require(inode > 0, 'Loaded library has no file inode')
        mappings.append({'path': path, 'device': (major, minor), 'inode': inode})
    require(mappings, 'Ordinary imports did not map ' + prefix)
    return mappings


def file_identity(path):
    path = Path(path)
    before = path.stat()
    require(stat.S_ISREG(before.st_mode), 'Runtime library is not a regular file')
    body = path.read_bytes()
    after = path.stat()
    attributes = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
    require(all(getattr(before, name) == getattr(after, name) for name in attributes),
            'Runtime library changed while hashing')
    return {
        'path': str(path), 'sha256': hashlib.sha256(body).hexdigest(),
        'device': f'{os.major(after.st_dev):x}:{os.minor(after.st_dev):x}',
        'inode': after.st_ino,
    }, after


def verify_loaded_library(canonical, prefix, maps_text, expected_sha256=None):
    """Require the mapped inode, device and bytes to match the installed target."""
    canonical = Path(canonical)
    require(canonical.is_absolute() and canonical.resolve(strict=True) == canonical,
            'Installed library is not at its canonical path')
    identity, installed = file_identity(canonical)
    if expected_sha256 is not None:
        require(identity['sha256'] == expected_sha256,
                'Installed library does not match the reviewed package hash')
    device = (os.major(installed.st_dev), os.minor(installed.st_dev))
    for mapped in library_mappings(maps_text, prefix):
        mapped_path = Path(mapped['path'])
        require(mapped_path.resolve(strict=True) == canonical,
                'Ordinary import loaded an unexpected library: ' + mapped['path'])
        require(mapped['device'] == device and mapped['inode'] == installed.st_ino,
                'Mapped library device or inode differs from the installed file')
        mapped_identity, _ = file_identity(mapped_path)
        require(mapped_identity['sha256'] == identity['sha256']
                and mapped_identity['inode'] == installed.st_ino
                and mapped_identity['device'] == identity['device'],
                'Mapped library bytes or identity differ from the installed file')
    return identity


def exercise_expat():
    import pyexpat

    expected_version = tuple(int(part) for part in EXPAT_VERSION.split('.'))
    require(pyexpat.EXPAT_VERSION == 'expat_' + EXPAT_VERSION
            and pyexpat.version_info == expected_version, 'Unexpected ordinary pyexpat version')
    events = []
    parser = pyexpat.ParserCreate()
    parser.StartElementHandler = lambda name, attrs: events.append(('start', name, attrs))
    parser.CharacterDataHandler = lambda data: events.append(('text', data))
    parser.EndElementHandler = lambda name: events.append(('end', name))
    parser.Parse(b'<keep><entry id="1">ready</entry></keep>', True)
    require(events == [('start', 'keep', {}), ('start', 'entry', {'id': '1'}),
                       ('text', 'ready'), ('end', 'entry'), ('end', 'keep')],
            'Ordinary Expat parsing failed')
    try:
        pyexpat.ParserCreate().Parse(b'<keep><entry></keep>', True)
    except pyexpat.ExpatError:
        pass
    else:
        raise ValueError('Malformed XML was not rejected')
    return EXPAT_VERSION


def exercise_openssl(version=OPENSSL_VERSION):
    import ssl

    # CPython decodes OpenSSL 3's 0xMNN00PP0 number using the legacy five
    # fields, so the patch release is the fourth field, not the third.
    require(ssl.OPENSSL_VERSION.startswith('OpenSSL ' + version + ' ')
            and ssl.OPENSSL_VERSION_INFO == (3, 5, 0, int(version.rsplit('.', 1)[1]), 0),
            'Unexpected ordinary ssl version')
    context = ssl.create_default_context()
    # CPython gh-164803 is specific to the optional diagnostic callback.
    # Keep uses standard TLS client contexts without message tracing.
    require(context._msg_callback is None, 'Unexpected TLS message callback')
    require(context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
            and bool(context.get_ca_certs()), 'Default TLS trust context is incomplete')
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    connection = context.wrap_bio(incoming, outgoing, server_hostname='example.invalid')
    require(isinstance(connection, ssl.SSLObject) and connection.context is context
            and connection.server_hostname == 'example.invalid', 'TLS object setup failed')
    try:
        connection.do_handshake()
    except ssl.SSLWantReadError:
        require(outgoing.pending > 0, 'TLS object did not produce a normal ClientHello')
    else:
        raise ValueError('TLS object unexpectedly completed without a peer')
    return version


def memory_tls_handshake(client, server, client_in, client_out, server_in, server_out):
    """Complete a normal client/server exchange using only in-memory BIOs."""
    import ssl

    finished = set()
    for _ in range(128):
        for name, connection in (('client', client), ('server', server)):
            if name not in finished:
                try:
                    connection.do_handshake()
                    finished.add(name)
                except ssl.SSLWantReadError:
                    pass
        for outgoing, incoming in ((client_out, server_in), (server_out, client_in)):
            if outgoing.pending:
                incoming.write(outgoing.read())
        if len(finished) == 2:
            break
    require(len(finished) == 2, 'In-memory TLS handshake did not complete')
    client.write(b'keep runtime check')
    server_in.write(client_out.read())
    require(server.read(64) == b'keep runtime check', 'In-memory TLS request failed')
    server.write(b'ready')
    client_in.write(server_out.read())
    require(client.read(64) == b'ready', 'In-memory TLS response failed')


SPKI_FIXTURE = Path(__file__).with_name('security-fixtures') / 'distrusted.zip'
SPKI_FIXTURE_SHA256 = '8a9874e20b8583e80e9d7d6c82ea566c22d50458a93bfef6400d70dde132a053'


def exercise_python_spki():
    """Reject the upstream synthetic denylisted key even with its root trusted."""
    import ssl

    body = SPKI_FIXTURE.read_bytes()
    require(hashlib.sha256(body).hexdigest() == SPKI_FIXTURE_SHA256,
            'Distrusted SPKI fixture checksum differs')
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        expected = {'distrusted/': 0, 'distrusted/distrusted_keycert.pem': 5493,
                    'distrusted/distrusted_intermediate.pem': 1241,
                    'distrusted/distrusted_root.pem': 810}
        require(len(archive.infolist()) == len(expected)
                and {row.filename: row.file_size for row in archive.infolist()} == expected,
                'Distrusted SPKI fixture members differ')
        # Upstream's public test password; these synthetic credentials are not secrets.
        root = archive.read('distrusted/distrusted_root.pem', pwd=b'Brave Sir Robin')
        keycert = archive.read('distrusted/distrusted_keycert.pem', pwd=b'Brave Sir Robin')
    client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_context.load_verify_locations(cadata=root.decode('ascii'))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory(prefix='keep-spki-') as directory:
        certificate = Path(directory) / 'public-test-keycert.pem'
        certificate.write_bytes(keycert)
        certificate.chmod(0o600)
        server_context.load_cert_chain(certificate)
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    client = client_context.wrap_bio(client_in, client_out, server_hostname='localhost')
    server = server_context.wrap_bio(server_in, server_out, server_side=True)
    try:
        memory_tls_handshake(client, server, client_in, client_out, server_in, server_out)
    except ssl.SSLCertVerificationError as error:
        require(error.verify_code == 28, 'Distrusted SPKI failed for an unrelated reason')
    else:
        raise ValueError('Python accepted the distrusted SPKI test certificate')
    return True


def exercise_python_tls():
    """Check hostname enforcement and a legitimate SNI context switch offline."""
    import ssl

    client_context = ssl.create_default_context(cadata=TLS_CERTIFICATE)
    require(client_context.check_hostname and client_context.verify_mode == ssl.CERT_REQUIRED,
            'Python TLS hostname verification is not enabled')
    for hostname in (None, ''):
        try:
            client_context.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_hostname=hostname)
        except ValueError:
            pass
        else:
            raise ValueError('Hostname-checking wrap_bio accepted an absent server_hostname')

    with tempfile.TemporaryDirectory(prefix='keep-python-tls-') as directory:
        certificate = Path(directory) / 'certificate.pem'
        private_key = Path(directory) / 'key.pem'
        certificate.write_text(TLS_CERTIFICATE)
        private_key.write_text(TLS_PRIVATE_KEY)
        selected_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        selected_context.load_cert_chain(certificate, private_key)
        selected_reference = weakref.ref(selected_context)
        pending_contexts = [selected_context]
        del selected_context
        initial_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        callbacks = []

        def select_context(connection, server_name, original_context):
            require(server_name == 'keep-runtime.invalid' and original_context is initial_context,
                    'Unexpected SNI callback identity')
            callbacks.append(server_name)
            connection.context = pending_contexts.pop()
            gc.collect()
            require(selected_reference() is not None
                    and connection.context is selected_reference(),
                    'SNI-selected context was not retained by the TLS connection')

        initial_context.sni_callback = select_context
        client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
        client = client_context.wrap_bio(client_in, client_out,
                                         server_hostname='keep-runtime.invalid')
        server = initial_context.wrap_bio(server_in, server_out, server_side=True)
        memory_tls_handshake(client, server, client_in, client_out, server_in, server_out)
        require(callbacks == ['keep-runtime.invalid'] and not pending_contexts
                and selected_reference() is not None
                and server.context is selected_reference() and bool(client.getpeercert()),
                'SNI context switch or verified peer handshake failed')
    require(exercise_python_spki(), 'Distrusted SPKI rejection failed')
    return dict(PYTHON_TLS_PROBES)


def exercise_python():
    require(platform.python_implementation() == 'CPython'
            and sys.version_info[:3] == (3, 14, 11)
            and sys.version_info.releaselevel == 'final' and not sys.abiflags,
            'Unexpected ordinary Python version or ABI')
    return {'version': PYTHON_VERSION, 'tls_probes': exercise_python_tls()}


def verify_python_files(manifest, maps_text, executable=None, process_executable=None):
    """Bind the active interpreter, aliases and imported TLS files to signed bytes."""
    import _ssl

    executable = sys.executable if executable is None else executable
    process_executable = PROC_EXECUTABLE_PATH if process_executable is None else process_executable
    canonical = Path(manifest['executable']['path'])
    require(canonical.resolve(strict=True) == canonical,
            'Python executable is not at its canonical path')
    binary, _ = file_identity(canonical)
    require(binary['sha256'] == manifest['executable']['sha256'],
            'Python executable does not match the signed package')
    for active in (Path(executable), Path(process_executable)):
        require(active.resolve(strict=True) == canonical,
                'Active Python interpreter does not resolve to the signed executable')
        identity, _ = file_identity(active)
        require(all(identity[key] == binary[key] for key in ('sha256', 'device', 'inode')),
                'Active Python executable bytes or inode differ from the signed package')
    for name, target in manifest['aliases'].items():
        alias = Path(name)
        require(alias.is_symlink() and str(alias.readlink()) == target
                and alias.resolve(strict=True) == canonical,
                'Python executable alias differs from the signed package')
    abi_path = Path(manifest['abi_library']['path'])
    require(abi_path.resolve(strict=True) == abi_path, 'Python ABI library is not canonical')
    abi, _ = file_identity(abi_path)
    require(abi['sha256'] == manifest['abi_library']['sha256'],
            'Python ABI library does not match the signed package')
    library = Path(manifest['library']['path'])
    allowed = {library, abi_path}
    for mapped in library_mappings(maps_text, 'libpython3'):
        require(Path(mapped['path']).resolve(strict=True) in allowed,
                'Ordinary import mapped an unreviewed Python library')
        if Path(mapped['path']).resolve(strict=True) == abi_path:
            verify_loaded_library(abi_path, 'libpython3.so', maps_text, abi['sha256'])
    python = verify_loaded_library(library, 'libpython3.14.so', maps_text,
                                   manifest['library']['sha256'])
    extension = Path(manifest['ssl_extension']['path'])
    require(isinstance(getattr(_ssl, '__file__', None), str)
            and Path(_ssl.__file__).resolve(strict=True) == extension,
            'Ordinary ssl import selected an unreviewed Python extension')
    python_ssl = verify_loaded_library(extension, '_ssl', maps_text,
                                       manifest['ssl_extension']['sha256'])
    return {'files': {'executable': binary, 'abi_library': abi},
            'libraries': {'python': python, 'python_ssl': python_ssl},
            'aliases': dict(manifest['aliases'])}


def check_socket_runtime(arch, maps_path=MAPS_PATH):
    import socket
    import _socket
    if __package__:
        from . import build_patched_socket as socket_build
        from .socket_security_checks import check_socket
    else:
        import build_patched_socket as socket_build
        from socket_security_checks import check_socket
    replacement = socket_build.verify_runtime(arch)
    probes = {'direct': check_socket(_socket), 'public': check_socket(socket)}
    library = verify_loaded_library(Path(replacement['library']['path']), '_socket',
                                    Path(maps_path).read_text(), replacement['library']['sha256'])
    return {'socket_manifest': replacement,
            'socket_manifest_sha256': socket_build.digest(socket_build.json_bytes(replacement)),
            'socket_probes': probes, 'library': library}


def check_hashlib_runtime(manifest, maps_path=MAPS_PATH):
    import _hashlib
    if __package__:
        from .hashlib_security_checks import check_hashlib
    else:
        from hashlib_security_checks import check_hashlib
    expected = manifest['hashlib_extension']
    path = Path(expected['path'])
    require(Path(_hashlib.__file__).resolve(strict=True) == path
            and not path.is_symlink(), 'Ordinary hashlib import differs from signed vendor input')
    library = verify_loaded_library(path, '_hashlib', Path(maps_path).read_text(),
                                    expected['sha256'])
    return library, check_hashlib()


def check_python(arch, manifest_path=PYTHON_MANIFEST_PATH, maps_path=MAPS_PATH):
    import ssl
    manifest, install_hash = read_python_manifest(manifest_path, arch)
    python_packages().verify_installed(python_packages().reviewed_spec(), arch, manifest)
    binding = verify_python_files(manifest, Path(maps_path).read_text())
    result = exercise_python()
    socket = check_socket_runtime(arch, maps_path)
    binding['libraries']['python_socket'] = socket.pop('library')
    binding['libraries']['python_hashlib'], hashlib_probes = check_hashlib_runtime(manifest, maps_path)
    return {**binding, **result, **socket, 'hashlib_probes': hashlib_probes,
            'source_manifest_sha256': manifest['source_manifest_sha256'],
            'install_manifest_sha256': install_hash}


def verify_musl_files(manifest, maps_text):
    """Bind the default process loader and every libc mapping to signed bytes."""
    canonical = Path(manifest['library']['path'])
    for name, target in manifest['aliases'].items():
        alias = Path(name)
        require(alias.is_symlink() and os.readlink(alias) == target
                and alias.resolve(strict=True) == canonical,
                'musl libc alias differs from the signed package')
    library = verify_loaded_library(canonical, canonical.name, maps_text,
                                    manifest['library']['sha256'])
    allowed = {str(canonical), *manifest['aliases']}
    aliases = set()
    for line in maps_text.splitlines():
        fields = line.split(None, 5)
        if len(fields) != 6:
            continue
        name = Path(fields[5].removesuffix(' (deleted)')).name
        if not name.startswith(('ld-musl-', 'libc.musl-', 'libc.so')):
            continue
        require(fields[5] in allowed, 'Process mapped an unreviewed or deleted libc: ' + fields[5])
        if name != canonical.name:
            aliases.add(name)
    for name in aliases:
        verify_loaded_library(canonical, name, maps_text, manifest['library']['sha256'])
    return library


def exercise_musl_compatibility():
    """Bounded ordinary libc consumers supplement the full application suite."""
    import queue
    import socket
    import sqlite3
    import threading
    import zlib

    with closing(sqlite3.connect(':memory:')) as database:
        database.execute('CREATE TABLE keep_probe (value TEXT)')
        database.execute('INSERT INTO keep_probe VALUES (?)', ('ready',))
        database.commit()
        require(database.execute('SELECT value FROM keep_probe').fetchall() == [('ready',)]
                and database.execute('PRAGMA integrity_check').fetchone() == ('ok',),
                'musl SQLite transaction failed')
    local, results = threading.local(), queue.Queue()
    local.value = 'main'

    def worker():
        local.value = 'worker'
        results.put(local.value)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout=5)
    require(not thread.is_alive() and results.get_nowait() == 'worker' and local.value == 'main',
            'musl thread-local storage failed')
    child = subprocess.run([sys.executable, '-I', '-c', 'print("keep-libc-exec")'],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=10, check=True)
    require(child.stdout == 'keep-libc-exec\n' and child.stderr == '',
            'musl process execution failed')
    addresses = socket.getaddrinfo('127.0.0.1', 5000, socket.AF_INET,
                                   socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST)
    require(addresses and all(row[4] == ('127.0.0.1', 5000) for row in addresses),
            'musl numeric name resolution failed')
    body = b'keep native extension compatibility'
    require(zlib.decompress(zlib.compress(body)) == body
            and hashlib.sha256(body).hexdigest()
            == '699d7988743ecc7c524c177fce5d811ebc619debc7f717be7881352286647c01',
            'musl native standard-library operations failed')


def exercise_musl_regex():
    """Call the proven fixed default libc with benign expressions only."""
    # Exact signed musl-dev 1.2.6-r5 regex.h SHA256:
    # 4acf94cf0e0f14b2eb50accac93fee886fcc4f821a9b7bb5347a5d035a027ad3.
    # bits/alltypes.h defines regoff_t as _Addr, signed long on both LP64 arches.
    class Regex(ctypes.Structure):
        _fields_ = [('re_nsub', ctypes.c_size_t), ('opaque', ctypes.c_void_p),
                    ('padding', ctypes.c_void_p * 4), ('nsub2', ctypes.c_size_t),
                    ('padding2', ctypes.c_char)]

    class Match(ctypes.Structure):
        _fields_ = [('start', ctypes.c_long), ('end', ctypes.c_long)]

    require(ctypes.sizeof(ctypes.c_void_p) == 8 and ctypes.sizeof(ctypes.c_long) == 8
            and ctypes.sizeof(Regex) == 64 and ctypes.sizeof(Match) == 16,
            'Unexpected reviewed musl regex ABI')
    libc = ctypes.CDLL(None)
    libc.regcomp.argtypes = [ctypes.POINTER(Regex), ctypes.c_char_p, ctypes.c_int]
    libc.regcomp.restype = ctypes.c_int
    libc.regexec.argtypes = [ctypes.POINTER(Regex), ctypes.c_char_p, ctypes.c_size_t,
                            ctypes.POINTER(Match), ctypes.c_int]
    libc.regexec.restype = ctypes.c_int
    libc.regfree.argtypes = [ctypes.POINTER(Regex)]
    libc.regfree.restype = None
    regex, match = Regex(), Match()
    require(libc.regcomp(ctypes.byref(regex), b'^keep[0-9]+$', 1) == 0,
            'musl ordinary regex compilation failed')
    try:
        require(libc.regexec(ctypes.byref(regex), b'keep42', 1, ctypes.byref(match), 0) == 0
                and (match.start, match.end) == (0, 6), 'musl ordinary regex match failed')
        require(libc.regexec(ctypes.byref(regex), b'other', 1, ctypes.byref(match), 0) == 1,
                'musl regex no-match result failed')
    finally:
        libc.regfree(ctypes.byref(regex))
    require(libc.regcomp(ctypes.byref(Regex()), b'[', 1) == 7,
            'musl invalid regex was not rejected')
    # A plain literal reaches only the vendor's fixed upfront length check.
    # It is not an overflowing repetition or crash-triggering expression.
    require(libc.regcomp(ctypes.byref(Regex()), b'a' * 1024000, 1) == 12,
            'musl fixed regex input-length limit was not enforced')


def check_musl(arch, manifest_path=MUSL_MANIFEST_PATH, maps_path=MAPS_PATH):
    manifest, install_hash = read_musl_manifest(manifest_path, arch)
    musl_packages().verify_installed(arch, manifest)
    library = verify_musl_files(manifest, Path(maps_path).read_text())
    # Never invoke C regex probes before the default loader bytes are proven.
    exercise_musl_regex()
    exercise_musl_compatibility()
    return {'version': MUSL_PACKAGE_VERSION, 'libraries': {'musl': library},
            'aliases': dict(manifest['aliases']), 'probes': dict(MUSL_PROBES),
            'source_manifest_sha256': manifest['source_manifest_sha256'],
            'install_manifest_sha256': install_hash}


def read_expat_replacement(arch, manifest_path=EXPAT_PATCHED_MANIFEST_PATH,
                           lock_path=EXPAT_BUILD_PATH):
    body = patched_expat.regular_bytes(manifest_path, 'Expat replacement manifest')
    manifest = json.loads(body)
    require(body == patched_expat.json_bytes(manifest),
            'Expat replacement manifest must use canonical JSON bytes')
    patched_expat.verify_build_manifest(manifest, arch, lock_path=lock_path)
    return manifest, hashlib.sha256(body).hexdigest()


def check_expat(arch, manifest_path=MANIFEST_PATH, maps_path=MAPS_PATH):
    version = exercise_expat()
    manifest, install_hash = read_expat_manifest(manifest_path, arch)
    replacement, replacement_hash = read_expat_replacement(arch)
    require(EXPAT_ALIAS.is_symlink() and EXPAT_ALIAS.resolve(strict=True) == EXPAT_LIBRARY,
            'Expat SONAME alias does not resolve to the reviewed 2.11.0 library')
    library = verify_loaded_library(EXPAT_LIBRARY, 'libexpat.so', Path(maps_path).read_text(),
                                    replacement['library']['sha256'])
    probes = expat_security.exercise_expat_security()
    return {'version': version, 'libraries': {'expat': library},
            'source_manifest_sha256': manifest['source_manifest_sha256'],
            'install_manifest_sha256': install_hash,
            'build_manifest': replacement, 'build_manifest_sha256': replacement_hash,
            'security_probes': probes}


def openssl_runtime_manifest(arch):
    if __package__:
        from . import build_patched_openssl as build
    else:
        import build_patched_openssl as build
    lock = Path('/app/OPENSSL_BUILD.json')
    legacy = Path('/app/OPENSSL_SECURITY.json')
    vendor = Path('/app/OPENSSL_VENDOR_SECURITY.json')
    if vendor.exists() or vendor.is_symlink():
        require(not any(path.exists() or path.is_symlink() for path in (legacy, lock)),
                'Conflicting OpenSSL runtime receipts')
        body = build.profile.regular_bytes(vendor, 'Vendor OpenSSL runtime receipt')
        manifest = json.loads(body)
        require(manifest == vendor_openssl.runtime_manifest(arch),
                'Vendor OpenSSL receipt differs from the pinned packages')
    else:
        body = build.profile.regular_bytes(legacy, 'OpenSSL runtime receipt')
        manifest = build.verify_manifest(json.loads(body), arch, lock_path=lock)
    require(body == build.json_bytes(manifest), 'OpenSSL receipt is not canonical')
    for name, checksum in manifest['native']['files'].items():
        path = Path('/') / name
        require(not path.is_symlink() and path.resolve(strict=True) == path,
                'OpenSSL runtime payload is not canonical')
        build.checked(build.profile.regular_bytes(path, 'OpenSSL runtime payload', 32 * 1024 * 1024),
                      checksum, 'OpenSSL runtime payload')
    return manifest


def check_openssl(arch, maps_path=MAPS_PATH):
    manifest = openssl_runtime_manifest(arch)
    version = (exercise_openssl(vendor_openssl.VERSION)
               if manifest.get('schema') == 'keep-vendor-openssl-v1' else exercise_openssl())
    maps_text = Path(maps_path).read_text()
    trust = certificate_trust.qualify_trust(
        arch, TLS_CERTIFICATE, TLS_PRIVATE_KEY, memory_tls_handshake)
    return {'version': version, 'certificate_trust': trust,
            'build_manifest': manifest,
            'build_manifest_sha256': hashlib.sha256((json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode()).hexdigest(),
            'libraries': {
        'ssl': verify_loaded_library(SSL_LIBRARY, 'libssl.so', maps_text,
                                    manifest['native']['files']['usr/lib/libssl.so.3']),
        'crypto': verify_loaded_library(CRYPTO_LIBRARY, 'libcrypto.so', maps_text,
                                       manifest['native']['files']['usr/lib/libcrypto.so.3']),
    }}


def sqlite_builder():
    if __package__:
        from . import build_patched_sqlite
    else:
        import build_patched_sqlite
    return build_patched_sqlite


def verify_sqlite_files(manifest, maps_text):
    """Reject obsolete siblings and bind the default SONAME to one exact inode."""
    canonical = Path(manifest['library']['path'])
    alias = canonical.with_name(manifest['library']['soname'])
    require(not canonical.is_symlink() and canonical.resolve(strict=True) == canonical,
            'SQLite replacement library is not canonical')
    require(alias.is_symlink() and alias.readlink().as_posix() == canonical.name
            and alias.resolve(strict=True) == canonical,
            'SQLite SONAME alias differs from the reviewed replacement')
    family = set(canonical.parent.glob('libsqlite3*'))
    require(family == {canonical, alias},
            'SQLite runtime contains an obsolete or unreviewed library sibling')
    return verify_loaded_library(canonical, 'libsqlite3', maps_text,
                                 manifest['library']['sha256'])


def sqlite_limit_defaults(database):
    # The signed Python extension predates these SQLite 3.54 categories and
    # need not expose their names; sqlite3_limit's public numeric IDs are stable.
    return {'schema': database.getlimit(13), 'trigger_steps': database.getlimit(14)}


def check_sqlite(arch, manifest_path=SQLITE_MANIFEST_PATH, maps_path=MAPS_PATH,
                 lock_path=SQLITE_BUILD_PATH):
    require(not any(name in os.environ for name in ('LD_LIBRARY_PATH', 'LD_PRELOAD')),
            'SQLite qualification requires ordinary loading without loader overrides')
    import sqlite3
    build = sqlite_builder()
    manifest = build.read_build_manifest(arch, manifest_path=manifest_path, lock_path=lock_path)
    with closing(sqlite3.connect(':memory:')) as database:
        version, source_id = database.execute('SELECT sqlite_version(), sqlite_source_id()').fetchone()
        require(version == sqlite3.sqlite_version == SQLITE_VERSION == manifest['upstream_version']
                and source_id == manifest['source_id'],
                'Default SQLite version or source ID differs from the reviewed release')
        options = [row[0] for row in database.execute('PRAGMA compile_options')]
        limits = sqlite_limit_defaults(database)
    require(options == sorted(set(options)) == manifest['required_compile_options'],
            'Default SQLite compile options differ from the reviewed compatibility baseline')
    require(limits == manifest['required_limit_defaults'],
            'Default SQLite limits differ from the reviewed release')
    library = verify_sqlite_files(manifest, Path(maps_path).read_text())
    probes = sqlite_security.exercise_sqlite_security(expected_version=version, expected_source_id=source_id)
    return {'version': version, 'source_id': source_id, 'compile_options': options, 'limit_defaults': limits,
            'libraries': {'sqlite': library}, 'build_manifest': manifest,
            'build_manifest_sha256': hashlib.sha256(build.json_bytes(manifest)).hexdigest(),
            'security_probes': probes}


def qualify_runtime(manifest_path=MANIFEST_PATH, maps_path=MAPS_PATH,
                    python_manifest_path=PYTHON_MANIFEST_PATH,
                    musl_manifest_path=MUSL_MANIFEST_PATH,
                    sqlite_manifest_path=SQLITE_MANIFEST_PATH,
                    sqlite_lock_path=SQLITE_BUILD_PATH):
    report = {'schema': 9, 'arch': None, 'success': False, 'tests': 0, 'failures': 0,
              'errors': [], 'versions': {}, 'loaded_libraries': {},
              'expat_source_manifest_sha256': None, 'expat_install_manifest_sha256': None,
              'expat_build_manifest': None, 'expat_build_manifest_sha256': None,
              'expat_security_probes': {},
              'python_source_manifest_sha256': None, 'python_install_manifest_sha256': None,
              'python_files': {}, 'python_aliases': {}, 'python_tls_probes': {},
              'socket_manifest': None, 'socket_manifest_sha256': None, 'socket_probes': {},
              'hashlib_probes': {},
              'musl_source_manifest_sha256': None, 'musl_install_manifest_sha256': None,
              'musl_aliases': {}, 'musl_probes': {},
              'certificate_trust': None,
              'openssl_build_manifest': None, 'openssl_build_manifest_sha256': None,
              'sqlite_source_id': None, 'sqlite_compile_options': [], 'sqlite_limit_defaults': {},
              'sqlite_build_manifest': None, 'sqlite_build_manifest_sha256': None,
              'sqlite_security_probes': {}}
    try:
        report['arch'] = architecture()
        require(not any(name in os.environ for name in ('LD_LIBRARY_PATH', 'LD_PRELOAD')),
                'Qualification requires ordinary loading without LD_LIBRARY_PATH or LD_PRELOAD')
    except (ValueError, OSError) as error:
        report['errors'].append({'check': 'environment', 'message': str(error)})
    else:
        for name, check in (
            ('expat', lambda: check_expat(report['arch'], manifest_path, maps_path)),
            ('openssl', lambda: check_openssl(report['arch'], maps_path)),
            ('python', lambda: check_python(report['arch'], python_manifest_path, maps_path)),
            ('musl', lambda: check_musl(report['arch'], musl_manifest_path, maps_path)),
            ('sqlite', lambda: check_sqlite(report['arch'], sqlite_manifest_path, maps_path,
                                           sqlite_lock_path)),
        ):
            report['tests'] += 1
            try:
                result = check()
                report['versions'][name] = result['version']
                report['loaded_libraries'].update(result['libraries'])
                if name == 'expat':
                    report['expat_source_manifest_sha256'] = result['source_manifest_sha256']
                    report['expat_install_manifest_sha256'] = result['install_manifest_sha256']
                    report['expat_build_manifest'] = result['build_manifest']
                    report['expat_build_manifest_sha256'] = result['build_manifest_sha256']
                    report['expat_security_probes'] = result['security_probes']
                elif name == 'openssl':
                    report['certificate_trust'] = result['certificate_trust']
                    report['openssl_build_manifest'] = result['build_manifest']
                    report['openssl_build_manifest_sha256'] = result['build_manifest_sha256']
                elif name == 'python':
                    report['python_source_manifest_sha256'] = result['source_manifest_sha256']
                    report['python_install_manifest_sha256'] = result['install_manifest_sha256']
                    report['python_files'] = result['files']
                    report['python_aliases'] = result['aliases']
                    report['python_tls_probes'] = result['tls_probes']
                    for key in ('socket_manifest', 'socket_manifest_sha256', 'socket_probes', 'hashlib_probes'):
                        report[key] = result[key]
                elif name == 'musl':
                    report['musl_source_manifest_sha256'] = result['source_manifest_sha256']
                    report['musl_install_manifest_sha256'] = result['install_manifest_sha256']
                    report['musl_aliases'] = result['aliases']
                    report['musl_probes'] = result['probes']
                elif name == 'sqlite':
                    report['sqlite_source_id'] = result['source_id']
                    report['sqlite_compile_options'] = result['compile_options']
                    report['sqlite_limit_defaults'] = result['limit_defaults']
                    report['sqlite_build_manifest'] = result['build_manifest']
                    report['sqlite_build_manifest_sha256'] = result['build_manifest_sha256']
                    report['sqlite_security_probes'] = result['security_probes']
            except Exception as error:
                report['errors'].append({'check': name, 'message': str(error)})
    report['failures'] = len(report['errors'])
    report['success'] = report['tests'] == 5 and report['failures'] == 0
    return report


def expected_expat_manifest(arch, root):
    if __package__:
        from . import alpine_expat_sources
    else:
        import alpine_expat_sources
    return alpine_expat_sources.build_security_manifest(
        arch, root=Path(root) if root is not None else None)


def validate_report(report, arch, root=ROOT):
    """Replay retained native evidence without accessing a runtime filesystem."""
    require(arch in EXPAT_LIBRARY_SHA256, 'Unreviewed dependency report architecture')
    keys = {'schema', 'arch', 'success', 'tests', 'failures', 'errors', 'versions',
            'loaded_libraries', 'expat_source_manifest_sha256', 'expat_install_manifest_sha256',
            'expat_build_manifest', 'expat_build_manifest_sha256', 'expat_security_probes',
            'python_source_manifest_sha256', 'python_install_manifest_sha256',
            'musl_source_manifest_sha256', 'musl_install_manifest_sha256',
            'musl_aliases', 'musl_probes',
            'python_files', 'python_aliases', 'python_tls_probes', 'certificate_trust',
            'openssl_build_manifest', 'openssl_build_manifest_sha256',
            'socket_manifest', 'socket_manifest_sha256', 'socket_probes', 'hashlib_probes',
            'sqlite_source_id', 'sqlite_compile_options', 'sqlite_limit_defaults', 'sqlite_build_manifest',
            'sqlite_build_manifest_sha256', 'sqlite_security_probes'}
    require(isinstance(report, dict) and set(report) == keys,
            'Invalid dependency qualification report schema')
    require(type(report['schema']) is int and report['schema'] == 9
            and report['arch'] == arch and report['success'] is True
            and type(report['tests']) is int and report['tests'] == 5
            and type(report['failures']) is int and report['failures'] == 0
            and report['errors'] == [], 'Missing or failed native dependency qualification')
    openssl = report['openssl_build_manifest']
    vendor = isinstance(openssl, dict) and openssl.get('schema') == 'keep-vendor-openssl-v1'
    openssl_version = vendor_openssl.VERSION if vendor else OPENSSL_VERSION
    require(report['versions'] == {'expat': EXPAT_VERSION, 'openssl': openssl_version,
                                   'python': PYTHON_VERSION, 'musl': MUSL_PACKAGE_VERSION,
                                   'sqlite': SQLITE_VERSION},
            'Dependency report versions differ from the reviewed runtime')
    certificate_trust.validate_trust_report(report['certificate_trust'], arch, root=root)
    if __package__:
        from . import build_patched_openssl as openssl_build
    else:
        import build_patched_openssl as openssl_build
    if vendor:
        require(openssl == vendor_openssl.runtime_manifest(arch),
                'Dependency report vendor OpenSSL receipt differs from the pinned packages')
    else:
        openssl = openssl_build.verify_manifest(openssl, arch, root)
    require(report['openssl_build_manifest_sha256'] == openssl_build.digest(openssl_build.json_bytes(openssl)),
            'Dependency report OpenSSL receipt digest differs')
    expected = validate_expat_manifest(expected_expat_manifest(arch, root), arch)
    expected_install_hash = hashlib.sha256(
        (json.dumps(expected, sort_keys=True, indent=2) + '\n').encode()).hexdigest()
    require(report['expat_source_manifest_sha256'] == expected['source_manifest_sha256']
            and report['expat_install_manifest_sha256'] == expected_install_hash,
            'Dependency report source or install manifest differs from the reviewed packages')
    replacement = patched_expat.verify_build_manifest(report['expat_build_manifest'], arch, root)
    require(report['expat_build_manifest_sha256'] == hashlib.sha256(
        patched_expat.json_bytes(replacement)).hexdigest(),
        'Dependency report Expat replacement manifest hash differs')
    try:
        expat_security.validate_report(report['expat_security_probes'])
    except RuntimeError as error:
        raise ValueError(str(error)) from error
    python = validate_python_manifest(expected_python_manifest(arch, root), arch)
    python_install_hash = hashlib.sha256(
        (json.dumps(python, sort_keys=True, indent=2) + '\n').encode()).hexdigest()
    require(report['python_source_manifest_sha256'] == python['source_manifest_sha256']
            and report['python_install_manifest_sha256'] == python_install_hash,
            'Dependency report Python source or install manifest differs from the reviewed packages')
    probes = report['python_tls_probes']
    require(isinstance(probes, dict) and set(probes) == set(PYTHON_TLS_PROBES)
            and all(value is True for value in probes.values()),
            'Missing or failed Python TLS qualification probes')
    require(report['python_aliases'] == python['aliases'],
            'Dependency report Python aliases differ from the signed package')
    musl = validate_musl_manifest(expected_musl_manifest(arch, root), arch)
    musl_install_hash = hashlib.sha256(
        (json.dumps(musl, sort_keys=True, indent=2) + '\n').encode()).hexdigest()
    require(report['musl_source_manifest_sha256'] == musl['source_manifest_sha256']
            and report['musl_install_manifest_sha256'] == musl_install_hash,
            'Dependency report musl source or install manifest differs from the reviewed packages')
    require(report['musl_aliases'] == musl['aliases'],
            'Dependency report musl aliases differ from the signed package')
    probes = report['musl_probes']
    require(isinstance(probes, dict) and set(probes) == set(MUSL_PROBES)
            and all(value is True for value in probes.values()),
            'Missing or failed musl qualification probes')
    if __package__:
        from . import build_patched_socket as socket_build
        from .socket_security_checks import expected_report as socket_probe_report
    else:
        import build_patched_socket as socket_build
        from socket_security_checks import expected_report as socket_probe_report
    socket_manifest = socket_build.verify_manifest(report['socket_manifest'], arch, root)
    require(report['socket_manifest_sha256'] == socket_build.digest(socket_build.json_bytes(socket_manifest))
            and report['socket_probes'] == socket_probe_report(),
            'Missing or failed socket replacement evidence')
    if __package__:
        from .hashlib_security_checks import expected_report as hashlib_probe_report
    else:
        from hashlib_security_checks import expected_report as hashlib_probe_report
    require(report['hashlib_probes'] == hashlib_probe_report(),
            'Missing or failed native hashlib FIPS property evidence')
    sqlite_build = sqlite_builder()
    sqlite_manifest = sqlite_build.verify_build_manifest(report['sqlite_build_manifest'], arch, root)
    require(report['sqlite_build_manifest_sha256'] == hashlib.sha256(
                sqlite_build.json_bytes(sqlite_manifest)).hexdigest()
            and report['sqlite_source_id'] == sqlite_manifest['source_id']
            and report['sqlite_compile_options'] == sqlite_manifest['required_compile_options']
            and report['sqlite_limit_defaults'] == sqlite_manifest['required_limit_defaults'],
            'Dependency report SQLite build, source ID or compile options differ')
    sqlite_security.validate_report(report['sqlite_security_probes'])
    libraries = report['loaded_libraries']
    require(isinstance(libraries, dict)
            and set(libraries) == {'expat', 'ssl', 'crypto', 'python', 'python_ssl', 'python_socket', 'python_hashlib', 'musl', 'sqlite'},
            'Incomplete dependency loaded-library evidence')
    for name, canonical in (('expat', EXPAT_LIBRARY), ('ssl', SSL_LIBRARY),
                            ('crypto', CRYPTO_LIBRARY),
                            ('python', Path(python['library']['path'])),
                            ('python_ssl', Path(python['ssl_extension']['path'])),
                            ('python_socket', Path(socket_manifest['library']['path'])),
                            ('python_hashlib', Path(python['hashlib_extension']['path'])),
                            ('musl', Path(musl['library']['path'])),
                            ('sqlite', Path(sqlite_manifest['library']['path']))):
        validate_file_identity(libraries[name], canonical)
    require(libraries['expat']['sha256'] == replacement['library']['sha256'],
            'Dependency report Expat hash differs from the reviewed replacement')
    for name, path in (('ssl', 'usr/lib/libssl.so.3'), ('crypto', 'usr/lib/libcrypto.so.3')):
        require(libraries[name]['sha256'] == openssl['native']['files'][path],
                'Dependency report OpenSSL mapped bytes differ from reviewed replacement')
    for name, record in (('python', python['library']), ('python_ssl', python['ssl_extension']),
                         ('python_hashlib', python['hashlib_extension'])):
        require(libraries[name]['sha256'] == record['sha256'],
                'Dependency report Python loaded-library hash differs from the signed package')
    require(libraries['musl']['sha256'] == musl['library']['sha256'],
            'Dependency report musl loaded-library hash differs from the signed package')
    require(libraries['python_socket']['sha256'] == socket_manifest['library']['sha256'],
            'Dependency report socket differs from reviewed replacement')
    require(libraries['sqlite']['sha256'] == sqlite_manifest['library']['sha256'],
            'Dependency report SQLite loaded-library hash differs from reviewed replacement')
    files = report['python_files']
    require(isinstance(files, dict) and set(files) == {'executable', 'abi_library'},
            'Incomplete dependency Python file evidence')
    for name in ('executable', 'abi_library'):
        validate_file_identity(files[name], Path(python[name]['path']))
        require(files[name]['sha256'] == python[name]['sha256'],
                'Dependency report Python file hash differs from the signed package')
    return report


def validate_file_identity(identity, canonical):
    require(isinstance(identity, dict)
            and set(identity) == {'path', 'sha256', 'device', 'inode'},
            'Invalid dependency loaded-library identity')
    require(identity['path'] == str(canonical),
            'Dependency report used a noncanonical file: ' + str(canonical))
    require(isinstance(identity['sha256'], str) and SHA256.fullmatch(identity['sha256'])
            and isinstance(identity['device'], str)
            and re.fullmatch(r'[0-9a-f]+:[0-9a-f]+', identity['device'])
            and type(identity['inode']) is int and identity['inode'] > 0,
            'Invalid dependency loaded-library hash, device or inode')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--report', action='store_true', help='Print the JSON qualification report')
    mode.add_argument('--sqlite-only', action='store_true',
                      help='Check SQLite through the system interpreter without application packages')
    args = parser.parse_args(argv)
    if args.sqlite_only:
        try:
            require(not any(name in os.environ for name in ('LD_LIBRARY_PATH', 'LD_PRELOAD')),
                    'SQLite qualification requires ordinary loading without loader overrides')
            arch = architecture()
            result = check_sqlite(arch)
        except Exception as error:
            print(json.dumps({'success': False, 'error': str(error)}, sort_keys=True))
            return 1
        print(json.dumps({'schema': 'keep-sqlite-standalone-v1', 'arch': arch,
                          'success': True, 'sqlite': result}, sort_keys=True))
        return 0
    report = qualify_runtime()
    if args.report:
        print(json.dumps(report, sort_keys=True))
    else:
        for error in report['errors']:
            print(error['check'] + ': ' + error['message'])
        print(f"Dependency qualification: {report['tests']} checks, {report['failures']} failures")
    return int(not report['success'])


if __name__ == '__main__':
    raise SystemExit(main())
