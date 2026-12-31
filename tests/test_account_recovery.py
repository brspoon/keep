"""Exercise notification delivery with isolated Jellyfin fixtures and no real recipients."""
import re
import unittest
from unittest.mock import patch

import notification_settings
import notifications
import telegram_bot
import test_jellyfin_connections as connections
from test_keep import keep

ADMIN = '/settings/notifications'
EMAIL = 'owner@example.test'


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.test = connections.ReconnectTests()
        self.addCleanup(self.test.doCleanups)
        self.test.setUp()
        self.owner = self.test.owner
        self.public = self.test.recovery
        self.store = self.test.t.store
        self.enterContext(patch.object(keep.notification_routes.adapter, 'connections', keep.connection_settings))
        self.settings = keep.notification_settings_store(initialize=True)
        self.actor = notification_settings.Actor(keep.owner_id(), True, True)
        self.guest = keep.app.test_client()
        self.csrf = self.test.t.field(self.guest.get(self.public), 'csrf_token')
        self.mail = self.enterContext(patch.object(keep, 'send_email'))
        self.push = self.enterContext(patch('pushover.send', return_value=notifications.Outcome('accepted')))

    def connect_email(self):
        keep.connection_settings.save(dict(EMAIL_ENABLED='true', SMTP_HOST='mail.test', SMTP_PORT='465',
                                           SMTP_SECURITY='ssl', SMTP_FROM='keep@example.test'))

    def connect_push(self):
        self.settings.save_installation(self.actor, enabled=True, token_mode='replace', token='A'*30)
        self.settings.save_preferences(self.actor, enabled=True, key_mode='replace', user_key='B'*30,
            device='phone', collections={1}, events=notifications.MEDIA_EVENTS, available_collections={1})

    def channel(self, provider, name, **form):
        return self.settings.save_channel(self.actor, provider, channel_id=None, name=name, form=form,
            enabled=True, collections={1}, events=notifications.MEDIA_EVENTS,
            available_collections={1}, include_names=False)

    def post(self, action, **form):
        return self.owner.post(ADMIN + '/recovery', data=dict(action=action, csrf_token=self.test.csrf, **form))

    def guest_post(self, action='send', **form):
        return self.guest.post(self.public, data=dict(action=action, csrf_token=self.csrf, **form))

    def expire(self, purpose):
        with self.store.db() as db:
            db.execute('UPDATE plex_flows SET expires=0 WHERE purpose=?', (purpose,))

    @staticmethod
    def code(message):
        return re.search(r'Use ([0-9]{8}) to', message)[1]

    def enable_email(self):
        self.connect_email()
        self.assertEqual(self.post('select', method='email', email=EMAIL).status_code, 302)
        code = self.code(self.mail.call_args.args[-1])
        self.assertEqual(self.post('verify', code=code).status_code, 302)
        return code

    def test_no_integrations_or_non_owner(self):
        page = self.owner.get(ADMIN)
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="account-recovery"', page.text)
        self.assertNotIn('id="recovery-method"', page.text)
        self.assertNotIn('Docker', page.text)
        self.assertIn('onboarding recover-jellyfin', self.guest.get(self.public).text)
        self.assertEqual(self.post('select', method='email', email=EMAIL).status_code, 400)
        self.assertEqual(self.guest_post().status_code, 400)
        self.assertEqual(self.guest.get(ADMIN).location, '/login')
        member, _ = self.test.accounts.auth()
        self.assertEqual(member.get(ADMIN).status_code, 403)
        self.assertEqual(member.post(ADMIN + '/recovery', data={'action': 'disable'}).status_code, 403)
        self.assertEqual(member.get(self.public).status_code, 403)
        self.mail.assert_not_called()

    def test_dropdown_matches_enabled_private_services(self):
        self.connect_email()
        self.connect_push()
        self.channel('telegram', 'Shared', chat_id='-1392', token='123456:' + 'b' * 35)
        html = self.owner.get(ADMIN).text
        panel = html.split('id="account-recovery"', 1)[1].split('</section>', 1)[0]
        email_card = html.split('id="notification-email"', 1)[1].split('</summary>', 1)[0]
        self.assertIn('Enabled', email_card)
        self.assertIn('Choose a private destination for recovery codes if your Jellyfin address changes.', panel)
        self.assertNotIn('type="checkbox"', panel)
        self.assertEqual(re.findall(r'<option value="([^"]+)"', panel), ['email', 'pushover'])
        self.assertNotIn('Shared', panel)
        keep.connection_settings.save({'EMAIL_ENABLED': 'false'})
        html = self.owner.get(ADMIN).text
        panel = html.split('id="account-recovery"', 1)[1].split('</section>', 1)[0]
        self.assertEqual(re.findall(r'<option value="([^"]+)"', panel), ['pushover'])
        self.assertNotIn('recovery-email', panel)
        self.assertEqual(self.post('select', method='email', email=EMAIL).status_code, 400)
        self.mail.assert_not_called()

    def test_only_verified_recipient_and_owner_can_complete_outage_recovery(self):
        self.connect_push()
        self.enable_email()
        page = self.guest.get(self.public)
        self.assertIn('Send code via Email', page.text)
        for private in (EMAIL, 'Pushover', 'Docker', 'mail.test', self.test.original['url']):
            self.assertNotIn(private, page.text)
        self.assertEqual(self.guest.post(self.public, data={'action':'send'}).status_code, 403)
        self.assertEqual(self.guest_post(email='stranger@example.test', method='pushover').status_code, 302)
        self.assertEqual(self.mail.call_args.args[0], [EMAIL])
        self.push.assert_not_called()
        code = self.code(self.mail.call_args.args[-1])
        self.assertNotIn(code, self.guest.get(self.public).text)
        with self.store.db(write=False) as db:
            self.assertNotIn(code, str(db.execute('SELECT * FROM plex_flows').fetchall()))
        with self.guest.session_transaction() as cookie:
            self.assertNotIn(code, str(dict(cookie)))
        self.assertEqual(self.guest_post().status_code, 400)
        self.assertEqual(self.mail.call_count, 2)
        calls = self.test.moved_server()
        address = self.test.candidate
        data = dict(action='save-jellyfin', JELLYFIN_SERVER_URL=address, recovery_code=code)
        other = keep.app.test_client()
        token = self.test.t.field(other.get(self.public), 'csrf_token')
        self.assertEqual(other.post(self.public, data=dict(data, csrf_token=token)).status_code, 403)
        self.assertFalse(calls)
        challenge = self.guest_post(**data)
        key = self.test.t.field(challenge, 'flow')
        self.assertEqual(self.guest_post(**data).status_code, 403)
        self.assertEqual(self.store.jellyfin_connection(), self.test.original)
        self.assertEqual(self.guest.get(ADMIN).location, '/login')
        result = self.guest.post('/setup/jellyfin', data=dict(flow=key, csrf_token=self.csrf, action='check'))
        self.assertEqual(result.status_code, 302)
        self.assertEqual(self.store.jellyfin_connection()['url'], address)
        self.assertEqual(self.test.device_calls, ['GET', 'DELETE', 'GET'])

    def test_switch_requires_proof_and_invalidates_the_old_code(self):
        self.enable_email()
        self.guest_post()
        old = self.code(self.mail.call_args.args[-1])
        self.connect_push()
        self.expire('verify-recovery-cooldown')
        self.assertEqual(self.post('select', method='pushover').status_code, 302)
        new = self.code(self.push.call_args.args[2])
        self.assertIn('Check Email for the 8-digit code', self.guest.get(self.public).text)
        self.assertEqual(self.post('verify', code='bad').status_code, 400)
        self.assertEqual(self.post('verify', code=new).status_code, 302)
        self.assertIn('Send code via Pushover', self.guest.get(self.public).text)
        self.assertEqual(self.guest_post('save-jellyfin', recovery_code=old).status_code, 403)
        self.assertEqual(self.post('verify', code=new).status_code, 400)
        self.settings.save_preferences(self.actor, enabled=True, key_mode='replace', user_key='C'*30,
            device='phone', collections={1}, events=notifications.MEDIA_EVENTS, available_collections={1})
        self.assertIn('onboarding recover-jellyfin', self.guest.get(self.public).text)

    def test_clearing_pushover_key_before_removing_recovery(self):
        self.connect_push()
        self.assertEqual(self.post('select', method='pushover').status_code, 302)
        self.assertEqual(self.post('verify', code=self.code(self.push.call_args.args[2])).status_code, 302)
        self.assertEqual(self.guest_post().status_code, 302)
        pending = self.code(self.push.call_args.args[2])

        result = self.owner.post(ADMIN + '/pushover/preferences',
                                 data=dict(csrf_token=self.test.csrf, key_mode='clear'))
        self.assertEqual(result.status_code, 303)
        page = self.owner.get(ADMIN)
        self.assertIn('Your recovery method is unavailable.', page.text)
        self.assertIn('Remove recovery method', page.text)
        self.assertIn('onboarding recover-jellyfin', self.guest.get(self.public).text)
        self.assertEqual(self.guest_post('save-jellyfin', recovery_code=pending).status_code, 403)
        self.connect_push()
        self.assertIn('onboarding recover-jellyfin', self.guest.get(self.public).text)
        self.assertEqual(self.post('disable').status_code, 302)
        self.assertNotIn('Remove recovery method', self.owner.get(ADMIN).text)

    def test_email_destination_validation_and_cancel(self):
        self.connect_email()
        self.assertEqual(self.owner.post(ADMIN + '/recovery', data={'action':'select'}).status_code, 403)
        for address in ('', 'owner@example.test,other@example.test', 'owner@example.test\nBcc:example@test.com'):
            self.assertEqual(self.post('select', method='email', email=address).status_code, 400)
        retry = self.post('select', method='email', email='incomplete@')
        self.assertEqual(retry.status_code, 400)
        self.assertIn('<option value="email" selected>', retry.text)
        self.assertIn('value="incomplete@"', retry.text)
        self.mail.assert_not_called()
        self.assertEqual(self.post('select', method='email', email=EMAIL).status_code, 302)
        code = self.code(self.mail.call_args.args[-1])
        pending = self.owner.get(ADMIN).text
        self.assertIn(f'Code sent to {EMAIL}', pending)
        self.assertIn('id="verification-code"', pending)
        self.assertNotIn('id="recovery-method"', pending)
        self.assertEqual(self.post('cancel').status_code, 302)
        self.assertEqual(self.post('verify', code=code).status_code, 400)
        self.assertIn('onboarding recover-jellyfin', self.guest.get(self.public).text)

    def test_expiry_attempts_revocation_and_docker_independence(self):
        self.enable_email()
        host = self.store.issue_jellyfin_recovery()
        self.guest_post()
        code = self.code(self.mail.call_args.args[-1])
        self.expire('recover-address')
        self.assertEqual(self.guest_post('save-jellyfin', recovery_code=code).status_code, 403)
        self.expire('recover-address-cooldown')
        self.guest_post()
        code = self.code(self.mail.call_args.args[-1])
        for _ in range(5):
            self.assertEqual(self.guest_post('save-jellyfin', recovery_code=str((int(code)+1)%10**8).zfill(8)).status_code, 403)
        self.assertEqual(self.guest_post('save-jellyfin', recovery_code=code).status_code, 403)
        self.assertEqual(self.post('disable').status_code, 302)
        self.assertIn('onboarding recover-jellyfin', self.guest.get(self.public).text)
        self.assertEqual(self.store.take_jellyfin_recovery(host), self.test.original)

    def test_offline_and_changed_smtp_fall_back_without_exposing_config(self):
        self.enable_email()
        self.mail.side_effect = OSError('private.smtp.address')
        error = self.guest_post()
        self.assertIn('onboarding recover-jellyfin', error.text)
        self.assertNotIn('private.smtp.address', error.text)
        self.assertNotIn(EMAIL, error.text)
        keep.connection_settings.save({'SMTP_HOST':'other.test'})
        self.assertIn('onboarding recover-jellyfin', self.guest.get(self.public).text)
        self.assertEqual(self.guest_post().status_code, 400)
        self.assertEqual(self.mail.call_count, 2)

    def test_personal_chat_and_secure_gotify_only(self):
        chat = self.channel('telegram','Owner phone', chat_id='123456789', token='123456:'+'a'*35)
        self.channel('telegram','Shared group', chat_id='-123456789', token='123456:'+'b'*35)
        app = self.channel('gotify','Personal alerts',server='https://push.test',token='c'*32)
        self.channel('gotify','Insecure', server='http://10.20.30.40:9000', token='d'*32)
        options = self.settings.recovery_methods()
        self.assertEqual(set(options), {'telegram-'+chat, 'gotify-'+app})
        for kind, expected in [('channel',400), ('private',302)]:
            self.expire('verify-recovery-cooldown')
            def reply(url, body, accepted):
                self.assertTrue(url.endswith('/getChat'))
                return notifications.Outcome('accepted' if accepted({'ok':True,'result':dict(id=123456789,type=kind)}) else 'rejected')
            with patch.object(telegram_bot, 'post_json', side_effect=reply), patch.object(telegram_bot,'send',
                    return_value=notifications.Outcome('accepted')) as send:
                self.assertEqual(self.post('select',method='telegram-'+chat).status_code, expected)
                self.assertEqual(send.called, kind=='private')
        self.expire('verify-recovery-cooldown')
        with patch('gotify.send', return_value=notifications.Outcome('accepted')) as send:
            self.assertEqual(self.post('select',method='gotify-'+app).status_code, 302)
            code = self.code(send.call_args.args[1][0]['message'])
            self.assertEqual(self.post('verify',code=code).status_code, 302)
            self.assertIn('Send code via Gotify',self.guest.get(self.public).text)
