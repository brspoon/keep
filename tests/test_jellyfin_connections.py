"""Connections changes reuse sign-in, with a fresh proof for each edited address."""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import requests

import service_discovery
import test_jellyfin as setup
import test_jellyfin_users as users
from test_keep import keep


class DeviceCleanupTests(unittest.TestCase):
    def setUp(self):
        self.client = service_discovery.JellyfinClient(setup.BASE, 'test')
        self.admin = dict(id=setup.ADMIN, token='e' * 32)
        self.current = dict(Id=self.client.device, AppName='Keep', LastUserId=setup.ADMIN)
        self.old = dict(self.current, Id='8' * 32)
        self.identity = self.enterContext(patch.object(self.client, 'identify', return_value={'id': setup.SERVER}))
        self.request = self.enterContext(patch.object(self.client, '_request'))

    def retire(self):
        self.client.retire_previous_device(setup.SERVER, self.admin, self.old['Id'])

    def test_never_target_current_device_or_unknown_server(self):
        for bad in (None, '', 'other', self.client.device):
            with self.subTest(device=bad), self.assertRaises(service_discovery.JellyfinVerificationError):
                self.client.retire_previous_device(setup.SERVER, self.admin, bad)
        self.identity.return_value = {'id': 'f' * 32}
        with self.assertRaises(service_discovery.JellyfinVerificationError):
            self.retire()
        self.request.assert_not_called()

    def test_already_removed_requires_no_delete(self):
        self.request.return_value = dict(Items=[self.current], TotalRecordCount=1)
        self.retire()
        self.request.assert_called_once_with('GET', '/Devices', token=self.admin['token'])

    def test_uncertain_or_shared_device_never_deleted(self):
        for items in ([self.old], [self.current, self.old, self.old], [self.current, self.current, self.old],
                      [self.current, dict(self.old, LastUserId=users.MEMBER)],
                      [self.current, dict(self.old, AppName='Another app')],
                      [dict(self.current, LastUserId=users.MEMBER), self.old],
                      [self.current, None]):
            with self.subTest(items=items):
                self.request.reset_mock()
                self.request.return_value = dict(Items=items, TotalRecordCount=len(items))
                with self.assertRaises(service_discovery.JellyfinVerificationError):
                    self.retire()
                self.request.assert_called_once_with('GET', '/Devices', token=self.admin['token'])

    def test_recheck_requires_active_pair_and_no_previous_device(self):
        both = dict(Items=[self.current, self.old], TotalRecordCount=2)
        for after in (both, dict(Items=[], TotalRecordCount=0), dict(Items=[self.current], TotalRecordCount=2)):
            with self.subTest(after=after):
                self.request.reset_mock()
                self.request.side_effect = [both, None, after]
                with self.assertRaises(service_discovery.JellyfinVerificationError):
                    self.retire()
                self.assertEqual([c.args[0] for c in self.request.call_args_list], ['GET', 'DELETE', 'GET'])


class ReconnectTests(unittest.TestCase):
    path = '/settings/connections'
    recovery = '/login/jellyfin/recover'
    candidate = 'https://new.test:8443/media'

    def setUp(self):
        self.accounts = users.DirectoryTests()
        self.addCleanup(self.accounts.doCleanups)
        self.accounts.setUp()
        self.t = self.accounts.t
        self.owner = self.accounts.owner
        self.csrf = self.t.field(self.owner.get(self.path), 'csrf_token')
        self.original = keep.onboarding.jellyfin_connection()

    def post(self, action='save-jellyfin', **values):
        return self.owner.post(self.path, data=dict(action=action, csrf_token=self.csrf, **values))

    def challenge(self, **values):
        page = self.post(**values)
        self.assertIn('Back to Connections', page.text)
        self.assertNotIn(setup.SECRET, page.text)
        self.assertNotIn(setup.TOKEN, page.text)
        return self.t.field(page, 'flow')

    def finish(self, key, action='check', **values):
        return self.owner.post('/setup/jellyfin', data=dict(flow=key, csrf_token=self.csrf,
                                                           action=action, **values))

    def device_response(self, method, kwargs, replacement):
        saved = self.t.store.jellyfin_connection()
        self.assertEqual(saved['url'], self.candidate)
        self.assertEqual(saved['admin']['token'], replacement)
        self.assertNotEqual(saved['device'], self.original['device'])
        self.assertFalse(kwargs['allow_redirects'])
        auth = kwargs['headers']['Authorization']
        self.assertIn(f'DeviceId="{saved["device"]}"', auth)
        self.assertIn(f'Token="{replacement}"', auth)
        self.device_calls.append(method)
        if method == 'DELETE':
            self.assertEqual(kwargs['params'], {'id': self.original['device']})
            return setup.reply({}, 204)
        self.assertEqual(method, 'GET')
        items = [dict(Id=saved['device'], LastUserId=setup.ADMIN, AppName='Keep'),
                 dict(Id='7' * 32, LastUserId=setup.ADMIN, AppName='Keep')]
        if 'DELETE' not in self.device_calls:
            items.append(dict(Id=self.original['device'], LastUserId=setup.ADMIN, AppName='Keep'))
        return setup.reply(dict(Items=items, TotalRecordCount=len(items)))

    def test_reconnect_owner_only_and_bound_to_one_approval(self):
        page = self.owner.get(self.path + '?open=jellyfin')
        self.assertIn('Connect / Reconnect Jellyfin', page.text)
        self.assertIn('name="JELLYFIN_SERVER_URL_host"', page.text)
        self.assertNotIn('PLEX_ADMIN_TOKEN', page.text)
        self.assertNotIn(setup.TOKEN, page.text)
        self.assertEqual(self.owner.post(self.path, data=dict(action='save-jellyfin')).status_code, 403)
        guest, _ = self.accounts.auth()
        token = self.t.field(guest.get('/preferences'), 'csrf_token')
        self.assertEqual(guest.post(self.path, data=dict(action='save-jellyfin', csrf_token=token)).status_code, 403)
        key = self.challenge()
        self.assertEqual(guest.post('/setup/jellyfin', data=dict(action='check', flow=key,
                                                                 csrf_token=token)).status_code, 400)
        self.assertEqual(self.finish(key, 'poll').status_code, 200)
        self.assertEqual(keep.onboarding.jellyfin_connection(), self.original)
        result = self.finish(key, jellyfin_url='https://other.test')
        self.assertEqual(result.location, self.path + '?open=jellyfin#jellyfin')
        self.assertIn('Jellyfin reconnected.', self.owner.get(result.location).text)
        saved = keep.onboarding.jellyfin_connection()
        self.assertNotEqual(saved['device'], self.original['device'])
        self.assertEqual(saved['url'], self.original['url'])
        self.assertEqual(self.finish(key).status_code, 400)

    def test_address_edit_never_sends_existing_credential_to_candidate(self):
        replacement = 'e' * 32
        old_calls = []
        self.device_calls = []
        def respond(method, url, **kwargs):
            if url.startswith(setup.BASE + '/'):
                old_calls.append(url)
                return self.t.respond(method, url, **kwargs)
            self.assertTrue(url.startswith(self.candidate + '/'))
            path = url[len(self.candidate):]
            self.assertNotIn(setup.TOKEN, str(kwargs))
            if path == '/Users/AuthenticateByName':
                return setup.reply(dict(User=dict(Id=setup.ADMIN), ServerId=setup.SERVER, AccessToken=replacement))
            if path == '/Devices':
                return self.device_response(method, kwargs, replacement)
            if path in ('/Users/Me', '/Library/MediaFolders'):
                self.assertIn(replacement, kwargs['headers']['Authorization'])
            return setup.reply(self.t.responses[path])
        with patch.object(requests.Session, 'request', side_effect=respond):
            key = self.challenge(JELLYFIN_SERVER_URL_host='new.test', JELLYFIN_SERVER_URL_scheme='https',
                                 JELLYFIN_SERVER_URL_port='8443', JELLYFIN_SERVER_URL_path='media')
            self.assertEqual(keep.onboarding.jellyfin_connection(), self.original)
            result = self.finish(key, 'password', username='Morgan', password=setup.PASSWORD)
            self.assertEqual(result.status_code, 302)
            saved = keep.onboarding.jellyfin_connection()
            self.assertEqual(saved['url'], self.candidate)
            self.assertEqual(saved['admin']['token'], replacement)
            self.assertNotIn(setup.BASE + '/Sessions/Logout', old_calls)
            self.assertEqual(self.device_calls, ['GET', 'DELETE', 'GET'])
            page = self.owner.get(result.location)
            self.assertIn('Jellyfin reconnected. Keep verified your selected collections.', page.text)
            self.assertNotIn(replacement, page.text)
            self.assertNotIn(setup.PASSWORD, page.text)
            self.assertEqual(keep.get_collections(), {1: 'Leaving soon'})

    def test_reject_different_server_before_sign_in_and_recheck_identity_at_exchange(self):
        with self.assertRaises(ValueError):
            keep.connection_settings.save({'JELLYFIN_SERVER_URL': self.candidate})
        def respond(method, url, **kwargs):
            if url == self.candidate + '/System/Info/Public':
                self.assertNotIn(setup.TOKEN, str(kwargs))
                return setup.reply(dict(self.t.server, Id='f' * 32))
            return self.t.respond(method, url, **kwargs)
        with patch.object(requests.Session, 'request', side_effect=respond):
            self.assertIn('identity changed', self.post(JELLYFIN_SERVER_URL=self.candidate).text)
        key = self.challenge()
        self.t.server['Id'] = 'f' * 32
        self.t.paths.clear()
        self.assertEqual(self.finish(key).status_code, 302)
        self.assertEqual(self.t.paths, ['/System/Info/Public'])
        self.assertEqual(keep.onboarding.jellyfin_connection(), self.original)

    def test_wrong_member_cannot_replace_owner_and_is_signed_out(self):
        key = self.challenge()
        with patch.object(keep.JellyfinClient, 'authenticate', return_value=dict(member=dict(id=users.MEMBER),
                                                                               token='fresh-token')), \
             patch.object(keep.JellyfinClient, 'logout') as logout:
            result = self.finish(key)
            logout.assert_called_once_with('fresh-token')
        self.assertIn('owner account that set up Keep', self.owner.get(result.location).text)
        self.assertEqual(keep.onboarding.jellyfin_connection(), self.original)

    def test_changed_mapping_offline_or_concurrent_selection_preserves_previous_pair(self):
        for case in ('offline', 'another server', 'collection removed', 'changed during check'):
            with self.subTest(case=case):
                key = self.challenge()
                def probe(url, *, deadline):
                    if case == 'offline':
                        raise requests.Timeout('sensitive fixture')
                    if case == 'another server' and url.endswith('media-server'):
                        return b'{"machineId":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"}'
                    if case == 'collection removed' and url.endswith('collections'):
                        return b'[]'
                    if case == 'changed during check' and url.endswith('collections'):
                        keep.connection_settings.save({'KEEP_COLLECTIONS': '{"2":"Shows to review"}'})
                    return self.t.maintainerr(url, deadline=deadline)
                with patch('service_discovery.read_service', side_effect=probe):
                    result = self.finish(key)
                page = self.owner.get(result.location)
                self.assertIn('settings-error', page.text)
                self.assertNotIn('sensitive fixture', page.text)
                self.assertEqual(keep.onboarding.jellyfin_connection(), self.original)
        self.assertEqual(keep.get_collections(), {2: 'Shows to review'})

    def test_maintainerr_edit_rechecks_pairing_before_commit(self):
        current = self.t.address
        self.t.address = 'https://maintainerr.test:8443/new'
        self.t.api['/api/media-server/type'] = dict(type='plex')
        self.assertIn('settings-error', self.post('save-maintainerr', MAINTAINERR_URL=self.t.address).text)
        self.assertEqual(keep.connection_settings.get('MAINTAINERR_URL'), current)
        self.t.api['/api/media-server/type'] = dict(type='jellyfin')
        self.assertIn('Settings saved.', self.post('save-maintainerr', MAINTAINERR_URL=self.t.address).text)
        self.assertEqual(keep.connection_settings.get('MAINTAINERR_URL'), self.t.address)
        self.assertEqual(keep.get_collections(), {1: 'Leaving soon'})

    def moved_server(self, *, refuse_delete=False):
        """The old host is offline. Only the new device token is valid at the new host."""
        calls = []
        self.device_calls = []
        replacement = 'e' * 32
        def respond(method, url, **kwargs):
            calls.append(url)
            if url.startswith(setup.BASE + '/'):
                self.assertEqual(url, setup.BASE + '/System/Info/Public')
                raise requests.ConnectionError('private upstream failure')
            self.assertTrue(url.startswith(self.candidate + '/'))
            path = url[len(self.candidate):]
            self.assertNotIn(setup.TOKEN, str(kwargs))
            if path.startswith('/Users/Authenticate'):
                return setup.reply(dict(User=dict(Id=setup.ADMIN), ServerId=setup.SERVER, AccessToken=replacement))
            if path == '/Devices':
                response = self.device_response(method, kwargs, replacement)
                if refuse_delete and method == 'DELETE':
                    return setup.reply({'error': 'private upstream failure'}, 403)
                return response
            if path in ('/Users/Me', '/Library/MediaFolders', '/Sessions/Logout'):
                self.assertIn(replacement, kwargs['headers']['Authorization'])
            if path == '/Sessions/Logout':
                return setup.reply({}, 204)
            return setup.reply(self.t.responses[path])
        self.enterContext(patch.object(requests.Session, 'request', side_effect=respond))
        return calls

    def test_outage_offers_owner_only_address_repair_and_preserves_all_other_guards(self):
        member, _ = self.accounts.auth()
        self.moved_server()
        for path in ('/', self.path):
            page = self.owner.get(path)
            self.assertEqual(page.status_code, 503)
            self.assertIn('id="recovery-url"', page.text)
            self.assertIn(setup.BASE, page.text)
            for private in ('private upstream failure', setup.TOKEN, self.t.address, 'RADARR_URL', 'recovery-code'):
                self.assertNotIn(private, page.text)
        self.assertNotIn('recovery-url', member.get(self.path).text)
        self.assertEqual(member.get(self.recovery).status_code, 403)
        self.assertEqual(self.post('save-maintainerr', MAINTAINERR_URL='http://other.test').status_code, 503)
        self.assertEqual(keep.connection_settings.get('MAINTAINERR_URL'), self.t.address)
        self.assertEqual(self.owner.post(self.path, data=dict(action='save-jellyfin',
                         JELLYFIN_SERVER_URL=self.candidate)).status_code, 403)
        self.assertEqual(self.owner.get('/api/media').status_code, 503)
        self.assertEqual(self.t.store.jellyfin_connection(), self.original)
        self.assertFalse(self.accounts.read()['fresh'])

    def test_save_after_move_uses_quick_connect_and_same_owner(self):
        self.moved_server()
        key = self.challenge(JELLYFIN_SERVER_URL_host='new.test', JELLYFIN_SERVER_URL_scheme='https',
                             JELLYFIN_SERVER_URL_port='8443', JELLYFIN_SERVER_URL_path='media')
        self.assertEqual(self.finish(key, 'poll').status_code, 200)
        self.assertEqual(self.t.store.jellyfin_connection(), self.original)
        self.assertFalse(self.device_calls)
        result = self.finish(key)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(self.t.store.jellyfin_connection()['url'], self.candidate)
        self.assertEqual(self.t.store.owner(), users.OWNER)
        self.assertEqual(self.device_calls, ['GET', 'DELETE', 'GET'])
        self.assertIn('Keep verified your selected collections.', self.owner.get(result.location).text)
        self.assertEqual(keep.get_collections(), {1: 'Leaving soon'})

    def test_device_cleanup_failure_keeps_verified_pairing_and_warns_owner(self):
        self.moved_server(refuse_delete=True)
        result = self.finish(self.challenge(JELLYFIN_SERVER_URL=self.candidate))
        self.assertEqual(self.device_calls, ['GET', 'DELETE'])
        self.assertEqual(self.t.store.jellyfin_connection()['url'], self.candidate)
        page = self.owner.get(result.location)
        self.assertEqual(page.status_code, 200)
        self.assertIn('Review Devices in Jellyfin.', page.text)
        self.assertNotIn('private upstream failure', page.text)
        self.assertNotIn(self.original['device'], page.text)

    def test_login_distinguishes_unreachable_server_from_changed_identity(self):
        guest = keep.app.test_client()
        page = guest.get('/login')
        self.assertNotIn(self.recovery, page.text)
        csrf = self.t.field(page, 'csrf_token')
        self.t.server['Id'] = 'f' * 32
        changed = guest.post('/login/jellyfin', data={'csrf_token': csrf})
        self.assertIn('Jellyfin server identity changed', changed.text)
        self.assertNotIn('couldn’t reach Jellyfin', changed.text)
        with patch.object(requests.Session, 'request', side_effect=requests.Timeout()):
            offline = guest.post('/login/jellyfin', data={'csrf_token': csrf})
        self.assertIn('data-toast-error>Keep couldn’t reach Jellyfin. Try again shortly', offline.text)
        self.assertIn('Server moved? Update address', offline.text)
        self.assertNotIn(setup.BASE, offline.text)

    def test_signed_out_recovery_requires_host_proof_before_contact_and_owner_before_save(self):
        self.owner.get('/logout')
        calls = self.moved_server()
        self.csrf = self.t.field(self.owner.get('/login'), 'csrf_token')
        failed = self.owner.post('/login/jellyfin', data={'csrf_token': self.csrf})
        self.assertIn(self.recovery, failed.text)
        page = self.owner.get(self.recovery)
        self.assertNotIn(setup.BASE, page.text)
        self.assertIn('onboarding recover-jellyfin', page.text)
        calls.clear()
        candidate = dict(JELLYFIN_SERVER_URL=self.candidate, csrf_token=self.csrf)
        old = self.t.store.issue_jellyfin_recovery()
        code = subprocess.check_output([sys.executable, '-B', '-m', 'onboarding', 'recover-jellyfin'],
                                       env=dict(os.environ, KEEP_DB_PATH=self.t.store.path), text=True).strip()
        for invalid in ('', 'wrong', old):
            self.assertEqual(self.owner.post(self.recovery, data=dict(candidate, recovery_code=invalid)).status_code, 403)
        data = dict(candidate, recovery_code=code)
        self.assertEqual(self.owner.post(self.recovery, data=dict(data, csrf_token='bad')).status_code, 403)
        self.assertFalse(calls)
        challenge = self.owner.post(self.recovery, data=data)
        self.assertIn('id="quick-code"', challenge.text)
        self.assertNotIn(code, challenge.text)
        key = self.t.field(challenge, 'flow')
        self.assertEqual(self.owner.post(self.recovery, data=data).status_code, 403)
        self.assertEqual(self.owner.get(self.path).location, '/login')
        self.assertEqual(self.t.store.jellyfin_connection(), self.original)
        other = keep.app.test_client()
        csrf = self.t.field(other.get('/login'), 'csrf_token')
        replay = other.post('/setup/jellyfin', data=dict(flow=key, csrf_token=csrf, action='check'))
        self.assertEqual(replay.status_code, 400)
        result = self.finish(key, 'password', username='Morgan', password=setup.PASSWORD)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(self.device_calls, ['GET', 'DELETE', 'GET'])
        self.assertIn('Keep verified your selected collections.', self.owner.get(result.location).text)
        self.assertEqual(self.t.store.jellyfin_connection()['url'], self.candidate)
        self.assertEqual(self.t.store.owner(), users.OWNER)
        self.assertNotIn(setup.BASE + '/Users/Me', calls)

    def test_recovery_expires_and_cannot_overwrite_a_newer_sign_in(self):
        code = self.t.store.issue_jellyfin_recovery()
        with self.t.store.db() as db:
            db.execute("UPDATE plex_flows SET expires=0 WHERE purpose='jellyfin-recovery'")
        self.assertIsNone(self.t.store.take_jellyfin_recovery(code))
        code = self.t.store.issue_jellyfin_recovery()
        self.assertEqual(self.finish(self.challenge()).status_code, 302)
        self.assertIsNone(self.t.store.take_jellyfin_recovery(code))
        with self.assertRaises(ValueError):
            self.t.store.issue()

    def test_recovery_rejects_other_server_and_unavailable_maintainerr(self):
        self.owner.get('/logout')
        self.moved_server()
        self.csrf = self.t.field(self.owner.get(self.recovery), 'csrf_token')
        def start():
            return self.owner.post(self.recovery, data=dict(csrf_token=self.csrf,
                recovery_code=self.t.store.issue_jellyfin_recovery(), JELLYFIN_SERVER_URL=self.candidate))
        self.t.server['Id'] = 'f' * 32
        self.assertIn('identity changed', start().text)
        self.t.server['Id'] = setup.SERVER
        key = self.t.field(start(), 'flow')
        with patch('service_discovery.read_service', side_effect=requests.Timeout()):
            result = self.finish(key)
        self.assertEqual(result.status_code, 400)
        self.assertIn('verify Maintainerr', result.text)
        self.assertFalse(self.device_calls)
        self.assertEqual(self.t.store.jellyfin_connection(), self.original)
        self.assertEqual(self.owner.get(self.path).location, '/login')
