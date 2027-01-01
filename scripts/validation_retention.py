#!/usr/bin/env python3
"""Plan or remove only superseded, authenticated validation storage.

Normal releases, Git tags and registry objects are outside this tool's scope.
The latest usable native build survives documentation-only main changes. Cleanup
defaults to a dry run and blocks while validation or publication is active.
"""
import argparse
import base64
import binascii
import datetime as dt
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import urllib.request

import release_channel as channel
import validated_build as builds

REPOSITORY = builds.REPOSITORY
WORKFLOW = builds.WORKFLOW
CLEANUP_WORKFLOW = '.github/workflows/validation-retention.yml'
LIMIT = 4 * 1024 * 1024
CANDIDATE = re.compile(r'candidate-([0-9a-f]{40})-([1-9][0-9]{0,19})\Z')
VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z')
ACTIVE = {'queued', 'in_progress', 'requested', 'pending', 'waiting'}
CONCLUSIONS = {'success', 'failure', 'neutral', 'cancelled', 'skipped', 'timed_out',
               'action_required', 'stale', 'startup_failure'}
LOADER_STEP = 'Verify default Expat and OpenSSL library loading'
CURRENT_ACCEPTANCE_STEP = 'Accept only reviewed fixed findings and block all others'
LEGACY_ACCEPTANCE_STEP = 'Accept only the nine verified-fixed findings and block all others'
RUNTIME_STEP = 'Verify all ten runtime security probe groups in the tested image'
HISTORICAL_RUNTIME_STEP = 'Verify all nine runtime security fixes in the tested image'
NATIVE_WORKFLOW = '.github/workflows/native-image.yml'
# Reviewed original 2.30.0 contract. This is cleanup compatibility, never
# permission to publish a new image using the earlier runtime checks.
HISTORICAL_RUNTIME_WORKFLOWS = {
    '38d10126835f14ddaf2e65605f7c3739398586a6':
        'e485db0164bfcb7c0cafbe35a3420ab760a0111d33eb9dac38d4f351d1f31fa4',
}
MAINTENANCE_STEPS = frozenset((
    'Set up the optional host helper runtime',
    'Preload pinned isolated native maintenance tooling',
    'Exercise the real optional maintenance lifecycle on the native architecture',
    'Preserve native maintenance delivery evidence',
))


def api(path, *, method='GET'):
    if path and (not path.startswith('/') or path.startswith('//')):
        raise ValueError('Invalid scoped GitHub API path')
    request = urllib.request.Request('https://api.github.com/repos/' + REPOSITORY + path,
        method=method, headers={'Authorization': 'Bearer ' + os.environ['GITHUB_TOKEN'],
                               'Accept': 'application/vnd.github+json',
                               'X-GitHub-Api-Version': '2022-11-28',
                               'User-Agent': 'Keep-validation-retention'})
    with urllib.request.build_opener(builds.materials.NoRedirect()).open(request, timeout=60) as response:
        if method == 'DELETE':
            if response.status != 204:
                raise ValueError('Scoped cleanup did not return HTTP 204')
            return None
        body = response.read(LIMIT + 1)
    if len(body) > LIMIT:
        raise ValueError('Cleanup metadata exceeds its size limit')
    return json.loads(body)


def pages(path, key=None):
    rows = []
    for page in range(1, 1001):
        result = api(path + ('&' if '?' in path else '?') + f'per_page=100&page={page}')
        batch = result.get(key) if key and isinstance(result, dict) else result
        if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
            raise ValueError('Invalid cleanup pagination')
        rows.extend(batch)
        if len(batch) < 100:
            return rows
    raise ValueError('Cleanup pagination exceeds its bound')


def timestamp(value):
    if not isinstance(value, str) or not value.endswith('Z'):
        raise ValueError('Require a UTC provider timestamp')
    try:
        return dt.datetime.fromisoformat(value[:-1] + '+00:00')
    except ValueError:
        raise ValueError('Invalid provider timestamp') from None


def identity(workflow_path=WORKFLOW):
    if os.environ.get('GITHUB_REPOSITORY', REPOSITORY) != REPOSITORY:
        raise ValueError('Cleanup is restricted to the primary repository')
    repository = api('')
    workflow = api('/actions/workflows/' + PurePosixPath(workflow_path).name)
    if repository.get('full_name') != REPOSITORY or workflow.get('path') != workflow_path:
        raise ValueError('Cleanup repository or producer workflow differs')
    return builds.positive(repository.get('id'), 'repository ID'), builds.positive(workflow.get('id'), 'workflow ID')


def status(run):
    value = run.get('status')
    if value not in ACTIVE | {'completed'}:
        raise ValueError('Unknown workflow status; cleanup cannot prove inactivity')
    if value == 'completed' and run.get('conclusion') not in CONCLUSIONS:
        raise ValueError('Unknown completed workflow conclusion')
    return value


def active_runs(workflow_id, workflow_path=WORKFLOW):
    active = []
    name = PurePosixPath(workflow_path).name
    # Ask only for nonterminal states: cleanup must not walk the repository's
    # entire completed Actions history before every scoped deletion.
    for state in sorted(ACTIVE):
        for run in pages(f'/actions/workflows/{name}/runs?status=' + state, 'workflow_runs'):
            if run.get('workflow_id') != workflow_id or run.get('path') != workflow_path or status(run) != state:
                raise ValueError('Ambiguous active validation/publication run identity')
            active.append(builds.positive(run.get('id'), 'active workflow run ID'))
    if len(set(active)) != len(active):
        raise ValueError('Duplicate active workflow run identity')
    return sorted(active)


def run_identity(run, revision, run_id, repository_id, workflow_id, *, preview=False):
    path, event, branch = ((channel.PREVIEW_WORKFLOW, 'workflow_dispatch', channel.DEVELOP)
                           if preview else (WORKFLOW, 'push', 'main'))
    if (run.get('id') != run_id or run.get('workflow_id') != workflow_id or
            run.get('path') != path or run.get('event') != event or
            run.get('head_branch') != branch or run.get('head_sha') != revision or
            any(run.get(key, {}).get('id') != repository_id or
                run.get(key, {}).get('full_name') != REPOSITORY
                for key in ('repository', 'head_repository'))):
        raise ValueError(f'Candidate lacks a trusted primary-repository {branch} producer')
    builds.positive(run.get('run_attempt'), 'producer attempt')
    status(run)


def release_identity(release, *, preview=False):
    tag = release.get('tag_name', '')
    if preview and not tag.startswith('preview-candidate-'):
        raise ValueError('Expected a preview candidate draft')
    match = CANDIDATE.fullmatch(tag.removeprefix('preview-') if preview else tag)
    author = release.get('author', {})
    if (not match or release.get('draft') is not True or release.get('published_at') is not None or
            release.get('prerelease') is not True or release.get('target_commitish') != match[1] or
            author.get('login') != 'github-actions[bot]' or author.get('type') != 'Bot'):
        raise ValueError('Candidate draft namespace, source or creator is untrusted')
    builds.positive(release.get('id'), 'candidate release ID')
    return match[1], builds.positive(match[2], 'candidate producer run ID')


def expected_paths(version, arch, *, legacy=False, maintenance=None):
    source = f'distribution/keep-{version}-source-materials-{arch}.tar.gz'
    paths = {f'keep-tested-{arch}.tar', source, source + '.sha256',
             *builds.materials.evidence_names(arch), f'portable-recovery-{arch}.json',
             f'installer-trial-{arch}.json', f'distribution/source-bundle-{arch}.json'}
    if maintenance is None:
        maintenance = False
    if maintenance:
        paths.add(f'maintenance-native-{arch}.json')
    if legacy:
        paths.remove(f'candidate-dependencies-{arch}.json')
    return paths


def asset_snapshot(assets, run_id, attempt, *, preview=False):
    result, ids, names = [], set(), set()
    versions = channel.PRERELEASE if preview else VERSION
    for asset in assets:
        asset_id = builds.positive(asset.get('id'), 'candidate asset ID')
        match = re.fullmatch(rf'build-{run_id}-([1-9][0-9]{{0,19}})-(amd64|arm64)--([A-Za-z0-9_.-]+)',
                             asset.get('name', ''))
        if not match or int(match[1]) > attempt:
            raise ValueError('Candidate contains an unknown asset namespace')
        arch, basename = match[2], match[3]
        # Historical helper evidence remains an authenticated asset namespace;
        # accepting its name does not make an incomplete index usable.
        fixed = {PurePosixPath(path).name for path in expected_paths('0.0.0', arch, maintenance=True)
                 if 'keep-0.0.0-source-materials-' not in path}
        source = re.fullmatch(rf'keep-(.+)-source-materials-{arch}\.tar\.gz(?:\.sha256)?', basename)
        if (basename not in fixed and not (source and versions.fullmatch(source[1]))) or asset.get('state') != 'uploaded':
            raise ValueError('Candidate contains an unknown or incomplete asset')
        if asset_id in ids or asset['name'] in names:
            raise ValueError('Duplicate candidate asset identity')
        ids.add(asset_id)
        names.add(asset['name'])
        size = asset.get('size')
        if type(size) is not int or not 0 < size <= builds.asset_limit(basename):
            raise ValueError('Invalid candidate asset size')
        builds.checked_digest(asset.get('digest'))
        result.append({key: asset.get(key) for key in ('id', 'name', 'size', 'digest', 'state')})
    return sorted(result, key=lambda row: row['id'])


def artifacts_for(run, repository_id, *, preview=False):
    result = []
    for artifact in pages(f"/actions/runs/{run['id']}/artifacts", 'artifacts'):
        name = artifact.get('name', '')
        if not name.startswith('validated-build-'):
            continue
        match = re.fullmatch(rf"validated-build-{run['id']}-([1-9][0-9]{{0,19}})-(amd64|arm64)", name)
        origin = artifact.get('workflow_run', {})
        if (not match or int(match[1]) > run['run_attempt'] or type(artifact.get('expired')) is not bool or
                origin != {'id': run['id'], 'repository_id': repository_id,
                           'head_repository_id': repository_id, 'head_branch': channel.DEVELOP if preview else 'main',
                           'head_sha': run['head_sha']}):
            raise ValueError('Unknown or mismatched validation index artifact')
        builds.positive(artifact.get('id'), 'index artifact ID')
        builds.checked_digest(artifact.get('digest'))
        size = artifact.get('size_in_bytes')
        if type(size) is not int or not 0 < size <= builds.ZIP_LIMIT:
            raise ValueError('Invalid validation index size')
        result.append(artifact)
    if len({row['id'] for row in result}) != len(result) or len({row['name'] for row in result}) != len(result):
        raise ValueError('Duplicate validation index artifacts')
    return sorted(result, key=lambda row: row['id'])


def latest_producer_job(jobs, run, name):
    """Select a producer before interpreting its native validation contract."""
    matches = [job for job in jobs if job.get('name') == name]
    if not matches:
        raise ValueError('Missing required main validation job: ' + name)
    attempts, ids = [], set()
    for job in matches:
        attempt = builds.positive(job.get('run_attempt'), 'job attempt')
        job_id = builds.positive(job.get('id'), 'job ID')
        if (type(job.get('run_attempt')) is not int or type(job.get('id')) is not int or
                job.get('run_id') != run['id'] or job.get('head_sha') != run['head_sha'] or
                attempt > run['run_attempt'] or job_id in ids):
            raise ValueError('Required job has an ambiguous or different producer identity')
        ids.add(job_id)
        attempts.append((attempt, job))
    latest = max(attempt for attempt, _ in attempts)
    newest = [job for attempt, job in attempts if attempt == latest]
    if len(newest) != 1:
        raise ValueError('Duplicate required main validation job: ' + name)
    builds.job_success(newest[0])
    return newest[0]


def historical_runtime_workflow(job):
    revision = job.get('head_sha')
    expected = HISTORICAL_RUNTIME_WORKFLOWS.get(revision)
    if expected is None:
        raise ValueError('Unreviewed historical native runtime contract')
    source = api('/contents/' + NATIVE_WORKFLOW + '?ref=' + revision)
    if (not isinstance(source, dict) or source.get('type') != 'file'
            or source.get('path') != NATIVE_WORKFLOW or source.get('encoding') != 'base64'
            or type(source.get('size')) is not int or not 0 < source['size'] <= 64 * 1024
            or not isinstance(source.get('content'), str) or len(source['content']) > 100 * 1024):
        raise ValueError('Original historical native workflow is unavailable')
    try:
        body = base64.b64decode(source['content'].replace('\n', ''), validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('Original historical native workflow encoding differs') from None
    git_blob = b'blob ' + str(len(body)).encode() + b'\0' + body
    if (len(body) != source['size'] or hashlib.sha256(body).hexdigest() != expected
            or hashlib.sha1(git_blob, usedforsecurity=False).hexdigest() != source.get('sha')):
        raise ValueError('Original historical native workflow hash differs')


def native_profile(job):
    """Recognize complete current and historical native validation contracts."""
    steps = job.get('steps')
    if (not isinstance(steps, list) or any(not isinstance(step, dict) or
            not isinstance(step.get('name'), str) or not step['name'].strip() for step in steps)):
        raise ValueError('Native validation step metadata is unavailable or malformed')
    by_name = {step['name']: step for step in steps}
    if len(by_name) != len(steps):
        raise ValueError('Duplicate native validation step metadata')
    maintenance = MAINTENANCE_STEPS.intersection(by_name)
    if maintenance and maintenance != MAINTENANCE_STEPS:
        raise ValueError('Unknown or incomplete native maintenance validation profile')
    if LOADER_STEP not in by_name and CURRENT_ACCEPTANCE_STEP not in by_name and LEGACY_ACCEPTANCE_STEP in by_name and not maintenance:
        profile = 'legacy'
        required = tuple(name for name in builds.NATIVE_STEPS
                         if name not in MAINTENANCE_STEPS | {LOADER_STEP, CURRENT_ACCEPTANCE_STEP}) + (LEGACY_ACCEPTANCE_STEP,)
    elif LOADER_STEP in by_name and CURRENT_ACCEPTANCE_STEP in by_name and LEGACY_ACCEPTANCE_STEP not in by_name:
        profile = 'current' if maintenance else 'pre-maintenance'
        required = builds.LEGACY_NATIVE_STEPS if maintenance else builds.NATIVE_STEPS
    else:
        raise ValueError('Unknown or incomplete native validation profile')
    if HISTORICAL_RUNTIME_STEP in by_name:
        if profile != 'pre-maintenance' or RUNTIME_STEP in by_name:
            raise ValueError('Mixed or unknown native runtime validation profile')
        historical_runtime_workflow(job)
        required = tuple(HISTORICAL_RUNTIME_STEP if name == RUNTIME_STEP else name
                         for name in required)
        profile = 'pre-http-framing'
    for name in (*required, builds.RETAIN_STEP, builds.INDEX_STEP):
        step = by_name.get(name, {})
        if step.get('status') != 'completed' or step.get('conclusion') != 'success':
            raise ValueError('Native validation gate did not succeed: ' + name)
    return profile


def usable(run, release, artifacts, assets, *, preview=False):
    if run.get('status') != 'completed' or run.get('conclusion') != 'success':
        return False
    jobs = pages(f"/actions/runs/{run['id']}/jobs?filter=all", 'jobs')
    selected = {name: latest_producer_job(jobs, run, name)
                for name in ('prepare-candidate', 'installer-windows', 'contributor-tests', 'required-checks',
                             *(builds.job_name(arch) for arch in builds.ARCHES))}
    if preview:
        selected['preflight'] = latest_producer_job(jobs, run, 'preflight')
    relevant = [job for job in jobs if job.get('name') in selected]
    if len({job['id'] for job in relevant}) != len(relevant):
        raise ValueError('Duplicate required validation producer job identity')
    profiles = {native_profile(selected[builds.job_name(arch)]) for arch in builds.ARCHES}
    if len(profiles) != 1:
        raise ValueError('Native architectures disagree on the validation profile')
    legacy = profiles == {'legacy'}
    maintenance = profiles == {'current'}
    available = True
    versions = set()
    schemas = set()
    indexed_assets = set()
    version_pattern = channel.PRERELEASE if preview else VERSION
    for arch in builds.ARCHES:
        matches = [row for row in artifacts if row['name'].endswith('-' + arch)]
        job = selected[builds.job_name(arch)]
        matching = [row for row in matches if row['name'] == builds.artifact_name(run['id'], job['run_attempt'], arch)]
        if not matching or matching[0]['expired']:
            available = False
            continue
        artifact = matching[0]
        index = builds.read_index(artifact)
        if not isinstance(index, dict):
            raise ValueError('Usable validation index is malformed')
        version = index.get('version', '')
        schema = index.get('schema')
        if (not isinstance(version, str) or not version_pattern.fullmatch(version) or
                schema not in (builds.SCHEMA, builds.LEGACY_SCHEMA) or
                index.get('repository') != REPOSITORY or index.get('revision') != run['head_sha'] or
                index.get('architecture') != arch or
                index.get('build') != {'run_id': run['id'], 'run_attempt': job['run_attempt'],
                                       'job_id': job['id'], 'job_name': builds.job_name(arch),
                                       'workflow_id': run['workflow_id']} or
                index.get('candidate') != {'id': release['id'], 'tag_name': release['tag_name']}):
            raise ValueError('Usable validation index source or producer binding differs')
        if schema == builds.SCHEMA and profiles not in ({'pre-maintenance'}, {'pre-http-framing'}):
            raise ValueError('The v2 evidence layout differs from the native validation profile')
        schemas.add(schema)
        builds.checked_digest(index.get('config_digest'))
        records = index.get('assets')
        expected = expected_paths(version, arch, legacy=legacy, maintenance=maintenance)
        if (not isinstance(records, list) or len(records) != len(expected) or
                any(not isinstance(row, dict) or not isinstance(row.get('path'), str) for row in records) or
                {row.get('path') for row in records} != expected):
            raise ValueError('Usable candidate evidence inventory is incomplete')
        ids = set()
        for record in records:
            asset_id = builds.positive(record.get('id'), 'index asset ID')
            basename = PurePosixPath(record['path']).name
            if (asset_id in ids or record.get('name') != f"build-{run['id']}-{job['run_attempt']}-{arch}--{basename}" or
                    type(record.get('bytes')) is not int or
                    not 0 < record['bytes'] <= builds.asset_limit(record['path']) or
                    not isinstance(record.get('sha256'), str) or not builds.HASH.fullmatch(record['sha256'])):
                raise ValueError('Invalid indexed candidate asset')
            ids.add(asset_id)
            matching_assets = [row for row in assets if row['id'] == asset_id]
            if (len(matching_assets) != 1 or matching_assets[0]['name'] != record['name'] or
                    matching_assets[0]['size'] != record['bytes'] or
                    matching_assets[0]['digest'] != 'sha256:' + record['sha256']):
                raise ValueError('Candidate storage no longer agrees with its immutable index')
        prefix = f"build-{run['id']}-{job['run_attempt']}-{arch}--"
        if {row['id'] for row in assets if row['name'].startswith(prefix)} != ids:
            raise ValueError('Candidate producer asset inventory differs from its immutable index')
        indexed_assets.update(ids)
        versions.add(version)
    if available and len(versions) != 1:
        raise ValueError('Native indexes disagree on the version')
    if len(schemas) > 1:
        raise ValueError('Native indexes disagree on the evidence layout')
    if preview and (len(artifacts) != len(builds.ARCHES) or indexed_assets != {a['id'] for a in assets}):
        # A rerun can leave earlier attempts outside the two reviewed indexes.
        return False
    # Historical storage remains protected as fallback. Neither the v1 layout
    # nor the earlier runtime contract can qualify current publication storage.
    return available and schemas == {builds.SCHEMA} and profiles == {'pre-maintenance'}


def snapshot(release, run, artifacts, assets):
    return {'release': {key: release.get(key) for key in ('id', 'tag_name', 'draft', 'prerelease',
             'target_commitish', 'author', 'published_at', 'created_at', 'updated_at')},
            'run': {key: run.get(key) for key in ('id', 'workflow_id', 'path', 'event', 'head_branch',
             'head_sha', 'run_attempt', 'status', 'conclusion', 'created_at', 'updated_at',
             'repository', 'head_repository')},
            'artifacts': [{key: row.get(key) for key in ('id', 'name', 'expired', 'size_in_bytes', 'digest', 'workflow_run')}
                          for row in artifacts], 'assets': assets}


def preview_sources(releases):
    """Keep every published preview and any version draft awaiting publication."""
    revisions = set()
    for release in releases:
        if channel.PRERELEASE.fullmatch(release.get('tag_name', '')):
            revision = release.get('target_commitish', '')
            if not builds.SHA.fullmatch(revision):
                raise ValueError('Unknown preview release source')
            revisions.add(revision)
    return sorted(revisions)


def development_tip():
    revision = api('/git/ref/heads/' + channel.DEVELOP).get('object', {}).get('sha', '')
    if not builds.SHA.fullmatch(revision):
        raise ValueError('Development revision unavailable')
    return revision


def busy_runs(workflow_id, preview):
    if not preview:
        return active_runs(workflow_id)
    return sorted(active_runs(workflow_id, channel.PREVIEW_WORKFLOW) + active_runs(identity()[1]))


def plan(now=None, *, preview=False):
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        raise ValueError('Cleanup planning requires an aware time')
    repository_id, workflow_id = identity(channel.PREVIEW_WORKFLOW if preview else WORKFLOW)
    main_revision = api('/git/ref/heads/main').get('object', {}).get('sha', '')
    if not builds.SHA.fullmatch(main_revision):
        raise ValueError('Current main revision is unavailable')
    active = busy_runs(workflow_id, preview)
    releases = pages('/releases')
    tip = development_tip() if preview else main_revision
    sources = preview_sources(releases) if preview else []
    prefix = 'preview-candidate-' if preview else 'candidate-'
    candidates, release_ids, run_ids = [], set(), set()
    for release in releases:
        tag = release.get('tag_name', '')
        if not isinstance(tag, str):
            raise ValueError('Invalid release tag metadata')
        if not tag.startswith(prefix):
            continue
        revision, run_id = release_identity(release, preview=preview)
        if release['id'] in release_ids or run_id in run_ids:
            raise ValueError('Ambiguous candidate draft or producer identity')
        release_ids.add(release['id'])
        run_ids.add(run_id)
        run = api(f'/actions/runs/{run_id}')
        run_identity(run, revision, run_id, repository_id, workflow_id, preview=preview)
        assets = asset_snapshot(pages(f"/releases/{release['id']}/assets"), run_id, run['run_attempt'], preview=preview)
        artifacts = artifacts_for(run, repository_id, preview=preview)
        dates = [timestamp(row.get(key)) for row in (release, run) for key in ('created_at', 'updated_at')]
        if any(value > now for value in dates):
            raise ValueError('Candidate lifecycle timestamp is in the future')
        candidates.append({'release_id': release['id'], 'tag_name': tag, 'run_id': run_id,
                           'revision': revision,
                           'created_at': run['created_at'], 'last_activity': max(dates).isoformat(),
                           'usable': usable(run, release, artifacts, assets, preview=preview),
                           'successful': run.get('conclusion') == 'success' and run.get('status') == 'completed',
                           'snapshot': snapshot(release, run, artifacts, assets)})
    eligible = [row for row in candidates if row['usable']]
    # If index storage was removed/expired, preserve the newest successful draft
    # until replacement validation exists rather than deleting the final copy.
    fallback = [row for row in candidates if row['successful']]
    protected = max(eligible or fallback, key=lambda row: (timestamp(row['created_at']), row['run_id']), default=None)
    protected_ids = {row['release_id'] for row in candidates if row['revision'] == tip or row['revision'] in sources}
    if protected is not None:
        protected_ids.add(protected['release_id'])
    for row in candidates:
        if active:
            reason = 'active validation or publication'
        elif row['revision'] == tip:
            reason = 'current development candidate' if preview else 'current main candidate'
        elif row['revision'] in sources:
            reason = 'preview release source'
        elif preview and not row['usable']:
            reason = 'preview validation evidence incomplete'
        elif protected is not None and row['release_id'] == protected['release_id']:
            reason = 'latest usable native build' if eligible else 'latest successful build; current validation unavailable'
        elif row['snapshot']['run']['status'] != 'completed':
            reason = 'producer is active'
        else:
            reason = 'superseded or abandoned candidate'
        if preview and not reason.startswith('superseded'):
            protected_ids.add(row['release_id'])
        row.update(action='delete' if reason.startswith('superseded') else 'keep', reason=reason)
    return {'schema': 'keep.validation-retention-plan.v1', 'repository': REPOSITORY,
            'preview': preview, 'source_tip': tip, 'preview_sources': sources,
            'workflow_id': workflow_id, 'active_runs': active,
            'blocked': bool(active), 'protected_release_id': protected['release_id'] if protected else None,
            'protected_release_ids': sorted(protected_ids), 'main_revision': main_revision,
            'candidates': sorted(candidates, key=lambda row: row['run_id'])}


def execute_guard():
    if (os.environ.get('GITHUB_REPOSITORY') != REPOSITORY or
            os.environ.get('GITHUB_REF') != 'refs/heads/main' or
            os.environ.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch', 'workflow_run') or
            os.environ.get('GITHUB_WORKFLOW_REF') != REPOSITORY + '/' + CLEANUP_WORKFLOW + '@refs/heads/main'):
        raise ValueError('Cleanup writes require the trusted main retention workflow')
    repository_id, producer_workflow_id = identity()
    workflow = api('/actions/workflows/validation-retention.yml')
    workflow_id = builds.positive(workflow.get('id'), 'cleanup workflow ID')
    run_id = builds.positive(os.environ.get('GITHUB_RUN_ID'), 'cleanup run ID')
    run = api('/actions/runs/' + str(run_id))
    revision = os.environ.get('GITHUB_SHA', '')
    if (workflow.get('path') != CLEANUP_WORKFLOW or run.get('id') != run_id or run.get('workflow_id') != workflow_id or
            run.get('path') != CLEANUP_WORKFLOW or run.get('head_branch') != 'main' or
            run.get('head_sha') != revision or not builds.SHA.fullmatch(revision) or
            run.get('event') != os.environ['GITHUB_EVENT_NAME'] or run.get('status') != 'in_progress' or
            any(run.get(key, {}).get('id') != repository_id or run.get(key, {}).get('full_name') != REPOSITORY
                for key in ('repository', 'head_repository')) or
            api('/git/ref/heads/main').get('object', {}).get('sha') != revision):
        raise ValueError('Cleanup workflow is untrusted or no longer current main')
    if os.environ['GITHUB_EVENT_NAME'] == 'workflow_run':
        trigger_id = builds.positive(os.environ.get('RETENTION_TRIGGER_RUN_ID'), 'cleanup trigger run ID')
        trigger = api('/actions/runs/' + str(trigger_id))
        trigger_revision = trigger.get('head_sha', '')
        if not builds.SHA.fullmatch(trigger_revision) or trigger.get('status') != 'completed':
            raise ValueError('Cleanup trigger must be a completed primary main validation')
        run_identity(trigger, trigger_revision, trigger_id, repository_id, producer_workflow_id)


def recheck_candidate(candidate, repository_id, workflow_id, *, preview=False):
    release = api(f"/releases/{candidate['release_id']}")
    revision, run_id = release_identity(release, preview=preview)
    run = api(f'/actions/runs/{run_id}')
    run_identity(run, revision, run_id, repository_id, workflow_id, preview=preview)
    assets = asset_snapshot(pages(f"/releases/{candidate['release_id']}/assets"), run_id, run['run_attempt'], preview=preview)
    artifacts = artifacts_for(run, repository_id, preview=preview)
    if snapshot(release, run, artifacts, assets) != candidate['snapshot']:
        raise ValueError('Candidate metadata changed before scoped cleanup')


def protection_guard(current, rows, deleted, repository_id, workflow_id):
    """Reconfirm surviving storage and workflow inactivity before EACH write."""
    execute_guard()
    preview = current['preview']
    if busy_runs(workflow_id, preview):
        raise ValueError('Validation/publication started during cleanup')
    actual_ids = set()
    releases = pages('/releases')
    if preview and (development_tip() != current['source_tip'] or
                    preview_sources(releases) != current['preview_sources']):
        raise ValueError('Preview protection changed during cleanup')
    for release in releases:
        if release.get('tag_name', '').startswith('preview-candidate-' if preview else 'candidate-'):
            release_identity(release, preview=preview)
            if release['id'] in actual_ids:
                raise ValueError('Ambiguous candidate inventory during cleanup')
            actual_ids.add(release['id'])
    if actual_ids != set(rows) - set(deleted):
        raise ValueError('Candidate inventory changed during cleanup')
    for release_id in current['protected_release_ids']:
        recheck_candidate(rows[release_id], repository_id, workflow_id, preview=preview)


def reviewed_preview_ids(inventory, value):
    """Require exact operator clearance of recovery dependencies per draft."""
    if not inventory['preview'] or inventory['blocked']:
        raise ValueError('Require an unblocked preview inventory')
    ids = [builds.positive(part.strip(), 'preview draft ID') for part in value.split(',')]
    eligible = {row['release_id'] for row in inventory['candidates'] if row['action'] == 'delete'}
    if len(ids) != len(set(ids)) or not set(ids) <= eligible:
        raise ValueError('Unrecognized, protected or duplicate preview draft ID')
    return set(ids)


def execute(original):
    execute_guard()
    if original['blocked']:
        raise ValueError('Cleanup is blocked by active validation or publication')
    # Reassess protection once before mutations, including immutable index ZIPs.
    # Later boundaries re-read current provider metadata without downloading the
    # same immutable indexes or walking every producer's jobs for each deletion.
    preview = original['preview']
    selected = None
    if preview:
        if os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch':
            raise ValueError('Preview cleanup requires a manual dispatch')
        selected = reviewed_preview_ids(original, os.environ.get('RETENTION_PREVIEW_IDS', ''))
    current = plan(preview=True) if preview else plan()
    if (current['blocked'] or current['source_tip'] != original['source_tip'] or
            current['preview_sources'] != original['preview_sources'] or
            current['protected_release_ids'] != original['protected_release_ids'] or
            current['main_revision'] != original['main_revision']):
        raise ValueError('Cleanup plan changed; refusing stale deletion')
    rows = {row['release_id']: row for row in current['candidates']}
    for candidate in original['candidates']:
        if candidate['action'] == 'delete' and (
                candidate['release_id'] not in rows or rows[candidate['release_id']]['action'] != 'delete' or
                rows[candidate['release_id']]['snapshot'] != candidate['snapshot']):
            raise ValueError('Cleanup plan changed; refusing stale deletion')
    repository_id, workflow_id = identity(channel.PREVIEW_WORKFLOW if preview else WORKFLOW)
    if workflow_id != current['workflow_id']:
        raise ValueError('Producer workflow changed')
    deleted = []
    for candidate in original['candidates']:
        if candidate['action'] != 'delete' or (preview and candidate['release_id'] not in selected):
            continue
        protection_guard(current, rows, deleted, repository_id, workflow_id)
        recheck_candidate(candidate, repository_id, workflow_id, preview=preview)
        for offset, artifact in enumerate(candidate['snapshot']['artifacts']):
            protection_guard(current, rows, deleted, repository_id, workflow_id)
            if preview:
                remaining = {**candidate['snapshot'], 'artifacts': candidate['snapshot']['artifacts'][offset:]}
                recheck_candidate({**candidate, 'snapshot': remaining}, repository_id, workflow_id, preview=True)
            actual = api(f"/actions/artifacts/{artifact['id']}")
            if {key: actual.get(key) for key in artifact} != artifact:
                raise ValueError('Index changed before scoped deletion')
            api(f"/actions/artifacts/{artifact['id']}", method='DELETE')
        protection_guard(current, rows, deleted, repository_id, workflow_id)
        if preview:
            remaining = {**candidate['snapshot'], 'artifacts': []}
            recheck_candidate({**candidate, 'snapshot': remaining}, repository_id, workflow_id, preview=True)
        release = api(f"/releases/{candidate['release_id']}")
        release_identity(release, preview=preview)
        assets = asset_snapshot(pages(f"/releases/{candidate['release_id']}/assets"), candidate['run_id'],
                                candidate['snapshot']['run']['run_attempt'], preview=preview)
        run = api(f"/actions/runs/{candidate['run_id']}")
        expected = snapshot(release, run, [], assets)
        saved = {**candidate['snapshot'], 'artifacts': []}
        if expected != saved:
            raise ValueError('Draft or producer changed before scoped deletion')
        api(f"/releases/{candidate['release_id']}", method='DELETE')
        deleted.append(candidate['release_id'])
    return deleted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true', help='Remove only reviewed, superseded candidate storage')
    parser.add_argument('--preview', action='store_true', help='Review preview validations separately')
    args = parser.parse_args()
    if not args.preview and os.environ.get('RETENTION_PREVIEW_IDS'):
        raise ValueError('Preview IDs require preview mode')
    inventory = plan(preview=args.preview)
    print(json.dumps(inventory, sort_keys=True, indent=2), flush=True)
    if args.execute:
        print(json.dumps({'deleted_candidate_ids': execute(inventory)}, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = ': ' + str(error) if isinstance(error, ValueError) else ''
        raise SystemExit('Validation retention failed: ' + type(error).__name__ + detail) from None
