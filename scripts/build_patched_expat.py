#!/usr/bin/env python3
"""Build a source-identified Expat overlay without changing vendor APK claims.

Preparation only discovers native output identities. It never creates a manifest
accepted by verify_build_manifest; normal builds require reviewed hashes for both
architectures and reproduce them before an output manifest is written.
"""
import argparse
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import shlex
import struct
import subprocess
import tarfile
import urllib.request

if __package__:
    from . import fortify_header_sources as fortify
    from . import dhi_cpp_packages as cpp
    from . import expat_build_tools as build_tools
else:
    import fortify_header_sources as fortify
    import dhi_cpp_packages as cpp
    import expat_build_tools as build_tools


ROOT = Path(__file__).resolve().parents[1]
WORK = Path('/opt/keep-expat-build')
SOURCE_DIRECTORY = 'expat-2.11.0'
LIBRARY = 'libexpat.so.1.14.0'
PATCH_PATH = 'scripts/expat_security_patches.json'
BUILD_SCRIPT = 'scripts/build_patched_expat.py'
FORTIFY_HELPER = 'scripts/fortify_header_sources.py'
FORTIFY_HELPER_SHA256 = '931dee2acb84af6bb7f18f5eb0bd8e46c931c954d6e96e3e1a27ae8cb44b66e0'
CPP_HELPER = 'scripts/dhi_cpp_packages.py'
CPP_HELPER_SHA256 = '3563bab213c2e8d24ccf362d51e58ff1275ec09cce383c10148185b9b87c7cfb'
BUILD_TOOLS_HELPER = 'scripts/expat_build_tools.py'
BUILD_TOOLS_HELPER_SHA256 = '648f9c4be04ffa54e13d3dc0d382f8c6f019b76619ac14163486581b7370b9fa'
BUILD_IDENTITY = 'keep-expat-2.11.0-backports-v1'
UPSTREAM_VERSION = '2.11.0'
UPSTREAM_RELEASE = {'tag': 'R_2_11_0', 'commit': 'bbdb35e85b68284cb20ad8876c56e9b80175babb', 'url': 'https://github.com/libexpat/libexpat/releases/tag/R_2_11_0'}
BUILD_IMAGE = ('dhi.io/python:3.14-alpine3.24-dev@sha256:'
               'b718c87cdd7bb7dc88d6bbe347f81123b9cf6f2dac6eec6d4828c2cd8262582d')
SOURCE_URL = 'https://github.com/libexpat/libexpat/releases/download/R_2_11_0/expat-2.11.0.tar.xz'
SOURCE_SHA256 = '61e7614b602201c28a189dafee78f5bceaee192bbde46a930752ff09cf5542fa'
SOURCE_SHA512 = '9a820eba2d2fc966d891e60e38c832a1477e16aa2f35c2f0e9cec36b10a70cccbf6b94dd2750b74925b74210543c57acb22b344ce522b7d03bfdadeeacbcca03'
COPYING_SHA256 = '31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87'
PATCH_SHA256 = 'c48e22c5abf9b24064d4e54c0f15e90be00c8a352785cd685b40ed1f6e3f9807'
RECIPE_URL = 'https://gitlab.alpinelinux.org/api/v4/projects/alpine%2Faports/repository/files/main%2Fexpat%2FAPKBUILD/raw?ref=17a850105cb64f89503b8f0735b3330a65830387'
RECIPE_SHA256 = '639f1221c09ac2f3598cd8b4497c78be21a9e20ce671b298becf8531473ddf57'
COMMITS = ('cd97b390fc12d51122cd2740d974d1f454698c5f',
 '6341e5240d07cb1635ddf0e18c314915f5a5b249',
 'accaab524822d6191bc2ddbeeb7f01e0a56c37fc',
 'e54f3b23382dbe9a6667edc688fa0253423bb4cf',
 '8ee5a2dfffad1349432953e9ba0fce171ec15bfe',
 'f19730c20dc06c5ae74e0afe79b0a96e8a205a05',
 'e06b823b1be5120c7537590f4d5be0e74d77ac1d',
 'c9087a0715f281a00155ceb6f7d7b07e89f82777',
 'e1759e34cb9d56c4e487cbd44a2d80dc9a50f331',
 '307189a1aca41873aed81df4640a8f60874fc5e2',
 '37ab297fd1a32f6e22192ab881b24cb46b9abf82',
 '747f052faee5eea3e87d7be1a295b424e4486177',
 'be4e19b03142a2c9a0607cf0d7710fb704a32802',
 'd6492919dc80934d985f935c304db6383ec40e6c',
 'e5ba0c5160c7c6a8e6a827bf65add4fd2f97d94a',
 '71c726791f8970125d0b9ff3b678039242145b5c',
 'c30aaa27adb664881d8bb1175c3dcdafa9559265',
 '0ee77e3af667f1e3d098cbc7bfe78f173ac0aecb',
 '855096f91d9754f5ec6f2a556329c8aa2a56d88d',
 '8c34d95953889670ac0e43e15a5e7f924e70bd2d',
 'd3f882d685f06d211d10286984e663b3b1108d6b',
 '9c315fc015bcd24fa80057bf611a01207c42d9a6',
 '9f78c42b030d3804d29099dd48b01ef83d39b5f4',
 '64ab6bdd20747240db8cc252d3f704df3a1911ac',
 '7d19adc1946c2c801dffc6655c8e7cd844596222',
 '8e4c46fdfa51bc142724edc451d77bacd7a740c3',
 '1ef196b47c6d41bd603999c52bc39b3c8b316f29',
 '3ded53a7ce4e1cc14fc90ea26424d1094de764f1',
 'd900c1b3b94914301dd543a88eab4b333b377b68',
 '995be5c48a1ad391b4caeeef4adf00909e91a984',
 'c76d2e86ec3018e31ad1c1b2be98fc40cca42a83',
 'a8bde070700f1c17228b73b8bcb120e7dc0d8313',
 'a49fdca3c1bc634a1c1911f72517ffffab70e260',
 '5ebca47cf6e9c4394f5bfe3ec27ad2ba3b82c112',
 'cf702bd1f0bf283f5cda7d20dce9fb9fd76c9a39',
 'db1c5f161b0ba423940ac1fd921d7a51be1c8d3f',
 '37faaa096edbccd74105bec5fb6252a3044b89e1',
 '3b9032821f870fb2a2609786d99baa0f1b1a0980',
 '7ddf8b0369296cba31b67c8a90769713c80d4510',
 '1923f564f7b5de224a7a4b8c82fcdcef0af796fd',
 'a48e73953efc997508b5e5bdc2788c8ad125fce2',
 '9744d5a849cbecc17f3e81bb19a3bbb72e9167a3',
 '09e8e60993555ba3036af4577b9fffcff53cf3f5',
 'c0bb70209db17ecd55a04ad5aa735c9d8d5144b5',
 '324b19d9397475121eb6e9a76661434feb1a628f',
 '3aee17c3d68889d04b6ac4d7829e4cfae6b70602',
 '75e4d8659a9f1990bb800fbce64ad0c47572af0c',
 '0bdbc30831d80b70a02d55502b6985389920bcc8',
 '20937920d83da6910cc02071f5316ad61baf0fa3',
 '03bc42aa0d8ed5f630d0a8acba75b34c0e68f9f0',
 '898e041cc1ba18863516588ac016e2d626b003d0',
 '26d9e1f0b1ecde26427f53ec1a99837ffb2f6af6',
 '4375331888d664f97abcc176691f28ddb84539d4',
 '8a45359a7c7f962ee7b8e902903e0333a0441a1e',
 '8d073ab0667ba734dc4bef2273b35f530a730144')
LOCAL_PATCHES = ()
ORIGINAL_FILES = {'lib/entities.h': 'ed3546fec0e33f14a99c95753357becfaec7c577965dc442d1cefd437acc5e92',
 'lib/expat.h': '8dfdb5b7d0392391e74cd9cdb74455fcbebfdcfa75c5d7c6ac59fb5855af31fe',
 'lib/hash_table.h': 'ad93851f86df1f4e8f85488dbac53cab3539e59d701ad747c7beea354d69e0dc',
 'lib/internal.h': '959b292f428b4ba899a620ae9c214e5a731396982aa445a997705bd8a420a6c8',
 'lib/random_dev_urandom.c': '4d2a204c94285b0c459397619acfca5a8f5d690fbd8f419ac45879074e6afebd',
 'lib/xcs.c': 'ab9228cf9662af965bd2222cae6797c6379ab0408501965294c00ca828f6bcb8',
 'lib/xmlparse.c': '9fb20afd85f627248e637f150f5f1031bdaaed2ec3b96fd1c99d56a02fda74d9',
 'lib/xmltok.c': '14cc3ff861c70528c7807a1fccf794c7e0c5c00185462e5066092e61e3e1d23c',
 'lib/xmltok_impl.c': '2e0e61c0125f165c98b310888c642e36b49068a33b93662e5989a07094cb20bc',
 'tests/acc_tests.c': '15452296497c3a241852eea8c03657d8a15a2c78447743951764528658669817',
 'tests/alloc_tests.c': '5772f1a59c60c16ed53982ebbf169a06b6081ca13fd6b87137c75f0eb73261fa',
 'tests/basic_tests.c': '2497fc66434dd9c6824689ec7dfdbd51ff3d819b24fc498cf837b668d86e4ab0',
 'tests/misc_tests.c': '46f513837611c15cd97b8998abdc1c7b90f1faea0a8533f384b23c0109cf8ee7'}
PATCHED_FILES = {'lib/entities.h': 'a932c25aeec55bb2d3a0e714739d89380c0c0f2b3452063466ad51441d89c4e1',
 'lib/expat.h': '66fc947b88ffdc38850e1022b049244b53c3b19a06d65190555e89c2dfba39ec',
 'lib/hash_table.h': 'dd3feb4a58be1ec2ec619e7c2bd297d1b7990b43a29d49ec27e1df3f3121bcdb',
 'lib/internal.h': '90a8dc2dc25711f9470cfabb001869875b86118e74e138d10b437967fdb93606',
 'lib/random_dev_urandom.c': '09c5165725280b1e286527701a16406e493855406f41e957b201c5c906564500',
 'lib/xcs.c': 'ab9228cf9662af965bd2222cae6797c6379ab0408501965294c00ca828f6bcb8',
 'lib/xmlparse.c': 'f7f37f7912827352d6706063c0fe5b8c78a22cb138c5c6634663fa6ff2326249',
 'lib/xmltok.c': '2584b098d400d6a6ae14385069f89ae37de26205b77f4a8514b1d4aa094c54b3',
 'lib/xmltok_impl.c': 'c52f54f690412d672a39f8c768b49732336cf95e7f674d7453306a494aabefc5',
 'tests/acc_tests.c': '15452296497c3a241852eea8c03657d8a15a2c78447743951764528658669817',
 'tests/alloc_tests.c': '5772f1a59c60c16ed53982ebbf169a06b6081ca13fd6b87137c75f0eb73261fa',
 'tests/basic_tests.c': '7625b471d0b52f874052157c85d1f808a28445d2c466f1478dce2bfbf4f51d6f',
 'tests/misc_tests.c': '2e81a4f6171eacbdddaed8013adde2a08bdfe246fe6b081a3949f5f61f74eed2'}

TARGETS = {'amd64': 'x86_64-alpine-linux-musl', 'arm64': 'aarch64-alpine-linux-musl'}
# Commit timestamp of the reviewed R_2_11_0 release.
SOURCE_DATE_EPOCH = '1795444433'
CONFIGURE_OPTIONS = ('--prefix=/usr', '--mandir=/usr/share/man', '--enable-static')
ENVIRONMENT = {
    'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
    'CC': '/usr/bin/gcc',
    'CXX': '/usr/bin/g++',
    'CFLAGS': ('-Os -fstack-clash-protection -Wformat -Werror=format-security '
               '-fstack-protector-strong -ffile-prefix-map=/opt/keep-expat-build=.'),
    'CPPFLAGS': '-D_FORTIFY_SOURCE=2 -I/opt/keep-expat-build/fortify/include',
    'LDFLAGS': ('-Wl,--as-needed,-O1,--sort-common,--build-id=sha1 '
                '-Wl,-z,pack-relative-relocs,-z,relro,-z,now,-z,noexecstack'),
    'SOURCE_DATE_EPOCH': SOURCE_DATE_EPOCH, 'LC_ALL': 'C', 'TZ': 'UTC',
    'SHELL': '/bin/sh', 'CONFIG_SHELL': '/bin/sh',
}
ARCHITECTURE_CFLAGS = {'amd64': '-fno-plt', 'arm64': ''}
REQUIRED_BUILD_TOOLS = (
    'gcc', 'g++', 'make', 'bash', 'ar', 'ranlib', 'as', 'ld', 'nm', 'strip', 'objdump',
    'sh', 'env', 'awk', 'sed', 'grep', 'sort', 'uniq', 'tr', 'head', 'tail', 'cut', 'expr',
    'basename', 'dirname', 'cat', 'cp', 'mv', 'rm', 'mkdir', 'rmdir', 'ln', 'chmod',
    'touch', 'uname', 'sleep', 'xargs', 'wc', 'install', 'find',
)
EXPECTED_HARDENING = {'gnu_stack_non_executable': True, 'relro': True,
                      'bind_now': True, 'stack_protector': True, 'fortify_source': 2}
# Signed Alpine 2.11.0-r0 keeps all 83 prior XML exports and adds
# XML_GetBuffer64, XML_Parse64 and XML_ParseBuffer64 on both architectures.
EXPECTED_ABI = {
    'exports_sha256': '63528c2ee675266021b0d4c1a49d631ddfa8f2b276e4c20fb4304512cc573e06',
    'export_count': 86,
    'features': {'sizeof(XML_Char)': 1, 'sizeof(XML_LChar)': 1,
                 'XML_DTD': 0, 'XML_CONTEXT_BYTES': 1024, 'XML_NS': 0,
                 'XML_BLAP_MAX_AMP': 100, 'XML_BLAP_ACT_THRES': 8388608,
                 'XML_GE': 0, 'XML_AT_MAX_AMP': 100, 'XML_AT_ACT_THRES': 67108864},
}
LIMIT = 16 * 1024 * 1024
DOWNLOAD_LIMIT = 64 * 1024 * 1024
SHA256 = re.compile(r'[a-f0-9]{64}')


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()


def digest(body):
    return hashlib.sha256(body).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked(body, expected, label):
    require(digest(body) == expected, label + ' checksum mismatch')
    return body


def regular_bytes(path, label, limit=LIMIT):
    path = Path(path)
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= limit,
            label + ' must be a bounded regular file')
    body = path.read_bytes()
    require(len(body) <= limit, label + ' exceeds size limit')
    return body


def download(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        body = response.read(DOWNLOAD_LIMIT + 1)
    require(len(body) <= DOWNLOAD_LIMIT, 'Expat build input exceeds size limit')
    return body


def immutable_spec():
    """Source facts remain compiled into the checker, including runtime use."""
    return {
        'schema': 'keep-expat-build-v1', 'identity': BUILD_IDENTITY,
        'upstream_release': dict(UPSTREAM_RELEASE),
        'upstream_version': UPSTREAM_VERSION, 'vendor_package_version': '2.11.0-r0',
        'source': {'url': SOURCE_URL, 'sha256': SOURCE_SHA256, 'sha512': SOURCE_SHA512,
                   'directory': SOURCE_DIRECTORY, 'copying_sha256': COPYING_SHA256},
        'vendor_recipe': {'url': RECIPE_URL, 'sha256': RECIPE_SHA256},
        'patch_manifest': {'path': PATCH_PATH, 'sha256': PATCH_SHA256},
        'commits': list(COMMITS), 'local_patches': list(LOCAL_PATCHES),
        'original_files': dict(ORIGINAL_FILES),
        'patched_files': dict(PATCHED_FILES), 'build_script': BUILD_SCRIPT,
        'fortify_headers': fortify.reviewed_spec(),
        'fortify_helper': {'path': FORTIFY_HELPER, 'sha256': FORTIFY_HELPER_SHA256},
        'cpp_packages': cpp.reviewed_spec(),
        'cpp_helper': {'path': CPP_HELPER, 'sha256': CPP_HELPER_SHA256},
        'build_tools': build_tools.reviewed_spec(),
        'build_tools_helper': {'path': BUILD_TOOLS_HELPER, 'sha256': BUILD_TOOLS_HELPER_SHA256},
        'build': {'image': BUILD_IMAGE, 'directory': str(WORK),
                  'compiler': '/usr/bin/gcc', 'compiler_targets': dict(TARGETS),
                  'environment': dict(ENVIRONMENT), 'configure_options': list(CONFIGURE_OPTIONS),
                  'architecture_cflags': dict(ARCHITECTURE_CFLAGS),
                  'required_tools': list(REQUIRED_BUILD_TOOLS),
                  'commands': [['make', '-j2'], ['make', 'check']]},
        'library': {'path': '/usr/lib/' + LIBRARY, 'soname': 'libexpat.so.1'},
        'required_hardening': dict(EXPECTED_HARDENING),
        'required_abi': {**EXPECTED_ABI, 'features': dict(EXPECTED_ABI['features'])},
    }


def reviewed_spec(root=None, *, lock_path=None):
    """Read the reviewed lock; nullable output pins never qualify a build."""
    require(lock_path is None or root is None or Path(root) == ROOT,
            'Specify either an Expat root or an explicit lock path')
    path = Path(lock_path) if lock_path is not None else Path(root or ROOT) / 'docs/expat-build.json'
    body = regular_bytes(path, 'Expat build lock')
    spec = json.loads(body)
    require(isinstance(spec, dict), 'Invalid Expat build lock')
    remaining = dict(spec)
    for name in ('expected_library_sha256', 'compiler_sha256'):
        values = remaining.pop(name, None)
        require(isinstance(values, dict) and set(values) == set(TARGETS),
                'Expat build lock requires both native ' + name + ' records')
        require(all(value is None or isinstance(value, str) and SHA256.fullmatch(value)
                    for value in values.values()), 'Invalid Expat ' + name)
    script_hash = remaining.pop('build_script_sha256', None)
    require(isinstance(script_hash, str) and SHA256.fullmatch(script_hash),
            'Missing reviewed Expat build script hash')
    require(remaining == immutable_spec(), 'Expat build lock differs from reviewed source or recipe facts')
    require(body == json_bytes(spec), 'Expat build lock must use canonical JSON bytes')
    checked(regular_bytes(Path(__file__), 'Expat build script'), script_hash, 'Expat build script')
    checked(regular_bytes(Path(fortify.__file__), 'Fortify source helper'),
            FORTIFY_HELPER_SHA256, 'Fortify source helper')
    checked(regular_bytes(Path(cpp.__file__), 'C++ package helper'),
            CPP_HELPER_SHA256, 'C++ package helper')
    checked(regular_bytes(Path(build_tools.__file__), 'Expat build-tool helper'),
            BUILD_TOOLS_HELPER_SHA256, 'Expat build-tool helper')
    return spec


def require_output_pins(spec):
    for field in ('expected_library_sha256', 'compiler_sha256'):
        require(all(isinstance(value, str) and SHA256.fullmatch(value)
                    for value in spec[field].values()),
                'Expat ' + field + ' must be reviewed for both architectures; preparation is not qualified')


def source_replay_record():
    return {'schema': 'keep-expat-source-replay-v4', 'identity': BUILD_IDENTITY,
            'upstream_release': dict(UPSTREAM_RELEASE),
            'source_sha256': SOURCE_SHA256, 'vendor_recipe_sha256': RECIPE_SHA256,
            'patch_manifest_sha256': PATCH_SHA256, 'commits': list(COMMITS),
            'local_patches': list(LOCAL_PATCHES),
            'original_files': dict(ORIGINAL_FILES), 'patched_files': dict(PATCHED_FILES),
            'fortify_headers': fortify.reviewed_spec(), 'cpp_packages': cpp.reviewed_spec(),
            'build_tools': build_tools.reviewed_spec()}


def source_download_records():
    """Actual original downloads retained below the common Expat replay root."""
    return [
        {'path': SOURCE_DIRECTORY + '.tar.xz', 'url': SOURCE_URL, 'sha256': SOURCE_SHA256, 'role': 'upstream-source'},
        {'path': 'APKBUILD', 'url': RECIPE_URL, 'sha256': RECIPE_SHA256, 'role': 'matching-apk-build-script'},
        *[{**record, 'path': 'fortify/' + record['path']} for record in fortify.source_download_records()],
        *[{**record, 'path': 'cpp/' + record['path']} for record in cpp.source_download_records()],
        *[{**record, 'path': 'build-tools/' + record['path']} for record in build_tools.source_download_records()],
    ]


def _manifest(spec, arch, library_hash, compiler_hash, *, qualified):
    require(arch in TARGETS, 'Unsupported native Expat architecture')
    return {
        'schema': 'keep-expat-patched-security-v1', 'architecture': arch,
        'qualified': qualified, 'purpose': 'reviewed-build' if qualified else 'preparation-only',
        'identity': BUILD_IDENTITY, 'upstream_version': UPSTREAM_VERSION,
        'vendor_package_version': '2.11.0-r0',
        'vendor_apk_signature_applies_to_replacement': False,
        'build_lock_sha256': digest(json_bytes(spec)),
        'build_script_sha256': spec['build_script_sha256'],
        'build_image': BUILD_IMAGE, 'source_sha256': SOURCE_SHA256,
        'patch_manifest_sha256': PATCH_SHA256, 'patched_files': dict(PATCHED_FILES),
        'source_replay_sha256': digest(json_bytes(source_replay_record())),
        'fortify_source_manifest_sha256': digest(fortify.source_lock_bytes()),
        'cpp_source_manifest_sha256': digest(cpp.source_lock_bytes()),
        'cpp_installation_manifest_sha256': digest(cpp.json_bytes(cpp.installation_manifest(arch))),
        'build_tools_source_manifest_sha256': digest(build_tools.source_lock_bytes()),
        'build_tools_installation_manifest_sha256': digest(json_bytes(build_tools.installation_manifest(arch))),
        'compiler': {'path': '/usr/bin/gcc', 'target': TARGETS[arch], 'sha256': compiler_hash},
        'library': {**spec['library'], 'sha256': library_hash},
        'hardening': dict(EXPECTED_HARDENING),
        'abi': {**EXPECTED_ABI, 'features': dict(EXPECTED_ABI['features'])},
    }


def expected_manifest(arch, root=ROOT, *, lock_path=None):
    spec = reviewed_spec(root, lock_path=lock_path)
    require_output_pins(spec)
    require(arch in TARGETS, 'Unsupported native Expat architecture')
    return _manifest(spec, arch, spec['expected_library_sha256'][arch],
                     spec['compiler_sha256'][arch], qualified=True)


def verify_build_manifest(manifest, arch, root=ROOT, *, lock_path=None):
    require(isinstance(manifest, dict) and manifest.get('qualified') is True
            and manifest.get('purpose') == 'reviewed-build',
            'Expat preparation or unqualified manifest cannot qualify a runtime')
    require(manifest == expected_manifest(arch, root, lock_path=lock_path),
            'Expat replacement manifest differs from reviewed build/source/library identities')
    return manifest


def empty_directory(path):
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts, 'Expat output must be an absolute path')
    require(not any(part.is_symlink() for part in (path, *path.parents)),
            'Expat output path must not contain symlinks')
    require(not path.exists() or path.is_dir() and not any(path.iterdir()),
            'Expat output directory must be empty')
    path.mkdir(parents=True, exist_ok=True)
    return path


def source_members(body):
    """Return only regular bounded members below the exact release directory."""
    files, total, seen = {}, 0, set()
    with tarfile.open(fileobj=io.BytesIO(body), mode='r:xz') as archive:
        for number, member in enumerate(archive, 1):
            path = PurePosixPath(member.name)
            require(member.name and not path.is_absolute() and '..' not in path.parts
                    and '\\' not in member.name and '\x00' not in member.name
                    and path.parts[0] == SOURCE_DIRECTORY,
                    'Unsafe Expat source archive path')
            name = path.as_posix()
            require(name not in seen, 'Duplicate Expat source archive path')
            seen.add(name)
            total += member.size
            require(number <= 10000 and 0 <= member.size <= LIMIT and total <= 64 * 1024 * 1024,
                    'Expat source archive exceeds inventory limit')
            require(member.isfile() or member.isdir(), 'Unsupported Expat source archive member')
            require(not member.mode & 0o7000, 'Unsafe Expat source file mode')
            if member.isfile():
                require(len(path.parts) >= 2, 'Invalid Expat source file path')
                relative = '/'.join(path.parts[1:])
                files[relative] = (archive.extractfile(member).read(), member.mode & 0o777)
    require(files, 'Empty Expat source archive')
    return files


def apply_source_patches(files, manifest):
    require(isinstance(manifest, dict) and manifest.get('schema') == 'keep-expat-patches-v1'
            and manifest.get('upstream_version') == UPSTREAM_VERSION
            and manifest.get('upstream_release') == UPSTREAM_RELEASE
            and manifest.get('patched_files') == PATCHED_FILES,
            'Invalid Expat patch manifest')
    require([row['commit'] for row in manifest.get('patches', [])] == list(COMMITS),
            'Expat upstream patch sequence differs')
    local = manifest.get('local_patches', [])
    require([row.get('source_id') for row in local] == list(LOCAL_PATCHES)
            and all(row.get('source_kind') == 'keep-local' and row.get('commit') is None
                    for row in local), 'Expat local patch provenance differs')
    result = dict(files)
    for path, expected in ORIGINAL_FILES.items():
        require(path in result, 'Missing original Expat source file')
        checked(result[path][0], expected, 'Original Expat source ' + path)
    for patch in [*manifest['patches'], *local]:
        for file in patch['files']:
            path = file['path']
            require(path in PATCHED_FILES, 'Unreviewed Expat patch target')
            body, mode = result[path]
            checked(body, file['before_sha256'], 'Expat patch input ' + path)
            for hunk in file['hunks']:
                before, after = hunk['before'].encode(), hunk['after'].encode()
                require(before and body.count(before) == 1,
                        'Expat security patch context mismatch: ' + path)
                body = body.replace(before, after, 1)
            checked(body, file['after_sha256'], 'Expat patch output ' + path)
            result[path] = (body, mode)
    for path, expected in PATCHED_FILES.items():
        checked(result[path][0], expected, 'Complete patched Expat source ' + path)
    return result


def replay_sources(output, *, root=ROOT, lock_path=None, fetch=download):
    """Recreate full matching sources offline when fetch supplies retained bytes.

    This step does not compile or qualify a runtime and accepts an unpinned lock
    solely to prepare the exact same source inputs for initial native builds.
    """
    spec = reviewed_spec(root, lock_path=lock_path)
    patch_body = checked(regular_bytes(Path(root) / PATCH_PATH, 'Expat patch manifest'),
                         PATCH_SHA256, 'Expat patch manifest')
    archive = checked(fetch(SOURCE_URL), SOURCE_SHA256, 'Expat release source')
    require(hashlib.sha512(archive).hexdigest() == SOURCE_SHA512,
            'Expat release source SHA-512 mismatch')
    recipe = checked(fetch(RECIPE_URL), RECIPE_SHA256, 'Original Expat APKBUILD')
    files = apply_source_patches(source_members(archive), json.loads(patch_body))
    checked(files['COPYING'][0], COPYING_SHA256, 'Expat full COPYING notice')
    destination = empty_directory(output)
    source = destination / SOURCE_DIRECTORY
    source.mkdir()
    for name, (body, mode) in sorted(files.items()):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        path.chmod(mode)
        os.utime(path, (int(SOURCE_DATE_EPOCH), int(SOURCE_DATE_EPOCH)))
    retained = {
        SOURCE_DIRECTORY + '.tar.xz': archive, 'expat_security_patches.json': patch_body,
        'APKBUILD': recipe, 'build_patched_expat.py': regular_bytes(Path(__file__), 'Expat build script'),
        'fortify_header_sources.py': regular_bytes(Path(fortify.__file__), 'Fortify source helper'),
        'dhi_cpp_packages.py': regular_bytes(Path(cpp.__file__), 'C++ package helper'),
        'expat_build_tools.py': regular_bytes(Path(build_tools.__file__), 'Expat build-tool helper'),
        'expat-build.json': json_bytes(spec), 'SOURCE_REPLAY.json': json_bytes(source_replay_record()),
    }
    for name, body in retained.items():
        (destination / name).write_bytes(body)
    fortify.prepare(destination / 'fortify', fetch=fetch)
    cpp.prepare(destination / 'cpp', fetch=fetch)
    build_tools.prepare(destination / 'build-tools', fetch=fetch)
    return source_replay_record()


def native_architecture():
    require(platform.system() == 'Linux', 'Expat build requires native Linux')
    arch = {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(platform.machine())
    require(arch in TARGETS, 'Unsupported native Expat build architecture')
    return arch


def build_environment(arch):
    require(arch in TARGETS, 'Unsupported native Expat architecture')
    environment = dict(ENVIRONMENT)
    if ARCHITECTURE_CFLAGS[arch]:
        environment['CFLAGS'] += ' ' + ARCHITECTURE_CFLAGS[arch]
    return environment


def required_build_tools(environment):
    """Fail before configure if the complete upstream build/test tools are absent."""
    tools, fingerprints = {}, {}
    for name in REQUIRED_BUILD_TOOLS:
        path = shutil.which(name, path=environment['PATH'])
        row = {'path': path, 'sha256': None}
        if path is not None:
            resolved = Path(path).resolve(strict=True)
            if resolved not in fingerprints:
                fingerprints[resolved] = digest(regular_bytes(resolved, 'Expat build tool ' + name,
                                                              128 * 1024 * 1024))
            row['sha256'] = fingerprints[resolved]
        tools[name] = row
    missing = [name for name, row in tools.items() if row['path'] is None]
    require(not missing, 'Missing required upstream Expat build/test tools: '
            + ', '.join(missing) + '; ' + json.dumps(tools, sort_keys=True))
    return tools


def build_failure_diagnostics(source, command, error, environment):
    """Capture bounded fixed-path configure/test evidence without inherited env."""
    diagnostics = {'schema': 'keep-expat-build-failure-v1', 'command': list(command),
                   'error': type(error).__name__, 'returncode': getattr(error, 'returncode', None),
                   'tools': {name: shutil.which(name, path=environment['PATH'])
                             for name in REQUIRED_BUILD_TOOLS}, 'logs': {}}
    for name in ('config.log', 'tests/test-suite.log'):
        path = Path(source) / name
        if path.is_symlink() or not path.is_file():
            continue
        info = path.stat()
        row = {'bytes': info.st_size}
        if info.st_size <= 4 * 1024 * 1024:
            body = regular_bytes(path, 'Expat failure log', 4 * 1024 * 1024)
            row['sha256'] = digest(body)
            lines = body.decode('utf-8', errors='replace').splitlines()
            selected = set(range(max(0, len(lines) - 32), len(lines)))
            for number, line in enumerate(lines):
                if any(marker in line.lower() for marker in
                       ('not found', 'no such file', 'am--depfiles', 'bootstrapping', 'error:',
                        'make sets', 'make supports', 'dependency style')):
                    selected.update(range(max(0, number - 2), min(len(lines), number + 4)))
            excerpt = '\n'.join(str(number + 1) + ': ' + lines[number] for number in sorted(selected))
            row['excerpt'] = excerpt[-16000:]
        else:
            row['excerpt'] = 'Log exceeds the bounded diagnostic read limit; retained in build workspace.'
        diagnostics['logs'][name] = row
    return diagnostics


def run_build_command(command, source, environment, destination):
    try:
        subprocess.run(command, cwd=source, env=environment, check=True, timeout=1800)
    except (OSError, subprocess.SubprocessError) as error:
        diagnostics = build_failure_diagnostics(source, command, error, environment)
        (Path(destination) / 'BUILD_FAILURE.json').write_bytes(json_bytes(diagnostics))
        print('Expat build failure diagnostics: ' + json.dumps(diagnostics, sort_keys=True), flush=True)
        raise


def compiler_identity(arch):
    environment = build_environment(arch)
    compiler = Path('/usr/bin/gcc').resolve(strict=True)
    compiler_hash = digest(regular_bytes(compiler, 'Native Expat compiler', 128 * 1024 * 1024))
    target = subprocess.check_output(['/usr/bin/gcc', '-dumpmachine'], env=environment,
                                     timeout=30).decode().strip()
    require(target == TARGETS[arch], 'Expat compiler target differs from native reviewed target')
    version = subprocess.check_output(['/usr/bin/gcc', '--version'], env=environment,
                                      timeout=30).decode()
    return compiler_hash, version


def compiler_diagnostics(macros, arch):
    """Bounded non-secret evidence for a failed native compiler precondition."""
    names = ('_FORTIFY_SOURCE', '_FORTIFY_STRING_H', '_FORTIFY_HEADERS_H',
             '__SSP_STRONG__', '__SSP__', '__OPTIMIZE__', '__GNUC__', '__GNUC_MINOR__')
    headers = {}
    for name in ('/usr/include/string.h', '/usr/include/fortify/string.h',
                 '/usr/include/fortify/fortify-headers.h',
                 str(WORK / 'fortify/include/string.h'), str(WORK / 'fortify/include/fortify-headers.h')):
        path = Path(name)
        item = {'exists': path.exists(), 'is_symlink': path.is_symlink()}
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 512 * 1024:
            item['sha256'] = digest(regular_bytes(path, 'Compiler diagnostic header', 512 * 1024))
        headers[name] = item
    environment = build_environment(arch)
    return {'schema': 'keep-expat-compiler-diagnostics-v1', 'architecture': arch,
            'macros': {name: macros.get(name) for name in names}, 'headers': headers,
            'cflags': environment['CFLAGS'], 'cppflags': environment['CPPFLAGS']}


def compiler_hardening(arch):
    """Check effective SSP and fortify headers, rather than only spelling flags."""
    environment = build_environment(arch)
    command = ['/usr/bin/gcc', *shlex.split(environment['CFLAGS']),
               *shlex.split(environment['CPPFLAGS']), '-dM', '-E', '-x', 'c', '-']
    output = subprocess.check_output(command, input=b'#include <string.h>\n',
                                     env=environment, timeout=30).decode()
    macros = dict(re.findall(r'^#define (\w+)(?: ([^\n]*))?$', output, re.M))
    if not (macros.get('_FORTIFY_SOURCE') == '2' and '_FORTIFY_STRING_H' in macros
            and '__SSP_STRONG__' in macros):
        raise ValueError('Expat effective compiler stack protection or fortify headers are missing; '
                         + json.dumps(compiler_diagnostics(macros, arch), sort_keys=True))
    return {'fortify_source': 2, 'fortify_headers_active': True, 'stack_protector_strong': True}


def check_library(body, arch):
    require(len(body) >= 64 and body[:6] == b'\x7fELF\x02\x01',
            'Expat replacement must be a 64-bit little-endian ELF library')
    require(int.from_bytes(body[16:18], 'little') == 3
            and int.from_bytes(body[18:20], 'little') == {'amd64': 62, 'arm64': 183}[arch],
            'Expat replacement ELF architecture or type differs')


def elf_protections(body, arch):
    """Inspect final ELF bytes without relying on readelf in a shell-free image."""
    check_library(body, arch)

    def bounded(offset, size):
        require(0 <= offset <= len(body) and 0 <= size <= len(body) - offset,
                'Invalid Expat ELF table bounds')
        return body[offset:offset + size]

    def string(table, offset):
        require(0 <= offset < len(table), 'Invalid Expat ELF string offset')
        end = table.find(b'\0', offset)
        require(end >= offset, 'Unterminated Expat ELF string')
        return table[offset:end].decode('ascii')

    header = struct.unpack('<16sHHIQQQIHHHHHH', bounded(0, 64))
    phoff, shoff, phsize, phcount, shsize, shcount = (
        header[5], header[6], header[9], header[10], header[11], header[12])
    require(phsize == 56 and shsize == 64 and 0 < phcount <= 128 and 0 < shcount <= 1024,
            'Invalid Expat ELF header table dimensions')
    programs = [struct.unpack('<IIQQQQQQ', bounded(phoff + number * phsize, phsize))
                for number in range(phcount)]
    stacks = [row for row in programs if row[0] == 0x6474e551]
    require(len(stacks) == 1 and stacks[0][1] == 6,
            'Expat GNU_STACK must explicitly be readable/writable and non-executable')
    relro = [row for row in programs if row[0] == 0x6474e552]
    require(len(relro) == 1 and relro[0][6] > 0, 'Expat ELF requires GNU_RELRO protection')
    dynamic = [row for row in programs if row[0] == 2]
    require(len(dynamic) == 1 and dynamic[0][5] % 16 == 0,
            'Invalid Expat ELF dynamic table')
    entries = struct.iter_unpack('<qQ', bounded(dynamic[0][2], dynamic[0][5]))
    tags = {}
    ended = False
    for tag, value in entries:
        if tag == 0:
            ended = True
            break
        tags.setdefault(tag, []).append(value)
    require(ended, 'Unterminated Expat ELF dynamic table')
    require(24 in tags or any(value & 8 for value in tags.get(30, []))
            or any(value & 1 for value in tags.get(0x6ffffffb, [])),
            'Expat ELF requires immediate binding (NOW)')
    require(len(tags.get(5, [])) == len(tags.get(10, [])) == len(tags.get(14, [])) == 1,
            'Expat ELF requires one string table and SONAME')
    address, size = tags[5][0], tags[10][0]
    loads = [row for row in programs if row[0] == 1 and row[3] <= address
             and address + size <= row[3] + row[5]]
    require(len(loads) == 1, 'Expat ELF string table is outside its file-backed load segment')
    strings = bounded(loads[0][2] + address - loads[0][3], size)
    require(string(strings, tags[14][0]) == 'libexpat.so.1',
            'Built Expat SONAME differs from the vendor ABI')
    require([string(strings, value) for value in tags.get(1, [])]
            == ['libc.musl-' + {'amd64': 'x86_64', 'arm64': 'aarch64'}[arch] + '.so.1'],
            'Expat replacement has unreviewed dynamic dependencies')
    sections = [struct.unpack('<IIQQQQIIQQ', bounded(shoff + number * shsize, shsize))
                for number in range(shcount)]
    symbols = [row for row in sections if row[1] == 11]
    require(len(symbols) == 1 and symbols[0][9] == 24 and symbols[0][5] % 24 == 0,
            'Invalid Expat ELF dynamic symbol table')
    symbol_section = symbols[0]
    require(symbol_section[6] < len(sections), 'Invalid Expat ELF symbol string-table link')
    symbol_strings = sections[symbol_section[6]]
    require(symbol_strings[1] == 3, 'Expat ELF symbols require a string table')
    symbol_names = bounded(symbol_strings[4], symbol_strings[5])
    exports, stack_protected = [], False
    for name, info, other, index, _, _ in struct.iter_unpack(
            '<IBBHQQ', bounded(symbol_section[4], symbol_section[5])):
        symbol = string(symbol_names, name)
        if index == 0 and symbol == '__stack_chk_fail':
            stack_protected = True
        if index != 0 and info >> 4 in (1, 2) and info & 15 in (2, 10) and other & 3 == 0:
            if symbol.startswith('XML_'):
                exports.append(symbol)
    require(stack_protected, 'Expat ELF has no stack-protector failure binding')
    exports.sort()
    export_hash = digest(('\n'.join(exports) + '\n').encode())
    require(len(exports) == EXPECTED_ABI['export_count']
            and export_hash == EXPECTED_ABI['exports_sha256'],
            'Expat exported API differs from the reviewed vendor-compatible ABI')
    return {'hardening': {key: value for key, value in EXPECTED_HARDENING.items()
                          if key != 'fortify_source'},
            'exports_sha256': export_hash, 'export_count': len(exports)}


def runtime_features(library):
    """The build uses this exact file; final delivery checks normal loading."""
    class Feature(ctypes.Structure):
        _fields_ = [('feature', ctypes.c_int), ('name', ctypes.c_char_p), ('value', ctypes.c_long)]

    loaded = ctypes.CDLL(str(library))
    loaded.XML_GetFeatureList.argtypes = []
    loaded.XML_GetFeatureList.restype = ctypes.POINTER(Feature)
    table = loaded.XML_GetFeatureList()
    require(bool(table), 'Expat feature list is missing')
    features = {}
    for number in range(64):
        item = table[number]
        if item.feature == 0:
            break
        require(item.name is not None, 'Expat feature name is missing')
        name = item.name.decode('ascii')
        require(name not in features, 'Duplicate Expat feature')
        features[name] = item.value
    else:
        raise ValueError('Expat feature list is not bounded')
    require(features == EXPECTED_ABI['features'], 'Expat default build features differ from the vendor ABI')
    return features


def build(output, preparation=False, *, architecture=None, root=ROOT, fetch=download):
    require(type(preparation) is bool, 'Expat preparation must be explicit')
    spec = reviewed_spec(root)
    if not preparation:
        require_output_pins(spec)
    arch = native_architecture()
    require(architecture is None or architecture == arch, 'Expat cross-compilation is not qualified')
    require(os.environ.get('KEEP_EXPAT_BUILD_IMAGE') == BUILD_IMAGE,
            'Expat build image declaration differs from reviewed DHI development image')
    compiler_hash, compiler_version = compiler_identity(arch)
    expected_compiler = spec['compiler_sha256'][arch]
    require(expected_compiler is None or compiler_hash == expected_compiler,
            'Expat native compiler differs from reviewed compiler hash')
    cpp_proof = cpp.verify_installed(arch)
    require(regular_bytes(cpp.PREPARED_ROOT / 'CPP_BUILD_SECURITY.json', 'Installed C++ build receipt')
            == cpp.json_bytes(cpp_proof), 'Expat C++ build receipt differs')
    tools_proof = build_tools.verify_installed(arch)
    require(regular_bytes(build_tools.PREPARED_ROOT / 'BUILD_TOOLS_SECURITY.json', 'Installed build-tool receipt')
            == json_bytes(tools_proof), 'Expat build-tool receipt differs')
    destination = empty_directory(output)
    require(destination != WORK and not destination.is_relative_to(WORK)
            and not WORK.is_relative_to(destination), 'Expat output overlaps its fixed build workspace')
    replay_sources(WORK, root=root, fetch=fetch)
    fortify.verify_prepared_headers(WORK / 'fortify/include')
    effective_hardening = compiler_hardening(arch)
    source = WORK / SOURCE_DIRECTORY
    environment = build_environment(arch)
    tools = required_build_tools(environment)
    configure = ['./configure', '--build=' + TARGETS[arch], '--host=' + TARGETS[arch],
                 *CONFIGURE_OPTIONS]
    for command in (configure, ['make', '-j2'], ['make', 'check']):
        run_build_command(command, source, environment, destination)
    built = source / 'lib' / '.libs' / LIBRARY
    library = regular_bytes(built, 'Built Expat replacement')
    protections = elf_protections(library, arch)
    features = runtime_features(built)
    fortify.verify_prepared_headers(WORK / 'fortify/include')
    require(cpp.verify_installed(arch) == cpp_proof, 'Expat C++ build inputs changed during compilation')
    require(build_tools.verify_installed(arch) == tools_proof, 'Expat build tools changed during compilation')
    library_hash = digest(library)
    expected_library = spec['expected_library_sha256'][arch]
    require(expected_library is None or library_hash == expected_library,
            'Built Expat library differs from reviewed native output hash')
    manifest = _manifest(spec, arch, library_hash, compiler_hash, qualified=not preparation)
    if not preparation:
        verify_build_manifest(manifest, arch, root)
    (destination / LIBRARY).write_bytes(library)
    (destination / LIBRARY).chmod(0o755)
    (destination / 'COPYING').write_bytes(regular_bytes(source / 'COPYING', 'Expat COPYING'))
    for name in (SOURCE_DIRECTORY + '.tar.xz', 'expat_security_patches.json', 'APKBUILD',
                 'build_patched_expat.py', 'fortify_header_sources.py',
                 'dhi_cpp_packages.py',
                 'expat_build_tools.py',
                 'expat-build.json', 'SOURCE_REPLAY.json'):
        shutil.copyfile(WORK / name, destination / name)
    shutil.copytree(WORK / 'fortify', destination / 'fortify')
    shutil.copytree(WORK / 'cpp', destination / 'cpp')
    shutil.copytree(WORK / 'build-tools', destination / 'build-tools')
    (destination / 'CPP_BUILD_SECURITY.json').write_bytes(cpp.json_bytes(cpp_proof))
    (destination / 'BUILD_TOOLS_SECURITY.json').write_bytes(json_bytes(tools_proof))
    (destination / 'BUILD_ENVIRONMENT.json').write_bytes(json_bytes({
        'compiler_version': compiler_version, 'compiler_sha256': compiler_hash,
        'configure': configure, 'environment': environment,
        'required_build_tools': tools,
        'effective_compiler_hardening': effective_hardening,
        'elf_verification': protections, 'runtime_features': features,
        'build_image_declaration': BUILD_IMAGE,
        'image_identity_requires_external_provenance_verification': True,
        'upstream_make_check_passed': True,
        'cpp_build_inputs': cpp_proof,
        'build_tool_inputs': tools_proof,
    }))
    # Write the accepted/unqualified record last; a partial build has no receipt.
    (destination / 'EXPAT_PATCHED_SECURITY.json').write_bytes(json_bytes(manifest))
    require(WORK == Path('/opt/keep-expat-build') and not WORK.is_symlink(),
            'Expat workspace cleanup identity differs')
    shutil.rmtree(WORK)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--preparation', action='store_true')
    parser.add_argument('--architecture', choices=TARGETS)
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    result = build(args.output, args.preparation, architecture=args.architecture, root=args.root)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
