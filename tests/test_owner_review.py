"""Owner-only navigation, issue lifetimes, and links to the underlying decisions."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import test_keep

keep = test_keep.keep


class OwnerReviewTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.heartbeat = Path(directory.name) / 'heartbeat'
        self.heartbeat.touch()
        for name in ('connection_settings', 'onboarding', 'PLEX_CLIENT_IDENTIFIER', 'notification_routes'):
            self.addCleanup(setattr, keep, name, getattr(keep, name))
        for replacement in (patch.object(keep, 'KEEP_DB_PATH', str(Path(directory.name) / 'test.sqlite')),
                            patch.object(keep, 'DIGEST_WORKER_HEARTBEAT_PATH', str(self.heartbeat)),
                            patch.dict(os.environ, RADARR_URL='http://radarr', RADARR_API_KEY='fictional',
                                       PLEX_ADMIN_TOKEN='synthetic')):
            replacement.start()
            self.addCleanup(replacement.stop)
        with patch.object(keep.api_v1, 'ApiV1'):
            keep.initialize_application_schema()
        connection = patch.object(keep.notification_routes.adapter, 'connections', keep.connection_settings)
        connection.start()
        self.addCleanup(connection.stop)
        test_keep.KeepTests.setUp(self)
        self.movie = test_keep.seed_local_sections()
        self.db = keep.attribution_db()
        self.addCleanup(self.db.close)
        with self.db:
            keep.record_mapping_reviews(self.db, keep.library_policy(self.db))

    def dispatch(self, state='review', batch='pending'):
        with self.db:
            self.db.execute("""INSERT INTO notification_dispatches
                (batch_id,provider,destination_id,generation,state,created_at,error_code)
                VALUES (?,'email','jamie@example.org','fake',?,?,'email_uncertain')""",
                (batch,state,time.time()))

    def check(self, service, passed=False):
        store = keep.connection_settings
        store.record_automatic_check(service, store.connection_fingerprint(service, keep.connection_value), passed)

    def review(self):
        with keep.app.test_request_context('/settings/general'):
            keep.session['plex_user'] = {'id': '7'}
            return keep.owner_review_summary()

    def test_successful_deliveries_keep_their_accessible_status_without_a_badge(self):
        self.dispatch()
        with self.db:
            self.db.executemany("""INSERT INTO notification_dispatches
                (batch_id,provider,destination_id,generation,state,created_at,accepted_at)
                VALUES ('sent',?,?,'fake','accepted',1,2)""",
                [('email','alex@example.org'), ('pushover','7')])
        for view in ('all', 'deliveries'):
            with self.subTest(view=view):
                page = self.client.get('/settings/activity?filter=' + view).text
                self.assertIn('alex@example.org', page)
                self.assertEqual(page.count('class="activity-row delivery-event"'), 3)
                self.assertEqual(page.count('data-local-time="activity"'), 3)
                self.assertEqual(page.count('<span class="visually-hidden">Sent</span>'), 2)
                self.assertNotIn('notification-delivery-state status-badge', page)
                self.assertIn('>NEEDS REVIEW</span>', page)
                self.assertIn('data-delivery-review', page)

    def test_upgrade_only_flags_subscriptions_it_actually_pauses(self):
        with self.db:
            self.db.execute("DELETE FROM account_upgrade")
            self.db.executemany("INSERT INTO email_recipients(email,enabled) VALUES (?,?)",
                                [('OWNER@example.com', 1), ('former@example.org', 0), ('missing@example.org', 1)])
        with patch.object(keep.api_v1, 'ApiV1'):
            keep.initialize_application_schema()
        states = dict(self.db.execute("SELECT email,enabled FROM email_recipients"))
        self.assertEqual(states, {'OWNER@example.com': 1, 'former@example.org': 0, 'missing@example.org': 0})
        self.assertEqual(self.review().sections, {'users': 1})
        page = self.client.get('/settings/users').text
        self.assertIn('Account menu, Admin needs review', page)
        self.assertIn('aria-label="Admin, needs review"', page)
        self.assertIn('aria-label="Users, needs review"', page)
        summary = page.split('class="review-note upgrade-summary"', 1)[1].split('</form>', 1)[0]
        self.assertIn('>NEEDS REVIEW</span>', summary)
        self.assertIn('Paused 1 email subscription without a unique account', summary)
        self.client.post('/settings/users/acknowledge-upgrade', data={'csrf_token': 'test-csrf'})
        with patch.object(keep.api_v1, 'ApiV1'):
            keep.initialize_application_schema()
        self.assertNotIn('data-owner-review', self.client.get('/settings/users').text)
        self.assertEqual(dict(self.db.execute("SELECT email,enabled FROM email_recipients")), states)

    def test_account_menu_tabs_and_resolution(self):
        with self.db:
            self.db.execute("UPDATE account_upgrade SET unmatched=2, reviewed=0")
        self.dispatch()
        page = self.client.get('/settings/general').text
        self.assertIn('Account menu, Admin needs review', page)
        self.assertIn('aria-label="Admin, needs review"', page)
        self.assertNotIn('mapping-review-link', page)
        self.assertIn('aria-label="Users, needs review"', page)
        self.assertIn('aria-label="Activity, needs review"', page)
        self.assertNotIn('aria-label="Jobs, needs review"', page)
        self.assertEqual(self.review().sections, {'activity': 1, 'users': 1})
        self.client.post('/settings/users/acknowledge-upgrade', data={'csrf_token':'test-csrf'})
        self.assertEqual(self.review().sections, {'activity': 1})
        response = self.client.post('/settings/notifications/review', data=dict(
            csrf_token='test-csrf', batch_id='pending', provider='email', destination_id='jamie@example.org',
            action='discard', return_activity='1', return_review='1'))
        self.assertEqual(response.location, '/settings/activity?filter=review')
        self.assertNotIn('data-owner-review', self.client.get('/settings/activity').text)

    def test_unconfirmed_deletions_are_actionable_without_touching_media(self):
        with self.db:
            event = self.db.execute("""INSERT INTO activity_log(action, description)
                VALUES ('season-delete-unconfirmed','Season deletion needs review for series 1')""").lastrowid
            normal = self.db.execute("""INSERT INTO activity_log(action, description)
                VALUES ('media-deleted','Completed')""").lastrowid
            self.db.executemany("INSERT INTO activity_log(action, description) VALUES ('login', ?)",
                                [('Routine login',)] * 65)
        page = self.client.get('/settings/activity?filter=review').text
        self.assertIn('Season deletion unconfirmed for series 1', page)
        self.assertEqual(page.count('>NEEDS REVIEW</span>'), 1)
        self.assertIn('<p class="review-note">Check the files',page)
        self.assertNotIn('Routine login', page)
        url = f'/settings/activity/deletions/{event}/review'
        self.assertEqual(self.client.post(url).status_code,403)
        for target in (normal, event, event):
            self.client.post(f'/settings/activity/deletions/{target}/review',data={'csrf_token':'test-csrf'})
        self.assertEqual([r[0] for r in self.db.execute('SELECT activity_id FROM reviewed_deletions')], [event])
        self.assertEqual(self.review().activity, 0)
        history = self.client.get('/settings/activity?filter=library').text
        self.assertIn('Season deletion unconfirmed for series 1', history)
        self.assertNotIn('>NEEDS REVIEW</span>', history)
        self.assertEqual(self.db.execute('SELECT description FROM activity_log WHERE id=?', (event,)).fetchone()[0],
                         'Season deletion needs review for series 1')
        self.delete.assert_not_called()

    def test_unauthorized_account_sees_no_signal_or_review_actions(self):
        with self.db:
            self.db.execute("""INSERT INTO user_profiles(plex_id,auth_type,status,can_delete_any,local_sections)
                VALUES ('guest','local','active',1,?)""",(json.dumps([self.movie]),))
            self.db.execute("INSERT INTO activity_log(action,description) VALUES ('media-delete-unconfirmed','sample')")
        with self.client.session_transaction() as s:
            s['plex_user'] = dict(id='guest', auth_type='local', username='Jamie',session_version=0)
        with patch.object(keep,'owner_review_summary', side_effect=AssertionError('owner only')):
            page = self.client.get('/help')
            self.assertEqual(page.status_code,200)
            self.assertNotIn('data-owner-review',page.text)
            self.assertNotIn('Admin needs review',page.text)
            self.assertEqual(self.client.post('/settings/activity/deletions/1/review',
                                             data={'csrf_token':'test-csrf'}).status_code,403)

    def test_only_current_repeated_connection_failures_and_bad_providers(self):
        self.check('radarr')
        self.assertFalse(self.review().sections)
        self.check('radarr')
        self.check('email')
        self.check('email')
        self.assertEqual(self.review().sections,{'connections':1,'notifications':1})
        page = self.client.get('/settings/connections').text
        self.assertIn('Review connections', page)
        self.assertEqual(page.count('>NEEDS REVIEW</span>'), 1)
        self.assertIn('>NEEDS REVIEW</span>', page.split('id="radarr-title"', 1)[1].split('</summary>', 1)[0])
        self.assertIn('<p class="review-note">Repeated checks failed.', page)
        with patch.dict(os.environ, RADARR_URL='http://another',EMAIL_ENABLED='false'):
            self.assertFalse(self.review().sections)
        self.check('radarr',True)
        self.check('email',True)
        with patch.dict(os.environ, PUSHOVER_ENABLED='true',PUSHOVER_APP_TOKEN=''):
            self.assertIn('pushover', self.review().notifications)
        self.assertFalse(self.review().sections)

    def test_review_badge_follows_each_provider_in_the_collapsed_summary(self):
        def expect(*affected):
            page = self.client.get('/settings/notifications').text
            for provider in ('email', 'pushover'):
                panel = page.split(f'id="notification-{provider}"', 1)[1].split('</details>', 1)[0]
                summary, editor = panel.split('</summary>', 1)
                self.assertEqual(editor.count('<p class="review-note">'), int(provider in affected))
                self.assertEqual('data-review-target' in summary, provider in affected)
                self.assertEqual(summary.count('>NEEDS REVIEW</span>'), int(provider in affected))
                self.assertIn('service-state help status-indicator', summary)
                self.assertNotIn('Automatic:', summary)
                self.assertNotIn('notification-state status-badge', summary)

        expect()
        self.check('email')
        expect()
        self.check('email')
        expect('email')
        with patch.dict(os.environ, PUSHOVER_ENABLED='true', PUSHOVER_APP_TOKEN=''):
            expect('email', 'pushover')
            self.check('email', True)
            expect('pushover')
        expect()

    def test_stale_pending_test_and_rejected_delivery_but_no_retry_or_other_test(self):
        self.dispatch('rejected','rejected')
        self.dispatch('retry','retry')
        now = time.time()
        with self.db:
            for i, user, age in [(1,'7',120),(2,'7',0),(3,'19',120)]:
                self.db.execute("""INSERT INTO notification_test_attempts
                  (id,user_id,kind,credential_scope,destination_generation,reserved_at,state)
                  VALUES (?,?,'notification','fake','test',?,'reserved')""",(str(i)*32,user,now-age))
        self.assertEqual(self.review().activity,2)
        page = self.client.get('/settings/activity?filter=review').text
        self.assertEqual(page.count('data-delivery-review'),2)
        matches = self.client.get('/settings/activity?filter=review&q=needs+review',
                                  headers={'X-Keep-History': 'activity'}).text
        self.assertEqual(matches.count('data-delivery-review'), 2)
        self.assertIn('Test notification', matches)
        self.assertEqual(page.count('>NEEDS REVIEW</span>'),2)
        self.assertEqual(page.count('>Resend</button>'),1)

    def test_conflict_and_account_selection_have_one_destination(self):
        with self.db:
            self.db.execute("""INSERT INTO user_profiles(plex_id,auth_type,local_sections,plex_conflict)
                VALUES ('local:a','local','[]',?)""",(json.dumps({'id':'23'}),))
        self.assertEqual(self.review().sections,{'users':1})
        with self.db:
            self.db.execute("UPDATE user_profiles SET local_sections=?,plex_conflict=? WHERE plex_id='local:a'",
                            (json.dumps([self.movie]),json.dumps({'id':'23','ignored':True})))
        self.assertFalse(self.review().sections)

    def test_jobs_page_only_displays_badges_for_problems(self):
        self.check('radarr', passed=True)
        with self.db:
            self.db.executemany("""INSERT INTO background_jobs(job_id,run_token,started,status,result)
                VALUES (?,'example',?,?,?)""", [
                ('onboarding-cleanup', time.time(), 'success', 'Completed'),
                ('release-check', time.time(), 'waiting', 'Waiting for the next release check'),
                ('plex-access-sync', time.time(), 'failed', 'Connection unavailable'),
            ])
        page = self.client.get('/settings/jobs').text
        for label in ('Completed', 'Healthy', 'Waiting'):
            self.assertIn(f'class="visually-hidden" data-job-status>{label}</span>', page)
        self.assertIn('class="job-status job-status-failed" data-job-status>Retrying</span>', page)
        self.assertIn('Waiting for the next release check', page)
        self.assertNotIn('>NEEDS REVIEW</span>', page)

    @patch.dict(os.environ, MAINTAINERR_URL='http://maintainerr', EMAIL_ENABLED='false')
    def test_notification_job_badges_follow_enabled_channels(self):
        with self.db:
            self.db.execute("""INSERT INTO background_jobs(job_id,run_token,started,status,result)
                VALUES ('queue-cleanup','example',?,'failed','Result unavailable')""", (time.time(),))
            self.db.execute("""INSERT INTO notification_transitions
                VALUES ('job','queue-cleanup','','failed',1)""")
        self.assertEqual(self.review().jobs, [])
        with patch.dict(os.environ, PUSHOVER_ENABLED='true', PUSHOVER_APP_TOKEN='A' * 30):
            self.assertEqual(self.review().jobs, ['queue-cleanup'])

    def test_persistent_job_recovery_suppresses_probes_and_delivery_duplicates(self):
        with self.db:
            self.db.executemany("""INSERT INTO background_jobs(job_id,run_token,started,status,result)
                VALUES (?,'example',?,'failed','Result unavailable')""",
                [(job,time.time()) for job in ('release-check','probe-radarr','email-digest')])
        self.assertFalse(self.review().sections)
        with self.db:
            self.db.execute("""INSERT INTO notification_transitions
                SELECT 'job',job_id,'','failed',1 FROM background_jobs""")
            self.db.execute("UPDATE background_jobs SET status='review' WHERE job_id='email-digest'")
        self.assertEqual(self.review().jobs,['release-check'])
        def release_check_row():
            page = self.client.get('/settings/jobs').text
            return page.split('data-job-id="release-check"', 1)[1].split('</article>', 1)[0]
        self.assertIn('Review jobs',self.client.get('/settings/jobs').text)
        self.assertIn('>NEEDS REVIEW</span>', release_check_row())
        self.assertIn('class="job-result review-note"', release_check_row())
        with self.db:
            self.db.execute("UPDATE background_jobs SET status='success' WHERE job_id='release-check'")
        self.assertEqual(self.client.get('/settings/jobs?format=json').json['review_jobs'],[])
        self.assertNotIn('>NEEDS REVIEW</span>', release_check_row())
        self.assertNotIn('class="job-result review-note"', release_check_row())
        self.assertIn('class="visually-hidden" data-job-status>Completed</span>', release_check_row())

    def test_successful_manual_retest_clears_alert_and_queues_automatic_verification(self):
        self.check('email')
        self.check('email')
        with patch.object(keep,'test_smtp_connection'):
            response = self.client.post('/settings/connections',data={'csrf_token':'test-csrf','action':'smtp'})
        self.assertIn('/settings/notifications', response.location)
        self.assertFalse(self.review().notifications)
        self.assertTrue(keep.connection_settings.automatic_due('email', keep.connection_value))

    def test_stale_worker_is_one_issue_until_next_heartbeat(self):
        past = time.time()-360
        os.utime(self.heartbeat,(past,past))
        self.assertEqual(self.review().jobs, ['worker'])
        self.assertIn('data-worker-review >', self.client.get('/settings/jobs').text)
        self.heartbeat.touch()
        self.assertFalse(self.review().jobs)

    def test_delivery_worker_exception_requires_repeated_failures_then_clears(self):
        job = 'email-digest'
        initial = time.time()-360
        for i, status in enumerate(('failed','failed','success')):
            finished = initial + 180*i + (120 if i else 0)
            with self.db:
                store = keep.background_jobs.Store
                store._write_start(self.db,job,str(i),finished-1)
                store._write_finish(self.db,job,str(i),finished,1,status,'Result unavailable',30)
            self.assertEqual(self.review().jobs, [job] if i==1 else [])

    def test_review_history_paginates_before_filtering_out_resolved_events(self):
        with self.db:
            self.db.executemany("""INSERT INTO activity_log(action,description)
                VALUES ('media-delete-unconfirmed',?)""",[(f'Review film {i}',) for i in range(52)])
            self.db.execute("INSERT INTO reviewed_deletions(activity_id) VALUES (1)")
        first,cursor = keep.notification_store().history('7',activity=True,review=True)
        second,end = keep.notification_store().history('7',cursor,activity=True,review=True)
        self.assertEqual(self.review().activity,51)
        self.assertEqual(len(first),50)
        self.assertEqual([row['description'] for row in second],['Review film 1'])
        self.assertIsNone(end)
