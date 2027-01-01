"""Isolated first-run checks. No Jellyfin, Plex or optional service is contacted."""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from onboarding import Onboarding
from test_keep import keep


BASE = 'http://media.test:8096/jellyfin'
SERVER = 'a' * 32
ADMIN = 'b' * 32
SECRET = 'c' * 64
TOKEN = 'd' * 32
PASSWORD = 'synthetic-password'


def reply(payload, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload).encode()
    result._content_consumed = True
    return result


class JellyfinFixture(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Onboarding(str(Path(root.name) / 'setup.sqlite3'))
        self.code = self.store.issue()
        self.enterContext(patch.object(keep, 'onboarding', self.store))
        self.limit = self.enterContext(patch.object(keep, 'persistent_rate_limit', return_value=None))
        self.http = self.enterContext(patch.object(requests.Session, 'request', side_effect=self.respond))
        self.client = keep.app.test_client()
        with self.client.session_transaction() as session:
            session['csrf_token'] = 'csrf'
        self.server = dict(Id=SERVER, ProductName='Jellyfin Server', ServerName='Home Cinema', StartupWizardCompleted=True)
        self.me = dict(Id=ADMIN, ServerId=SERVER, Name='Morgan', Policy=dict(IsAdministrator=True, IsDisabled=False, EnableAllFolders=True))
        self.responses = {
            '/System/Info/Public': self.server,
            '/QuickConnect/Initiate': dict(Secret=SECRET, Code='032189'),
            '/QuickConnect/Connect': dict(Secret=SECRET, Authenticated=True),
            '/Users/AuthenticateWithQuickConnect': dict(AccessToken=TOKEN, User=dict(Id=ADMIN), ServerId=SERVER),
            '/Users/AuthenticateByName': dict(AccessToken=TOKEN, User=dict(Id=ADMIN), ServerId=SERVER),
            '/Users/Me': self.me,
            '/Library/MediaFolders': dict(Items=[dict(Id='1' * 32, Name='Movies', CollectionType='movies'),
                                      dict(Id='2' * 32, Name='Shows', CollectionType='tvshows'),
                                      dict(Name='Music collection', CollectionType='music')]),
            '/Sessions/Logout': reply({}, 204),
        }
        self.paths = []

    def respond(self, method, url, **kwargs):
        self.assertTrue(url.startswith(BASE + '/'))
        path = url[len(BASE):]
        self.paths.append(path)
        self.assertFalse(kwargs['allow_redirects'])
        self.assertTrue(kwargs['stream'])
        self.assertIn('DeviceId=', kwargs['headers']['Authorization'])
        self.assertEqual(TOKEN in str(kwargs), path in ('/Users/Me', '/Users', '/Library/MediaFolders',
                                                       '/Library/VirtualFolders', '/Sessions/Logout'))
        self.assertEqual(method, 'GET' if path in ('/System/Info/Public', '/QuickConnect/Connect',
                                                     '/Users/Me', '/Users', '/Library/MediaFolders',
                                                     '/Library/VirtualFolders') else 'POST')
        if path == '/Users/AuthenticateByName':
            self.assertEqual(kwargs['json'], {'Username': 'Morgan', 'Pw': PASSWORD})
        if path == '/Users/AuthenticateWithQuickConnect':
            self.assertEqual(kwargs['json'], {'Secret': SECRET})
        if path == '/QuickConnect/Connect':
            self.assertEqual(kwargs['params'], {'secret': SECRET})
        payload = self.responses[path]
        if isinstance(payload, Exception):
            raise payload
        return payload if isinstance(payload, requests.Response) else reply(payload)

    def start(self, **changes):
        data = dict(csrf_token='csrf', provider='jellyfin', bootstrap_code=self.code, jellyfin_url=BASE + '/')
        response = self.client.post('/setup', data={**data, **changes})
        match = re.search(r'name="flow" value="([^"]+)"', response.get_data(as_text=True))
        if match:
            self.key = match[1]
        return response

    def finish(self, action='check', **changes):
        data = dict(csrf_token='csrf', flow=self.key, action=action)
        if action == 'password':
            data.update(username='Morgan', password=PASSWORD)
        return self.client.post('/setup/jellyfin', data={**data, **changes})

    def assert_private(self, response):
        self.assertIn('no-store', response.headers['Cache-Control'])
        with self.client.session_transaction() as session:
            visible = response.get_data(as_text=True) + str(response.headers) + str(dict(session))
            self.assertNotIn('plex_user', session)
        for value in (SECRET, TOKEN, PASSWORD, self.code):
            self.assertNotIn(value, visible)
        self.assertFalse(self.store.owner())


class JellyfinSetupTests(JellyfinFixture):
    def test_quick_connect_bound_to_server_and_device_and_used_once(self):
        start = self.start()
        self.assert_private(start)
        self.assertIn(b'value="032189"', start.data)
        self.assertIn(b'id="copy-quick-code" type="button"', start.data)
        self.assertIn(b'Copy code', start.data)
        self.assertIn(b'aria-controls="quick-choice" checked', start.data)
        self.assertIn(b'aria-controls="password-choice"', start.data)
        self.assertIn(b'Change server', start.data)
        self.assertIn(b'/static/keep-jellyfin.js?v=', start.data)
        self.assertEqual(self.finish('poll').status_code, 200)
        result = self.finish(jellyfin_url='https://different.test/')
        self.assert_private(result)
        self.assertIn(b'Administrator verified', result.data)
        self.assertIn(b'Morgan', result.data)
        self.assertIn(b'Shows', result.data)
        self.assertNotIn(b'Music collection', result.data)
        self.assertIn(b'Connect Maintainerr', result.data)
        self.assertLess(result.text.index('Available libraries'), result.text.index('Connect Maintainerr'))
        self.assertNotIn('<details', result.text)
        self.assertIn('switch-server', result.text)
        self.assertEqual(self.paths[-1], '/Library/MediaFolders')
        self.assertEqual(len({c.kwargs['headers']['Authorization'].split(', Token=')[0]
                              for c in self.http.call_args_list}), 1)
        self.assertEqual(self.finish().status_code, 400)
        self.assertEqual(self.paths.count('/Users/AuthenticateWithQuickConnect'), 1)
        self.assertTrue(self.store.valid_code(self.code))

    def test_pending_code_cannot_trigger_authentication(self):
        self.start()
        self.responses['/QuickConnect/Connect']['Authenticated'] = False
        self.assertEqual(self.finish('poll').status_code, 204)
        self.assertIn(b'Waiting for approval', self.finish().data)
        self.assertNotIn('/Users/AuthenticateWithQuickConnect', self.paths)
        self.responses['/QuickConnect/Connect']['Authenticated'] = True
        self.assertIn(b'Administrator verified', self.finish().data)

    def test_disabled_quick_connect_allows_direct_sign_in(self):
        self.responses['/QuickConnect/Initiate'] = reply({}, 401)
        start = self.start()
        self.assertIn(b'Quick Connect is unavailable', start.data)
        self.assertNotIn(b'quick-form', start.data)
        self.assertNotIn(b'sign-in-method', start.data)
        self.assertIn(b'id="password-choice"', start.data)
        result = self.finish('password')
        self.assert_private(result)
        self.assertIn(b'Administrator verified', result.data)
        self.assertIn(b'Connect Maintainerr', result.data)
        self.client.get('/setup')
        self.assertEqual(self.paths[-1], '/Sessions/Logout')
        self.assertNotIn(PASSWORD, Path(self.store.path).read_bytes().decode('latin1'))

    def test_no_network_before_valid_setup_code_and_csrf(self):
        self.assertEqual(self.start(csrf_token='wrong').status_code, 403)
        self.assertIn(b'invalid or expired', self.start(bootstrap_code='wrong').data)
        self.assertEqual(self.start(provider='unknown').status_code, 400)
        self.limit.return_value = ('Slow down', 429)
        self.assertEqual(self.start().status_code, 429)
        self.http.assert_not_called()

    def test_server_address_boundary(self):
        for bad in ('file:///tmp', 'http://user:password@example.test', 'http://test:99999',
                    'http://a.test/?key=value', 'https://a.test/#title', 'http://a.test/../',
                    'http://a.test/\\other', 'https://bad host', 'http://host:0'):
            with self.subTest(url=bad):
                self.assertEqual(self.start(jellyfin_url=bad).status_code, 400)
        self.http.assert_not_called()

    def test_invalid_or_changed_server_never_receives_credentials(self):
        self.server['StartupWizardCompleted'] = False
        self.assertEqual(self.start().status_code, 400)
        self.server['StartupWizardCompleted'] = True
        self.start()
        self.server['Id'] = 'e' * 32
        self.assertIn(b'server changed', self.finish('password').data)
        self.assertNotIn('/Users/AuthenticateByName', self.paths)

    def test_authentication_is_browser_bound_and_expires_on_code_rotation(self):
        self.start()
        other = keep.app.test_client()
        with other.session_transaction() as session:
            session['csrf_token'] = 'other'
        self.assertEqual(other.post('/setup/jellyfin', data=dict(csrf_token='other', action='check',
                                                                 flow=self.key)).status_code, 400)
        self.assertEqual(self.finish(csrf_token='other').status_code, 403)
        self.store.issue()
        self.assertEqual(self.finish().status_code, 400)
        self.assertEqual(self.paths, ['/System/Info/Public', '/QuickConnect/Initiate'])

    def test_wrong_disabled_or_ambiguous_identity_never_reads_libraries(self):
        for change in [dict(Policy={}), dict(Policy=dict(IsAdministrator=1, IsDisabled=False)),
                       dict(Policy=dict(IsAdministrator=True, IsDisabled=True)),
                       dict(Policy=dict(IsAdministrator=False, IsDisabled=False)),
                       dict(ServerId='1' * 32), dict(Id='2' * 32)]:
            with self.subTest(change=change):
                self.start()
                self.responses['/Users/Me'] = {**self.me, **change}
                result = self.finish('password')
                self.assertEqual(result.status_code, 400)
                self.assert_private(result)
                self.assertEqual(self.paths[-1], '/Sessions/Logout')
                self.assertNotIn('/Library/MediaFolders', self.paths)

    def test_bad_responses_and_failed_logout_are_visible_and_redacted(self):
        for payload in (reply({}, 302), requests.Timeout(SECRET), {'Items': [None]}, {'data': 'x' * 1048577}):
            self.start()
            self.responses['/Library/MediaFolders'] = payload
            result = self.finish()
            self.assertEqual(result.status_code, 400)
            self.assert_private(result)
            self.assertEqual(self.paths[-1], '/Sessions/Logout')
        self.start()
        self.responses['/Sessions/Logout'] = reply({}, 500)
        self.assertIn(b'Revoke', self.finish().data)

    def test_no_jellyfin_switch_on_established_plex_install(self):
        self.start()
        self.store.claim(keep.bootstrap_digest(self.code), '7')
        before = self.http.call_count
        self.assertEqual(self.finish().status_code, 302)
        self.assertEqual(self.start().status_code, 302)
        self.assertEqual(self.http.call_count, before)
        self.assertEqual(self.store.owner(), '7')
        self.assertNotIn(b'Jellyfin', self.client.get('/login').data)

    def test_plex_is_still_the_default_for_existing_bootstrap_forms(self):
        with patch.object(keep, 'begin_plex_flow', return_value='plex') as plex:
            self.assertEqual(self.client.post('/setup', data=dict(csrf_token='csrf', bootstrap_code=self.code)).data, b'plex')
            plex.assert_called_once_with('bootstrap', {'bootstrap': keep.bootstrap_digest(self.code)})
        self.http.assert_not_called()

    def test_expired_quick_connect_replaces_challenge_and_allows_password(self):
        self.start()
        old = self.key
        self.responses['/QuickConnect/Connect'] = reply({}, 404)
        result = self.finish()
        self.assertIn(b'code expired', result.data)
        self.assertNotIn(b'quick-form', result.data)
        self.key = re.search(r'name="flow" value="([^"]+)"', result.get_data(as_text=True))[1]
        self.assertNotEqual(self.key, old)
        self.assertEqual(self.finish(flow=old).status_code, 400)
        self.assertIn(b'Administrator verified', self.finish('password').data)

    def test_start_over_invalidates_the_pending_browser_challenge(self):
        self.start()
        self.client.get('/setup')
        self.assertEqual(self.finish().status_code, 400)
        self.assertNotIn('/QuickConnect/Connect', self.paths)

    def test_wrong_password_does_not_echo_server_errors_or_break_retry(self):
        self.start()
        self.responses['/Users/AuthenticateByName'] = reply({'message': PASSWORD}, 401)
        result = self.finish('password')
        self.assert_private(result)
        self.assertIn(b'Check your username', result.data)
        self.assertIn(b'action="/setup"', result.data)
        self.assertIn(b'quick-form', self.start().data)

    def test_server_and_library_names_are_escaped(self):
        self.server['ServerName'] = '<b>Server</b>'
        self.responses['/Library/MediaFolders']['Items'][0]['Name'] = '<i>Movies</i>'
        self.assertIn(b'&lt;b&gt;Server&lt;/b&gt;', self.start().data)
        self.assertIn(b'&lt;i&gt;Movies&lt;/i&gt;', self.finish().data)


class PairingTests(JellyfinFixture):
    address = 'http://maintainerr.test:6246/base'

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.multiple(keep, KEEP_DB_PATH=self.store.path, PLEX_OWNER_ID='',
                                        connection_settings=None, onboarding=None, PLEX_CLIENT_IDENTIFIER='test',
                                        PLEX_SERVER_URL='', PLEX_ADMIN_TOKEN='', PLEX_MACHINE_IDENTIFIER='',
                                        COLLECTIONS={}, EMAIL_ENABLED='false'))
        with patch.object(keep.api_v1, "ApiV1"):
            keep.initialize_application_schema()
            keep.api_v1.initialize_schema(keep)
        self.store = keep.onboarding
        self.rows = [
            dict(id=1, title='Leaving soon', mediaServerType='jellyfin', type='movie', libraryId='1' * 32),
            dict(id=2, title='Shows to review', mediaServerType='jellyfin', type='show', libraryId='2' * 32),
        ]
        self.api = {'/api/media-server/type': {'type': 'jellyfin'}, '/api/media-server': {'machineId': SERVER},
                    '/api/collections': self.rows}
        for cid in (1, 2):
            for kind in ('media', 'exclusions'):
                self.api[f'/api/collections/{kind}/{cid}/content/1?size=100'] = dict(totalSize=0, items=[])
        self.probe = self.enterContext(patch('service_discovery.read_service', side_effect=self.maintainerr))

    def maintainerr(self, url, *, deadline):
        self.assertTrue(url.startswith(self.address + '/api/'))
        self.assertGreater(deadline, 0)
        return json.dumps(self.api[url[len(self.address):]]).encode()

    @staticmethod
    def field(page, name):
        return re.search(fr'name="{name}" value="([^"]+)"', page.get_data(as_text=True))[1]

    def pair(self, page, action='discover', **changes):
        params = dict(action=action, csrf_token=self.field(page, 'csrf_token'), flow=self.field(page, 'flow'))
        if action == 'discover':
            params['maintainerr_url'] = self.address + '/'
        return self.client.post('/setup/maintainerr', data={**params, **changes})

    def verified(self, method='check'):
        self.start()
        return self.finish(method)

    def test_setup_persists_verified_identity_and_selection_and_supports_sign_in(self):
        page = self.verified()
        self.assertIn(b'Connect Maintainerr', page.data)
        choices = self.pair(page)
        self.assert_private(choices)
        self.assertIn(b'Choose collections', choices.data)
        completed = self.pair(choices, 'finish', collection='2', maintainerr_url='http://wrong.test/')
        self.assertIn(b'Setup verified', completed.data)
        self.assertIn(b'Shows to review', completed.data)
        self.assertNotIn(b'Leaving soon', completed.data)
        self.assertNotIn(b'Plex', completed.data)
        self.assertEqual(self.store.owner(), 'jellyfin:' + ADMIN)
        self.assertFalse(self.store.pending())
        self.assertFalse(self.store.valid_code(self.code))
        self.assertEqual(keep.get_collections(), {2: 'Shows to review'})
        self.assertEqual(keep.connection_settings.get('MAINTAINERR_URL'), self.address)
        self.assertEqual(self.probe.call_count, 6)
        with self.store.db(write=False) as db:
            self.assertEqual(db.execute('SELECT auth_type FROM user_profiles').fetchall(), [('jellyfin',)])
            self.assertFalse(db.execute('SELECT 1 FROM plex_flows').fetchone())
        with self.client.session_transaction() as session:
            for secret in (TOKEN, PASSWORD, SECRET, self.code):
                self.assertNotIn(secret, str(dict(session)) + completed.text)
        self.assertEqual(self.pair(choices, 'finish', collection='1').status_code, 403)
        self.assertEqual(self.client.post('/settings/connections/plex/connect').status_code, 403)
        self.assertEqual(self.client.get('/api/media').status_code, 403)
        self.assertEqual(self.client.get('/health').status_code, 200)
        self.assertIn('id="leaving-total"', self.client.get('/').text)
        self.client.get('/logout')
        self.assertEqual(self.client.get('/').location, '/login')
        login = self.client.get('/login')
        self.assertIn('Sign in with Jellyfin', login.text)
        self.assertNotIn('Plex', login.text)
        csrf = self.field(login, 'csrf_token')
        challenge = self.client.post('/login/jellyfin', data={'csrf_token': csrf})
        self.assertNotIn('Change server', challenge.text)
        self.key = self.field(challenge, 'flow')
        self.assertEqual(self.finish('password', csrf_token=csrf).location, '/')
        self.assertIn('id="leaving-total"', self.client.get('/').text)
        self.api['/api/media-server/type']['type'] = 'plex'
        self.assertIn('instance connected to Jellyfin', self.client.get('/').text)
        self.api['/api/media-server/type']['type'] = 'jellyfin'
        self.rows[1]['title'] = 'Replaced'
        self.assertIn('changed or is unavailable', self.client.get('/').text)
        self.me['Policy']['IsAdministrator'] = False
        self.assertEqual(self.client.get('/').status_code, 403)
        self.assertEqual(self.client.get('/').location, '/login')

    def test_expired_pairing_is_unusable_and_worker_closes_the_device_once(self):
        page = self.verified()
        with patch.object(keep, '_background_maintenance_once'):
            keep.background_maintenance_once({})
            self.assertNotIn('/Sessions/Logout', self.paths)
            with self.store.db() as db:
                db.execute("UPDATE plex_flows SET expires=expires-605 WHERE purpose='pair-jellyfin'")
            self.assertEqual(self.pair(page).status_code, 302)
            self.assertNotIn('/Sessions/Logout', self.paths)
            keep.background_maintenance_once({})
            keep.background_maintenance_once({})
        self.assertEqual(self.paths.count('/Sessions/Logout'), 1)
        self.assertFalse(self.store.owner())
        self.probe.assert_not_called()

    def test_worker_never_sends_expired_device_token_to_a_replacement_server(self):
        self.verified()
        with self.store.db() as db:
            db.execute("UPDATE plex_flows SET expires=expires-605 WHERE purpose='pair-jellyfin'")
        self.server['Id'] = 'e' * 32
        with patch.object(keep, '_background_maintenance_once'), self.assertLogs(keep.app.logger, 'WARNING'):
            keep.background_maintenance_once({})
        self.assertNotIn('/Sessions/Logout', self.paths)
        self.assertIsNone(self.store.expired_jellyfin_pairing())

    def test_another_administrator_cannot_replace_the_owner_on_sign_in(self):
        self.pair(self.pair(self.verified()), 'finish', collection='1')
        saved = self.store.jellyfin_connection()
        self.client.get('/logout')
        csrf = self.field(self.client.get('/login'), 'csrf_token')
        challenge = self.client.post('/login/jellyfin', data={'csrf_token': csrf})
        self.key = self.field(challenge, 'flow')
        self.me['Id'] = self.responses['/Users/AuthenticateByName']['User']['Id'] = '7' * 32
        self.assertEqual(self.finish('password', csrf_token=csrf).status_code, 403)
        self.assertEqual(self.client.get('/').location, '/login')
        self.assertEqual(self.store.jellyfin_connection(), saved)
        # Close the temporary member session before rechecking the saved owner's identity.
        self.assertEqual(self.paths[-3:], ['/Sessions/Logout', '/System/Info/Public', '/Users/Me'])

    def test_configured_email_is_checked_before_commit_and_can_be_retried(self):
        keep.connection_settings.save(dict(EMAIL_ENABLED='true', SMTP_HOST='smtp.test',
                                            SMTP_FROM='sender@example.test'))
        choices = self.pair(self.verified())
        with patch.object(keep, 'test_smtp_connection', side_effect=[OSError(SECRET), None]) as smtp:
            failed = self.pair(choices, 'finish', collection='1')
            self.assertIn('Check the configured email service', failed.text)
            self.assert_private(failed)
            self.assertFalse(keep.get_collections())
            done = self.pair(failed, 'finish', collection='1')
            self.assertIn('SMTP verified', done.text)
            self.assertEqual(smtp.call_count, 2)

    def test_provider_and_machine_mismatch_do_not_offer_collections(self):
        page = self.verified('password')
        self.api['/api/media-server/type']['type'] = 'plex'
        wrong = self.pair(page)
        self.assertIn(b'instance connected to Jellyfin', wrong.data)
        self.assertEqual(self.probe.call_count, 1)
        self.api['/api/media-server/type']['type'] = 'jellyfin'
        self.api['/api/media-server']['machineId'] = 'f' * 32
        other = self.pair(wrong)
        self.assertIn(b'different media server', other.data)
        self.assertNotIn(b'Leaving soon', other.data)
        self.assert_private(other)
        self.assertFalse(keep.connection_settings.get('MAINTAINERR_URL'))
        self.assertNotIn(PASSWORD.encode(), Path(self.store.path).read_bytes())

    def test_invalid_address_wrong_csrf_stale_form_and_expired_bootstrap(self):
        page = self.verified()
        self.assertEqual(self.pair(page, csrf_token='wrong').status_code, 403)
        invalid = self.pair(page, maintainerr_url='https://account:password@example.test/')
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.pair(page).status_code, 302)
        self.store.issue()
        self.assertEqual(self.pair(invalid).status_code, 400)
        self.probe.assert_not_called()
        self.assertFalse(self.store.owner())

    def test_unsupported_types_and_unauthorized_libraries_are_excluded(self):
        self.me['Policy'].update(EnableAllFolders=False, EnabledFolders=['1' * 32])
        self.rows += [dict(self.rows[0], id=3, mediaServerType='plex'),
                      dict(self.rows[0], id=4, type='season'),
                      dict(self.rows[0], id=5, libraryId='f' * 32),
                      dict(self.rows[0], id=6, type='show')]
        choices = self.pair(self.verified())
        self.assertEqual(choices.text.count('name="collection"'), 1)
        for selection in ([], ['1', '1'], ['2'], ['4'], ['6']):
            choices = self.pair(choices, 'finish', collection=selection)
            self.assertEqual(choices.status_code, 400)
            self.assertFalse(self.store.owner())
        self.assertEqual(self.pair(choices, 'finish', collection='1').status_code, 200)

    def test_refuses_changed_membership_and_stale_identity_at_finish(self):
        choices = self.pair(self.verified())
        self.rows[0]['title'] = 'Replacement'
        changed = self.pair(choices, 'finish', collection='1')
        self.assertIn(b'collections changed', changed.data)
        self.assertIn(b'0 selected', changed.data)
        self.assert_private(changed)
        self.api['/api/media-server']['machineId'] = 'e' * 32
        changed = self.pair(changed, 'finish', collection='2')
        self.assertIn(b'different media server', changed.data)
        self.me['Policy']['IsAdministrator'] = False
        revoked = self.pair(changed, 'finish', collection='2')
        self.assertIn(b'active Jellyfin administrator', revoked.data)
        self.assertFalse(self.store.owner())
        self.assertEqual(keep.get_collections(), {})

    def test_no_collections_and_offline_are_recoverable(self):
        page = self.verified()
        self.api['/api/collections'] = []
        empty = self.pair(page)
        self.assertIn(b'No compatible collections', empty.data)
        with patch('service_discovery.read_service', side_effect=requests.Timeout(SECRET)):
            failed = self.pair(empty)
        self.assert_private(failed)
        self.assertIn('couldn’t verify Maintainerr', failed.text)
        self.api['/api/collections'] = self.rows
        choices = self.pair(failed)
        edit = self.pair(choices, 'edit')
        self.assertIn(self.address, edit.text)
        self.assertIn(b'Setup verified', self.pair(self.pair(edit), 'finish', collection='1').data)

    def test_atomic_claim_rolls_back_if_configuration_write_fails(self):
        choices = self.pair(self.verified())
        with self.store.db() as db:
            db.execute("""CREATE TRIGGER reject_save BEFORE INSERT ON connection_settings
                          BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
        result = self.pair(choices, 'finish', collection='2')
        self.assert_private(result)
        self.assertTrue(self.store.valid_code(self.code))
        self.assertFalse(self.store.jellyfin_connection())
        with self.store.db() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM user_profiles').fetchone())
            db.execute('DROP TRIGGER reject_save')
        self.assertIn(b'Setup verified', self.pair(result, 'finish', collection='1').data)

    def configure_plex_owner(self):
        self.store.claim(keep.bootstrap_digest(self.code), '12345')
        user = dict(id='12345', username='Morgan', email='', thumb='')
        keep.remember_plex_user(user, access_verified=True)
        with self.client.session_transaction() as session:
            session['plex_user'] = user
        keep.connection_settings.save(dict(PLEX_SERVER_URL='https://plex.test',
            PLEX_MACHINE_IDENTIFIER='machine', PLEX_ADMIN_TOKEN='private'), plex_override=True)

    def test_plex_library_preview_failure_does_not_block_or_disclose_unverified_names(self):
        self.configure_plex_owner()
        identity = b'<MediaContainer machineIdentifier="machine"/>'
        row = b'<Directory key="1" type="movie" title="Unverified"/>'
        for replies in (
            [requests.Timeout(SECRET)],
            [b'<MediaContainer machineIdentifier="other"/>'],
            [identity, b'<MediaContainer machineIdentifier="other">' + row + b'</MediaContainer>'],
            [identity, b'<MediaContainer size="2">' + row + b'</MediaContainer>'],
            [identity, b'<MediaContainer>' + row + row + b'</MediaContainer>'],
        ):
            with patch('service_discovery.read_service', side_effect=replies):
                page = self.client.get('/setup')
            self.assertIn('couldn’t load the Plex library list', page.text)
            self.assertNotIn('Unverified', page.text)
            self.assertNotIn(SECRET, page.text)
            self.assertIn('Find collections', page.text)
            self.assertTrue(self.store.pending())
        with patch('service_discovery.read_service', side_effect=[identity, b'<MediaContainer size="0"/>']):
            self.assertIn('No movie or TV libraries', self.client.get('/setup').text)

    def test_plex_uses_the_same_picker_without_jellyfin_or_optional_services(self):
        self.configure_plex_owner()
        catalog = b"""<MediaContainer size="3">
            <Directory key="1" type="movie" title="Films &amp; more"><Location path="/private/movies"/></Directory>
            <Directory key="2" type="show" title="Kids &lt;TV&gt;"/>
            <Directory key="3" type="artist" title="Music"/>
        </MediaContainer>"""
        with patch('service_discovery.read_service', side_effect=[
                b'<MediaContainer machineIdentifier="machine"/>', catalog]) as read:
            page = self.client.get('/setup')
        self.assertEqual([c.args[0] for c in read.call_args_list],
                         ['https://plex.test/identity', 'https://plex.test/library/sections'])
        self.assertEqual(len({c.kwargs['deadline'] for c in read.call_args_list}), 1)
        for call in read.call_args_list:
            self.assertEqual(call.args[1]['X-Plex-Token'], 'private')
        self.assertLess(page.text.index('Available libraries'), page.text.index('Connect Maintainerr'))
        self.assertIn('Films &amp; more', page.text)
        self.assertIn('Kids &lt;TV&gt;', page.text)
        self.assertIn('switch-server', page.text)
        for hidden in ('Music', 'private', '<details', 'Setup checklist', 'setup-finish'):
            self.assertNotIn(hidden, page.text)
        self.assertIn(b'Connect Maintainerr', page.data)
        self.assertNotIn(b'Jellyfin', page.data)
        wrong = self.pair(page)
        self.assertIn('instance connected to Plex', wrong.text)
        self.api['/api/media-server/type']['type'] = 'plex'
        self.api['/api/media-server']['machineId'] = 'machine'
        self.rows[0].update(mediaServerType='plex', libraryId='1')
        choices = self.pair(wrong)
        self.assertIn('Films &amp; more', choices.text)
        self.assertNotIn('Shows to review', choices.text)
        with patch.object(keep, 'test_plex') as probe:
            result = self.pair(choices, 'finish', collection='1')
        probe.assert_called_once_with('https://plex.test', 'private', 'machine')
        self.assertIn('Setup verified', result.text)
        self.assertFalse(self.store.pending())
        self.assertEqual(self.store.owner(), '12345')
        self.assertEqual(keep.get_collections(), {1: 'Leaving soon'})
        self.http.assert_not_called()
