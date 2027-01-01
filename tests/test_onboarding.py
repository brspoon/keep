import concurrent.futures
import json
import re
import sqlite3
import tempfile
import time
import unittest
from contextlib import ExitStack, closing, contextmanager
from unittest.mock import patch
from connection_settings import ConnectionSettings
from onboarding import Onboarding, digest


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = self.directory.name + '/test.sqlite3'
        self.store = Onboarding(self.path)

    def test_cleanup_only_requests_a_writer_for_expired_records(self):
        self.store.issue()
        self.store.put_flow('browser', 'login', {})
        with patch.object(self.store, 'db', wraps=self.store.db) as connections:
            self.store.cleanup()
            connections.assert_called_once_with(write=False)
        with self.store.db() as db:
            db.execute('UPDATE plex_flows SET expires=0')
        self.store.cleanup()
        with self.store.db() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM plex_flows').fetchone())
            self.assertIsNotNone(db.execute('SELECT 1 FROM bootstrap').fetchone())
            db.execute('UPDATE bootstrap SET expires=0')
        self.store.cleanup()
        with self.store.db(write=False) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM bootstrap').fetchone())

    def test_code_is_hashed_rotated_and_single_use(self):
        old = self.store.issue()
        code = self.store.issue()
        self.assertFalse(self.store.valid_code(old))
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertNotIn(code, str(db.execute('SELECT * FROM bootstrap').fetchall()))
        self.store.claim(digest(code), '7')
        self.assertEqual(self.store.owner(), '7')
        self.assertTrue(self.store.pending())
        with self.assertRaises(ValueError):
            self.store.claim(digest(code), '8')
        with self.assertRaises(ValueError):
            self.store.issue()
        self.store.finish()
        self.assertFalse(Onboarding(self.path).pending())

    def test_concurrent_claims_have_exactly_one_winner(self):
        code = self.store.issue()
        def claim(owner):
            try:
                self.store.claim(digest(code), owner)
                return True
            except ValueError:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(claim, ['7', '8'])), 1)

    def test_expiry_and_invalid_identity_do_not_claim(self):
        code = self.store.issue()
        with self.assertRaises(ValueError):
            self.store.claim(digest(code), 'local:7')
        self.assertTrue(self.store.valid_code(code))
        with patch('onboarding.time.time', return_value=time.time() + 601):
            with self.assertRaises(ValueError):
                self.store.claim(digest(code), '7')
        self.assertEqual(self.store.owner(), '')

    def test_legacy_owner_is_complete_and_cannot_be_reassigned(self):
        existing = Onboarding(self.path, '7')
        self.assertFalse(existing.pending())
        with self.assertRaises(ValueError):
            Onboarding(self.path, '8')
        self.assertEqual(Onboarding(self.path).owner(), '7')

    def test_legacy_profiles_prevent_bootstrap(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE user_profiles (id TEXT)')
            db.execute("INSERT INTO user_profiles VALUES ('retained')")
        with self.assertRaises(ValueError):
            self.store.issue()

    def test_profiles_added_after_code_issuance_prevent_claim(self):
        code = self.store.issue()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE user_profiles (id TEXT)')
            db.execute("INSERT INTO user_profiles VALUES ('retained')")
        with self.assertRaises(ValueError):
            self.store.claim(digest(code), '7')
        self.assertEqual(self.store.owner(), '')

    def test_flow_binding_expiry_and_atomic_replay_protection(self):
        key = self.store.put_flow('browser-one', 'connect', {'token': 'private'})
        self.assertIsNone(self.store.take_flow(key, 'browser-two'))
        self.assertEqual(self.store.take_flow(key, 'browser-one')[0], 'connect')
        self.assertIsNone(self.store.take_flow(key, 'browser-one'))
        key = self.store.put_flow('browser-one', 'connect', {})
        with patch('onboarding.time.time', return_value=time.time() + 601):
            self.assertIsNone(self.store.take_flow(key, 'browser-one'))


# Reuse the isolated application fixture, never live services.
from test_keep import keep, KeepTests


class PlexFlowTests(unittest.TestCase):
    setUp = KeepTests.setUp
    def test_login_requires_csrf_and_callback_requires_binding(self):
        self.assertEqual(self.client.post('/auth/plex').status_code, 403)
        with patch.object(keep.requests, 'get') as get:
            self.assertEqual(self.client.get('/auth/plex/callback?state=forged').status_code, 400)
            get.assert_not_called()

    def test_owned_resource_filter_and_no_account_token_fallback(self):
        row = {'owned': True, 'provides': 'server', 'product': 'Plex Media Server',
               'clientIdentifier': 'machine', 'accessToken': 'resource-secret',
               'connections': [{'uri': 'https://plex.example:32400'}, {'uri': 'http://plex:32400'}]}
        rows = [row, {**row, 'owned': False}, {**row, 'accessToken': ''}, {**row, 'owned': 'false'}]
        with patch('service_discovery.read_service', return_value=json.dumps(rows).encode()):
            servers = keep.owned_plex_servers('broad-account-secret')
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]['urls'], ['https://plex.example:32400'])
        self.assertNotIn('broad-account-secret', str(servers))

    def selection(self):
        key = keep.onboarding.put_flow('selection-browser', 'selection', {'owner': '7', 'servers': [
            {'id': 'machine', 'name': '<Server>', 'token': 'resource-private-secret', 'urls': ['https://plex.example']}]})
        with self.client.session_transaction() as session:
            session['plex_selection'] = key
            session['plex_selection_binding'] = 'selection-browser'
        return key

    def test_unusable_addresses_offer_manual_settings_only_when_no_other_server_is_available(self):
        row = dict(owned=True, provides='server', product='Plex Media Server',
                   clientIdentifier='machine', accessToken='resource-secret', name='Living <Room>',
                   connections=[dict(uri='http://media.test:32400')])
        with patch('service_discovery.read_service', return_value=json.dumps([row]).encode()):
            servers = keep.owned_plex_servers('broad-token')
        self.assertEqual(servers, [dict(name='Living <Room>', urls=[])])
        def choose():
            key = keep.onboarding.put_flow('browser', 'selection', dict(owner='7', servers=servers))
            with self.client.session_transaction() as session:
                session.update(plex_selection=key, plex_selection_binding='browser')
            return self.client.get('/settings/connections/plex/select')
        with patch.object(keep, 'test_plex') as probe:
            page = choose()
            self.assertIn('Living &lt;Room&gt;', page.text)
            self.assertIn('Remote Access can stay off', page.text)
            self.assertNotIn('name="server"', page.text)
            self.assertIn('/settings/connections?open=plex#plex', page.text)
            manual = self.client.get('/settings/connections?open=plex')
            self.assertRegex(manual.text, r'id="plex"[^>]* open')
            post = self.client.post('/settings/connections/plex/select', data=dict(server='0', csrf_token='test-csrf'))
            self.assertEqual(post.status_code, 400)
            probe.assert_not_called()
        servers.append(dict(name='Studio', urls=['https://secure.test'], id='second', token='other-secret'))
        mixed = choose()
        self.assertIn('name="server" value="1"', mixed.text)
        self.assertNotIn('other-secret', mixed.text)
        self.assertNotIn('Enter Plex settings manually', mixed.text)

    def lan_selection(self, *connections):
        row = dict(owned=True, provides='server', product='Plex Media Server',
                   clientIdentifier='machine', accessToken='resource-secret', name='Living Room',
                   connections=list(connections))
        with patch('service_discovery.read_service', return_value=json.dumps([row]).encode()):
            servers = keep.owned_plex_servers('account-secret')
        key = keep.onboarding.put_flow('browser', 'selection', dict(owner='7', servers=servers))
        with self.client.session_transaction() as session:
            session.update(plex_selection=key, plex_selection_binding='browser')
        return key

    def test_lan_plex_requires_explicit_selection_bound_consent(self):
        path = '/settings/connections/plex/select'
        local = dict(uri='http://192.168.5.10:32400', local=True)
        other = dict(uri='http://10.1.1.5:32400', local=True)
        with patch.object(keep, 'verify_local_plex') as probe, patch.object(keep.connection_settings, 'save') as save:
            key = self.lan_selection(local, other)
            page = self.client.get(path)
            self.assertIn('Connect using local HTTP', page.text)
            for hidden in ('resource-secret', 'account-secret', 'Enter Plex settings manually'):
                self.assertNotIn(hidden, page.text + str(page.headers))
            self.assertIn(local['uri'], page.text)
            self.assertIn(other['uri'], page.text)
            self.assertEqual(self.client.post(path, data=dict(server='0', csrf_token='test-csrf')).status_code, 400)
            key = self.lan_selection(local, other)
            form = dict(confirm_http=key, address='1', csrf_token='test-csrf')
            self.assertEqual(self.client.post(path, data=dict(form, csrf_token='bad')).status_code, 403)
            self.assertEqual(self.client.post(path, data=dict(form, address='3')).status_code, 400)
            self.lan_selection(local)
            self.assertEqual(self.client.post(path, data=form).status_code, 400)
            probe.assert_not_called()
            save.assert_not_called()
            form['confirm_http'] = self.lan_selection(local, other)
            result = self.client.post(path, data=dict(form, url='http://unexpected.test'))
            self.assertEqual(result.status_code, 302)
            probe.assert_called_once_with(other['uri'], 'resource-secret', 'machine')
            self.assertEqual(save.call_args.args[0]['PLEX_SERVER_URL'], other['uri'])
            self.assertEqual(self.client.post(path, data=form).status_code, 400)
            save.assert_called_once()

    def test_local_http_is_never_an_automatic_fallback(self):
        path = '/settings/connections/plex/select'
        local = dict(uri='http://192.168.0.7:32400', local=True)
        secure = dict(uri='https://plex.example')
        with patch.object(keep, 'test_plex') as tls, patch.object(keep, 'verify_local_plex') as probe, \
                patch.object(keep.connection_settings, 'save') as save:
            self.lan_selection(local, secure)
            self.assertNotIn(local['uri'], self.client.get(path).text)
            data = dict(server='0', csrf_token='test-csrf')
            self.assertEqual(self.client.post(path, data=data).status_code, 302)
            self.assertEqual(save.call_args.args[0]['PLEX_SERVER_URL'], secure['uri'])
            self.lan_selection(local, secure)
            tls.side_effect = ValueError()
            retry = self.client.post(path, data=data)
            self.assertIn(local['uri'], retry.text)
            self.assertNotIn('Enter Plex settings manually', retry.text)
            probe.assert_not_called()
            key = re.search('name="confirm_http" value="([^"]+)"', retry.text)[1]
            probe.side_effect = ValueError()
            failed = self.client.post(path, data=dict(confirm_http=key, address='0', csrf_token='test-csrf'))
            self.assertIn('Enter Plex settings manually', failed.text)
            save.assert_called_once()

    def test_failed_https_server_leaves_other_server_selectable_before_local_confirmation(self):
        path = '/settings/connections/plex/select'
        servers = [dict(name='Studio', urls=['https://studio.test'], id='studio', token='one'),
                   dict(name='Cinema', urls=[], local=['http://10.0.1.9:32400'], id='cinema', token='two')]
        key = keep.onboarding.put_flow('browser', 'selection', dict(owner='7', servers=servers))
        with self.client.session_transaction() as session:
            session.update(plex_selection=key, plex_selection_binding='browser')
        with patch.object(keep, 'test_plex', side_effect=ValueError), patch.object(keep, 'verify_local_plex') as probe:
            retry = self.client.post(path, data=dict(server='0', csrf_token='test-csrf'))
            self.assertIn('name="server" value="1"', retry.text)
            self.assertNotIn('Enter Plex settings manually', retry.text)
            page = self.client.post(path, data=dict(server='1', csrf_token='test-csrf'))
            self.assertIn('Connect using local HTTP', page.text)
            self.assertIn('http://10.0.1.9:32400', page.text)
            self.assertNotIn('Enter Plex settings manually', page.text)
            probe.assert_not_called()

    def test_local_confirmation_excludes_remote_relay_ambiguous_and_non_lan_addresses(self):
        private = 'http://192.168.1.10:32400'
        for candidate in [dict(uri=private), dict(uri=private, local=False),
                          dict(uri=private, local=True, relay=True),
                          *(dict(uri='http://' + host, local=True) for host in
                            ('127.0.0.1','localhost','8.8.8.8','169.254.169.254','[::1]',
                             '172.32.0.1','192.168.1.10/path','a@10.0.0.1','192.168.1.1?x=1'))]:
            with self.subTest(candidate=candidate):
                self.lan_selection(candidate)
                page = self.client.get('/settings/connections/plex/select')
                self.assertNotIn('name="confirm_http"', page.text)
                self.assertIn('Enter Plex settings manually', page.text)

    def test_local_probe_checks_uncredentialed_identity_first_and_rejects_redirects(self):
        for code, machine, valid in [(302, 'machine', False), (200, 'other', False), (200, 'machine', True)]:
            with patch('service_discovery.requests.Session') as session:
                http = session.return_value.__enter__.return_value
                response = http.get.return_value.__enter__.return_value
                response.status_code = code
                response.iter_content.return_value = [f'<MediaContainer machineIdentifier="{machine}"/>'.encode()]
                args = ('http://192.168.1.10:32400', 'resource-secret', 'machine')
                if valid:
                    keep.verify_local_plex(*args)
                    self.assertEqual(http.get.call_args.kwargs['headers']['X-Plex-Token'], args[1])
                else:
                    with self.assertRaises(ValueError):
                        keep.verify_local_plex(*args)
                    http.get.assert_called_once()
                self.assertFalse(http.trust_env)
                self.assertEqual(http.get.call_args_list[0].kwargs['headers'], {})
                self.assertTrue(all(not c.kwargs['allow_redirects'] for c in http.get.call_args_list))

    def test_selection_html_cookie_and_failures_never_contain_token(self):
        self.selection()
        response = self.client.get('/settings/connections/plex/select')
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertNotIn('resource-private-secret', response.get_data(as_text=True) + str(response.headers))
        self.assertIn('&lt;Server&gt;', response.get_data(as_text=True))
        with patch.dict(keep.os.environ, {}, clear=True), patch.object(keep, 'test_plex', side_effect=ValueError('resource-private-secret')):
            response = self.client.post('/settings/connections/plex/select', data={'csrf_token': 'test-csrf', 'server': '0'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('Enter Plex settings manually', response.text)
        self.assertNotIn('resource-private-secret', response.get_data(as_text=True))
        self.assertEqual(self.client.get('/settings/connections/plex/select').status_code, 400)

    def test_environment_fallback_does_not_block_connection_and_selection(self):
        with patch.dict(keep.os.environ, KEEP_URL='https://keep.example.test'), patch.object(keep.requests, 'post') as post:
            post.return_value.json.return_value = {'id': 123, 'code': 'synthetic-pin'}
            self.assertEqual(self.client.post('/settings/connections/plex/connect', data={'csrf_token': 'test-csrf'}).status_code, 302)
        self.selection()
        with patch.object(keep, 'test_plex') as probe, patch.object(keep.connection_settings, 'save') as save:
            response = self.client.post('/settings/connections/plex/select', data={'csrf_token': 'test-csrf', 'server': '0'})
        self.assertEqual(response.status_code, 302)
        probe.assert_called_once_with('https://plex.example', 'resource-private-secret', 'machine')
        save.assert_called_once_with({'PLEX_SERVER_URL': 'https://plex.example',
            'PLEX_MACHINE_IDENTIFIER': 'machine', 'PLEX_ADMIN_TOKEN': 'resource-private-secret'},
            plex_override=True)

    def test_non_owner_cannot_connect(self):
        with self.client.session_transaction() as session:
            session['plex_user']['id'] = '8'
        with patch.object(keep.requests, 'post') as post:
            self.assertNotEqual(self.client.post('/settings/connections/plex/connect', data={'csrf_token': 'test-csrf'}).status_code, 200)
            post.assert_not_called()

    def test_wrong_plex_identity_cannot_reconnect(self):
        key = keep.onboarding.put_flow('browser', 'connect', {'pin': 1, 'code': 'code', 'owner': '7'})
        with self.client.session_transaction() as session:
            session['plex_binding'] = 'browser'
        with patch.object(keep.requests, 'get') as get, patch.object(keep, 'get_plex_user', return_value={'id': '8'}), patch.object(keep, 'owned_plex_servers') as resources:
            get.return_value.json.return_value = {'authToken': 'private'}
            response = self.client.get('/auth/plex/callback?state=' + key)
        self.assertEqual(response.status_code, 403)
        resources.assert_not_called()

    def test_verify_before_save_and_replay_does_not_save(self):
        self.selection()
        with patch.dict(keep.os.environ, {}, clear=True), patch.object(keep, 'test_plex') as probe, patch.object(keep.connection_settings, 'save') as save:
            response = self.client.post('/settings/connections/plex/select', data={'csrf_token': 'test-csrf', 'server': '0'})
            self.assertEqual(response.status_code, 302)
            probe.assert_called_once_with('https://plex.example', 'resource-private-secret', 'machine')
            save.assert_called_once()
            response = self.client.post('/settings/connections/plex/select', data={'csrf_token': 'test-csrf', 'server': '0'})
            self.assertEqual(response.status_code, 400)
            save.assert_called_once()



# The imported fixture class must not be discovered a second time.
del KeepTests

class FirstRunJourneyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Onboarding(self.directory.name + '/setup.db')
        self.patch = patch.object(keep, 'onboarding', self.store)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.client = keep.app.test_client()
        with self.client.session_transaction() as session:
            session['csrf_token'] = 'bootstrap-csrf'
        with closing(keep.attribution_db()) as db, db:
            db.execute("DELETE FROM user_profiles WHERE plex_id='12345'")
            db.commit()

    def callback(self, code, user=None, resources=None):
        state = self.store.put_flow('browser', 'bootstrap', {'pin': 1, 'code': 'pin-code', 'bootstrap': digest(code)})
        with self.client.session_transaction() as session:
            session['plex_binding'] = 'browser'
        user = user or {'id': '12345', 'username': 'Synthetic Owner', 'email': '', 'thumb': ''}
        if resources is None:
            resources = [{'id': 'machine', 'name': 'Synthetic Plex', 'token': 'resource-secret', 'urls': ['https://plex.example']}]
        with patch.object(keep.requests, 'get') as get, patch.object(keep, 'get_plex_user', return_value=user), patch.object(keep, 'owned_plex_servers', return_value=resources):
            get.return_value.json.return_value = {'authToken': 'broad-secret'}
            return self.client.get('/auth/plex/callback?state=' + state)

    @contextmanager
    def saved_setup_configuration(self, **overrides):
        values = {
            'PLEX_SERVER_URL': 'https://plex.example',
            'PLEX_MACHINE_IDENTIFIER': 'machine',
            'PLEX_ADMIN_TOKEN': 'private-plex-credential',
            'MAINTAINERR_URL': 'http://maintainerr.test:6246',
            'KEEP_COLLECTIONS': json.dumps({'1': 'Movies'}),
            'EMAIL_ENABLED': 'false',
        }
        for name, value in overrides.items():
            if value is None:
                values.pop(name, None)
            else:
                values[name] = value
        settings = ConnectionSettings(self.directory.name + '/readiness.sqlite3')
        # Keep missing fields genuinely absent, without test_keep's legacy env
        # configuration or an earlier test's saved connection falling back in.
        with ExitStack() as stack:
            stack.enter_context(patch.dict(keep.os.environ, {}, clear=True))
            for name in ('PLEX_SERVER_URL', 'PLEX_MACHINE_IDENTIFIER', 'PLEX_ADMIN_TOKEN',
                         'MAINTAINERR_URL', 'SMTP_HOST', 'SMTP_FROM'):
                stack.enter_context(patch.object(keep, name, ''))
            stack.enter_context(patch.object(keep, 'COLLECTIONS', {}))
            stack.enter_context(patch.object(keep, 'connection_settings', settings))
            # Reset saved fields so each subtest starts with its own configuration.
            with closing(sqlite3.connect(settings.path)) as db, db:
                db.execute('DELETE FROM connection_settings')
                db.execute('DELETE FROM plex_connection_overrides')
            settings.save(values, plex_override=True)
            with self.client.session_transaction() as session:
                session['csrf_token'] = 'bootstrap-csrf'
            yield settings

    def assert_setup_finish_control(self, page, *, missing=()):
        button = re.search(r'<button\b[^>]*id="setup-finish"[^>]*>', page)
        self.assertIsNotNone(button, 'Setup must include its finish button')
        if missing:
            self.assertRegex(button.group(), r'\sdisabled(?:\s|=|>)')
            self.assertIn('aria-describedby="setup-missing"', button.group())
            checklist = re.search(r'<section\b[^>]*id="setup-missing"[^>]*>(.*?)</section>', page, re.S)
            self.assertIsNotNone(checklist, 'Disabled setup must explain the missing settings')
            self.assertEqual(re.findall(r'<li>(.*?)</li>', checklist.group(1), re.S), list(missing))
        else:
            self.assertNotRegex(button.group(), r'\sdisabled(?:\s|=|>)')
            self.assertNotIn('id="setup-missing"', page)

    def assert_setup_appearance(self, response, theme):
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        root = re.search(r'<html\b[^>]*\bdata-theme="([^"]+)"', page)
        self.assertIsNotNone(root, 'Setup must use the shared appearance preference')
        self.assertEqual(root.group(1), theme)
        self.assertIn(f'src="/static/keep-theme.js?v={keep.STATIC_VERSION}"', page)
        for stylesheet in ('keep-ui.css', 'keep-theme.css', 'keep-setup.css'):
            self.assertIn(f'href="/static/{stylesheet}?v={keep.STATIC_VERSION}"', page)

    def assert_owner_appearance(self, theme):
        with closing(keep.attribution_db()) as db, db:
            saved = db.execute("SELECT theme_mode FROM user_profiles WHERE plex_id='12345'").fetchone()
        self.assertIsNotNone(saved)
        self.assertEqual(saved[0], theme)

    def test_each_required_saved_connection_controls_setup_finish(self):
        self.callback(self.store.issue())
        plex_missing = 'Plex: connect your owned server and save its address, server identity, and credential.'
        for field, value, message in (
            ('PLEX_SERVER_URL', None, plex_missing),
            ('PLEX_MACHINE_IDENTIFIER', None, plex_missing),
            ('PLEX_ADMIN_TOKEN', None, plex_missing),
            ('MAINTAINERR_URL', None, 'Maintainerr: save its address.'),
            ('KEEP_COLLECTIONS', '{}', 'Collections: select and save at least one Maintainerr collection.'),
        ):
            with self.subTest(field=field), self.saved_setup_configuration(**{field: value}):
                if field in ('MAINTAINERR_URL', 'KEEP_COLLECTIONS'):
                    with patch.object(keep, 'plex_setup_libraries', return_value={}):
                        guided = self.client.get('/setup')
                    self.assertIn('Find collections', guided.text)
                    self.assertNotIn('setup-finish', guided.text)
                    self.assertNotIn('Setup checklist and advanced settings', guided.text)
                    # A direct submit of the old checklist must still explain the missing setting.
                    response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
                else:
                    response = self.client.get('/setup')
                self.assertEqual(response.status_code, 200)
                page = response.get_data(as_text=True)
                self.assert_setup_finish_control(page, missing=[message])
                plex_status = re.search(r'<div><dt>Plex</dt><dd>(.*?)</dd></div>', page, re.S)
                self.assertIsNotNone(plex_status)
                if field == 'PLEX_SERVER_URL':
                    expected_status = '<span class="setup-state pending">Not connected</span>'
                elif field in ('PLEX_MACHINE_IDENTIFIER', 'PLEX_ADMIN_TOKEN'):
                    expected_status = '<span class="setup-state pending">Needs configuration</span>'
                else:
                    expected_status = '<span class="setup-state ready">Configured</span>'
                self.assertIn(expected_status, plex_status.group(1))
                self.assertTrue(self.store.pending())

    def test_setup_links_to_email_configuration_and_back(self):
        self.callback(self.store.issue())
        self.assertIn('/settings/notifications?provider=email#notification-email', self.client.get('/setup').text)
        page = self.client.get('/settings/notifications?provider=email')
        self.assertEqual(page.status_code, 200)
        self.assertRegex(page.text, r'id="notification-email"[^>]* open')
        self.assertIn('href="/setup">Return to Setup', page.text)

    def test_email_requires_host_and_sender_only_when_enabled(self):
        self.callback(self.store.issue())
        email_missing = 'Email: save an SMTP host and sender email address, or disable email.'
        for enabled, host, sender, missing in (
            ('false', None, None, []),
            ('true', None, 'owner@example.com', [email_missing]),
            ('true', 'smtp.example.com', None, [email_missing]),
            ('true', 'smtp.example.com', 'owner@example.com', []),
        ):
            with self.subTest(enabled=enabled, host=host, sender=sender), \
                 self.saved_setup_configuration(EMAIL_ENABLED=enabled, SMTP_HOST=host, SMTP_FROM=sender):
                response = self.client.get('/setup')
                self.assertEqual(response.status_code, 200)
                self.assert_setup_finish_control(response.get_data(as_text=True), missing=missing)

    def test_optional_library_discovery_runs_after_setup_without_blocking_completion(self):
        self.callback(self.store.issue())
        with self.saved_setup_configuration(SONARR_URL='http://sonarr', SONARR_API_KEY='test'), \
                patch.object(keep, 'test_plex'), patch.object(keep, 'discover_collections', return_value={1:'Movies'}), \
                patch.object(keep, 'job_store') as jobs, patch.object(keep.media_services, 'discover_libraries') as read:
            response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.store.pending())
        read.assert_not_called()
        self.assertEqual([call.args[0] for call in jobs.return_value.request_run.call_args_list],
                         ['probe-sonarr', 'plex-access-sync'])

    def test_saved_configuration_enables_button_but_does_not_replace_live_verification(self):
        self.callback(self.store.issue())
        with self.saved_setup_configuration(), \
             patch.object(keep, 'test_plex', side_effect=ValueError('private-service-error')) as plex_probe, \
             patch.object(keep, 'discover_collections') as maintainerr_probe:
            response = self.client.get('/setup')
            self.assertEqual(response.status_code, 200)
            self.assert_setup_finish_control(response.get_data(as_text=True))
            plex_probe.assert_not_called()
            maintainerr_probe.assert_not_called()
            response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
            self.assertEqual(response.status_code, 200)
            self.assertIn('Verification failed', response.get_data(as_text=True))
            self.assertNotIn('private-service-error', response.get_data(as_text=True))
            self.assertTrue(self.store.pending())
            plex_probe.assert_called_once_with('https://plex.example', 'private-plex-credential', 'machine')
            maintainerr_probe.assert_not_called()

    def test_direct_finish_post_cannot_bypass_missing_saved_configuration(self):
        self.callback(self.store.issue())
        missing = 'Plex: connect your owned server and save its address, server identity, and credential.'
        with self.saved_setup_configuration(PLEX_ADMIN_TOKEN=None), \
             patch.object(keep, 'test_plex') as plex_probe, \
             patch.object(keep, 'discover_collections') as maintainerr_probe, \
             patch.object(keep, 'test_smtp_connection') as smtp_probe:
            response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
            self.assertEqual(response.status_code, 200)
            self.assert_setup_finish_control(response.get_data(as_text=True), missing=[missing])
            self.assertTrue(self.store.pending())
            plex_probe.assert_not_called()
            maintainerr_probe.assert_not_called()
            smtp_probe.assert_not_called()

    def test_owned_server_without_https_can_get_to_manual_setup(self):
        result = self.callback(self.store.issue(), resources=[dict(name='Family TV', urls=[])])
        self.assertEqual(result.location, '/settings/connections/plex/select')
        self.assertTrue(self.store.pending())
        page = self.client.get(result.location)
        self.assertIn('Family TV', page.text)
        self.assertIn('Enter Plex settings manually', page.text)
        self.assertNotIn('broad-secret', page.text)

    def test_first_visitor_cannot_claim_and_no_server_does_not_consume(self):
        self.assertEqual(self.client.get('/').location, '/setup')
        self.assertEqual(self.client.post('/setup', data={'bootstrap_code': 'guess'}).status_code, 403)
        code = self.store.issue()
        self.assertEqual(self.callback(code, resources=[]).status_code, 400)
        self.assertTrue(self.store.valid_code(code))
        self.assertEqual(self.store.owner(), '')

    def test_bootstrap_uses_code_from_installer_without_requiring_another_command(self):
        response = self.client.get('/setup')
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('installer', page.lower())
        self.assertIn('Setup code', page)
        self.assertIn('Continue with Plex', page)
        self.assertNotIn('python -m onboarding bootstrap', page)

    def test_claim_selection_resume_and_verified_finish(self):
        code = self.store.issue()
        self.assert_setup_appearance(self.client.get('/setup'), 'system')
        response = self.callback(code)
        self.assertEqual(response.location, '/settings/connections/plex/select')
        self.assert_setup_appearance(self.client.get(response.location), 'system')
        self.assertEqual(self.store.owner(), '12345')
        self.assertFalse(self.store.valid_code(code))
        self.assertEqual(self.client.get('/').location, '/setup')
        self.assert_setup_appearance(self.client.get('/setup'), 'system')
        self.assert_owner_appearance('system')
        with self.client.session_transaction() as session:
            self.assertNotIn('broad-secret', str(dict(session)))
            self.assertNotIn('resource-secret', str(dict(session)))
            session['csrf_token'] = 'bootstrap-csrf'
        with self.saved_setup_configuration(), patch.object(keep, 'test_plex'), patch.object(keep, 'discover_collections', return_value={1: 'Movies'}):
            response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
        self.assert_setup_appearance(response, 'system')
        self.assert_owner_appearance('system')
        self.assertIn('Setup verified', response.get_data(as_text=True))
        self.assertFalse(self.store.pending())
        self.assertEqual(self.store.owner(), '12345')
        self.assertEqual(self.client.get('/setup').location, '/settings/connections')

    def saved_appearance_survives_setup(self, theme):
        self.callback(self.store.issue())
        with self.saved_setup_configuration(), \
             patch.object(keep, 'test_plex'), \
             patch.object(keep, 'discover_collections', return_value={1: 'Movies'}):
            response = self.client.post('/preferences', data={
                'csrf_token': 'bootstrap-csrf', 'theme_mode': theme,
            })
            self.assertEqual(response.status_code, 302)
            self.assert_owner_appearance(theme)

            self.assert_setup_appearance(self.client.get('/settings/connections/plex/select'), theme)
            response = self.client.post('/settings/connections/plex/select', data={
                'csrf_token': 'bootstrap-csrf', 'server': '0',
            })
            self.assertEqual(response.location, '/setup')
            self.assert_setup_appearance(self.client.get(response.location), theme)
            connections = self.client.get('/settings/connections')
            self.assertEqual(connections.status_code, 200)
            self.assertIn(f'data-theme="{theme}"', connections.get_data(as_text=True))
            self.assertIn('Return to Setup', connections.get_data(as_text=True))
            self.assert_setup_appearance(self.client.get('/setup'), theme)
            self.assert_owner_appearance(theme)

            response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
            self.assert_setup_appearance(response, theme)
            self.assertIn('Setup verified', response.get_data(as_text=True))
            self.assertFalse(self.store.pending())
            self.assert_owner_appearance(theme)

    def test_saved_light_appearance_survives_setup_navigation_and_completion(self):
        self.saved_appearance_survives_setup('light')

    def test_saved_dark_appearance_survives_setup_navigation_and_completion(self):
        self.saved_appearance_survives_setup('dark')

    def test_expired_bootstrap_after_authentication_cannot_claim(self):
        code = self.store.issue()
        with self.store.db() as db:
            db.execute('UPDATE bootstrap SET expires=0')
        self.assertEqual(self.callback(code).status_code, 400)
        self.assertFalse(self.store.owner())

    def test_failed_service_verification_keeps_setup_resumable(self):
        self.callback(self.store.issue())
        with self.client.session_transaction() as session:
            session['csrf_token'] = 'bootstrap-csrf'
        with self.saved_setup_configuration(), patch.object(keep, 'test_plex', side_effect=ValueError('private-secret')):
            response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
        self.assertTrue(self.store.pending())
        self.assertNotIn('private-secret', response.get_data(as_text=True))
        self.assertIn('Verification failed', response.get_data(as_text=True))

    def test_saved_connections_return_to_setup_and_completion_survives_service_failure(self):
        self.callback(self.store.issue())
        with self.client.session_transaction() as session:
            session['csrf_token'] = 'bootstrap-csrf'
        settings = ConnectionSettings(self.directory.name + '/connections.sqlite3')
        with patch.object(keep, 'connection_settings', settings), \
             patch.dict(keep.os.environ, {}, clear=True), \
             patch.object(keep, 'email_enabled', return_value=False):
            settings.save({'PLEX_SERVER_URL': 'https://plex.example',
                           'PLEX_MACHINE_IDENTIFIER': 'machine',
                           'PLEX_ADMIN_TOKEN': 'private-plex-credential'}, plex_override=True)
            response = self.client.post('/settings/connections', data={
                'csrf_token': 'bootstrap-csrf', 'action': 'save-maintainerr',
                'MAINTAINERR_URL': 'http://maintainerr.test:6246',
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(settings.get('MAINTAINERR_URL'), 'http://maintainerr.test:6246')
            with patch.object(keep, 'discover_collections', return_value={2: 'Movies to watch'}):
                response = self.client.post('/settings/connections', data={
                    'csrf_token': 'bootstrap-csrf', 'action': 'collections', 'collection_id': '2',
                })
            self.assertEqual(response.status_code, 200)
            self.assertTrue(self.store.pending())
            self.assertIn('Return to Setup', response.get_data(as_text=True))

            response = self.client.get('/setup')
            self.assertEqual(response.status_code, 200)
            page = response.get_data(as_text=True)
            self.assertIn('http://maintainerr.test:6246', page)
            self.assertIn('1 selected', page)
            self.assertIn('Verify services and finish setup', page)
            self.assertEqual(json.loads(settings.get('KEEP_COLLECTIONS')), {'2': 'Movies to watch'})

            with patch.object(keep, 'test_plex'), \
                 patch.object(keep, 'discover_collections', return_value={2: 'Movies to watch'}):
                response = self.client.post('/setup', data={'csrf_token': 'bootstrap-csrf'})
            self.assertIn('Setup verified', response.get_data(as_text=True))
            self.assertFalse(Onboarding(self.store.path).pending())
            with patch.object(keep, 'test_plex', side_effect=ValueError('Plex is offline')) as plex_probe, \
                 patch.object(keep, 'discover_collections', side_effect=ValueError('Maintainerr is offline')) as maintainerr_probe:
                self.assertEqual(self.client.get('/setup').location, '/settings/connections')
                response = self.client.get('/settings/connections')
                self.assertEqual(response.status_code, 200)
                self.assertNotIn('Return to Setup', response.get_data(as_text=True))
                plex_probe.assert_not_called()
                maintainerr_probe.assert_not_called()

class CallbackSessionTests(unittest.TestCase):
    setUp = PlexFlowTests.setUp

    def test_revoked_owner_session_cannot_finish_reconnect(self):
        client = keep.app.test_client()
        owner = keep.owner_id()
        with closing(keep.attribution_db()) as db, db:
            row = db.execute('SELECT session_version FROM user_profiles WHERE plex_id=?', (owner,)).fetchone()
        key = keep.onboarding.put_flow('revoked-browser', 'connect', {'pin': 1, 'code': 'code', 'owner': owner})
        with client.session_transaction() as session:
            session['plex_user'] = {'id': owner, 'session_version': row[0] - 1}
            session['plex_binding'] = 'revoked-browser'
        with patch.object(keep.requests, 'get') as get:
            self.assertEqual(client.get('/auth/plex/callback?state=' + key).status_code, 403)
            get.assert_not_called()

    def test_login_page_posts_with_csrf_without_extra_confirmation(self):
        client = keep.app.test_client()
        response = client.get('/login')
        self.assertIn('method="post" action="/auth/plex"', response.get_data(as_text=True))
        self.assertIn('name="csrf_token"', response.get_data(as_text=True))
