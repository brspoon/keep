"""Recipient identity and privacy after migrating subscriptions to Keep accounts."""
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch
import test_keep

keep = test_keep.keep


class EmailAccountTests(TestCase):
    def setUp(self):
        test_keep.KeepTests.setUp(self)
        with closing(keep.attribution_db()) as db,db:
            db.execute("DELETE FROM recipient_subscriptions")
            db.execute("DELETE FROM email_recipients")
            db.execute("INSERT INTO email_recipients(email) VALUES ('Alex@example.com')")
            db.execute("INSERT INTO recipient_subscriptions VALUES ('Alex@example.com',1,1)")

    def account(self, uid='local:1', status='active'):
        with closing(keep.attribution_db()) as db,db:
            db.execute("""INSERT INTO user_profiles(plex_id,email,full_name,auth_type,status,plex_checked_at)
                VALUES (?,'alex@EXAMPLE.com','<b>Alex</b>',?,?,CURRENT_TIMESTAMP)""",
                (uid,'local' if uid.startswith('local') else 'plex',status))

    def test_no_address_list_or_form_on_notifications(self):
        self.account()
        html = self.client.get('/settings/notifications').text
        for text in ('Alex@example.com','<b>Alex</b>', 'Add email recipient', 'Recent deliveries'):
            self.assertNotIn(text,html)
        html = self.client.get('/settings/users').text
        self.assertIn('&lt;b&gt;Alex&lt;/b&gt;',html)
        self.assertNotIn('<b>Alex</b>',html)

    def test_unmatched_disabled_pending_or_ambiguous_address_is_ineligible(self):
        with patch.object(keep,'email_scope',return_value={1}):
            self.assertFalse(keep.get_recipient_delivery_preferences())
            self.account(status='pending')
            self.assertFalse(keep.get_recipient_delivery_preferences())
            for state in ('disabled','active'):
                with closing(keep.attribution_db()) as db,db:
                    db.execute("UPDATE user_profiles SET status=? WHERE plex_id='local:1'",(state,))
                self.assertEqual(bool(keep.get_recipient_delivery_preferences()),state=='active')
            self.account('8')
            self.assertFalse(keep.get_recipient_delivery_preferences())

    def test_email_change_moves_preferences_and_deletion_retires_them(self):
        self.account()
        with closing(keep.attribution_db()) as db,db:
            keep.retire_email(db,'alex@example.com','new@example.org')
            self.assertEqual(tuple(db.execute('SELECT * FROM recipient_subscriptions').fetchone()),('new@example.org',1,1))
            keep.retire_email(db,'new@example.org')
            self.assertFalse(db.execute('SELECT 1 FROM recipient_subscriptions').fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM email_recipients').fetchone())

    def test_dormant_subscription_does_not_enroll_another_library(self):
        self.account()
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET email_scope='[1]' WHERE plex_id='local:1'")
            for eligible in (set(), {3}, {1, 3}):
                profile = db.execute("SELECT * FROM user_profiles WHERE plex_id='local:1'").fetchone()
                with patch.object(keep, 'email_scope', return_value=eligible):
                    keep.refresh_email_choices(db, profile)
                self.assertEqual(dict(db.execute('SELECT collection_id,enabled FROM recipient_subscriptions')), {1: 1})

    def test_new_collection_preserves_explicit_optouts(self):
        self.account()
        with closing(keep.attribution_db()) as db,db:
            db.execute("INSERT INTO recipient_subscriptions VALUES ('Alex@example.com',3,0)")
            db.execute("UPDATE user_profiles SET email_scope='[1]' WHERE plex_id='local:1'")
            profile=db.execute("SELECT * FROM user_profiles WHERE plex_id='local:1'").fetchone()
            with patch.object(keep,'email_scope',return_value={1,3,5}):
                keep.refresh_email_choices(db,profile)
            self.assertEqual(dict(db.execute('SELECT collection_id,enabled FROM recipient_subscriptions')),{1:1,3:0,5:1})
            db.execute("UPDATE email_recipients SET enabled=0")
            with patch.object(keep,'email_scope',return_value={1,3,5,6}):
                keep.refresh_email_choices(db,profile)
            self.assertNotIn(6,dict(db.execute('SELECT collection_id,enabled FROM recipient_subscriptions')))
