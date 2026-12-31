"""Exercise shared pages with the same isolated server and directory as title requests."""
from contextlib import closing
import unittest
from unittest.mock import patch

import test_jellyfin_titles as titles
from test_jellyfin_users import UID, OWNER
from test_keep import keep


class SharedPagesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = titles.TitleTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.owner = self.fixture.owner
        self.member = self.fixture.member
        self.directory = self.fixture.directory

    def csrf(self, client):
        return self.fixture.t.field(client.get('/preferences?fragment=1'), 'csrf_token')

    def test_shared_navigation_and_owner_boundary(self):
        tabs = ('general', 'users', 'notifications', 'connections', 'activity', 'jobs',
                'api-keys', 'api-reference', 'about')
        for tab in tabs:
            path = '/settings/' + tab
            with self.subTest(path=path):
                result = self.owner.get(path)
                self.assertEqual(result.status_code, 200)
                for other in tabs:
                    self.assertIn(f'href="/settings/{other}"', result.text)
                self.assertIn('id="preferences-dialog"', result.text)
                self.assertIn('href="/help"', result.text)
                self.assertIn('/static/keep-loading.js', result.text)
                self.assertEqual(self.member.get(path).status_code, 403)
        for client in (self.owner, self.member):
            for path in ('/', '/kept', '/preferences', '/help'):
                page = client.get(path)
                self.assertEqual(page.status_code, 200)
                self.assertIn('id="preferences-open"', page.text)
                if client is self.member:
                    self.assertNotIn('href="/settings/general"', page.text)
        self.assertEqual(self.owner.get('/library').status_code, 403)
        self.assertNotIn('href="/library"', self.owner.get('/kept').text)

    def test_preferences_and_announcements_are_private_to_each_account(self):
        for client, uid, mode in ((self.owner, OWNER, 'dark'), (self.member, UID, 'light')):
            data = dict(theme_mode=mode, action='email')
            path = '/preferences?fragment=1'
            self.assertEqual(client.post(path, data=data).status_code, 403)
            token = self.csrf(client)
            result = client.post(path, data=dict(data, csrf_token=token), follow_redirects=True)
            self.assertIn('Your preferences were saved.', result.text)
            self.assertIn(f'data-theme="{mode}"', client.get('/').text)
            self.assertEqual(self.directory.profile(uid)['theme_mode'], mode)
            self.assertFalse(keep.announcement_seen(uid))
            result = client.post('/api/announcements/seen', headers={'X-CSRF-Token': token},
                                 json={'version': keep.ANNOUNCEMENT_VERSION})
            self.assertEqual(result.status_code, 200)
            self.assertTrue(keep.announcement_seen(uid))
        self.assertEqual(self.directory.profile(OWNER)['theme_mode'], 'dark')
        self.directory.sql('UPDATE user_profiles SET session_version=session_version+1 WHERE plex_id=?', UID)
        self.assertEqual(self.member.post(path, data=dict(data, csrf_token=token)).status_code, 302)

    def test_connections_verify_paired_server_and_preserve_selection_on_failure(self):
        path = '/settings/connections'
        self.assertEqual(self.member.post(path, data=dict(action='collections',
                         csrf_token=self.csrf(self.member), collection_id='2')).status_code, 403)
        self.assertEqual(self.owner.post(path, data=dict(action='jellyfin')).status_code, 403)
        token = self.csrf(self.owner)
        def post(action, **kwargs):
            return self.owner.post(path, data=dict(action=action, csrf_token=token, **kwargs))
        self.assertEqual(post('save-plex', PLEX_SERVER_URL='http://wrong.test').status_code, 400)
        self.assertEqual(post('jellyfin').status_code, 200)
        self.assertIn('Shows to review', post('discover-collections').text)
        self.assertEqual(post('collections', collection_id='2').status_code, 200)
        self.assertEqual(keep.get_collections(), {2: 'Shows to review'})
        self.fixture.t.api['/api/media-server']['machineId'] = 'f' * 32
        self.assertIn('settings-error', post('collections', collection_id='1').text)
        self.assertEqual(keep.get_collections(), {2: 'Shows to review'})

    def test_shared_worker_and_server_specific_jobs(self):
        with patch.object(keep, 'release_store') as releases, \
             patch.object(keep, 'sync_plex_user_access', side_effect=AssertionError) as plex:
            releases.return_value.due.return_value = False
            self.directory.worker()
            releases.return_value.due.assert_called_once()
            plex.assert_not_called()
        keep.connection_monitor_once()
        jobs = {job['id']: job for job in keep.jobs_snapshot(read_only=True)['jobs']}
        self.assertEqual(set(jobs), keep.background_jobs.JOB_IDS - {
            'plex-access-sync', 'probe-plex', 'probe-tautulli'})
        records = keep.job_store().records()
        for job in ('onboarding-cleanup', 'jellyfin-access-sync', 'keep-expiry',
                    'probe-jellyfin', 'probe-maintainerr', 'connection-monitor'):
            self.assertEqual(records[job]['status'], 'success', job)
        self.assertEqual([o['seconds'] for o in jobs['jellyfin-access-sync']['interval_options']], [300, 600])

    def key(self, scopes):
        with closing(keep.attribution_db()) as db, db:
            api = keep.app.extensions['keep_api']
            token, _ = api.create_key(db, self.directory.profile(OWNER), 'Reader', scopes, 0)
        return {'Authorization': 'Bearer ' + token}

    def test_bearer_does_not_inherit_a_browser_identity(self):
        path = '/api/v1/status'
        self.assertEqual(self.owner.get(path).status_code, 401)
        key = self.key(['status:read'])
        client = keep.app.test_client()
        self.assertEqual(client.get(path, headers=key).status_code, 200)
        with patch.object(keep, 'verify_api_owner', side_effect=AssertionError) as verify:
            for endpoint in ('collections', 'media', 'keeps', 'keeps/1:' + titles.MOVIE):
                self.assertEqual(client.get('/api/v1/' + endpoint, headers=key).status_code, 403)
            verify.assert_not_called()
        self.assertEqual(client.get('/settings/general').status_code, 302)
        self.directory.sql('UPDATE user_profiles SET session_version=session_version+1 WHERE plex_id=?', OWNER)
        self.assertEqual(client.get(path, headers=key).status_code, 401)

    def test_api_uses_the_verified_catalog_and_keeps_separate_from_browser_sessions(self):
        client = keep.app.test_client()
        key = self.key(['media:read', 'collections:read', 'keeps:read', 'keeps:write'])
        self.fixture.enable_changes()
        movie = titles.MOVIE
        path = '/api/v1/keeps/1:' + movie
        self.assertEqual(client.get('/api/v1/collections', headers=key).json['data'],
                         [{'collection_id': 1, 'name': 'Leaving soon'}])
        self.assertEqual(client.get('/api/v1/media/1:123', headers=key).status_code, 404)
        media = client.get('/api/v1/media/1:' + movie, headers=key)
        self.assertEqual(media.json['data']['title'], 'North Shore')
        self.assertNotIn('/private/', media.text)
        self.assertNotIn('native', media.text)
        post = dict(headers={**key, 'Idempotency-Key': 'fixture-create-00001'},
                    json=dict(collection_id=1, media_id=movie))
        self.assertEqual(client.post('/api/v1/keeps', **post).status_code, 201)
        replay = client.post('/api/v1/keeps', **post)
        self.assertEqual(replay.headers.get('Idempotency-Replayed'), 'true')
        self.assertEqual(self.fixture.writes, ['protect', 'membership'])
        self.assertEqual(client.get(path, headers=key).json['data']['duration'], 'temporary')
        update = client.patch(path, headers={**key, 'Idempotency-Key': 'fixture-update-00001'},
                              json={'duration': 'indefinite'})
        self.assertEqual(update.status_code, 200)
        self.assertIsNone(self.fixture.schedule()['expires_at'])
        self.assertEqual(client.delete(path, headers={**key, 'Idempotency-Key': 'fixture-remove-00001'}).status_code, 204)
        self.assertEqual(self.fixture.writes, ['protect', 'membership', 'release'])
        self.assertEqual(client.get(path, headers=key).status_code, 404)

    def test_api_cannot_release_replaced_protection_or_change_servers(self):
        self.fixture.enable_changes()
        client = keep.app.test_client()
        key = self.key(['keeps:write', 'keeps:read'])
        path = '/api/v1/keeps/1:' + titles.MOVIE
        created = client.post('/api/v1/keeps', headers={**key, 'Idempotency-Key': 'fixture-create-00002'},
                              json=dict(collection_id=1, media_id=titles.MOVIE))
        self.assertEqual(created.status_code, 201)
        self.fixture.t.api[self.fixture.lookup][0]['id'] = 999
        self.assertEqual(client.get(path, headers=key).status_code, 404)
        result = client.delete(path, headers={**key, 'Idempotency-Key': 'fixture-remove-00002'})
        self.assertEqual(result.status_code, 409)
        self.fixture.t.api['/api/media-server']['machineId'] = 'f' * 32
        result = client.delete(path, headers={**key, 'Idempotency-Key': 'fixture-remove-00003'})
        self.assertEqual(result.status_code, 502)
        self.assertIsNotNone(self.fixture.schedule())
        self.assertEqual(self.fixture.writes, ['protect', 'membership'])
