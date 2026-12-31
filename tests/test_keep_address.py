"""Exercise both owners through real Keep requests, with isolated media servers."""
import os
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from test_keep import keep
import test_jellyfin as jellyfin

LAN = 'http://192.168.50.10:15000'
PUBLIC = 'https://keep.example.test'
SECOND = 'https://other.example.test:8443'


class KeepAddressTests(unittest.TestCase):
    def setUp(self):
        t = self.t = jellyfin.PairingTests('test_no_collections_and_offline_are_recoverable')
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.client = t.client
        self.enterContext(patch.dict(os.environ, KEEP_URL=LAN))
        self.enterContext(patch.dict(keep.app.config, KEEP_TRANSPORT_MODE='lan-http',
                                     SESSION_COOKIE_SECURE=False))
        self.pin = Mock()
        self.pin.json.return_value = {'id': 123, 'code': 'pin', 'authToken': 'token'}
        self.enterContext(patch.object(keep.requests, 'post', return_value=self.pin))
        self.enterContext(patch.object(keep.requests, 'get', return_value=self.pin))
        self.identity = self.enterContext(patch.object(keep, 'get_plex_user',
            return_value=dict(id='7', username='Morgan', thumb='', email='owner@example.test')))
        self.enterContext(patch.object(keep, 'owned_plex_servers', return_value=[
            dict(id='machine', name='Movies', token='token', urls=['https://plex.example.test'])]))

    def csrf(self, url):
        with self.client.session_transaction(base_url=url) as session:
            return session.setdefault('csrf_token', 'test-' + url)

    def setup_page(self, provider, url=LAN):
        return self.client.post('/setup', base_url=url, data=dict(bootstrap_code=self.t.code,
            provider=provider, jellyfin_url=jellyfin.BASE, csrf_token=self.csrf(url)))

    def submit(self, source, target, action, **params):
        data = dict(mode='local' if target == LAN else 'public', public_url=target,
                    revision=self.t.store.keep_address(os.environ['KEEP_URL'])['revision'],
                    csrf_token=self.csrf(source), action=action)
        return self.client.post('/keep-address', base_url=source, data={**data, **params})

    def proof(self, source, target):
        challenge = self.submit(source, target, 'test')
        self.assertEqual(challenge.status_code, 200, challenge.text[:200])
        key = challenge.json['key']
        path = urlsplit(challenge.json['url']).path
        self.assertEqual(self.client.get(path, base_url='https://wrong.example.test').status_code, 404)
        checked = self.client.get(path, base_url=target)
        self.assertNotIn('Set-Cookie', checked.headers)
        if target == LAN:
            self.assertTrue(checked.location.startswith(source + '/settings/general#local-check=' + key + '.'))
            proof = checked.location.split('.')[-1]
        else:
            self.assertEqual(checked.headers['Access-Control-Allow-Origin'], source)
            proof = checked.json['proof']
        data = dict(key=key, proof=proof)
        self.assertEqual(self.submit(source, target, 'verify', **data).json, {'target': target})
        return data

    def start(self, source, target):
        proof = self.proof(source, target)
        result = self.submit(source, target, 'continue', **proof)
        self.assertEqual(result.status_code, 303, result.text[:200])
        self.assertTrue(result.location.startswith(target + '/keep-address/start#'))
        self.assertEqual(self.submit(source, target, 'continue', **proof).status_code, 400)
        options = dict(base_url=target, headers={'Origin': target},
                       data={'key': urlsplit(result.location).fragment})
        path = '/keep-address/start'
        self.assertEqual(self.client.post(path, **{**options, 'headers': {'Origin': source}}).status_code, 400)
        login = self.client.post(path, **options)
        self.assertEqual('; Secure' in login.headers['Set-Cookie'], target != LAN)
        self.assertEqual(self.client.post(path, **options).status_code, 400)
        self.assertEqual(keep.connection_value('KEEP_URL'), source)
        return login

    def plex(self, page, url):
        callback = parse_qs(urlsplit(page.location).fragment.lstrip('?'))['forwardUrl'][0]
        self.assertTrue(callback.startswith(url + '/auth/plex/callback?'))
        return self.client.get(callback)

    def pair(self, page, url):
        def post(page, path, action, **extra):
            return self.client.post(path, base_url=url, data=dict(csrf_token=self.t.field(page, 'csrf_token'),
                flow=self.t.field(page, 'flow'), action=action, **extra))
        verified = post(page, '/setup/jellyfin', 'check')
        if self.t.store.owner():
            return verified
        choices = post(verified, '/setup/maintainerr', 'discover', maintainerr_url=self.t.address)
        self.assertEqual(keep.connection_value('KEEP_URL'), LAN)
        return post(choices, '/setup/maintainerr', 'finish', collection='1')

    def check_links(self, target):
        self.assertEqual(keep.connection_value('KEEP_URL'), target)
        self.assertEqual(keep.notification_runtime()._url(), target)
        with patch.object(keep, 'send_email') as mail:
            for reset in (True, False):
                keep.send_local_setup_email(dict(display_name='Morgan', email='owner@example.test'),
                                            'sample', reset=reset)
                self.assertIn(target + '/auth/local/setup/sample', mail.call_args.args[-1])
        with keep.app.test_request_context('/'):
            self.assertIn(target + '/auth/local/setup/sample', keep.private_setup_link('sample').get_data(as_text=True))

    def test_plex_setup_public_domain_change_and_return_to_lan(self):
        self.assertIn('Shared Docker network', self.setup_page('plex').text)
        result = self.plex(self.start(LAN, PUBLIC), PUBLIC)
        self.assertEqual(result.location, '/settings/connections/plex/select')
        self.check_links(PUBLIC)
        with self.t.store.db() as db:
            db.execute('UPDATE installation SET complete=1')
        for source, target in ((PUBLIC, SECOND), (SECOND, LAN)):
            self.assertIn('Change address', self.client.get('/settings/general', base_url=source).text)
            result = self.plex(self.start(source, target), target)
            self.assertEqual(result.location, '/settings/general')
            self.assertEqual('; Secure' in result.headers['Set-Cookie'], target != LAN)
            self.assertEqual(self.client.get('/login', base_url=source).status_code, 400)
            self.check_links(target)

    def test_jellyfin_setup_public_domain_change_and_return_to_lan(self):
        self.assertIn('http://keep-app:5000', self.setup_page('jellyfin').text)
        result = self.pair(self.start(LAN, PUBLIC), PUBLIC)
        self.assertIn('Setup verified', result.text)
        self.check_links(PUBLIC)
        saved = self.t.store.jellyfin_connection()
        for source, target in ((PUBLIC, SECOND), (SECOND, LAN)):
            self.assertIn('Change address', self.client.get('/settings/general', base_url=source).text)
            result = self.pair(self.start(source, target), target)
            self.assertEqual(result.location, '/settings/general')
            self.assertEqual('; Secure' in result.headers['Set-Cookie'], target != LAN)
            self.assertEqual(self.t.store.jellyfin_connection(), saved)
            self.check_links(target)

    def test_local_jellyfin_then_public_address_and_operator_reset(self):
        self.setup_page('jellyfin')
        self.assertIn('Setup verified', self.pair(self.submit(LAN, LAN, 'continue'), LAN).text)
        self.check_links(LAN)
        self.assertEqual(self.pair(self.start(LAN, PUBLIC), PUBLIC).location, '/settings/general')
        self.check_links(PUBLIC)
        self.t.store.reset_address()
        self.check_links(LAN)
        self.assertEqual(self.client.get('/health', base_url='http://127.0.0.1:5000').status_code, 200)

    def test_preconfigured_https_skips_address_step_and_keeps_existing_port(self):
        with patch.dict(os.environ, KEEP_URL=PUBLIC, KEEP_PORT='8788'), patch.dict(
                keep.app.config, KEEP_TRANSPORT_MODE='https', SESSION_COOKIE_SECURE=True):
            page = self.setup_page('jellyfin', PUBLIC)
            self.assertIn('Quick Connect', page.text)
            self.assertNotIn('Shared Docker network', page.text)
            self.assertEqual(keep.keep_address.local_url(PUBLIC), 'http://127.0.0.1:8788')
            self.assertEqual(self.setup_page('plex', PUBLIC).status_code, 302)

    def test_bad_targets_cross_browser_expiry_and_wrong_owner_preserve_address(self):
        self.assertEqual(self.submit(LAN, PUBLIC, 'test').status_code, 403)
        self.setup_page('plex')
        for bad in ('http://example.test', 'https://example.test/path', 'https://user@example.test',
                    'https://keep.example.test?x', 'https://127.0.0.1', 'https://example.test:0'):
            self.assertEqual(self.submit(LAN, bad, 'test').status_code, 400)
        self.assertEqual(self.submit(LAN, PUBLIC, 'test', csrf_token='other').status_code, 403)
        good = self.proof(LAN, PUBLIC)
        self.assertEqual(self.submit(LAN, SECOND, 'continue', **good).status_code, 400)
        self.assertEqual(self.submit(LAN, PUBLIC, 'verify', key=good['key'], proof='wrong').status_code, 400)
        with self.client.session_transaction(base_url=LAN) as session:
            session['csrf_token'] = 'another-browser'
        self.assertEqual(self.submit(LAN, PUBLIC, 'verify', **good).status_code, 403)
        self.setup_page('plex')
        result = self.plex(self.submit(LAN, LAN, 'continue'), LAN)
        self.assertEqual(result.location, '/settings/connections/plex/select')
        with self.t.store.db() as db:
            db.execute('UPDATE installation SET complete=1')
        page = self.start(LAN, PUBLIC)
        self.identity.return_value['id'] = '8'
        self.assertEqual(self.plex(page, PUBLIC).status_code, 403)
        self.check_links(LAN)
        page = self.start(LAN, PUBLIC)
        self.t.store.reset_address()
        self.assertEqual(self.plex(page, PUBLIC).status_code, 400)
        self.check_links(LAN)

    def test_existing_https_owner_can_change_domain_without_enabling_loopback(self):
        with patch.dict(os.environ, KEEP_URL=PUBLIC, KEEP_PORT='8788'), patch.dict(
                keep.app.config, KEEP_TRANSPORT_MODE='https', SESSION_COOKIE_SECURE=True):
            self.assertEqual(self.plex(self.setup_page('plex', PUBLIC), PUBLIC).status_code, 302)
            with self.t.store.db() as db:
                db.execute('UPDATE installation SET complete=1')
            page = self.client.get('/settings/general', base_url=PUBLIC)
            self.assertIn('http://127.0.0.1:8788', page.text)
            self.assertIn('http://keep-app:5000', page.text)
            self.assertEqual(self.submit(PUBLIC, LAN, 'test').status_code, 400)
            self.assertEqual(self.plex(self.start(PUBLIC, SECOND), SECOND).location, '/settings/general')
            self.check_links(SECOND)
            self.assertEqual(os.environ['KEEP_URL'], PUBLIC)
            self.t.store.reset_address()
            self.check_links(PUBLIC)

    def test_jellyfin_non_owner_and_offline_server_leave_existing_address_intact(self):
        self.setup_page('jellyfin')
        self.pair(self.submit(LAN, LAN, 'continue'), LAN)
        saved = self.t.store.jellyfin_connection()
        login = self.start(LAN, PUBLIC)
        with patch.object(keep.JellyfinClient, 'authenticate', return_value=dict(member={}, token='temporary')), \
             patch.object(keep.JellyfinClient, 'logout') as logout:
            self.assertEqual(self.pair(login, PUBLIC).status_code, 403)
            logout.assert_called_once_with('temporary')
        login = self.start(LAN, PUBLIC)
        self.t.responses['/System/Info/Public'] = jellyfin.reply({}, 503)
        self.assertEqual(self.pair(login, PUBLIC).status_code, 400)
        self.assertEqual(self.t.store.jellyfin_connection(), saved)
        self.check_links(LAN)

    def test_offline_optional_mail_does_not_gate_address_or_leave_old_links(self):
        self.setup_page('plex')
        self.plex(self.submit(LAN, LAN, 'continue'), LAN)
        with self.t.store.db() as db:
            db.execute('UPDATE installation SET complete=1')
        with patch.dict(os.environ, EMAIL_ENABLED='true', SMTP_HOST='mail.example.test',
                        SMTP_FROM='keep@example.test'), patch.object(keep, 'send_email', side_effect=OSError) as mail:
            self.assertEqual(self.plex(self.start(LAN, PUBLIC), PUBLIC).location, '/settings/general')
            mail.assert_not_called()
            with self.assertRaises(OSError):
                keep.send_notification_email_test('morgan@example.test')
            self.assertIn(PUBLIC, str(mail.call_args))
            self.assertNotIn(LAN, str(mail.call_args))

    def test_expired_check_and_stale_sign_in_cannot_overwrite_new_address(self):
        self.setup_page('plex')
        proof = self.proof(LAN, PUBLIC)
        with patch('onboarding.time.time', return_value=keep.time.time() + 601):
            self.assertEqual(self.submit(LAN, PUBLIC, 'verify', **proof).status_code, 403)
        self.t.code = self.t.store.issue()
        self.setup_page('plex')
        login = self.start(LAN, PUBLIC)
        self.t.store.issue()
        self.assertEqual(self.plex(login, PUBLIC).status_code, 400)
        self.assertFalse(self.t.store.owner())
        self.check_links(LAN)
