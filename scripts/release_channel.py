"""Keep stable and public preview identities disjoint, including retained builds."""
import os
import re
from pathlib import Path

REPOSITORY = 'brspoon/keep'
DEVELOP = 'brspoon/develop'
PREVIEW_WORKFLOW = '.github/workflows/preview.yml'
NUMBER = r'(?:0|[1-9][0-9]{0,8})'
BASE = rf'{NUMBER}\.{NUMBER}\.{NUMBER}'
STABLE = re.compile(BASE)
PRERELEASE = re.compile(rf'({BASE})-(beta|rc)\.([1-9][0-9]{{0,8}})')


def source_version():
    return Path('VERSION').read_text().strip()


def preview():
    channel = os.environ.get('KEEP_RELEASE_CHANNEL', 'stable')
    if channel not in ('stable', 'preview'):
        raise ValueError('Unknown release channel')
    return channel == 'preview'


def branch():
    return DEVELOP if preview() else 'main'


def workflow():
    return PREVIEW_WORKFLOW if preview() else '.github/workflows/image.yml'


def prefix():
    return 'preview-' if preview() else ''


def valid_version(version):
    pattern = PRERELEASE if preview() else STABLE
    return isinstance(version, str) and len(version) <= 64 and bool(pattern.fullmatch(version))


def version_key(version):
    """Order numbered prereleases numerically before the corresponding final."""
    match = PRERELEASE.fullmatch(version)
    if match:
        base, kind, serial = match.groups()
        suffix = (0 if kind == 'beta' else 1, int(serial))
    elif STABLE.fullmatch(version):
        base, suffix = version, (2, 0)
    else:
        raise ValueError('Invalid release version')
    return (*map(int, base.split('.')), *suffix)


def require_preview(operation):
    ref = 'refs/heads/' + DEVELOP
    revision = os.environ.get('GITHUB_SHA', '')
    if (not preview() or operation not in ('validate', 'stage', 'release') or
            os.environ.get('GITHUB_REPOSITORY') != REPOSITORY or
            os.environ.get('GITHUB_REF') != ref or
            os.environ.get('GITHUB_WORKFLOW_REF') != f'{REPOSITORY}/{PREVIEW_WORKFLOW}@{ref}' or
            os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch' or
            not re.fullmatch('[0-9a-f]{40}', revision) or
            os.environ.get('KEEP_PREVIEW_SHA') != revision or
            os.environ.get('KEEP_RELEASE_CONFIRMATION') != operation + '-preview' or
            not valid_version(Path('VERSION').read_text().strip())):
        raise ValueError('Require a confirmed preview dispatch on the exact development revision')
    if operation != 'validate' and (
            os.environ.get('DOCKERHUB_IMAGE', REPOSITORY) != REPOSITORY or
            os.environ.get('KEEP_CANDIDATE_ONLY') != ('true' if operation == 'stage' else 'false') or
            not re.fullmatch('[1-9][0-9]{0,19}', os.environ.get('KEEP_VALIDATION_RUN_ID', ''))):
        raise ValueError('Invalid preview publication inputs')


if __name__ == '__main__':
    version = source_version()
    # Nonpublishing source checks can run against either version series.
    qualifying_preview = (os.environ.get('KEEP_SOURCE_QUALIFICATION') == 'true'
                          and PRERELEASE.fullmatch(version))
    if not valid_version(version) and not qualifying_preview:
        raise SystemExit('VERSION does not match the selected release channel')
    print('version=' + version)
