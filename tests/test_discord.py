"""Discord webhook contract and end-to-end delivery using only local fixtures."""
from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

import requests

import discord_webhook as discord
import notifications as n
import notification_settings
import test_notification_app_routes as fixture


keep = fixture.keep
ENDPOINT = '123456789012345678'
TOKEN = 'synthetic_' * 6
URL = 'https://discord.com/api/webhooks/' + ENDPOINT + '/' + TOKEN
SECOND = URL.replace(ENDPOINT, '223456789012345678')
POSTER = 'https://image.tmdb.org/t/p/w500/example.jpg'
ROUTE = '/settings/notifications/discord'
TEST = '/settings/notifications/test/discord'
REVIEW = '/settings/notifications/review'


class WebhookTests(TestCase):
    def test_exact_host_and_path_only(self):
        with patch.object(requests, 'Session') as session:
            for url in (URL + '?wait=false', URL + '#token', URL.replace('https:', 'http:'),
                        URL.replace('.com', '.com@localhost'), URL.replace('.com', '.com.example'),
                        URL.replace(ENDPOINT, '..'), URL.replace(TOKEN, 'abc'), URL + '\n'):
                self.assertEqual(discord.send(url, {}), n.Outcome('rejected', 'configuration'))
            session.assert_not_called()
        self.assertEqual(discord.webhook_id(URL.replace('api/', 'api/v10/')), ENDPOINT)

    def call(self, status, body=b'', headers=None):
        with patch.object(requests, 'Session') as session:
            client = session.return_value.__enter__.return_value
            if isinstance(status, Exception):
                client.post.side_effect = status
            else:
                response = client.post.return_value.__enter__.return_value
                response.status_code, response.headers = status, headers or {}
                response.iter_content.return_value = [body]
            result = discord.send(URL, discord.notice('Keep', 'Example'))
            self.assertFalse(client.trust_env)
            client.post.assert_called_once()
            options = client.post.call_args.kwargs
            self.assertEqual(options['params'], {'wait': 'true'})
            self.assertFalse(options['allow_redirects'])
            self.assertEqual(options['json']['allowed_mentions'], {'parse': []})
            self.assertNotIn(TOKEN, repr(result))
            return result

    def test_only_explicit_acknowledgment_counts(self):
        valid = json.dumps(dict(webhook_id=ENDPOINT, id='765432109876543210')).encode()
        self.assertEqual(self.call(200, valid).state, 'accepted')
        for status in (204, 301, 503, requests.ReadTimeout(URL), requests.ConnectionError(URL)):
            self.assertEqual(self.call(status), n.Outcome('review', 'response_uncertain'))
        for body in (b'{}', b'garbage', b' '*65536 + valid, valid.replace(ENDPOINT.encode(), b'1')):
            self.assertEqual(self.call(200, body).state, 'review')
        self.assertEqual(self.call(404, TOKEN.encode()), n.Outcome('rejected', 'rejected'))
        self.assertEqual(self.call(requests.ConnectTimeout(URL)), n.Outcome('retry', 'connect_failed'))

    def test_honor_retry_after(self):
        with patch.object(discord.time, 'time', return_value=100):
            self.assertEqual(self.call(429, b'{"retry_after":100.1}'), n.Outcome('retry', 'quota', retry_at=201))
            self.assertEqual(self.call(429, b'', {'Retry-After': '120'}).retry_at, 220)

    def test_embed_limits_and_private_urls(self):
        item = dict(title='[title](https://example.org) @everyone <@42>', collection='Movies',
                    year=2020, days=2, poster_url=POSTER)
        payload = discord.digest([item] * 12, 'https://keep.example.test')
        cards = payload['embeds']
        self.assertEqual(len(cards), 10)
        self.assertEqual(cards[0]['thumbnail']['url'], POSTER)
        self.assertEqual(sum('url' in c for c in cards), 1)
        self.assertIn('2 more', cards[-1]['footer']['text'])
        self.assertIn('2020', cards[0]['title'])
        self.assertIn('Leaving in 2 days', cards[0]['description'])
        self.assertNotIn('@everyone', str(payload))
        self.assertNotIn('<@42>', str(payload))
        for private in ('/kept/artwork/42', POSTER + '?token=abc', 'https://localhost/img.jpg'):
            self.assertEqual(discord.poster(private), '')
        self.assertNotIn('url', discord.notice('Hi', 'Hello', 'https://me:secret@keep.example')['embeds'][0])
        cards = discord.digest([dict(item, title='🎬'*400, collection='🎬'*400)]*12, '')['embeds']
        self.assertLess(sum(len((c['title']+c['description']).encode('utf-16-le'))//2 for c in cards), 5900)


class ChannelTests(TestCase):
    def setUp(self):
        self.case = fixture.NotificationAppRoutesTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.login('7')
        self.post, self.query, self.client = self.case.post, self.case.query, self.case.client
        self.cid = self.case.cid
        sender = patch.object(discord, 'send', return_value=n.Outcome('accepted'))
        self.send = sender.start()
        self.addCleanup(sender.stop)
        self.runtime = keep.notification_runtime()

    def save(self, name='Cinema', webhook=URL, **changes):
        data = dict(action='save', enabled='1', name=name, webhook=webhook,
                    collection_id=str(self.cid), event=list(n.PUSH_EVENTS))
        data.update(changes)
        result = self.post(ROUTE, **data)
        self.assertEqual(result.status_code, 303, result.text[:200])
        return self.query('SELECT id FROM discord_channels WHERE name=?', (name,))[0][0]

    def test_owner_only_csrf_validation_and_redaction(self):
        self.assertIn(self.client.post(ROUTE, data={'action':'save'}).status_code, (400, 403))
        channel = self.save()
        for changes in (dict(webhook=URL+'?x'), dict(name='Cinema',webhook=SECOND),
                        dict(webhook=URL), dict(event='bad'), dict(collection_id='999'),
                        dict(collection_id='', event=n.ADDED), dict(event=n.INCLUDE_OWN)):
            data = dict(action='save', name='Other', webhook=SECOND, enabled='1', event=n.ADDED,
                        collection_id=str(self.cid))
            data.update(changes)
            result = self.post(ROUTE, **data)
            self.assertEqual(result.status_code, 400)
            self.assertNotIn(TOKEN, result.text)
        self.assertNotIn(TOKEN, self.client.get('/settings/notifications').text)
        self.assertNotIn(TOKEN, repr(self.runtime.destinations()))
        self.assertNotIn(TOKEN, str(self.query('SELECT * FROM activity_log')))
        self.case.login('8')
        for path in (ROUTE, TEST):
            self.assertIn(self.post(path, action='remove', channel_id=channel, confirm_remove='1').status_code, (302,403))
        self.assertEqual(len(self.query('SELECT id FROM discord_channels')), 1)
        self.send.assert_not_called()

    def test_tests_use_only_saved_channel_and_appear_in_history(self):
        a = self.save()
        b = self.save('System', SECOND, event='JOB_FAILED', collection_id=[])
        self.assertEqual(self.post(TEST, channel_id=a, webhook=SECOND).status_code, 303)
        self.assertEqual(self.send.call_args.args[0], URL)
        self.assertEqual(self.post(TEST, channel_id=a).status_code, 400)
        self.assertEqual(self.post(TEST, channel_id=b).status_code, 303)
        self.assertEqual(self.send.call_args.args[0], SECOND)
        self.assertNotIn('discord', keep.notification_store().latest_sends())
        page = self.client.get('/settings/activity?q=cinema').text
        self.assertIn('Test notification · Cinema', page)
        self.assertNotIn('Test notification · System', page)
        self.assertNotIn(TOKEN, page)
        self.assertEqual(self.send.call_count, 2)

    def test_unconfirmed_test_requires_review(self):
        channel = self.save()
        self.send.return_value = n.Outcome('review', 'response_uncertain')
        self.assertEqual(self.post(TEST, channel_id=channel).status_code, 400)
        self.case.clock += 70
        self.assertEqual(self.post(TEST, channel_id=channel).status_code, 400)
        self.send.assert_called_once()
        test_id = self.query('SELECT id FROM notification_test_attempts')[0][0]
        self.assertEqual(self.post(REVIEW, provider='discord', batch_id='test:'+test_id,
                                  destination_id='7', action='discard').status_code, 303)
        self.assertEqual(self.query('SELECT state FROM notification_test_attempts'), [('cancelled',)])

    def test_test_quota_only_affects_the_same_channel(self):
        channel = self.save()
        other = self.save('Other', SECOND)
        self.send.return_value = n.Outcome('retry', 'quota', retry_at=1400)
        self.assertEqual(self.post(TEST, channel_id=channel).status_code, 400)
        self.case.clock += 90
        self.send.return_value = n.Outcome('accepted')
        self.assertEqual(self.post(TEST, channel_id=channel).status_code, 400)
        self.assertEqual(self.post(TEST, channel_id=other).status_code, 303)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.query('SELECT provider, generation FROM notification_cooldowns'),
                         [('discord', channel)])

    def test_fresh_owner_and_channel_guard_during_delivery_and_test(self):
        channel = self.save()
        target = next(t for t in self.runtime.destinations() if t.provider == 'discord')
        actor = notification_settings.Actor('7', True, True)
        settings = self.case.settings()
        test = settings.reserve_test(actor, 'discord', channel_id=channel)
        self.save(webhook=SECOND, channel_id=channel)
        self.assertIsNone(settings.channel_test_endpoint(actor, 'discord', test.id))
        self.assertEqual(self.runtime.send(target, {}).state, 'cancelled')
        self.save(webhook='', channel_id=channel, enabled='0')
        self.assertEqual(self.post(TEST, channel_id=channel).status_code, 400)
        self.save(webhook='', channel_id=channel)
        self.assertEqual(self.query('SELECT webhook FROM discord_channels'), [(SECOND,)])
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET plex_access='revoked' WHERE plex_id='7'")
        self.assertNotIn('discord', self.runtime.enabled_providers())
        self.assertFalse(settings.channel_destinations([self.cid]))
        self.send.assert_not_called()

    def test_keep_action_anonymous_or_named_per_channel_without_pushover(self):
        selected = ['KEEP_ADDED', n.INCLUDE_OWN]
        self.save(event=selected)
        self.save('Named', SECOND, event=selected, include_names='1')
        item = dict(self.case.item, image_path=POSTER)
        with patch.object(keep, 'get_collection_media', return_value={'items':[item]}), \
             patch.object(keep, 'change_maintainerr_exclusion'), \
             closing(keep.attribution_db()) as db:
            with db:
                db.execute("UPDATE user_profiles SET display_name='Sample Viewer' WHERE plex_id='7'")
            response = self.client.post('/api/keep', json=dict(collectionId=self.cid,mediaId='42'),
                                        headers={'X-CSRF-Token':'test-csrf'})
            self.assertEqual(response.status_code, 200)
        self.send.assert_not_called()
        self.runtime.process_operational()
        self.runtime.process_operational()
        payloads = {c.args[0]:c.args[1] for c in self.send.call_args_list}
        self.assertEqual(self.send.call_count, 2)
        self.assertNotIn('Sample Viewer', str(payloads[URL]))
        self.assertIn('Sample Viewer', str(payloads[SECOND]))
        self.assertIn('Test Movie (2026)', str(payloads[URL]))
        self.assertIn(POSTER, str(payloads[URL]))
        self.case.push_send.assert_not_called()

    def test_expiry_and_reminders_once_per_matching_channel(self):
        self.save()
        self.save('Second', SECOND)
        self.case.schedule()
        self.assertEqual(self.case.scan(), 2)
        self.assertEqual(self.case.scan(), 0)
        self.runtime.process_operational(now=self.case.deadline.timestamp()-3600)
        with patch.object(keep,'get_collection_exclusions',return_value={'items':[self.case.item]}), \
             patch.object(keep,'change_maintainerr_exclusion'):
            self.assertEqual(keep.expire_due_keeps(self.case.deadline)['released'], 1)
        self.runtime.process_operational(now=self.case.deadline.timestamp())
        self.assertEqual(self.send.call_count, 4)
        for url in (URL, SECOND):
            calls = [str(c.args[1]) for c in self.send.call_args_list if c.args[0]==url]
            self.assertEqual(len(calls), 2)
            self.assertIn('expires on', calls[0])
            self.assertIn('ended automatically', calls[1])

    def test_no_backlog_and_scoped_media(self):
        keep.queue_notifications(self.cid, ['41'], n.ADDED, now=100)
        self.save(event=n.ADDED)
        self.save('Other', SECOND, event=n.REMINDER, collection_id='3')
        keep.queue_notifications(self.cid, ['42'], n.ADDED, now=110)
        keep.queue_notifications(self.cid, ['43'], n.REMINDER, now=110)
        def resolve(events):
            return [dict(collection_id=r['collection_id'],media_id=r['media_id'],title='Movie '+r['media_id'],
                         collection='Movies',days=7,poster_id='42') for r in events]
        with patch.object(keep, 'reconcile_reminder_queue'), patch.object(keep, 'resolve_digest', side_effect=resolve), \
             patch.object(keep, 'get_kept_item_poster', return_value=POSTER):
            self.runtime.process_digest(now=120, quiet_seconds=0)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[0], URL)
        payload = str(self.send.call_args.args[1])
        self.assertIn('Movie 42', payload)
        self.assertNotIn('Movie 41', payload)
        self.assertNotIn('Movie 43', payload)
        self.assertIn(POSTER, payload)

    def test_channel_quota_does_not_block_others_or_replay_success(self):
        a = self.save()
        self.save('Other', SECOND)
        def send(url, body):
            return n.Outcome('retry', 'quota', retry_at=500) if url == URL else n.Outcome('accepted')
        self.send.side_effect = send
        keep.notification_store().observe_update('5.0.0',now=100)
        self.runtime.process_operational(now=101)
        self.runtime.process_operational(now=400)
        self.assertEqual(self.send.call_count, 2)
        self.send.side_effect = None
        self.runtime.process_operational(now=501)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.send.call_args.args[0], URL)
        self.assertEqual(self.query('SELECT attempts FROM notification_dispatches WHERE destination_id=?',(a,)), [(2,)])
        self.assertIn('Last sent', self.client.get('/settings/notifications').text)

    def test_old_review_cannot_be_resent_to_a_replacement_webhook(self):
        channel = self.save()
        self.send.return_value = n.Outcome('rejected', 'rejected')
        keep.notification_store().observe_update('5.0.0', now=100)
        self.runtime.process_operational(now=110)
        batch = self.query('SELECT batch_id FROM notification_dispatches')[0][0]
        self.save(channel_id=channel, webhook=SECOND)
        page = self.client.get('/settings/activity?filter=review').text
        self.assertIn('Keep updates · Cinema', page)
        self.assertNotIn('data-review-retry', page)
        fields = dict(batch_id=batch, provider='discord', destination_id=channel)
        self.assertEqual(self.post(REVIEW, **fields, action='retry', confirm_duplicate='1').status_code, 409)
        self.assertEqual(self.post(REVIEW, **fields, action='discard').status_code, 303)
        self.runtime.process_operational()
        self.send.assert_called_once()

    def test_removal_cancels_pending_and_review_requires_confirmation(self):
        channel = self.save()
        self.send.return_value = n.Outcome('review', 'response_uncertain')
        keep.notification_store().observe_update('5.0.0',now=100)
        self.runtime.process_operational(now=110)
        batch = self.query('SELECT batch_id FROM notification_dispatches')[0][0]
        fields = dict(batch_id=batch, provider='discord', destination_id=channel, action='retry')
        self.assertEqual(self.post(REVIEW, **fields).status_code, 400)
        self.assertEqual(self.post(REVIEW, **fields, confirm_duplicate='1').status_code, 303)
        self.assertEqual(self.post(ROUTE, action='remove', channel_id=channel).status_code, 400)
        self.assertEqual(self.post(ROUTE, action='remove', channel_id=channel, confirm_remove='1').status_code, 303)
        self.assertEqual(self.query('SELECT state FROM notification_dispatches'), [('cancelled',)])
        self.assertEqual(self.query('SELECT id FROM discord_channels'), [])
        self.send.assert_called_once()
