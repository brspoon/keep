"""Local ntfy contract checks and independent owner destinations."""
import json
from unittest import TestCase
from unittest.mock import patch

import requests

import notifications as n
import ntfy
import test_notification_app_routes as fixture


class TransportTests(TestCase):
    def test_validates_origin_topic_token_and_priority(self):
        form = dict(server='https://NTFY.SH:443/', topic='film-1', token='tk_example')
        config, _ = ntfy.configure(form, None)
        self.assertEqual(ntfy.endpoint(config), ntfy.Endpoint(ntfy.DEFAULT_SERVER, 'film-1', 'tk_example', 3))
        for origin in ('http://ntfy.sh', 'https://name:pass@host', 'https://host/topic', 'https://host?q',
                       'https://host#frag', 'https://host:90000', 'file:///a', 'https://host\\other'):
            with self.assertRaises(ValueError):
                ntfy.server_url(origin)
        for change in (dict(server='http://lan:8080'), dict(topic='a/b'), dict(topic='v1'),
                       dict(topic='a'*65), dict(token='a\r\nb'), dict(priority='6')):
            with self.assertRaises(ValueError):
                ntfy.configure({**form, **change}, None)
        self.assertNotIn('tk_example', repr(ntfy.endpoint(config)))
        text = ntfy.notice('Keep', '🎬'*2000, 'https://name:pass@host')
        self.assertLessEqual(len(text['message'].encode()), 4096)
        self.assertNotIn('click', text)

    def test_posts_one_authenticated_message_and_checks_receipt(self):
        target = ntfy.Endpoint('https://push.test', 'secret-topic', 'tk_sample', 4)
        message = ntfy.notice('Keep', 'A movie', 'https://keep.test/kept')
        self.assertNotIn('click', ntfy.notice('Keep', 'A movie', 'https://keep.test/?token=private'))
        receipt = dict(id='sample', event='message', topic=target.topic)
        with patch.object(requests, 'Session') as session:
            client = session.return_value.__enter__.return_value
            reply = client.post.return_value.__enter__.return_value
            reply.headers = {}
            reply.status_code = 200
            reply.iter_content.return_value = [json.dumps(receipt).encode()]
            self.assertEqual(ntfy.send(target, message).state, 'accepted')
            client.post.assert_called_once()
            args = client.post.call_args
            self.assertEqual(args.args[0], 'https://push.test/')
            self.assertEqual(args.kwargs['headers']['Authorization'], 'Bearer tk_sample')
            self.assertEqual(args.kwargs['json'], dict(message, priority=4, topic=target.topic))
            self.assertEqual(message['click'], 'https://keep.test/kept')
            self.assertFalse(client.trust_env or args.kwargs['allow_redirects'])
            reply.iter_content.return_value = [b'{"event":"message","topic":"other","id":"unexpected"}']
            self.assertEqual(ntfy.send(target, message).state, 'review')
            for status, state in ((302, 'review'), (403, 'rejected'), (503, 'review')):
                reply.status_code = status
                self.assertEqual(ntfy.send(target, message).state, state)
            reply.status_code, reply.headers = 429, {'Retry-After': '180'}
            with patch('time.time', return_value=100):
                self.assertEqual(ntfy.send(target, message), n.Outcome('retry', 'quota', retry_at=280))
            client.post.side_effect = requests.ReadTimeout()
            self.assertEqual(ntfy.send(target, message).state, 'review')
            client.post.side_effect = requests.ConnectTimeout()
            self.assertEqual(ntfy.send(ntfy.Endpoint('http://ntfy', 'local', '', 2), message).state, 'retry')
            self.assertNotIn('Authorization', client.post.call_args.kwargs['headers'])


class TopicTests(TestCase):
    def setUp(self):
        self.case = fixture.NotificationAppRoutesTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.login('7')
        self.route = '/settings/notifications/ntfy'
        self.test_url = '/settings/notifications/test/ntfy'
        self.data = dict(action='save', name='Movies', server='https://ntfy.sh', topic='film-private',
                         token='tk_sample', priority='5', enabled='1', event=list(n.PUSH_EVENTS),
                         collection_id=str(self.case.cid))
        mock = patch.object(ntfy, 'send', return_value=n.Outcome('accepted'))
        self.sender = mock.start()
        self.addCleanup(mock.stop)
        self.runtime = fixture.keep.notification_runtime()

    def save(self, **changes):
        result = self.case.post(self.route, **{**self.data, **changes})
        self.assertEqual(result.status_code, 303)
        return self.case.query('SELECT id FROM ntfy_topics WHERE name=?', (changes.get('name', 'Movies'),))[0][0]

    @patch.dict('os.environ', EMAIL_ENABLED='false', PUSHOVER_ENABLED='false')
    def test_jobs_follow_the_only_enabled_topic_without_email(self):
        def jobs():
            return {job['id'] for job in self.case.client.get('/settings/jobs?format=json').json['jobs']}

        initial = jobs()
        key = self.save()
        self.assertEqual(jobs() - initial, {'reminder-scan', 'reminder-reconcile', 'queue-cleanup', 'email-digest'})
        self.save(channel_id=key, topic='', token='', enabled='0')
        self.assertEqual(jobs(), initial)
        self.sender.assert_not_called()

    def test_no_secret_in_forms_or_history_and_no_token_forwarding(self):
        key = self.save()
        self.save(channel_id=key, topic='', token='', priority='2')
        changed = dict(self.data, channel_id=key, server='https://other.test', token='', topic='second')
        self.assertEqual(self.case.post(self.route, **changed).status_code, 400)
        self.assertEqual(self.case.post(self.test_url, channel_id=key, server='https://other.test').status_code, 303)
        self.assertEqual(self.sender.call_args.args[0], ntfy.Endpoint('https://ntfy.sh', 'film-private', 'tk_sample', 2))
        page = self.case.client.get('/settings/notifications?provider=ntfy').text
        log = self.case.client.get('/settings/activity?q=ntfy').text
        self.assertIn('Test notification · Movies', log)
        self.assertIn('public topic', page)
        for secret in ('tk_sample', 'film-private'):
            self.assertNotIn(secret, page + log + repr(self.runtime.destinations()))
        self.save(channel_id=key, clear_token='1', token='')
        self.assertEqual(self.case.query('SELECT token FROM ntfy_topics'), [('',)])
        self.case.login('8')
        for path in (self.route, self.test_url):
            self.assertIn(self.case.post(path, channel_id=key, **self.data).status_code, (302, 403))
        self.sender.assert_called_once()

    def test_independent_topics_retry_and_disable(self):
        one = self.save()
        two = self.save(name='Jobs', topic='ops-private', priority='2', event='UPDATE_AVAILABLE', collection_id=[])
        self.assertEqual(self.case.post(self.route, **dict(self.data, name='Duplicate')).status_code, 400)
        self.case.schedule()
        self.assertEqual(self.case.scan(), 1)
        self.runtime.process_operational(now=self.case.deadline.timestamp()-3600)
        self.sender.assert_called_once()
        self.assertEqual(self.sender.call_args.args[0].priority, 5)
        self.sender.reset_mock()
        self.sender.side_effect = lambda e, m: n.Outcome('retry', 'quota', retry_at=500) if e.priority == 2 else n.Outcome('accepted')
        fixture.keep.notification_store().observe_update('5.0.0', now=100)
        self.runtime.process_operational(now=110)
        self.assertEqual(self.sender.call_count, 2)
        self.save(name='Jobs', channel_id=two, topic='', token='', enabled='0')
        self.runtime.process_operational(now=501)
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(self.case.query('SELECT state FROM notification_dispatches WHERE destination_id=?', (two,)), [('cancelled',)])
        self.assertEqual(self.case.post(self.route, action='remove', channel_id=one, confirm_remove='1').status_code, 303)
        self.assertNotIn('ntfy', self.runtime.enabled_providers())
