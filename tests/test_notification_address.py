"""Optional notification addresses for signed-in native Jellyfin accounts."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
import unittest
from unittest.mock import patch

import test_jellyfin_titles as titles
from test_jellyfin_users import UID, OWNER, MOVIES, SHOWS
from test_keep import keep


class AddressTests(unittest.TestCase):
    def setUp(self):
        self.fixture = titles.TitleTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.directory = self.fixture.directory
        self.owner, self.member = self.fixture.owner, self.fixture.member
        self.send = self.enterContext(patch.object(keep, 'send_email'))
        self.configure()

    def configure(self, enabled=True, host='smtp.test'):
        keep.connection_settings.save(dict(EMAIL_ENABLED='true' if enabled else 'false',
            SMTP_HOST=host, SMTP_PORT='465', SMTP_SECURITY='ssl', SMTP_FROM='keep@example.test'))

    def submit(self, client, action, **data):
        token = self.fixture.t.field(client.get('/preferences?fragment=1'), 'csrf_token')
        return client.post('/preferences?fragment=1', data=dict(action=action, csrf_token=token, **data),
                           follow_redirects=True)

    def request_code(self, client, address='person@example.test'):
        page = self.submit(client, 'send-address', notification_address=address)
        self.assertIn('name="verification_code"', page.text)
        self.assertEqual(self.send.call_args.args[0], [address.lower()])
        code = re.search(r'\b[0-9]{8}\b', self.send.call_args.args[-1])[0]
        self.assertNotIn(code, page.text)
        with closing(keep.attribution_db()) as db:
            row = db.execute("SELECT payload FROM plex_flows WHERE purpose='verify-notification-email'").fetchone()
            self.assertNotIn('"' + code + '"', row[0])
        return code

    def subscribe(self, client):
        page = self.submit(client, 'email', receive_email='1', email_event='MEDIA_ADDED_TO_COLLECTION',
                           email_event_present='1', collection_id='1')
        self.assertIn('Your preferences were saved', page.text)

    def test_owner_and_member_verify_before_opt_in_and_recheck_native_titles_at_send(self):
        for client, uid, address in ((self.owner, OWNER, 'owner@example.test'), (self.member, UID, 'member@example.test')):
            self.assertIn('name="notification_address"', client.get('/preferences').text)
            code = self.request_code(client, address.upper())
            self.assertFalse(self.directory.profile(uid)['email'])
            page = self.submit(client, 'verify-address', verification_code=code)
            self.assertIn('Email verified.', page.text)
            self.assertEqual(self.directory.profile(uid)['email'], address)
            self.assertNotIn(address, keep.get_recipient_delivery_preferences())
            with closing(keep.attribution_db()) as db:
                self.assertEqual(db.execute('SELECT enabled FROM email_recipients WHERE email=?', (address,)).fetchone()[0], 0)
                self.assertIsNone(db.execute('SELECT 1 FROM recipient_subscriptions WHERE email=?', (address,)).fetchone())
            self.assertIn('no longer active', self.submit(client, 'verify-address', verification_code=code).text)
            self.subscribe(client)
            self.assertEqual(keep.get_recipient_delivery_preferences()[address], {1})
        self.directory.worker()
        self.assertEqual(self.directory.profile(UID)['email'], 'member@example.test')
        with patch.object(keep, 'get_collection_delete_after_days', return_value=10):
            items = keep.resolve_digest([dict(collection_id=1, media_id=titles.MOVIE, kind='MEDIA_ADDED_TO_COLLECTION')])
        self.assertEqual([row['title'] for row in items], ['North Shore'])
        runtime = keep.notification_runtime()
        target = next(t for t in runtime.destinations() if t.id == 'member@example.test')
        self.assertEqual(keep.filter_plex_email_items(target, items), items)
        self.assertFalse(keep.filter_plex_email_items(target, [dict(items[0], title='Another title')]))
        with patch.object(runtime, '_url', return_value='https://example.test'):
            message = runtime.render(target, items)
        for part in (message.html, message.text):
            self.assertIn('Jellyfin', part)
            self.assertNotIn('Plex', part)
        self.send.reset_mock()
        runtime.send(target, message)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[0], [target.id])
        self.fixture.folders[titles.MOVIE] = SHOWS
        runtime.send(target, message)
        self.send.assert_called_once()
        self.directory.sql('UPDATE jellyfin_directory SET verified=0')
        self.assertNotIn(target.id, keep.get_recipient_delivery_preferences())

    def test_temporary_keep_reminder_uses_the_verified_title_and_the_keepers_address(self):
        code = self.request_code(self.member)
        self.submit(self.member, 'verify-address', verification_code=code)
        page = self.submit(self.member, 'email', receive_email='1', email_event='KEEP_EXPIRING',
                           email_event_present='1', collection_id='1')
        self.assertIn('Your preferences were saved', page.text)
        now = datetime.now(timezone.utc)
        self.directory.sql("INSERT INTO keep_attribution VALUES ('1', ?, ?, 'Reader', ?)",
                           titles.KEPT, UID, keep.db_timestamp(now - timedelta(days=3)))
        self.directory.sql("INSERT INTO keep_schedules VALUES ('1', ?, ?, NULL, ?)",
                           titles.KEPT, keep.db_timestamp(now + timedelta(days=1)), keep.db_timestamp(now))
        with patch.object(keep, 'get_collection_details',
                          side_effect=lambda cid: dict(id=cid, arrAction=4, deleteAfterDays=None)):
            self.assertEqual(keep.queue_due_reminders(now.timestamp()), 1)
            self.assertEqual(keep.queue_due_reminders(now.timestamp()), 0)
        with closing(keep.attribution_db()) as db:
            event = db.execute("SELECT payload_json FROM notification_operational_events WHERE kind='KEEP_EXPIRING'").fetchone()
            self.assertIsNotNone(event)
            payload = json.loads(event[0])
            self.assertEqual(payload['title'], 'Twilight Bay')
            self.assertEqual(payload['account_id'], UID)

    def test_no_email_service_no_change_to_appearance_and_no_hidden_enrollment(self):
        self.configure(False)
        for client in (self.owner, self.member):
            page = client.get('/preferences')
            self.assertIn('Appearance', page.text)
            self.assertNotIn('notification_address', page.text)
            self.assertEqual(self.submit(client, 'send-address', notification_address='x@example.test').status_code, 403)
        self.assertNotIn('jellyfin-user-defaults', self.owner.get('/settings/general').text)
        self.configure()
        self.assertNotIn('jellyfin-user-defaults', self.owner.get('/settings/general').text)
        with patch.dict(keep.os.environ, SONARR_URL='http://offline.test', SONARR_API_KEY='synthetic'):
            general = self.owner.get('/settings/general')
            self.assertIn('Automatically enable Manage Library', general.text)
            self.assertNotIn('email_enabled', general.text)
        self.send.assert_not_called()

    def test_failed_delivery_in_use_and_invalid_addresses_leave_profile_unchanged(self):
        self.directory.sql("INSERT INTO email_recipients(email, enabled) VALUES ('busy@example.test',0)")
        for address in ('busy@EXAMPLE.test', 'hello', 'abc@example.test,def@example.test', 'bad\r\nx@example.test'):
            self.assertIn('address-error', self.submit(self.member, 'send-address', notification_address=address).text)
        self.send.assert_not_called()
        self.send.side_effect = OSError('test transport error')
        page = self.submit(self.member, 'send-address', notification_address='new@example.test')
        self.assertIn('couldn’t send', page.text)
        self.assertNotIn('test transport error', page.text)
        self.assertNotIn('verification_code', page.text)
        self.assertFalse(self.directory.profile()['email'])

    def test_challenge_is_private_limited_and_bound_to_the_active_configuration(self):
        self.assertEqual(self.member.post('/preferences', data={'action':'send-address'}).status_code, 403)
        code = self.request_code(self.member)
        self.assertIn('Wait a minute', self.submit(self.member, 'resend-address').text)
        self.send.assert_called_once()
        self.assertIn('no longer active', self.submit(self.owner, 'verify-address', verification_code=code).text)
        second, _ = self.directory.auth()
        self.assertIn('no longer active', self.submit(second, 'verify-address', verification_code=code).text)
        self.configure(host='new.test')
        self.assertIn('no longer active', self.submit(self.member, 'verify-address', verification_code=code).text)
        self.assertFalse(self.directory.profile()['email'])

    def test_wrong_attempts_and_expiration(self):
        code = self.request_code(self.member)
        for _ in range(5):
            page = self.submit(self.member, 'verify-address', verification_code='invalid')
        self.assertIn('Too many incorrect attempts', page.text)
        self.assertIn('no longer active', self.submit(self.member, 'verify-address', verification_code=code).text)
        self.directory.sql('UPDATE plex_flows SET expires=0')
        code = self.request_code(self.member)
        self.directory.sql('UPDATE plex_flows SET expires=0')
        self.assertIn('no longer active', self.submit(self.member, 'verify-address', verification_code=code).text)
        self.assertFalse(self.directory.profile()['email'])

    def test_replacement_is_atomic_and_preserves_manual_choices(self):
        code = self.request_code(self.member)
        self.submit(self.member, 'verify-address', verification_code=code)
        self.subscribe(self.member)
        self.directory.sql('UPDATE plex_flows SET expires=0')
        code = self.request_code(self.member, 'new@example.test')
        self.assertEqual(keep.get_recipient_delivery_preferences(), {'person@example.test': {1}})
        self.directory.sql("UPDATE user_profiles SET email='NEW@example.test' WHERE plex_id=?", OWNER)
        self.assertIn('unavailable', self.submit(self.member, 'verify-address', verification_code=code).text)
        self.assertEqual(self.directory.profile()['email'], 'person@example.test')
        self.directory.sql('UPDATE plex_flows SET expires=0')
        code = self.request_code(self.member, 'other@example.test')
        self.submit(self.member, 'verify-address', verification_code=code)
        self.assertEqual(keep.get_recipient_delivery_preferences(), {'other@example.test': {1}})
        self.assertEqual(self.directory.profile(OWNER)['email'], 'NEW@example.test')

    def test_verification_requires_verified_shares_and_does_not_change_owner_recovery(self):
        with closing(keep.attribution_db()) as db:
            before = list(map(tuple, db.execute('SELECT * FROM installation_metadata ORDER BY name')))
        code = self.request_code(self.owner, 'owner@example.test')
        self.submit(self.owner, 'verify-address', verification_code=code)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(before, list(map(tuple, db.execute('SELECT * FROM installation_metadata ORDER BY name'))))
        with patch.object(keep, 'verified_collections', return_value={}):
            self.assertNotIn('notification_address', self.member.get('/preferences').text)
            self.assertEqual(self.submit(self.member, 'send-address', notification_address='x@example.test').status_code, 403)
        self.assertEqual(self.send.call_count, 1)

    def test_cancel_and_resend_replace_only_this_browser_challenge(self):
        with patch('secrets.randbelow', side_effect=[12345678, 56789012]):
            code = self.request_code(self.member)
            self.directory.sql("UPDATE plex_flows SET expires=0 WHERE purpose LIKE '%-cooldown'")
            self.submit(self.member, 'resend-address')
        self.assertIn('didn’t match', self.submit(self.member, 'verify-address', verification_code=code).text)
        self.assertNotIn('verification_code', self.submit(self.member, 'cancel-address').text)
        self.assertIn('no longer active', self.submit(self.member, 'verify-address', verification_code='56789012').text)

    def test_local_keep_login_stays_separate(self):
        self.configure(False)
        invite = self.directory.submit(self.directory.form('invite', full_name='Alex',
                                         email='alex@example.test', library_key=MOVIES))
        path = re.search(r'(/auth/local/setup/[-\w]+)', invite.text)[1]
        guest = keep.app.test_client()
        token = self.fixture.t.field(guest.get(path), 'csrf_token')
        password = 'fictional test password'
        guest.post(path, data=dict(csrf_token=token, password=password, confirm_password=password))
        self.configure()
        page = guest.get('/preferences')
        self.assertIn('alex@example.test', page.text)
        self.assertNotIn('notification_address', page.text)
        self.assertEqual(self.submit(guest, 'send-address', notification_address='a@example.test').status_code, 403)
        self.send.assert_not_called()
