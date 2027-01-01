"""Exercise shared pages with the same isolated server and directory as title requests."""
from contextlib import closing
import unittest
from unittest.mock import patch

import test_jellyfin_titles as titles
from test_jellyfin_users import UID, OWNER, SHOWS
from test_keep import keep
from test_leaving_forecast import rule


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
                if tab == 'connections':
                    self.assertNotIn('Tautulli', result.text)
                if tab == 'api-reference':
                    self.assertIn('data-server="Jellyfin"', result.text)
                if tab == 'notifications':
                    self.assertIn('Push alerts sent directly to your devices.', result.text)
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

    def test_faq_limits_recovery_to_the_jellyfin_owner(self):
        for client in (self.owner, self.member):
            with self.subTest(owner=client is self.owner):
                page = client.get('/help')
                self.assertEqual(page.status_code, 200)
                self.assertIn('Jellyfin Quick Connect', page.text)
                self.assertIn('Check approval', page.text)
                self.assertIn('another viewer’s watch can move the Leaving estimate', page.text)
                self.assertIn('Watching an episode can change the estimate for the whole show', page.text)
                self.assertIn('Marking a movie as watched in Jellyfin', page.text)
                self.assertEqual('Jellyfin can mark a short video' in page.text, client is self.owner)
                for text in ('Plex', 'Tautulli', 'watched percentage', 'faq-plex-reconnect',
                             'faq-recovery-unavailable', 'faq-recovery-docker', 'recover?method=docker',
                             'What if I remove my Pushover key', 'What if I can’t get a recovery code?',
                             'Choose a Seerr account for each local Keep user'):
                    self.assertNotIn(text, page.text)
                for text in ('data-faq-topic="account-recovery"', 'id="account-recovery"',
                             'faq-jellyfin-owner', 'faq-jellyfin-names', 'faq-recovery-device',
                             'faq-job-retries', 'Jellyfin account access runs every 5 or 10 minutes',
                             '/settings/notifications#account-recovery', 'Verify and save',
                             'Save Jellyfin', 'Server moved? Update address', 'original owner account',
                             'follow the Docker instructions', '10 minutes', 'private Telegram chat'):
                    self.assertEqual(text in page.text, client is self.owner, text)

    def test_jellyfin_email_faq_matches_saved_notification_settings(self):
        for enabled in (False, True, False):
            keep.connection_settings.save(dict(EMAIL_ENABLED='true' if enabled else 'false',
                SMTP_HOST='mail.test', SMTP_PORT='465', SMTP_SECURITY='ssl', SMTP_FROM='keep@example.test'))
            with self.subTest(enabled=enabled):
                owner = self.owner.get('/help').text
                member = self.member.get('/help').text
                self.assertNotIn('Plex', owner + member)
                services = owner.split('class="faq-service-list">')[1].split('</ul>')[0]
                self.assertIn('<strong>Jellyfin</strong>', services)
                self.assertNotIn('email', services.lower())
                self.assertIn('href="/settings/notifications?provider=email#notification-email"', owner)
                self.assertIn('With email on,', owner)
                self.assertIn('With email off,', owner)
                self.assertIn('verify another method before turning email off', owner)
                self.assertEqual('faq-email-setup' in owner, not enabled)
                for page in (owner, member):
                    self.assertEqual('Jellyfin sign-in doesn’t require email' in page, enabled)
                    self.assertEqual('select Verify email' in page, enabled)
                self.assertNotIn('How do I configure Jellyfin user defaults?', owner)
                for topic in ('faq-email-test', 'faq-email-recipients', 'enter your recovery address',
                              'email with encrypted SMTP'):
                    self.assertEqual(topic in owner, enabled, topic)
                for topic in ('faq-email-preferences', 'faq-email-reminders'):
                    self.assertEqual(topic in owner, enabled)
                    self.assertEqual(topic in member, enabled)
                self.assertEqual('data-faq-topic="notifications"' in member, enabled)
                self.assertEqual('id="notifications"' in member, enabled)
                for topic in ('faq-email-delivery', 'faq-email-setup', 'faq-email-test',
                              'faq-email-recipients', '/settings/notifications', 'SMTP', 'Account recovery'):
                    self.assertNotIn(topic, member)

    def test_faq_rules_use_jellyfin_fields_and_only_visible_libraries(self):
        self.fixture.t.rows[0]['title'] = 'Movies Leaving Jellyfin Soon'
        self.fixture.group.update(isActive=True, useRules=True, rules=[
            rule([6, 0], 5, 30 * 86400, 0, None, 1), rule([6, 5], 2, 0, 0, 0, 2),
            rule([6, 42], 2, False, 1, 1, 3)])
        show = dict(self.fixture.group, id=9, collectionId=2, libraryId=SHOWS, dataType='show', rules=[
            rule([6, 7], 5, 14 * 86400, 0, None, 4), rule([6, 16], 5, 7 * 86400, 0, 0, 5),
            rule([6, 15], 2, 0, 0, 0, 6), rule([6, 17], 2, 1, 1, 1, 7)])
        with (patch.object(keep, 'get_collections', return_value={1: 'Movies', 2: 'Shows'}),
              patch.object(keep.leaving_forecast, '_get_json', return_value=[self.fixture.group, show]),
              patch.object(keep.leaving_forecast, 'tautulli_thresholds', side_effect=AssertionError)):
            member = self.member.get('/api/leaving-criteria')
            owner = self.owner.get('/api/leaving-criteria')
        self.assertEqual(member.status_code, 200)
        self.assertEqual(owner.status_code, 200)
        self.assertEqual(member.json, [dict(name='Movies', kind='movie', watched_percent=None, paths=[
            'The movie was added to Jellyfin 30 days ago or earlier and Jellyfin reports 0 movie views.',
            'Jellyfin marks the movie as unwatched.'])])
        self.assertEqual(owner.json[:1], member.json)
        self.assertEqual(len(owner.json), 2)
        self.assertEqual(owner.json[1]['paths'], [
            'Jellyfin last recorded a view of the show 14 days ago or earlier, its newest episode was added '
            '7 days ago or earlier, and Jellyfin reports 0 episodes with play history.',
            'Jellyfin reports 1 episode play.'])

    def test_faq_omits_mismatched_rules_even_for_the_owner(self):
        group = dict(self.fixture.group, isActive=True, useRules=True, rules=[rule([6, 0], 5, 86400, 0, None, 1)])
        for change in (dict(mediaServerType='plex'), dict(libraryId=SHOWS), dict(dataType='show'),
                       dict(rules=[rule([0, 5], 2, 0, 0, None, 1)]),
                       dict(rules=[rule([4, 3], 2, 0, 0, None, 1)])):
            with self.subTest(change=change), patch.object(keep.leaving_forecast, '_get_json',
                                                          return_value=[dict(group, **change)]):
                self.assertEqual(self.owner.get('/api/leaving-criteria').status_code, 503)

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
            announcement = client.get('/').text.split('id="whats-new-dialog"', 1)[1].split('</dialog>', 1)[0]
            self.assertIn('Keep for Jellyfin', announcement)
            self.assertIn('Quick Connect', announcement)
            self.assertIn('All Keeps and My Keeps', announcement)
            self.assertNotIn('In Manage Library', announcement)
            self.assertEqual('Change the address Keep uses' in announcement, client is self.owner)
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
