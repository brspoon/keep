"""Follow Maintainerr events through the real queue and Jellyfin permission checks."""
from contextlib import closing
import time
import unittest
from unittest.mock import patch
from uuid import UUID

import notifications
import test_notification_address as address
import test_jellyfin_titles as titles
from test_keep import keep


class JellyfinNotificationTests(unittest.TestCase):
    def setUp(self):
        self.case = address.AddressTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.enterContext(patch.dict(keep.os.environ, KEEP_URL='https://keep.example.test'))
        self.enterContext(patch.object(keep, 'KEEP_WEBHOOK_SECRET', 'test'))
        self.name = 'Movies Leaving Jellyfin Soon'
        self.case.fixture.t.rows[0]['title'] = self.name
        self.enterContext(patch.object(keep, 'get_collections', return_value={1: self.name}))
        self.enterContext(patch.object(keep, 'get_collection_details', return_value=dict(id=1, deleteAfterDays=10)))
        code = self.case.request_code(self.case.member)
        self.case.submit(self.case.member, 'verify-address', verification_code=code)
        self.case.subscribe(self.case.member)
        self.case.send.reset_mock()

    def event(self, media_id=titles.MOVIE, **fields):
        data = dict(notificationType=notifications.ADDED, collectionName=self.name, mediaServerId=media_id)
        return keep.app.test_client().post('/api/webhooks/maintainerr', json={**data, **fields},
                                           headers={'Authorization': 'Bearer test'})

    def test_webhook_inventory_and_exclusions_share_the_catalog_id(self):
        key = 'abcdef01' * 4
        self.case.fixture.add(key, 'Second title')
        dashed = str(UUID(key)).upper()
        self.case.fixture.t.api[titles.MEDIA]['items'][-1]['mediaServerId'] = dashed
        self.assertEqual(self.event('wrong').status_code, 400)
        self.assertEqual(self.event(dashed, mediaItems=[dict(mediaServerId=key)]).json['items'], 1)
        self.assertEqual(self.event(key).status_code, 200)
        self.assertEqual(keep.prune_notification_queue(), 0)
        with closing(keep.attribution_db()) as db:
            self.assertEqual([r[0] for r in db.execute('SELECT media_id FROM notification_queue')], [key])
        self.assertEqual(keep.process_digest(), 'waiting')
        self.case.send.assert_not_called()
        now = time.time() + keep.DIGEST_QUIET_SECONDS + 1
        self.assertEqual(keep.process_digest(now=now), 'sent')
        keep.process_digest(now=now + 120)
        self.case.send.assert_called_once()
        body = self.case.send.call_args.args[-1]
        self.assertIn('Second title', body)
        self.assertNotIn('Unverified title', body)
        self.assertNotIn(self.name, body)
        self.event(dashed)
        exclusions = self.case.fixture.t.api[titles.EXCLUSIONS]
        exclusions['items'].append(dict(id=77, mediaServerId=key))
        exclusions['totalSize'] += 1
        self.assertEqual(keep.prune_notification_queue(), 1)

    def test_unreachable_before_smtp_retries_once_after_access_is_rechecked(self):
        self.assertEqual(self.event().status_code, 200)
        original = keep.jellyfin_mail_catalog
        checks = 0

        def fail_final_check(uid):
            nonlocal checks
            if uid == address.UID:
                checks += 1
                if checks == 2:
                    raise keep.JellyfinUnreachable()
            return original(uid)

        now = time.time() + keep.DIGEST_QUIET_SECONDS + 1
        with patch.object(keep, 'jellyfin_mail_catalog', side_effect=fail_final_check):
            keep.process_digest(now=now)
            row, = keep.notification_store(read_only=True).snapshot()
            self.assertEqual((row['state'], row['error_code']), ('retry', 'connect_failed'))
            keep.process_digest(now=now + 59)
            self.case.send.assert_not_called()
            self.assertEqual(keep.process_digest(now=now + 61), 'sent')
            keep.process_digest(now=now + 300)
        self.case.send.assert_called_once()
        self.assertEqual(self.case.send.call_args.args[0], ['person@example.test'])

    def test_access_lost_during_outage_suppresses_retry(self):
        self.event()
        now = time.time() + keep.DIGEST_QUIET_SECONDS + 1
        with patch.object(keep.jellyfin_titles.Catalog, 'visible_email_items',
                          side_effect=keep.JellyfinUnreachable()):
            keep.process_digest(now=now)
            row, = keep.notification_store(read_only=True).snapshot()
            self.assertEqual((row['state'], row['attempts']), ('pending', 0))
        self.case.fixture.folders[titles.MOVIE] = address.SHOWS
        keep.process_digest(now=now + 61)
        self.case.send.assert_not_called()
        row, = keep.notification_store(read_only=True).snapshot()
        self.assertEqual(row['state'], 'cancelled')

    def test_opt_out_during_outage_suppresses_retry(self):
        self.event()
        now = time.time() + keep.DIGEST_QUIET_SECONDS + 1
        with patch.object(keep.jellyfin_titles.Catalog, 'visible_email_items',
                          side_effect=keep.JellyfinUnreachable()):
            keep.process_digest(now=now)
        page = self.case.submit(self.case.member, 'email', email_event_present='1', collection_id='1')
        self.assertIn('Your preferences were saved', page.text)
        self.assertNotIn('person@example.test', keep.get_recipient_delivery_preferences())
        keep.process_digest(now=now + 61)
        self.case.send.assert_not_called()
        row, = keep.notification_store(read_only=True).snapshot()
        self.assertEqual(row['state'], 'cancelled')

    def test_owner_channel_choices_use_short_collection_labels(self):
        page = self.case.owner.get('/settings/notifications')
        self.assertEqual(page.status_code, 200)
        self.assertIn('>Movies</label>', page.text)
        self.assertNotIn(self.name, page.text)
        self.assertEqual(self.case.member.get('/settings/notifications').status_code, 403)
