"""Checks and GitHub finalization for the manual preview workflow."""
import json
import os
from pathlib import Path
import sys
import time
import urllib.error

import release_channel as channel
import release_materials as materials
import validated_build as builds
from candidate_publication import selected_identity
from publish_image import hub
from publish_portable import release_plan
from publish_release import require_current_source, require_manual_dispatch, tested_identity
from registry_transfer import checked_digest


def check_progression(version):
    """Refuse an existing Git tag or a downgrade, including beta after RC."""
    if not channel.PRERELEASE.fullmatch(version):
        raise ValueError('Expected a numbered beta or release candidate')
    key = channel.version_key(version)
    for row in builds.pages('/tags'):
        tag = row['name']
        if channel.STABLE.fullmatch(tag) or channel.PRERELEASE.fullmatch(tag):
            if channel.version_key(tag) >= key:
                raise ValueError('Preview must be newer than existing release tags')


def preflight(operation):
    channel.require_preview(operation)
    require_current_source(os.environ['GITHUB_SHA'], True)
    version = Path('VERSION').read_text().strip()
    check_progression(version)
    if operation != 'validate':
        require_manual_dispatch(True)
        selected_identity()
    if operation == 'release':
        if not os.environ.get('KEEP_HUB_ANALYSIS_REVIEW', '').strip():
            raise ValueError('Require a fresh review for both native digests')
        if not os.environ.get('KEEP_PREVIEW_NOTES', '').strip():
            raise ValueError('Enter the reviewed prerelease notes')
    return version


def registry_index(tag):
    row = hub(f'repositories/{channel.REPOSITORY}/tags/{tag}/')
    checked_digest(row['digest'])
    images = row['images']
    if (row['name'] != tag or len(images) != 2 or
            {(item['os'], item['architecture']) for item in images} !=
            {('linux', 'amd64'), ('linux', 'arm64')}):
        raise ValueError('Expected one verified two-platform image index')
    return row['digest'], {item['architecture']: checked_digest(item['digest']) for item in images}


def check_indexes(version):
    revision = os.environ['GITHUB_SHA']
    index, images = registry_index(version)
    if (images != tested_identity()[0] or
            registry_index('preview-sha-' + revision) != (index, images) or
            registry_index('preview') != (index, images)):
        raise ValueError('Preview aliases must match both tested native digests')


def wait_for_indexes(version):
    # Hub's tag endpoint can lag a successful registry push. Retry reads only.
    for delay in (2, 4, 8, 16, None):
        try:
            check_indexes(version)
            return
        except (urllib.error.HTTPError, ValueError) as error:
            if delay is None or (isinstance(error, urllib.error.HTTPError) and error.code != 404):
                raise
            time.sleep(delay)


def finalize():
    version = preflight('release')
    release = materials.draft(version)
    wait_for_indexes(version)
    # The verified draft already contains the original sources, notices and
    # review receipts. Publish it in place without replacing any asset.
    path = '/releases/' + str(release['id'])
    require_current_source(os.environ['GITHUB_SHA'], True)
    materials.api(path, method='PATCH', data={
        'name': 'Keep ' + version, 'body': os.environ['KEEP_PREVIEW_NOTES'].strip(),
        'prerelease': True, 'draft': False, 'make_latest': 'false',
    })
    published = materials.api(path)
    if (published.get('tag_name') != version or published.get('draft') is not False or
            published.get('prerelease') is not True or
            materials.api('/git/ref/tags/' + version)['object']['sha'] != os.environ['GITHUB_SHA']):
        raise ValueError('Check the published GitHub prerelease and tag')
    print('Verified GitHub prerelease and preview tags for ' + version)


def plan():
    """Read-only rehearsal on the development branch, even before the first beta."""
    if (os.environ.get('GITHUB_REF') != 'refs/heads/' + channel.DEVELOP or
            os.environ.get('GITHUB_REPOSITORY') != channel.REPOSITORY or not channel.preview()):
        raise ValueError('Select the development branch')
    revision = os.environ['GITHUB_SHA']
    require_current_source(revision, True)
    version = os.environ['KEEP_PLAN_VERSION']
    check_progression(version)
    print(json.dumps(release_plan(channel.REPOSITORY, version, revision), indent=2))


if __name__ == '__main__':
    action = sys.argv[1]
    if action == 'plan':
        plan()
    elif action == 'finalize':
        finalize()
    else:
        print('Verified', action, preflight(action))
