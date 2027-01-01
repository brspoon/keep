"""Exercise the Jobs page and worker against a paired, disposable Jellyfin install."""
from pathlib import Path
import re
import unittest
from unittest.mock import patch

import test_jellyfin_titles as titles
from test_keep import keep
from test_seerr import snapshot


class JellyfinJobsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = titles.TitleTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.directory = self.fixture.directory
        self.owner = self.fixture.owner
        self.heartbeat = Path(keep.KEEP_DB_PATH).with_suffix('.heartbeat')
        self.heartbeat.touch()
        self.enterContext(patch.object(keep, 'DIGEST_WORKER_HEARTBEAT_PATH', str(self.heartbeat)))
        self.enterContext(patch.object(keep.release_store(), 'due', return_value=False))
        self.csrf = self.fixture.t.field(self.owner.get('/settings/jobs'), 'csrf_token')

    def rows(self):
        result = self.owner.get('/settings/jobs?format=json')
        self.assertEqual(result.status_code, 200)
        return {row['id']: row for row in result.json['jobs']}

    def action(self, name, action='run', **data):
        return self.owner.post(f'/settings/jobs/{name}/{action}', headers={'Accept': 'application/json'},
                               data={'csrf_token': self.csrf, **data})

    def test_owner_sees_rate_limited_retry_on_jobs_and_about(self):
        from test_about_routes import check_owner_retry
        check_owner_retry(self, self.owner, self.csrf, limited=True)

    def test_reminder_scan_recovers_with_no_removal_schedule(self):
        from test_jobs_routes import check_reminder_recovery
        keep.connection_settings.save(dict(EMAIL_ENABLED='true', SMTP_HOST='smtp.test', SMTP_PORT='465',
                                           SMTP_SECURITY='ssl', SMTP_FROM='keep@example.test'))
        check_reminder_recovery(self, self.rows)

    def test_minimal_owner_view_and_direct_requests(self):
        rows = self.rows()
        self.assertEqual(set(rows), {'jellyfin-access-sync', 'probe-jellyfin', 'probe-maintainerr',
            'onboarding-cleanup', 'keep-expiry', 'connection-monitor', 'release-check'})
        page = self.owner.get('/settings/jobs').text
        self.assertEqual(re.findall('data-job-id="([^"]+)"', page), list(rows))
        for name in ('probe-plex', 'plex-access-sync', 'probe-tautulli', 'probe-radarr',
                     'probe-email', 'seerr-availability', 'reminder-scan'):
            self.assertEqual(self.action(name).status_code, 404, name)
            self.assertEqual(self.action(name, 'schedule', interval='300').status_code, 404, name)
        member = self.fixture.member
        csrf = self.fixture.t.field(member.get('/preferences?fragment=1'), 'csrf_token')
        self.assertEqual(member.get('/settings/jobs?format=json').status_code, 403)
        for action in ('run', 'schedule'):
            url = '/settings/jobs/jellyfin-access-sync/' + action
            self.assertEqual(member.post(url, data=dict(csrf_token=csrf, interval='300')).status_code, 403)
            self.assertEqual(self.owner.post(url, data=dict(interval='300'),
                                             headers={'Accept': 'application/json'}).status_code, 403)
        self.assertFalse(keep.job_store().pending())
        self.heartbeat.unlink()
        self.assertFalse(any(row['can_run'] for row in self.rows().values()))
        self.assertEqual(self.action('probe-jellyfin').status_code, 409)

    def test_sync_uses_directory_deadline_and_retries_only_when_due(self):
        name = 'jellyfin-access-sync'
        self.assertEqual(self.action(name, 'schedule', interval='900').status_code, 400)
        self.assertEqual(self.action(name, 'schedule', interval='300').status_code, 200)
        self.assertEqual(self.action(name).status_code, 202)
        self.assertEqual(self.action(name).status_code, 202)
        self.assertEqual(self.rows()[name]['label'], 'Queued')
        with patch.object(keep.jellyfin_users.JellyfinClient, 'users',
                          side_effect=keep.JellyfinVerificationError('offline')) as users:
            keep.background_maintenance_once({})
            attempted = self.directory.read()['attempted']
            keep.background_maintenance_once({})
            users.assert_called_once()
        job = self.rows()[name]
        self.assertEqual(job['label'], 'Retrying')
        self.assertEqual(job['next_run'], keep.background_jobs.timestamp(attempted + 60))
        self.assertFalse(job['can_run'])
        restarted = keep.background_jobs.Store(keep.KEEP_DB_PATH)
        restarted.interrupt_running()
        self.enterContext(patch.object(keep, 'job_store', return_value=restarted))
        self.assertTrue(restarted.requested(name))
        self.assertFalse(restarted.requested(name, first_attempt=True))
        self.assertEqual(self.rows()[name]['interval'], 300)
        self.directory.sql('UPDATE jellyfin_directory SET attempted=attempted-61')
        keep.background_maintenance_once({})
        self.assertFalse(keep.job_store().requested(name))
        self.assertEqual(self.rows()[name]['status'], 'success')
        self.directory.sql('UPDATE jellyfin_directory SET attempted=attempted-20, verified=verified-20')
        verified = self.directory.read()['verified']
        self.assertEqual(self.rows()[name]['next_run'], keep.background_jobs.timestamp(verified + 300))
        self.assertEqual(self.action(name, 'schedule', interval='600').status_code, 200)
        self.assertEqual(self.rows()[name]['next_run'], keep.background_jobs.timestamp(verified + 600))

    @patch.dict('os.environ', PLEX_ADMIN_TOKEN='unused', PLEX_SERVER_URL='http://plex.test',
                PLEX_MACHINE_IDENTIFIER='unused')
    def test_review_badge_only_counts_jobs_for_the_selected_server(self):
        for name in ('plex-access-sync', 'jellyfin-access-sync'):
            keep.job_store().run(name, lambda: None, result_fn=lambda _: ('review', 'Delivery needs review'))
        self.assertEqual(self.owner.get('/settings/jobs?format=json').json['review_jobs'], ['jellyfin-access-sync'])

    def test_configured_jobs_and_connection_recovery_use_jellyfin_only(self):
        self.enterContext(patch.dict(keep.os.environ, RADARR_URL='http://radarr.test', RADARR_API_KEY='sample',
            SONARR_URL='http://sonarr.test', SONARR_API_KEY='sample', TAUTULLI_URL='http://tautulli.test',
            TAUTULLI_API_KEY='sample', PUSHOVER_ENABLED='true', PUSHOVER_APP_TOKEN='A' * 30))
        rows = self.rows()
        self.assertTrue({'probe-radarr', 'probe-sonarr', *keep.background_jobs.NOTIFICATION_JOBS} <= rows.keys())
        self.assertNotIn('probe-email', rows)
        self.assertNotIn('probe-tautulli', rows)
        self.assertEqual(self.action('probe-jellyfin', 'schedule', interval='900').status_code, 200)
        self.assertEqual(self.action('probe-jellyfin').status_code, 202)
        with patch.object(keep.connection_monitor, 'probe') as optional, \
             patch.object(keep, 'refresh_media_libraries'), \
             patch.object(keep, 'refresh_jellyfin', side_effect=ValueError('offline')):
            keep.connection_monitor_once()
            self.assertEqual([call.args[0] for call in optional.call_args_list], ['radarr', 'sonarr'])
        self.assertEqual(self.rows()['probe-jellyfin']['label'], 'Retrying')
        self.directory.sql('UPDATE automatic_connection_checks SET next_attempt=0 WHERE failures>0')
        keep.connection_monitor_once()
        row = self.rows()['probe-jellyfin']
        self.assertEqual(row['status'], 'success')
        self.assertEqual(row['interval'], 900)
        self.assertFalse(row['queued'])
        with patch.object(keep, 'notification_runtime') as runtime:
            keep.observe_notification_status()
            observed = runtime.return_value.observe_recorded.call_args.kwargs
        self.assertEqual(observed['current_connection_scopes']['jellyfin'],
                         observed['connections']['jellyfin']['fingerprint'])
        self.assertNotIn('tautulli', observed['current_connection_scopes'])
        self.assertNotIn('plex-access-sync', observed['current_job_scopes'])

    @patch.dict('os.environ', SEERR_URL='http://seerr.test', SEERR_API_KEY='sample')
    def test_seerr_run_now_retry_and_recovery(self):
        name = 'seerr-availability'
        with patch.object(keep.seerr.Client, 'sync_availability', side_effect=[False, ValueError('offline'), True]) as sync, \
             patch.object(keep.seerr.Client, 'snapshot', return_value=snapshot()) as history:
            self.assertEqual(self.action(name).status_code, 202)
            self.assertEqual(self.action('seerr-history').status_code, 202)
            sync.assert_not_called()
            keep.seerr_worker_once()
            sync.assert_called_once()
            history.assert_called_once()
            self.assertEqual(self.rows()['seerr-history']['status'], 'success')
            row = self.rows()[name]
            self.assertTrue(row['queued'])
            self.assertEqual(row['last_attempt_status'], 'waiting')
            self.assertIn('already syncing', row['result'])
            keep.seerr_worker_once()
            sync.assert_called_once()
            self.directory.sql('UPDATE seerr_availability_queue SET due=0')
            keep.seerr_worker_once()
            self.assertEqual(self.rows()[name]['label'], 'Retrying')
            keep.seerr_worker_once()
            self.assertEqual(sync.call_count, 2)
            self.directory.sql('UPDATE seerr_availability_queue SET due=0')
            keep.seerr_worker_once()
            self.assertEqual(sync.call_count, 3)
            row = self.rows()[name]
            self.assertEqual(row['status'], 'success')
            self.assertIsNone(row['next_run'])
            self.assertFalse(row['queued'])
