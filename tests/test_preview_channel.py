"""Exercise channel boundaries with simulated providers, never real credentials."""
from contextlib import chdir
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import candidate_publication as candidates
import install_keep
import preview_registry as registry
import preview_release as preview
import publish_release as publisher
import registry_transfer as transfer
import release_channel as channel
import release_materials as materials
import validated_build as builds


SHA = '1' * 40
TAG = '3.0.0-beta.10'
REF = 'refs/heads/brspoon/develop'
IMAGE = 'brspoon/keep'
ENV = dict(GITHUB_REF=REF, GITHUB_REPOSITORY=IMAGE, GITHUB_SHA=SHA,
           GITHUB_WORKFLOW_REF=IMAGE + '/.github/workflows/preview.yml@' + REF,
           GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_RUN_ID='101',
           GITHUB_RUN_ATTEMPT='1', KEEP_RELEASE_CHANNEL='preview',
           KEEP_RELEASE_CONFIRMATION='release-preview', KEEP_RELEASE_PUBLISH='true',
           KEEP_PREVIEW_SHA=SHA, KEEP_VALIDATION_RUN_ID='10', KEEP_CANDIDATE_ONLY='false',
           KEEP_CANDIDATE_RUN_ID='42', KEEP_CANDIDATE_RUN_ATTEMPT='2',
           KEEP_PREVIEW_NOTES='Release notes', KEEP_HUB_ANALYSIS_REVIEW='review')


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        Path('VERSION').write_text(TAG + '\n')

    def test_mutually_exclusive_tag_sets(self):
        plan = publisher.release_plan(IMAGE, TAG, SHA)
        self.assertEqual(plan['manifests'], [IMAGE + ':' + TAG, IMAGE + ':preview-sha-' + SHA,
                                             IMAGE + ':preview'])
        self.assertEqual(plan['images'], {a: f'{IMAGE}:preview-sha-{SHA}-{a}' for a in builds.ARCHES})
        self.assertEqual(transfer.transfer_tag('amd64'), 'preview-transfer-42-2-amd64')
        self.assertEqual(builds.candidate_tag(10), 'preview-candidate-' + SHA + '-10')
        for tag in ('3.0.0', 'v3.0.0-beta.1', '3.0.0-beta.0', '3.0.0-rc.01', '03.0.0-rc.1',
                    '3.0.0-BETA.1', '3.0.0-rc.1+local', 'stable', 'preview', '3.0.0-beta.1\n'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                publisher.release_plan(IMAGE, tag, SHA)
        with patch.dict(os.environ, KEEP_RELEASE_CHANNEL='stable'):
            for tag in (TAG, '3.0.0-rc.1'):
                with self.assertRaises(ValueError):
                    publisher.release_plan(IMAGE, tag, SHA)
            with self.assertRaises(ValueError):
                publisher.require_manual_dispatch(True)
            self.assertEqual(publisher.release_plan(IMAGE, '3.0.0', SHA)['manifests'][-1], IMAGE + ':stable')

    def test_numeric_order_and_installer_pins(self):
        versions = ['2.40.1', '3.0.0-beta.2', TAG, '3.0.0-rc.1', '3.0.0-rc.11', '3.0.0']
        self.assertEqual(sorted(reversed(versions), key=channel.version_key), versions)
        for tag in versions:
            self.assertRegex(tag, '^' + install_keep.PINNED_VERSION + '$')
        for tag in ('preview', 'stable', 'latest', '1.0.0-beta.01', '3.0.0-rc.0'):
            self.assertIsNone(re.fullmatch(install_keep.PINNED_VERSION, tag))
        with patch.object(builds, 'pages', return_value=[{'name': TAG}]):
            for tag in versions[1:3]:
                with self.assertRaises(ValueError):
                    preview.check_progression(tag)
            preview.check_progression('3.0.0-rc.1')

    def test_only_exact_development_dispatch_with_matching_confirmation(self):
        publisher.require_manual_dispatch(True)
        for key, value in [('GITHUB_REF', 'refs/heads/main'), ('GITHUB_REF', 'refs/heads/brspoon/topic'),
                           ('GITHUB_EVENT_NAME', 'push'), ('GITHUB_EVENT_NAME', 'pull_request'),
                           ('GITHUB_REPOSITORY', 'fork/keep'), ('GITHUB_WORKFLOW_REF', 'image.yml'),
                           ('KEEP_PREVIEW_SHA', '2' * 40), ('KEEP_RELEASE_CONFIRMATION', 'release-stable'),
                           ('KEEP_CANDIDATE_ONLY', 'true'), ('KEEP_VALIDATION_RUN_ID', ''),
                           ('DOCKERHUB_IMAGE', 'example/keep'), ('KEEP_RELEASE_PUBLISH', 'false')]:
            with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                publisher.require_manual_dispatch(True)
        with patch.dict(os.environ, KEEP_CANDIDATE_ONLY='true', KEEP_RELEASE_CONFIRMATION='stage-preview'):
            publisher.require_manual_dispatch(True)
            with self.assertRaises(ValueError):
                publisher.execute(IMAGE, SHA, Path('.'), release=True)
        with patch.object(publisher, 'github', side_effect=[{'private': False}, {'object': {'sha': '2'*40}}]) as api:
            with self.assertRaisesRegex(ValueError, 'stale'):
                publisher.require_current_source(SHA, True)
            self.assertEqual(api.call_args.args[0], '/git/ref/heads/brspoon/develop')

    def test_exact_native_validation_origin_and_immutable_indexes(self):
        repo = {'id': 1, 'full_name': IMAGE, 'private': False}
        workflow = {'id': 2, 'path': channel.PREVIEW_WORKFLOW}
        run = dict(id=10, run_attempt=1, workflow_id=2, path=workflow['path'], repository=repo,
                   head_repository=repo, event='workflow_dispatch', head_branch=channel.DEVELOP,
                   head_sha=SHA, status='completed', conclusion='success')
        for change in ({}, {'head_branch': 'main'}, {'path': builds.WORKFLOW}, {'head_sha': '2'*40},
                       {'event': 'push'}, {'conclusion': 'failure'}):
            with self.subTest(change=change), patch.object(builds, 'api', side_effect=[repo, workflow, run | change]):
                if change:
                    with self.assertRaises(ValueError):
                        builds.run_record(10, completed=True)
                else:
                    self.assertEqual(builds.run_record(10, completed=True), (run, 1))
        artifact = dict(id=7, name='validated-build-10-1-arm64', size_in_bytes=256, expired=False,
                        digest='sha256:' + '1'*64, workflow_run=dict(
                            id=10, repository_id=1, head_repository_id=1, head_branch=channel.DEVELOP, head_sha=SHA))
        self.assertEqual(builds.artifact_metadata(artifact, run, 1, 'arm64'), 1)
        artifact['workflow_run']['head_branch'] = 'main'
        with self.assertRaises(ValueError):
            builds.artifact_metadata(artifact, run, 1, 'arm64')

    def test_previous_preview_attempt_requires_both_successful_staging_jobs(self):
        repo = {'id': 1, 'full_name': IMAGE, 'private': False}
        workflow = {'id': 2, 'path': channel.PREVIEW_WORKFLOW}
        run = dict(id=42, run_attempt=2, workflow_id=2, path=workflow['path'], repository=repo,
                   head_repository=repo, event='workflow_dispatch', head_branch=channel.DEVELOP,
                   head_sha=SHA, status='completed', conclusion='success')
        jobs = [dict(id=i, name=name, run_id=42, run_attempt=2, head_sha=SHA,
                     status='completed', conclusion='success',
                     steps=[dict(name=s, status='completed', conclusion='success') for s in steps])
                for i, (name, steps) in enumerate(candidates.PREVIEW_REQUIRED.items(), 1)]
        jobs.append(dict(id=99, name='publish-release', conclusion='skipped'))
        def api(path):
            return {'': repo, '/actions/workflows/preview.yml': workflow,
                    '/actions/runs/42/attempts/2': run,
                    '/actions/runs/42/attempts/2/jobs?per_page=100&page=1': {
                        'jobs': jobs, 'total_count': len(jobs)}}[path]
        self.assertEqual(candidates.publication_identity(api), ('42', '2'))
        for obj, key, value in ((run, 'head_branch', 'main'), (run, 'path', builds.WORKFLOW),
                                (jobs[-1], 'conclusion', 'success'), (jobs[-2], 'steps', [])):
            with patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                candidates.publication_identity(api)

    def test_draft_and_final_release_are_never_latest(self):
        draft = dict(tag_name=TAG, target_commitish=SHA, draft=True, prerelease=True, id=21)
        with patch.object(materials, 'api', side_effect=[[], draft]) as api:
            materials.draft(TAG, create=True)
            self.assertIs(api.call_args.kwargs['data']['prerelease'], True)
        with patch.object(materials, 'api', return_value=[draft | {'prerelease': False}]), self.assertRaises(ValueError):
            materials.draft(TAG)
        with patch.object(preview, 'require_current_source'), patch.object(builds, 'pages', return_value=[]), \
             patch.object(preview, 'check_indexes') as indexes, \
             patch.object(materials, 'api', side_effect=[[draft], {}, draft | {'draft': False},
                                                         {'object': {'sha': SHA}}]) as api:
            preview.finalize()
            indexes.assert_called_once_with(TAG)
            data = api.call_args_list[1].kwargs['data']
            self.assertEqual((data['draft'], data['prerelease'], data['make_latest']), (False, True, 'false'))

    def test_readback_requires_identical_aliases_and_both_platforms(self):
        images = {'amd64': 'sha256:'+'1'*64, 'arm64': 'sha256:'+'2'*64}
        index = ('sha256:'+'3'*64, images)
        with patch.object(preview, 'tested_identity', return_value=(images, {})), \
             patch.object(preview, 'registry_index', side_effect=[index, index, index, index, index, ('changed', images)]):
            preview.check_indexes(TAG)
            with self.assertRaises(ValueError):
                preview.check_indexes(TAG)
        with patch.object(preview, 'hub', return_value={'name': TAG, 'digest': index[0], 'images': []}):
            with self.assertRaises(ValueError):
                preview.registry_index(TAG)

    def test_readback_retries_only_reads_and_rejects_persistent_mismatch(self):
        with patch.object(preview.time, 'sleep') as sleep, \
             patch.object(preview, 'check_indexes', side_effect=[ValueError(), None]):
            preview.wait_for_indexes(TAG)
            sleep.assert_called_once_with(2)
        with patch.object(preview.time, 'sleep'), \
             patch.object(preview, 'check_indexes', side_effect=ValueError()), self.assertRaises(ValueError):
            preview.wait_for_indexes(TAG)

    def test_retention_keeps_active_builds_aliases_and_stable_slots_separate(self):
        tags = {f'3.0.0-beta.{i}': str(i) for i in range(1, 12)}
        tags.update({'preview': '11', 'stable': 's', '2.40.1': 's', 'custom': '1', '2.40.0-rc.1': 'r'})
        plan = registry.retention(tags, ['3.0.0-beta.3'])
        self.assertEqual(plan['keep'], ['3.0.0-beta.11', TAG, '3.0.0-beta.9', '3.0.0-beta.3',
                                        '3.0.0-beta.1', '2.40.0-rc.1'])
        self.assertEqual(set(plan['review_only']), {f'3.0.0-beta.{i}' for i in (2, 4, 5, 6, 7, 8)})
        del tags['preview']
        with self.assertRaises(ValueError):
            registry.retention(tags)

    def test_stable_hotfix_cannot_displace_an_active_preview(self):
        Path('VERSION').write_text('2.40.2')
        with patch.dict(os.environ, GITHUB_REF='refs/heads/main', KEEP_RELEASE_CHANNEL='stable',
                        GITHUB_WORKFLOW_REF=IMAGE + '/' + channel.PREVIEW_WORKFLOW + '@refs/heads/main',
                        KEEP_RELEASE_CONFIRMATION='sync-preview'), \
             patch.object(registry, 'require_current_source'), patch.object(registry, 'registry_index', return_value=('s', {})), \
             patch.object(registry, 'github', side_effect=lambda path: {'sha': SHA} if path.startswith('/commits/')
                          else dict(tag_name=Path('VERSION').read_text(), draft=False, prerelease=False)), \
             patch.object(registry, 'inventory', return_value={'preview': 'p', TAG: 'p', 'stable': 's'}):
            with self.assertRaises(ValueError):
                registry.sync_target(SHA)
            Path('VERSION').write_text('3.0.0')
            self.assertEqual(registry.sync_target(SHA), ('s', {}))

    @unittest.skipUnless(os.name == 'posix', 'Native builds use Bash on Linux')
    def test_native_qualification_accepts_preview_without_changing_stable_builds(self):
        import subprocess
        import textwrap

        workflow = (ROOT / '.github/workflows/native-image.yml').read_text()
        step = workflow.split('- name: Read release metadata', 1)[1].split('      - name:', 1)[0]
        self.assertIn('QUALIFICATION: ${{ inputs.qualification }}', step)
        script = textwrap.dedent(step.split('run: |', 1)[1]).replace(
            'python3 scripts/release_channel.py', '"$PYTHON" "$CHANNEL_SCRIPT"')
        for version, qualification, allowed in [(TAG, 'true', True), ('2.40.4', 'true', True),
                                                (TAG, 'false', False), ('invalid-beta.1', 'true', False)]:
            with self.subTest(version=version, qualification=qualification):
                Path('VERSION').write_text(version + '\n')
                output = Path('output')
                output.write_text('')
                env = dict(os.environ, GITHUB_OUTPUT=str(output), KEEP_RELEASE_CHANNEL='stable',
                           QUALIFICATION=qualification, CHANNEL_SCRIPT=channel.__file__, PYTHON=sys.executable)
                result = subprocess.run(['/bin/bash', '-ec', script], env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, allowed, result.stderr)
                self.assertEqual(output.read_text().strip(), 'version=' + version if allowed else '')

    def test_preview_workflow_is_manual_only_and_separate_from_stable(self):
        workflow = (ROOT / channel.PREVIEW_WORKFLOW).read_text()
        self.assertEqual(re.findall(r'^  (\w+):', workflow.split('permissions:', 1)[0], re.M), ['workflow_dispatch'])
        self.assertIn('default: plan', workflow)
        self.assertNotIn('release-stable', workflow)
        self.assertIn('uses: ./.github/workflows/native-image.yml', workflow)
        self.assertIn("inputs.revision == github.sha", workflow)
        for steps in candidates.PREVIEW_REQUIRED.values():
            for name in steps:
                self.assertIn('- name: ' + name + '\n', workflow)
        self.assertIn('group: keep-image-refs/heads/main', workflow)
        self.assertIn('queue: max', workflow)
