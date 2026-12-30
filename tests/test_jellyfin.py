"""Isolated first-run checks. No Jellyfin, Plex or optional service is contacted."""
import json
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


class JellyfinSetupTests(unittest.TestCase):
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
        self.me = dict(Id=ADMIN, ServerId=SERVER, Name='Morgan', Policy=dict(IsAdministrator=True, IsDisabled=False))
        self.responses = {
            '/System/Info/Public': self.server,
            '/QuickConnect/Initiate': dict(Secret=SECRET, Code='032189'),
            '/QuickConnect/Connect': dict(Secret=SECRET, Authenticated=True),
            '/Users/AuthenticateWithQuickConnect': dict(AccessToken=TOKEN, User=dict(Id=ADMIN), ServerId=SERVER),
            '/Users/AuthenticateByName': dict(AccessToken=TOKEN, User=dict(Id=ADMIN), ServerId=SERVER),
            '/Users/Me': self.me,
            '/UserViews': dict(Items=[dict(Name='Movies', CollectionType='movies'),
                                      dict(Name='Shows', CollectionType='tvshows'),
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
        self.assertEqual(TOKEN in str(kwargs), path in ('/Users/Me', '/UserViews', '/Sessions/Logout'))
        self.assertEqual(method, 'GET' if path in ('/System/Info/Public', '/QuickConnect/Connect',
                                                     '/Users/Me', '/UserViews') else 'POST')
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
        self.assertEqual(self.paths[-1], '/Sessions/Logout')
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
                self.assertNotIn('/UserViews', self.paths)

    def test_bad_responses_and_failed_logout_are_visible_and_redacted(self):
        for payload in (reply({}, 302), requests.Timeout(SECRET), {'Items': [None]}, {'data': 'x' * 1048577}):
            self.start()
            self.responses['/UserViews'] = payload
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
        self.responses['/UserViews']['Items'][0]['Name'] = '<i>Movies</i>'
        self.assertIn(b'&lt;b&gt;Server&lt;/b&gt;', self.start().data)
        self.assertIn(b'&lt;i&gt;Movies&lt;/i&gt;', self.finish().data)
