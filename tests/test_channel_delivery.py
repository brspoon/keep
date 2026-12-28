"""Exercise owner destinations through Keep's real routes and serial worker."""
from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

import requests

import notifications as n
from notification_settings import CHANNELS
import test_notification_app_routes as fixture


keep = fixture.keep
BOT = '123456789:synthetic_' + 'x' * 30
DESTINATIONS = {
    'webhook': (dict(url='https://example.test/hook/private', header_name='X-Api-Key', header_value='synthetic-key'),
                dict(url='https://example.test/hook/updates')),
    'gotify': (dict(server='https://notify.example', token='A-test-123'), dict(token='B-test-456')),
    'telegram': (dict(token=BOT, chat_id='-100987654321'), dict(chat_id='8989101')),
    'ntfy': (dict(server='https://push.example', topic='film-private', token='tk_sample'), dict(topic='jobs-private')),
}


class ChannelDeliveryTests(TestCase):
    def setUp(self):
        self.case = fixture.NotificationAppRoutesTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.login('7')
        self.senders = {}
        for key in DESTINATIONS:
            sender = patch.object(CHANNELS[key], 'send', return_value=n.Outcome('accepted'))
            self.senders[key] = sender.start()
            self.addCleanup(sender.stop)
        self.runtime = keep.notification_runtime()

    def save(self, key, name='Cinema', **options):
        form = dict(action='save', name=name, event=list(n.PUSH_EVENTS), collection_id=str(self.case.cid),
                    enabled='1', **DESTINATIONS[key][0])
        result = self.case.post('/settings/notifications/' + key, **{**form, **options})
        self.assertEqual(result.status_code, 303, result.text[:250])
        return self.case.query(f'SELECT id FROM {n.CHANNEL_TABLES[key]} WHERE name=?', (name,))[0][0]

    def test_independent_saved_test_delivery_and_private_fields(self):
        for key, (config, other) in DESTINATIONS.items():
            with self.subTest(provider=key):
                route = '/settings/notifications/' + key
                self.assertIn(self.case.client.post(route, data=config).status_code, (400, 403))
                a = self.save(key)
                b = self.save(key, 'System', event='JOB_FAILED', collection_id=[], **other)
                test = '/settings/notifications/test/' + key
                self.assertEqual(self.case.post(test, channel_id=a, **other).status_code, 303)
                self.assertEqual(self.case.post(test, channel_id=a).status_code, 400)
                self.assertEqual(self.case.post(test, channel_id=b).status_code, 303)
                calls = self.senders[key].call_args_list
                self.assertNotEqual(calls[0].args[0], calls[1].args[0])
                self.assertNotIn(key, keep.notification_store().latest_sends())
                history = self.case.client.get('/settings/activity?q=' + key).text
                self.assertIn('Test notification · Cinema', history)
                self.assertIn('Test notification · System', history)
                page = self.case.client.get(route.rsplit('/', 1)[0]).text
                for field in ('token', 'chat_id', 'topic', 'url', 'header_value'):
                    if field in config:
                        self.assertNotIn(config[field], page + history + repr(self.runtime.destinations()))
                self.case.login('8')
                for path in (test, route):
                    self.assertIn(self.case.post(path, channel_id=a, action='remove', confirm_remove='1').status_code, (302, 403))
                self.assertEqual(self.senders[key].call_count, 2)
                self.case.login('7')

    def test_only_matching_collections_and_named_opt_in(self):
        for key, (_, other) in DESTINATIONS.items():
            self.save(key, event=['KEEP_ADDED', n.INCLUDE_OWN])
            self.save(key, 'Named', event=['KEEP_ADDED', n.INCLUDE_OWN], include_names='1', **other)
        with patch.object(keep, 'get_collection_media', return_value={'items':[self.case.item]}), \
             patch.object(keep, 'change_maintainerr_exclusion'), closing(keep.attribution_db()) as db:
            with db:
                db.execute("UPDATE user_profiles SET display_name='Sample Viewer' WHERE plex_id='7'")
            result = self.case.client.post('/api/keep', json=dict(collectionId=self.case.cid, mediaId='42'),
                                           headers={'X-CSRF-Token':'test-csrf'})
            self.assertEqual(result.status_code, 200)
        self.runtime.process_operational()
        self.runtime.process_operational()
        for sender in self.senders.values():
            self.assertEqual(sender.call_count, 2)
            self.assertEqual(sum('Sample Viewer' in str(c.args[1]) for c in sender.call_args_list), 1)

    def test_quota_retries_do_not_replay_accepted_notifications(self):
        for key, sender in self.senders.items():
            self.save(key)
            sender.side_effect = [n.Outcome('retry', 'quota', retry_at=500), n.Outcome('accepted')]
        keep.notification_store().observe_update('5.0.0', now=100)
        for now in (101, 450, 501, 650):
            self.runtime.process_operational(now=now)
        for sender in self.senders.values():
            self.assertEqual(sender.call_count, 2)

    def test_replacement_blocks_old_review_and_pending_delivery(self):
        ids = {key:self.save(key) for key in DESTINATIONS}
        for sender in self.senders.values():
            sender.return_value = n.Outcome('review', 'response_uncertain')
        keep.notification_store().observe_update('5.0.0', now=100)
        self.runtime.process_operational(now=101)
        for key, saved_id in ids.items():
            batch = self.case.query('SELECT batch_id FROM notification_dispatches WHERE destination_id=?', (saved_id,))[0][0]
            self.save(key, channel_id=saved_id, **DESTINATIONS[key][1])
            fields = dict(batch_id=batch, provider=key, destination_id=saved_id)
            response = self.case.post('/settings/notifications/review', **fields, action='retry', confirm_duplicate='1')
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.case.post('/settings/notifications/review', **fields, action='discard').status_code, 303)
            self.senders[key].assert_called_once()


def response(session, code, body):
    client = session.return_value.__enter__.return_value
    reply = client.post.return_value.__enter__.return_value
    reply.status_code, reply.headers = code, {}
    reply.iter_content.return_value = [json.dumps(body).encode()]
    return client


class WebhookTests(TestCase):
    @patch.object(requests, 'Session')
    def test_payload_is_structured_and_response_body_is_ignored(self, session):
        hook = CHANNELS['webhook']
        form = dict(DESTINATIONS['webhook'][0], header_name_2='Authorization', header_value_2='Bearer sample',
                    body_template='{"text":"{title} {message}","meta":[true,"{event}","{url}"]}')
        fields, _ = hook.configure(form, None)
        endpoint = hook.endpoint(fields)
        msg = hook.notice('Keep', 'Movie "A" {event}', 'https://keep.test', kind='KEEP_ADDED')
        client = response(session, 202, {'secret':'never read'})
        result = hook.send(endpoint, msg)
        self.assertEqual((result.state, result.http_status), ('accepted', 202))
        args = client.post.call_args.kwargs
        self.assertEqual(args['json'], dict(text='Keep Movie "A" {event}', meta=[True, 'KEEP_ADDED', 'https://keep.test']))
        self.assertEqual(args['headers']['Authorization'], 'Bearer sample')
        self.assertEqual(args['headers']['X-Api-Key'], 'synthetic-key')
        client.post.return_value.__enter__.return_value.iter_content.assert_not_called()
        self.assertFalse(args['allow_redirects'])
        for status, state in ((401, 'rejected'), (429, 'retry'), (307, 'review'), (502, 'review')):
            response(session, status, {})
            result = hook.send(endpoint, msg)
            self.assertEqual((result.state, result.http_status), (state, status))

    def test_standard_digest_omits_private_data(self):
        hook = CHANNELS['webhook']
        item = dict(title='Movie', year=2025, collection='Films', urgent=True, actor_id='private',
                    poster_url='private', media_id='private', days=5)
        msg = hook.digest([item], 'https://keep.test?secret')
        self.assertEqual(msg['event'], 'LEAVING_SUMMARY')
        self.assertTrue(msg['items'][0]['reminder'])
        self.assertNotIn('private', str(msg))
        self.assertNotIn('secret', str(msg))

    def test_template_limit_counts_substitutions_across_decoded_values(self):
        hook = CHANNELS['webhook']
        form = dict(DESTINATIONS['webhook'][0])
        form['body_template'] = '{"a":"{title}","b":["' + r'\u007bmessage}' * 23 + '"]}'
        hook.configure(form, None)
        form['body_template'] = form['body_template'].replace('{title}', '{title}{event}')
        with self.assertRaisesRegex(ValueError, '24 substitutions'):
            hook.configure(form, None)

    def test_validates_url_headers_and_template(self):
        hook = CHANNELS['webhook']
        fields, _ = hook.configure(DESTINATIONS['webhook'][0], None)
        for form in (dict(url='file:///tmp/other'), dict(url='https://name:pass@host'),
                     dict(url='https://other.test'), dict(header_name='Host', header_value='other'),
                     dict(header_name='X-Key', header_value='one\r\nTwo'),
                     dict(header_name='X-Key', header_value='one', header_name_2='X-key', header_value_2='two'),
                     dict(body_template='[]'), dict(body_template='{"n":NaN}'), dict(body_template='{invalid')):
            with self.subTest(form=form), self.assertRaises(ValueError):
                hook.configure(form, fields)
        cleared, _ = hook.configure(dict(clear_headers='1', url='https://other.test'), fields)
        self.assertEqual(cleared['headers_json'], '{}')

    @patch.object(requests, 'Session')
    def test_manual_test_reports_only_http_status(self, session):
        case = fixture.NotificationAppRoutesTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.login('7')
        route = '/settings/notifications/'
        result = case.post(route+'webhook', action='save', name='Cinema', enabled='1',
                           event='JOB_FAILED', **DESTINATIONS['webhook'][0])
        self.assertEqual(result.status_code, 303)
        key = case.query('SELECT id FROM outgoing_webhooks')[0][0]
        for code in (204, 403):
            case.clock += 90
            response(session, code, {'secret':'synthetic-response'})
            result = case.post(route+'test/webhook', channel_id=key)
            page = case.client.get(route[:-1]).text if code == 204 else result.text
            self.assertIn('HTTP ' + str(code), page)
            self.assertNotIn('synthetic-response', page)


class GotifyTests(TestCase):
    @patch.object(requests, 'Session')
    def test_failure_priority_link_and_token_scope(self, session):
        gotify = CHANNELS['gotify']
        form = dict(server='https://push.test/gotify/', token='A-synthetic', priority='3', failure_priority='9')
        fields, _ = gotify.configure(form, None)
        saved = gotify.endpoint(fields)
        for kind, priority in [('JOB_FAILED', 9), ('CONNECTION_FAILED', 9), ('JOB_RESTORED', 3), ('KEEP_EXPIRED', 3)]:
            client = response(session, 200, {'id':1234})
            message = gotify.notice('Keep', 'Alert', 'https://keep.test', kind=kind)
            self.assertEqual(gotify.send(saved, message).state, 'accepted')
            args = client.post.call_args
            self.assertEqual(args.args[0], 'https://push.test/gotify/message')
            self.assertEqual(args.kwargs['headers']['X-Gotify-Key'], 'A-synthetic')
            self.assertEqual(args.kwargs['json']['priority'], priority)
            self.assertIn('https://keep.test', str(args.kwargs['json']['extras']))
            self.assertNotIn('A-synthetic', str(args.kwargs['json']))
        for changes in (dict(server='https://other.test', token=''), dict(priority='20'),
                        dict(server='https://other.test?x'), dict(server='https://user:secret@host')):
            with self.assertRaises(ValueError):
                gotify.configure({**form, **changes}, fields)


class TelegramTests(TestCase):
    @patch.object(requests, 'Session')
    def test_chat_types_and_formatted_message(self, session):
        telegram = CHANNELS['telegram']
        for chat in ('-100123', '12345', '@Channel'):
            fields, _ = telegram.configure(dict(token=BOT, chat_id=chat), None)
            endpoint = telegram.endpoint(fields)
            client = response(session, 200, {'ok':True, 'result':{'message_id':5}})
            message = telegram.notice('Keep', 'A & <B>', 'https://keep.test/kept')
            self.assertEqual(telegram.send(endpoint, message).state, 'accepted')
            args = client.post.call_args
            self.assertTrue(args.args[0].endswith('/sendMessage'))
            self.assertFalse(args.kwargs['allow_redirects'])
            payload = args.kwargs['json']
            self.assertEqual(payload['chat_id'], chat.lower())
            self.assertIn('<b>Keep</b>\nA &amp; &lt;B&gt;', payload['text'])
            self.assertIn('Open in Keep', str(payload['reply_markup']))
        for bad in (dict(token='x/y', chat_id='123'), dict(token=BOT, chat_id='secret/123')):
            with self.assertRaises(ValueError):
                telegram.configure(bad, None)

    @patch.object(requests, 'Session')
    def test_artwork_quota_and_ambiguous_responses(self, session):
        telegram = CHANNELS['telegram']
        endpoint = telegram.Endpoint(BOT, '-1234')
        photo = 'https://image.tmdb.org/t/p/w500/example.jpg'
        caption = telegram.notice('Keep', '🎬'*1500, image=photo)
        self.assertLessEqual(len(caption['caption'].replace('<b>Keep</b>', 'Keep').encode('utf-16-le')), 2048)
        self.assertNotIn('photo', telegram.notice('Keep', 'Title', image='https://private.test/file'))
        client = response(session, 429, {'parameters': {'retry_after': 180}})
        with patch('time.time', return_value=100):
            self.assertEqual(telegram.send(endpoint, caption).retry_at, 280)
        self.assertTrue(client.post.call_args.args[0].endswith('/sendPhoto'))
        self.assertEqual(client.post.call_args.kwargs['json']['photo'], photo)
        response(session, 200, {'ok': False})
        self.assertEqual(telegram.send(endpoint, caption).state, 'review')
