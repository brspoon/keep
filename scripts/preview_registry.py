"""Read-only Docker Hub retention review and explicit post-stable preview sync."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import release_channel as channel
from preview_release import registry_index
from publish_image import hub
from publish_release import github, require_current_source
from registry_transfer import checked_digest


def inventory():
    tags = {}
    for page in range(1, 1001):
        result = hub(f'repositories/{channel.REPOSITORY}/tags?page_size=100&page={page}')
        for row in result['results']:
            name = row['name']
            if name in tags:
                raise ValueError('Docker Hub tag list changed during review')
            tags[name] = checked_digest(row['digest'])
        if not result.get('next'):
            return tags
    raise ValueError('Docker Hub tag listing exceeds the review limit')


def retention(tags, active=()):
    """Report numbered tags for review only. Never infer permission to delete."""
    versions = sorted((name for name in tags if channel.PRERELEASE.fullmatch(name)),
                      key=channel.version_key, reverse=True)
    if versions and 'preview' not in tags:
        raise ValueError('Preview alias missing, inspect incomplete promotion')
    if not set(active).issubset(versions):
        raise ValueError('Unknown active preview version')
    keep = set(versions[:3]) | set(active)
    newest_rc = next((v for v in versions if '-rc.' in v), None)
    if newest_rc:
        keep.add(newest_rc)
    protected = {digest for name, digest in tags.items()
                 if name in keep or (not channel.PRERELEASE.fullmatch(name) and
                                     not re.fullmatch('preview-sha-[a-f0-9]{40}', name))}
    return {'keep': [v for v in versions if tags[v] in protected],
            'review_only': [v for v in versions if tags[v] not in protected]}


def sync_target(revision):
    """Allow preview to follow a published final only when its cycle is over."""
    version = Path('VERSION').read_text().strip()
    if (channel.preview() or not channel.valid_version(version) or
            os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch' or
            os.environ.get('GITHUB_REF') != 'refs/heads/main' or
            os.environ.get('GITHUB_WORKFLOW_REF') != f'{channel.REPOSITORY}/{channel.PREVIEW_WORKFLOW}@refs/heads/main' or
            os.environ.get('GITHUB_REPOSITORY') != channel.REPOSITORY or
            os.environ.get('KEEP_RELEASE_CONFIRMATION') != 'sync-preview' or
            revision != os.environ.get('KEEP_PREVIEW_SHA')):
        raise ValueError('Require explicit preview sync on the released main revision')
    require_current_source(revision, True)
    latest = github('/releases/latest')
    if (latest.get('tag_name') != version or latest.get('draft') is not False or
            latest.get('prerelease') is not False or
            github('/commits/' + version)['sha'] != revision):
        raise ValueError('Current main is not the latest published stable release')
    tags = inventory()
    previews = [tag for tag in tags if channel.PRERELEASE.fullmatch(tag)]
    if (not previews or 'preview' not in tags or
            max(map(channel.version_key, previews)) >= channel.version_key(version)):
        raise ValueError('No completed preview cycle or a newer preview is active')
    index = registry_index('stable')
    if registry_index(version) != index or registry_index('sha-' + revision) != index:
        raise ValueError('Stable version and commit indexes disagree')
    if tags['preview'] == index[0]:
        return None
    if not any(tags[tag] == tags['preview'] and
               (channel.PRERELEASE.fullmatch(tag) or channel.STABLE.fullmatch(tag))
               for tag in tags):
        raise ValueError('Unrecognized preview target')
    return index


def sync():
    revision = os.environ['GITHUB_SHA']
    target = sync_target(revision)
    if target is None:
        print('Preview already matches stable.')
        return
    with tempfile.TemporaryDirectory() as config:
        env = {'PATH': os.environ['PATH'], 'DOCKER_CONFIG': config}
        subprocess.run(['docker', 'login', '--username', os.environ['DOCKERHUB_USERNAME'],
                        '--password-stdin'], input=os.environ['DOCKERHUB_TOKEN'], text=True,
                       check=True, env=env)
        if sync_target(revision) != target:
            raise ValueError('Stable or preview state changed during sync')
        subprocess.run(['docker', 'buildx', 'imagetools', 'create',
                        '--tag', channel.REPOSITORY + ':preview',
                        channel.REPOSITORY + '@' + target[0]], check=True, env=env)
    if registry_index('preview') != target or registry_index('stable') != target:
        raise ValueError('Verify preview and stable digest readback')
    print('Verified preview follows the published stable digest.')


if __name__ == '__main__':
    if sys.argv[1:] == ['--sync']:
        sync()
    else:
        print(json.dumps(retention(inventory(), sys.argv[1:]), indent=2))
