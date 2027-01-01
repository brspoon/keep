"""Notification integration through Keep's real authenticated Flask routes."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from connection_settings import ConnectionSettings
from onboarding import Onboarding
import notification_settings
import notifications
import pushover
import test_keep

keep = test_keep.keep


class Forms(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms, self.current = [], None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'form':
            self.current = {'attrs': values, 'fields': []}
            self.forms.append(self.current)
        elif self.current and tag in ('input', 'select', 'button'):
            self.current['fields'].append({'tag': tag, **values})

    def handle_endtag(self, tag):
        if tag == 'form':
            self.current = None


class PreferenceSections(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.sections, self.current = [], None
        self.in_summary = False
        self.in_selection = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'details' and 'data-preference-section' in values:
            self.current = {'attrs': values, 'fields': [], 'summary': [], 'selection': []}
            self.sections.append(self.current)
        elif self.current:
            if tag == 'summary':
                self.in_summary = True
            elif tag == 'span' and 'data-selection-summary' in values:
                self.in_selection = True
            elif tag == 'input':
                self.current['fields'].append(values)

    def handle_endtag(self, tag):
        if tag == 'details':
            self.current = None
        elif tag == 'summary':
            self.in_summary = False
        elif tag == 'span':
            self.in_selection = False

    def handle_data(self, value):
        if self.current and self.in_summary:
            self.current['summary'].append(value)
            if self.in_selection:
                self.current['selection'].append(value)


class NotificationAppRoutesTests(TestCase):
    def setUp(self):
        # Keep's shared test fixture already points at a temporary test database.
        # Copy its complete schema so this suite neither shares rows nor production state.
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'app-routes.sqlite3'
        with closing(sqlite3.connect(keep.KEEP_DB_PATH)) as source, closing(sqlite3.connect(self.path)) as destination:
            source.backup(destination)
        self.connections = ConnectionSettings(self.path)
        for target, name, value in ((keep, 'KEEP_DB_PATH', str(self.path)),
                                    (keep, 'connection_settings', self.connections),
                                    (keep, 'onboarding', Onboarding(self.path)),
                                    (keep.notification_routes.adapter, 'connections', self.connections)):
            mocked = patch.object(target, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        test_keep.KeepTests.setUp(self)
        with closing(keep.attribution_db()) as db, db:
            for table in ('notification_test_attempts', 'pushover_preferences', 'notification_provider_generations',
                          'notification_email_events', 'notification_dispatches', 'notification_runs',
                          'notification_destination_epochs', 'notification_cooldowns', 'notification_operational_events',
                          'notification_transitions', 'notification_deliveries', 'notification_queue',
                          'notification_job_observations', 'notification_job_scopes',
                          'notification_batches', 'recipient_subscriptions', 'email_recipients'):
                db.execute('DELETE FROM ' + table)
            db.execute("INSERT INTO email_recipients(email,enabled) VALUES ('owner@example.com',1)")
            keep.ensure_recipient_subscriptions(db, 'owner@example.com')
            db.execute("""INSERT INTO user_profiles
                (plex_id,plex_username,email,auth_type,status,plex_access,plex_checked_at)
                VALUES ('8','Viewer','viewer@example.com','plex','active','active',CURRENT_TIMESTAMP),
                       ('local-test','Local','local@example.com','local','active','active',CURRENT_TIMESTAMP)""")
        # Give the synthetic viewer a verified movie library and topics.
        test_keep.seed_local_sections()
        with closing(keep.attribution_db()) as db,db:
            scope = keep.plex_defaults_scope()
            proof = keep.plex_user_defaults._proof(db,scope)
            proof['users']['8']=dict(sections=['1'],restricted=False)
            keep.plex_user_defaults.reconcile(db,scope=scope,proof=proof,owner_id='7')
            keep.plex_defaults_email.save_collection_mappings(db,{cid:['1'] for cid in keep.get_collections()},scope,keep.recipient_collection_ids())
        self.clock = 1000
        mocked = patch.object(keep.notification_routes.adapter, 'now', lambda: self.clock, create=True)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.email_send = Mock()
        self.push_send = Mock(return_value=pushover.Result('accepted'))
        for target, name, value in ((keep, 'send_notification_email', self.email_send), (keep.pushover, 'send', self.push_send)):
            mocked = patch.object(target, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        blocked = patch.object(keep.requests.sessions.Session, 'request', side_effect=AssertionError('Unexpected network call'))
        blocked.start()
        self.addCleanup(blocked.stop)

    def login(self, user_id, auth_type='plex'):
        with self.client.session_transaction() as saved:
            saved['plex_user'] = {'id': user_id, 'username': 'Synthetic', 'auth_type': auth_type, 'session_version': 0}
            saved['csrf_token'] = 'test-csrf'

    def post(self, path, **data):
        return self.client.post(path, data={'csrf_token': 'test-csrf', **data})

    def query(self, sql, args=()):
        with closing(keep.attribution_db()) as db:
            return [tuple(row) for row in db.execute(sql, args)]

    def settings(self):
        return keep.notification_settings_store()

    def install(self):
        self.settings().save_installation(notification_settings.Actor('7', True, True),
            enabled=True, token_mode='replace', token='A' * 30, now=100)

    def push(self, user_id='7'):
        if user_id != '7':
            # Older versions allowed personal push destinations. Preserve a
            # legacy row to verify the owner-only boundary without bypassing it.
            generation = self.settings().synchronize(now=200)
            with closing(keep.attribution_db()) as db, db:
                db.execute('INSERT INTO pushover_preferences VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (user_id, 1, 'B' * 30, '', json.dumps(sorted({self.cid})),
                     json.dumps(sorted(notifications.MEDIA_EVENTS)), user_id + '-legacy', generation, 0, 200))
            return
        self.settings().save_preferences(notification_settings.Actor(user_id, True, user_id == '7'),
            enabled=True, key_mode='replace', user_key='B' * 30, collections={self.cid},
            events=notifications.MEDIA_EVENTS, available_collections=keep.get_collections(), now=200)

    def select_keep_events(self, *events):
        return self.post('/settings/notifications/pushover/preferences',
                         receive_pushover='1', pushover_event=list(events),
                         pushover_collection_id=str(self.cid), key_mode='keep')

    def test_keep_push_preferences_and_delivery(self):
        self.install()
        self.push()
        page = self.client.get('/settings/notifications').get_data(as_text=True)
        self.assertIn('Include my own Keep actions', page)
        for event in notifications.KEEP_COLLECTION_EVENTS | {notifications.INCLUDE_OWN}:
            self.assertIn(f'value="{event}"', page)
            self.assertNotIn(f'value="{event}" checked', page)
        self.select_keep_events(*notifications.KEEP_EVENTS)
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET display_name='Alex W' WHERE plex_id='7'")
        item = self.item
        test_keep.set_keep_duration_days(60)
        with patch.object(keep, 'get_collection_media', return_value={'items': [item]}), \
                patch.object(keep, 'get_collection_exclusions', return_value={'items': [item]}), \
                patch.object(keep, 'change_maintainerr_exclusion'):
            def action(path, **fields):
                return self.client.post('/api/' + path, json=dict(collectionId=self.cid, **fields),
                                        headers={'X-CSRF-Token': 'test-csrf'}).status_code
            self.assertEqual(action('keep', mediaId='42'), 200)
            self.assertEqual(self.query('SELECT kind FROM notification_operational_events'), [])
            self.select_keep_events(*notifications.KEEP_EVENTS, notifications.INCLUDE_OWN)
            self.assertEqual(action('update-keep', mediaId='42', duration='temporary'), 200)
            self.assertEqual(action('update-keep', mediaId='42', duration='temporary'), 409)
            for _ in range(2):
                self.assertEqual(action('update-keep', mediaId='42', duration='indefinite'), 200)
            self.assertEqual(action('remove-kept', exclusionId=91), 200)
            self.assertEqual(action('keep', mediaId='42'), 200)
            self.assertEqual(action('keep', mediaId='42'), 200)
        self.push_send.assert_not_called()
        for _ in range(2):
            keep.notification_runtime().process_operational()
        self.assertEqual([c.kwargs['title'] for c in self.push_send.call_args_list],
                         ['Keep: Keep extended', 'Keep: Item kept indefinitely',
                          'Keep: Item removed from Kept', 'Keep: Item kept'])
        messages = [c.args[2] for c in self.push_send.call_args_list]
        for message in messages:
            self.assertIn('Alex W', message)
            self.assertIn('Test Movie (2026)', message)
            self.assertIn(keep.get_collections()[self.cid], message)
        self.assertIn('by 60 days', messages[0])
        self.assertIn('for 60 days', messages[-1])
        self.email_send.assert_not_called()

        self.assertEqual({r['event_kind'] for r in keep.notification_store().snapshot()},
                         notifications.KEEP_EVENTS)

    deadline = datetime(2027, 1, 3, 18, tzinfo=timezone.utc)

    def schedule(self, user='8', *, deadline=deadline, cid=None):
        cid = str(cid or self.cid)
        with closing(keep.attribution_db()) as db, db:
            db.execute("""INSERT OR REPLACE INTO keep_attribution(collection_id,media_id,user_id,username)
                VALUES (?, '42', ?, 'Viewer')""", (cid, user))
            db.execute("""INSERT OR REPLACE INTO keep_schedules(collection_id,media_id,expires_at)
                VALUES (?, '42', ?)""", (cid, keep.db_timestamp(deadline) if deadline else None))

    def scan(self, seconds_left=3 * 86400, *, present=True, scheduled=True):
        def response(url, **kwargs):
            result = Mock()
            if '/collection/' in url:
                result.json.return_value = dict(id=int(url.rsplit('/', 1)[1]), arrAction=0 if scheduled else 4,
                                                deleteAfterDays=30 if scheduled else None)
            else:
                result.json.return_value = {'items': [self.item] if present and '/exclusions/' in url else []}
            return result
        with patch.object(keep.requests, 'get', side_effect=response):
            return keep.queue_due_reminders(self.deadline.timestamp() - seconds_left)

    def subscribe(self, user='8', event=notifications.KEEP_EXPIRING):
        self.login(user)
        response = self.post('/preferences', receive_email='1', email_event_present='1',
            email_event=event, collection_id=str(self.cid))
        self.assertEqual(response.status_code, 302)

    def test_reminders_are_opt_in_scoped_and_deduplicated_per_channel(self):
        self.install()
        self.push()
        self.schedule()
        self.assertEqual(self.scan(), 0)
        self.select_keep_events(notifications.KEEP_EXPIRING)
        self.subscribe('7')
        self.subscribe()
        test_keep.grant_test_titles(self, '42')
        self.schedule(cid=3)
        self.assertEqual(self.scan(3 * 86400 + 1), 0)
        self.assertEqual(self.scan(present=False), 0)
        self.assertEqual(self.scan(scheduled=False), 2)
        self.assertEqual(self.scan(3600), 0)
        self.email_send.assert_not_called()
        self.push_send.assert_not_called()
        now = self.deadline.timestamp() - 3600
        for _ in range(2):
            keep.notification_runtime().process_operational(now=now)
        self.email_send.assert_called_once()
        recipients, subject, html, plain = self.email_send.call_args.args
        self.assertEqual(recipients, ['viewer@example.com'])
        self.assertEqual(subject, 'Keep: Protection expiring soon')
        self.assertIn('Test Movie (2026)', html)
        self.assertIn('Jan 03, 2027 at 18:00 UTC', plain)
        self.push_send.assert_called_once()
        self.assertEqual(self.push_send.call_args.kwargs['title'], subject)
        self.assertIn('Test Movie (2026)', self.push_send.call_args.args[2])
        self.assertEqual(self.scan(60), 0)
        self.assertEqual({r['event_kind'] for r in keep.notification_store().snapshot()}, {notifications.KEEP_EXPIRING})

    def test_personal_reminder_checks_title_access_and_original_keeper_before_sending(self):
        self.subscribe()
        self.subscribe('7')
        self.schedule()
        access = test_keep.grant_test_titles(self)
        self.assertEqual(self.scan(1000), 1)
        now = self.deadline.timestamp() - 900
        keep.notification_runtime().process_operational(now=now)
        self.assertEqual(self.query('SELECT state FROM notification_dispatches'), [('cancelled',)])
        access.titles.add('42')
        self.schedule(deadline=self.deadline + timedelta(days=1))
        self.assertEqual(self.scan(500), 1)
        self.schedule(user='7', deadline=self.deadline + timedelta(days=1))
        keep.notification_runtime().process_operational(now=now+600)
        self.email_send.assert_not_called()
        self.push_send.assert_not_called()

    def test_reminder_follows_renewal_and_cancels_after_protection_changes(self):
        self.install()
        self.push()
        self.select_keep_events(notifications.KEEP_EXPIRING)
        self.schedule('7')
        self.assertEqual(self.scan(), 1)
        self.schedule('7', deadline=self.deadline + timedelta(days=1))
        now = self.deadline.timestamp() - 300
        keep.notification_runtime().process_operational(now=now)
        self.push_send.assert_not_called()
        self.assertEqual(self.scan(240), 1)
        keep.notification_runtime().process_operational(now=now+60)
        self.push_send.assert_called_once()
        self.assertIn('Jan 04', self.push_send.call_args.args[2])
        self.schedule(deadline=self.deadline + timedelta(days=2))
        self.assertEqual(self.scan(180), 1)
        self.schedule(deadline=None)
        self.assertEqual(self.scan(120), 0)
        keep.notification_runtime().process_operational(now=now+240)
        self.push_send.assert_called_once()
        self.email_send.assert_not_called()

    def test_pending_reminders_stop_on_opt_out_and_retry_stops_at_expiry(self):
        self.install()
        self.push()
        self.select_keep_events(notifications.KEEP_EXPIRING)
        self.subscribe()
        test_keep.grant_test_titles(self, '42')
        self.schedule()
        self.assertEqual(self.scan(90), 2)
        saved = self.post('/preferences', receive_email='1', email_event_present='1',
            email_event=notifications.REMINDER, collection_id=str(self.cid))
        self.assertEqual(saved.status_code, 302)
        self.push_send.return_value = pushover.Result('retry', 'connect_failed')
        keep.notification_runtime().process_operational(now=self.deadline.timestamp()-60)
        self.assertEqual(self.query("SELECT provider, state FROM notification_dispatches"), [('pushover', 'retry')])
        keep.notification_runtime().process_operational(now=self.deadline.timestamp())
        self.assertEqual(self.query("SELECT state FROM notification_dispatches"), [('cancelled',)])
        self.assertEqual(self.scan(0), 0)
        self.push_send.assert_called_once()
        self.email_send.assert_not_called()

    def test_expired_email_is_independent_and_only_for_the_original_keeper(self):
        self.subscribe('7', notifications.KEEP_EXPIRED)
        self.subscribe('8', notifications.KEEP_EXPIRED)
        test_keep.grant_test_titles(self, '42')
        self.schedule()
        self.schedule(cid=3)
        self.assertEqual(self.scan(), 0)
        with patch.object(keep, 'get_collection_exclusions', return_value={'items': [self.item]}), \
                patch.object(keep, 'change_maintainerr_exclusion'):
            self.assertEqual(keep.expire_due_keeps(self.deadline)['released'], 2)
            self.assertEqual(keep.expire_due_keeps(self.deadline)['released'], 0)
        self.assertEqual(self.query('SELECT * FROM keep_attribution'), [])
        self.email_send.assert_not_called()
        for _ in range(2):
            keep.notification_runtime().process_operational(now=self.deadline.timestamp())
        self.email_send.assert_called_once()
        recipients, subject, html, plain = self.email_send.call_args.args
        self.assertEqual(recipients, ['viewer@example.com'])
        self.assertEqual(subject, 'Keep: Protection expired')
        self.assertIn('Test Movie (2026)', html)
        self.assertIn('ended automatically', plain)
        self.push_send.assert_not_called()

    def test_expired_email_checks_access_after_release_without_blocking_push(self):
        self.install()
        self.push()
        self.select_keep_events(notifications.KEEP_EXPIRED)
        self.subscribe('8', notifications.KEEP_EXPIRED)
        self.schedule()
        with patch.object(keep, 'get_collection_exclusions', return_value={'items': [self.item]}), \
                patch.object(keep, 'change_maintainerr_exclusion'):
            self.assertEqual(keep.expire_due_keeps(self.deadline)['released'], 1)
        test_keep.grant_test_titles(self)
        keep.notification_runtime().process_operational(now=self.deadline.timestamp())
        self.assertEqual(dict(self.query('SELECT provider, state FROM notification_dispatches')),
                         {'email': 'cancelled', 'pushover': 'accepted'})
        self.email_send.assert_not_called()
        self.push_send.assert_called_once()

    def test_expired_push_only_after_successful_automatic_release(self):
        self.install()
        self.push()
        self.select_keep_events(notifications.KEEP_EXPIRED)
        self.schedule('7')
        self.assertEqual(self.scan(), 0)
        with patch.object(keep, 'get_collection_exclusions', return_value={'items': [self.item]}) as excluded, \
                patch.object(keep, 'change_maintainerr_exclusion') as change:
            change.side_effect = keep.requests.RequestException()
            self.assertEqual(keep.expire_due_keeps(self.deadline)['failed'], 1)
            self.assertEqual(self.query('SELECT kind FROM notification_operational_events'), [])
            change.side_effect = None
            self.assertEqual(keep.expire_due_keeps(self.deadline)['released'], 1)
            self.schedule(deadline=self.deadline + timedelta(days=1))
            excluded.return_value = {'items': []}
            self.assertEqual(keep.expire_due_keeps(self.deadline + timedelta(days=1))['missing'], 1)
        self.assertEqual(self.query('SELECT kind FROM notification_operational_events'), [('KEEP_EXPIRED',)])
        keep.notification_runtime().process_operational(now=self.deadline.timestamp())
        self.push_send.assert_called_once()
        self.assertEqual(keep.notification_store().snapshot()[0]['event_kind'], notifications.KEEP_EXPIRED)
        self.assertEqual(self.push_send.call_args.kwargs['title'], 'Keep: Protection expired')
        self.assertIn('Test Movie (2026)', self.push_send.call_args.args[2])
        self.email_send.assert_not_called()

    def test_keep_filter_alone_or_missing_collection_cannot_enable_push(self):
        self.install()
        self.push()
        self.assertEqual(self.select_keep_events(notifications.INCLUDE_OWN).status_code, 400)
        response = self.post('/settings/notifications/pushover/preferences',
                             receive_pushover='1', pushover_event='KEEP_ADDED', key_mode='keep')
        self.assertEqual(response.status_code, 400)
        with self.assertRaises(ValueError):
            self.settings().save_email_events(notification_settings.Actor('7', True, True),
                                              'owner@example.com', {'KEEP_ADDED'})

    def test_missing_collections_preserves_push_choices_without_saving_or_echoing_keys(self):
        self.install()
        self.push()
        before = self.query('SELECT * FROM pushover_preferences')
        choices = ['KEEP_EXTENDED', notifications.INCLUDE_OWN, 'JOB_FAILED']
        response = self.post('/settings/notifications/pushover/preferences',
                             receive_pushover='1', pushover_event=choices, device='phone',
                             key_mode='replace', user_key='Z' * 30)
        self.assertEqual(response.status_code, 400)
        self.assertIn('Select at least one collection to receive Keep activity notifications.', response.text)
        self.assertIn('aria-invalid="true"', response.text)
        self.assertNotIn('Z' * 30, response.text)
        fields = next(f['fields'] for f in Forms(response.text).forms
                      if f['attrs'].get('action') == '/settings/notifications/pushover/preferences')
        self.assertEqual({f['value'] for f in fields if f.get('name') == 'pushover_event' and 'checked' in f},
                         set(choices))
        self.assertFalse(any('checked' in f for f in fields if f.get('name') == 'pushover_collection_id'))
        self.assertIn('phone', [f.get('value') for f in fields if f.get('name') == 'device'])
        self.assertEqual(before, self.query('SELECT * FROM pushover_preferences'))
        self.assertEqual(self.select_keep_events(*choices).status_code, 303)

    def test_keep_succeeds_even_if_notification_queue_fails(self):
        self.install()
        self.push()
        self.select_keep_events('KEEP_INDEFINITE', notifications.INCLUDE_OWN)
        with patch.object(keep, 'get_collection_media', return_value={'items': [self.item]}), \
                patch.object(keep, 'change_maintainerr_exclusion'), \
                patch.object(notifications.Store, 'queue_keep', side_effect=sqlite3.Error) as enqueue, \
                self.assertLogs(keep.app.logger, level='ERROR'):
            response = self.client.post('/api/keep', json=dict(collectionId=self.cid, mediaId='42',
                                                               duration='indefinite'),
                                        headers={'X-CSRF-Token': 'test-csrf'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.query("SELECT expires_at FROM keep_schedules WHERE media_id='42'"), [(None,)])
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.args[1], 'KEEP_INDEFINITE')
        self.push_send.assert_not_called()

    def test_keep_actor_collection_and_opt_out(self):
        self.install()
        self.push()
        self.select_keep_events('KEEP_INDEFINITE')
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET display_name='Sam J' WHERE plex_id='local-test'")
        with keep.app.test_request_context('/'):
            keep.session['plex_user'] = {'id': 'local-test', 'username': 'private@example.test'}
            for cid in keep.get_collections():
                keep.queue_keep_action(cid, 'KEEP_INDEFINITE', cid, self.item, 'Toy')
            keep.queue_keep_action(self.cid, 'KEEP_INDEFINITE', self.cid, self.item, 'Toy')
            keep.queue_keep_action(50, 'KEEP_REMOVED', self.cid, self.item, 'Toy')
        rows = self.query('SELECT payload_json FROM notification_operational_events')
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0][0])['actor'], 'Sam J')
        self.select_keep_events('KEEP_ADDED')
        keep.notification_runtime().process_operational()
        self.push_send.assert_not_called()

    def test_owner_and_viewer_preferences_show_only_appearance_and_email(self):
        self.install()
        self.push()
        self.push('8')
        for user_id in ('7', '8'):
            self.login(user_id)
            for path in ('/preferences', '/preferences?fragment=1'):
                with self.subTest(user=user_id, path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 200)
                    html = response.text
                    forms = Forms(html).forms
                    channels = [form for form in forms if 'data-notification-channel' in form['attrs']]
                    self.assertEqual([form['attrs']['data-notification-channel'] for form in channels], ['email'])
                    self.assertNotIn('Pushover', html)
                    self.assertEqual(any(field.get('name') == 'email_event_present' for field in channels[0]['fields']), True)
                    self.assertNotIn('A' * 30, html)
                    self.assertNotIn('B' * 30, html)
                    self.assertTrue(all('value' not in field for form in forms for field in form['fields'] if field.get('type') == 'password'))
                    self.assertEqual('value="JOB_FAILED"' in html, user_id == '7')
                    shown_events = {field.get('value') for field in channels[0]['fields'] if field.get('name') == 'email_event'}
                    self.assertEqual(shown_events, notifications.EVENTS if user_id == '7' else notifications.PERSONAL_EVENTS)
                    self.assertIn('3-day Keep reminders', html)
                    self.assertIn('My Keeps expired', html)
                    for field in channels[0]['fields']:
                        if field.get('value') in notifications.EXPIRY_EVENTS:
                            self.assertNotIn('checked', field)
                    if 'fragment' in path:
                        self.assertNotIn('<html', html)
                    else:
                        self.assertEqual(html.count('/static/keep-notifications.css?'), 1)
        self.email_send.assert_not_called()
        self.push_send.assert_not_called()

    def test_owner_notifications_get_and_legacy_redirect_are_safe_and_readonly(self):
        self.install()
        self.push()
        before = self.query('SELECT * FROM notification_test_attempts')
        for path in ('/settings/notifications', '/settings/email'):
            response = self.client.get(path)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            if path.endswith('/email'):
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers['Location'], '/settings/notifications')
            else:
                self.assertEqual(response.status_code, 200)
                self.assertIn('href="/settings/notifications" class="active"', response.text)
                self.assertEqual(response.text.count('/static/keep-notifications.css?'), 1)
                self.assertEqual(response.text.count('/static/keep-notifications.js?'), 1)
                self.assertNotIn('A' * 30, response.text)
                self.assertNotIn('B' * 30, response.text)
                self.assertIn('action="/settings/notifications/pushover/preferences"', response.text)
                self.assertIn('name="user_key"', response.text)
                self.assertIn('Keep saved key', response.text)
                self.assertNotIn('Add your user key in Preferences', response.text)
        self.assertEqual(self.query('SELECT * FROM notification_test_attempts'), before)
        self.email_send.assert_not_called()
        self.push_send.assert_not_called()
        self.login('8')
        self.assertEqual(self.client.get('/settings/notifications').status_code, 403)
        self.assertEqual(self.client.get('/settings/email').status_code, 403)

    def test_preferences_sections_start_collapsed_with_summaries_for_the_displayed_choices(self):
        for user_id in ('7', '8'):
            self.login(user_id)
            for path in ('/preferences', '/preferences?fragment=1'):
                with self.subTest(user=user_id, path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 200)
                    sections = PreferenceSections(response.text).sections
                    self.assertEqual(len(sections), 2)
                    names = []
                    for section in sections:
                        self.assertNotIn('open', section['attrs'])
                        fields = section['fields']
                        self.assertTrue(fields)
                        name = fields[0]['name']
                        names.append(name)
                        self.assertTrue(all(field['name'] == name for field in fields))
                        count = sum('checked' in field for field in fields)
                        expected = 'None selected' if not count else f'All {count} selected' if count == len(fields) else f'{count} selected'
                        self.assertEqual(''.join(section['selection']).strip(), expected)
                        self.assertIn('Events' if name == 'email_event' else 'Collections', ''.join(section['summary']))
                    self.assertEqual(names, ['email_event', 'collection_id'])

    def test_empty_collection_section_has_a_useful_initial_summary(self):
        with patch.object(keep, 'get_collections', return_value={}):
            response = self.client.get('/preferences?fragment=1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PreferenceSections(response.text).sections,[])
        self.assertIn('theme_mode', response.text)

    def test_email_theme_and_events_save_atomically_without_changing_push(self):
        self.install()
        self.push()
        push = self.query('SELECT * FROM pushover_preferences')
        response = self.post('/preferences', action='email', theme_mode='light', receive_email='1',
            collection_id=str(self.cid), email_event_present='1', email_event='MEDIA_ABOUT_TO_BE_HANDLED')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT theme_mode FROM user_profiles WHERE plex_id='7'"), [('light',)])
        self.assertEqual(self.settings().email_event_preferences('owner@example.com')['events'], frozenset({notifications.REMINDER}))
        self.assertEqual(self.query('SELECT * FROM pushover_preferences'), push)
        with patch.object(notification_settings.Settings, 'save_email_events', side_effect=ValueError('private-token-error')):
            response = self.post('/preferences', action='email', theme_mode='dark', receive_email='1',
                collection_id='3', email_event_present='1', email_event='MEDIA_ADDED_TO_COLLECTION')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Your account changed.', response.text)
        self.assertNotIn('private-token-error', response.text)
        self.assertEqual(self.query("SELECT theme_mode FROM user_profiles WHERE plex_id='7'"), [('light',)])
        self.assertEqual(self.settings().email_event_preferences('owner@example.com')['events'], frozenset({notifications.REMINDER}))
        self.assertEqual(self.query("SELECT collection_id FROM recipient_subscriptions WHERE email='owner@example.com' AND enabled=1"), [(self.cid,)])

    def test_appearance_only_save_for_an_account_without_an_email_recipient_still_succeeds(self):
        self.login('8')
        response = self.post('/preferences', action='email', theme_mode='light')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT theme_mode FROM user_profiles WHERE plex_id='8'"), [('light',)])
        self.assertNotEqual(self.query("SELECT enabled FROM email_recipients WHERE email='viewer@example.com'"), [(1,)])

    def test_legacy_email_save_preserves_events_and_disabled_collection_choices(self):
        self.settings().save_email_events(notification_settings.Actor('7', True, True), 'owner@example.com', {notifications.REMINDER})
        selected = self.query("SELECT collection_id FROM recipient_subscriptions WHERE email='owner@example.com' AND enabled=1")
        response = self.post('/preferences', theme_mode='dark')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT enabled FROM email_recipients WHERE email='owner@example.com'"), [(0,)])
        self.assertEqual(self.query("SELECT collection_id FROM recipient_subscriptions WHERE email='owner@example.com' AND enabled=1"), selected)
        self.assertEqual(self.settings().email_event_preferences('owner@example.com')['events'], frozenset({notifications.REMINDER}))

    def test_intentionally_unchecked_events_are_rejected_while_email_is_enabled(self):
        before = self.query('SELECT * FROM user_profiles')
        response = self.post('/preferences?fragment=1', action='email', theme_mode='light', receive_email='1',
            collection_id=str(self.cid), email_event_present='1')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Select at least one event', response.text)
        self.assertEqual(self.query('SELECT * FROM user_profiles'), before)

    def test_push_save_does_not_change_email_or_appearance_even_if_forged_fields_are_supplied(self):
        self.install()
        self.push()
        email = self.query('SELECT * FROM email_recipients')
        response = self.post('/settings/notifications/pushover/preferences', receive_pushover='1', key_mode='keep',
            pushover_collection_id=str(self.cid), pushover_event='MEDIA_ADDED_TO_COLLECTION',
            device='phone', theme_mode='light', receive_email='1', email_event='JOB_FAILED')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.query("SELECT theme_mode FROM user_profiles WHERE plex_id='7'"), [('system',)])
        self.assertEqual(self.query('SELECT * FROM email_recipients'), email)
        self.assertEqual(self.query("SELECT device FROM pushover_preferences WHERE user_id='7'"), [('phone',)])
        self.assertEqual(self.settings().email_event_preferences('owner@example.com')['events'], notifications.MEDIA_EVENTS)

    def test_viewer_pushover_is_forbidden_and_only_personal_events_can_be_selected(self):
        self.install()
        self.push('8')
        self.login('8')
        before = self.query('SELECT * FROM pushover_preferences')
        response = self.post('/preferences?fragment=1', action='pushover', receive_pushover='1',
            pushover_collection_id=str(self.cid), pushover_event='JOB_FAILED')
        self.assertEqual(response.status_code, 403)
        for events in ([], [notifications.ADDED], [notifications.REMINDER], [notifications.KEEP_EXPIRING], [notifications.KEEP_EXPIRED], sorted(notifications.OPERATIONAL_EVENTS), ['unknown']):
            response = self.post('/preferences?fragment=1', action='email', receive_email='1',
                collection_id=str(self.cid), email_event_present='1', email_event=events)
            if len(events)==1 and events[0] in notifications.PERSONAL_EVENTS:
                self.assertEqual(response.status_code,302)
                self.assertEqual(self.settings().email_event_preferences('viewer@example.com')['events'],set(events))
            else:
                self.assertIn('role="alert"',response.text)
        self.assertEqual(self.query('SELECT * FROM pushover_preferences'), before)

    def test_regular_user_saves_appearance_optin_and_lists_without_event_fields(self):
        self.login('8')
        with closing(keep.attribution_db()) as db, db:
            db.execute("INSERT INTO notification_email_events VALUES ('viewer@example.com',?,NULL)",
                       (json.dumps([notifications.ADDED]),))
        response = self.post('/preferences?fragment=1', action='email', theme_mode='dark',
            receive_email='1', collection_id=str(self.cid))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT theme_mode FROM user_profiles WHERE plex_id='8'"), [('dark',)])
        self.assertEqual(self.settings().email_event_preferences('viewer@example.com')['events'], notifications.MEDIA_EVENTS)
        self.assertEqual(self.query("SELECT collection_id FROM recipient_subscriptions WHERE email='viewer@example.com' AND enabled=1"), [(self.cid,)])
        response = self.post('/preferences?fragment=1', action='email', theme_mode='light')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT enabled FROM email_recipients WHERE email='viewer@example.com'"), [(0,)])
        self.assertEqual(self.query("SELECT collection_id FROM recipient_subscriptions WHERE email='viewer@example.com' AND enabled=1"), [(self.cid,)])
        self.assertEqual(self.settings().email_event_preferences('viewer@example.com')['events'], notifications.MEDIA_EVENTS)

    def test_former_owner_preferences_lose_event_controls_without_changing_subscriptions(self):
        self.settings().save_email_events(notification_settings.Actor('7', True, True),
            'owner@example.com', {notifications.REMINDER, 'UPDATE_AVAILABLE'})
        before = {table: self.query('SELECT * FROM ' + table) for table in
                  ('email_recipients', 'recipient_subscriptions', 'notification_email_events')}
        with patch.object(keep, 'owner_id', return_value='8'):
            page = self.client.get('/preferences?fragment=1')
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('name="email_event"', page.text)
            self.assertNotIn('name="email_event_present"', page.text)
            self.assertNotIn('Receive email notifications', page.text)
            self.assertNotIn('name="collection_id"', page.text)
            self.assertEqual(self.settings().email_event_preferences('owner@example.com')['events'], notifications.MEDIA_EVENTS)
        self.assertEqual({table: self.query('SELECT * FROM ' + table) for table in before}, before)

    def test_owner_cannot_create_standalone_email_recipient(self):
        before = self.query('SELECT * FROM email_recipients')
        response = self.post('/settings/recipients',action='add',email='new@example.com')
        self.assertEqual(response.status_code,410)
        self.assertEqual(self.query('SELECT * FROM email_recipients'),before)

    def test_owner_tests_and_personal_push_actions_require_csrf(self):
        self.install()
        self.push()
        for path, data in (('/settings/notifications/test/email', {}),
                           ('/settings/notifications/test/pushover', {}),
                           ('/preferences?fragment=1', {'action':'test-pushover'}),
                           ('/preferences', {'action':'pushover','key_mode':'clear'})):
            self.assertEqual(self.client.post(path, data={'csrf_token':'wrong', **data}).status_code, 403)
        self.email_send.assert_not_called()
        self.push_send.assert_not_called()

    def test_real_sender_wrappers_use_fixed_body_and_saved_own_credentials_with_durable_cooldown(self):
        self.install()
        self.push()
        response = self.post('/settings/notifications/test/email', email='other@example.com', subject='Injected', message='Injected')
        self.assertEqual(response.status_code, 303)
        args = self.email_send.call_args.args
        self.assertEqual(args[0], ['owner@example.com'])
        self.assertEqual(args[1], 'Keep: Keep test notification')
        self.assertNotIn('Injected', ' '.join(map(str, args)))
        self.assertEqual(self.post('/settings/notifications/test/email').status_code, 400)
        self.assertEqual(self.email_send.call_count, 1)
        response = self.post('/settings/notifications/test/pushover', app_token='C'*30, user_key='D'*30, device='forged', message='Injected')
        self.assertEqual(response.status_code, 303)
        args, values = self.push_send.call_args
        self.assertEqual(args[:2], ('A'*30, 'B'*30))
        self.assertEqual(args[2], 'Your Keep Pushover notifications are working.')
        self.assertEqual(values['title'], 'Keep test notification')
        self.assertEqual(values['device'], '')
        self.assertIn('Test notification sent.', self.client.get(response.headers['Location']).text)
        self.assertNotIn('Your preferences were saved.', response.text)
        self.assertNotIn('B'*30, response.text)
        self.assertEqual(self.post('/settings/notifications/test/pushover').status_code, 400)
        self.assertEqual(self.push_send.call_count, 1)

    def test_fresh_key_change_between_reservation_and_real_test_send_blocks_transport(self):
        self.install()
        self.push()
        reserve = notification_settings.Settings.reserve_test
        def changed(store, *args, **kwargs):
            reservation = reserve(store, *args, **kwargs)
            with closing(keep.attribution_db()) as db, db:
                db.execute("UPDATE pushover_preferences SET generation='changed',user_key=? WHERE user_id='7'", ('C'*30,))
            return reservation
        with patch.object(notification_settings.Settings, 'reserve_test', changed):
            response = self.post('/settings/notifications/test/pushover')
        self.assertEqual(response.status_code, 400)
        self.push_send.assert_not_called()
        self.assertEqual(self.query('SELECT state,error_code FROM notification_test_attempts'), [('cancelled','preferences_changed')])

    def test_deleting_local_account_removes_push_key_and_email_subscriptions(self):
        self.install()
        self.push('local-test')
        with closing(keep.attribution_db()) as db, db:
            db.execute("INSERT INTO email_recipients(email,enabled) VALUES ('local@example.com',1)")
            keep.ensure_recipient_subscriptions(db, 'local@example.com')
        response = self.post('/settings/users/local-test/access', action='delete')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT * FROM user_profiles WHERE plex_id='local-test'"), [])
        self.assertEqual(self.query("SELECT * FROM pushover_preferences WHERE user_id='local-test'"), [])
        self.assertEqual(self.query("SELECT enabled FROM email_recipients WHERE email='local@example.com'"), [])


if __name__ == '__main__':
    import unittest
    unittest.main()
