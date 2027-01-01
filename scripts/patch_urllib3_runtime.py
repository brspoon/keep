"""Apply Keep's response-framing bounds to the reviewed urllib3 release."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import sysconfig

from patch_python_runtime import apply_patches


def main():
    if importlib.metadata.version('urllib3') != '2.8.1':
        raise RuntimeError('Unreviewed urllib3 version')
    patches = json.loads(Path(__file__).with_name('urllib3_security_patches.json').read_text())
    lock = json.loads(Path(__file__).with_name('http_framing_sources.json').read_text())
    root = Path(sysconfig.get_path('purelib'))
    source = lock['urllib3.response']
    digest = hashlib.sha256((root / 'urllib3/response.py').read_bytes()).hexdigest()
    if digest not in (source['before_sha256'], source['after_sha256']):
        raise RuntimeError('Unexpected urllib3 response source')
    for record in apply_patches(root, patches,
            final_hashes={'urllib3/response.py': source['after_sha256']}):
        print(json.dumps(record))


if __name__ == '__main__':
    main()
