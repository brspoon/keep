"""Exercise owner decisions against the real Flask transactions with synthetic Plex evidence."""
from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

import test_keep
from test_plex_access_lease import access_snapshot

keep = test_keep.keep


class AccountTransitions(TestCase):
    def setUp(self):
        test_keep.KeepTests.setUp(self)
        env = patch.dict('os.environ',RADARR_URL='http://radarr',RADARR_API_KEY='test')
        env.start()
        self.addCleanup(env.stop)
        keep.seerr_store()
        self.movie = test_keep.seed_local_sections()
        self.email = 'alex@example.org'
        with closing(keep.attribution_db()) as db,db:
            db.execute("""INSERT INTO user_profiles(plex_id,email,auth_type,local_sections,password_hash)
                VALUES ('local:abc',?,'local',?,'old')""",(self.email,json.dumps([self.movie])))
            db.execute("""INSERT INTO keep_attribution(collection_id,media_id,user_id,username)
                VALUES ('1','42','local:abc','Alex')""")
            db.execute("INSERT INTO media_libraries(library_key,service,external_id,name,path) VALUES ('radarr:1','radarr','1','Movies','/movies')")

    def profile(self,uid):
        with closing(keep.attribution_db()) as db:
            return db.execute('SELECT * FROM user_profiles WHERE plex_id=?',(uid,)).fetchone()

    def collide(self):
        self.assertFalse(keep.remember_plex_user(dict(id='11',email=self.email,username='Alex'),access_verified=True))
        self.assertFalse(self.profile('11'))
        snapshot = access_snapshot({'7','11'})
        snapshot['profiles']['11'] = dict(username='Alex',email=self.email)
        return snapshot

    def convert(self,uid,decision,snapshot,**kwargs):
        version = keep.editor_version(self.profile(uid),set())
        with patch.object(keep,'get_plex_user_access_snapshot',return_value=snapshot):
            return self.client.post('/settings/users/'+uid+'/convert',data=dict(csrf_token='test-csrf',
                editor_version=version,decision=decision,**kwargs))

    def test_keep_local_prevents_import_even_after_email_change(self):
        self.collide()
        self.assertEqual(self.convert('local:abc','keep',None).status_code,302)
        self.assertFalse(keep.remember_plex_user(dict(id='11',email='changed@example.org',username='Alex'),access_verified=True))
        self.assertFalse(self.profile('11'))

    def test_verified_conversion_round_trip_preserves_keep_and_invalidates_credentials(self):
        snapshot=self.collide()
        self.assertEqual(self.convert('local:abc','plex',None).status_code,409)
        self.assertEqual(self.convert('local:abc','plex',snapshot).status_code,302)
        self.assertFalse(self.profile('local:abc'))
        self.assertEqual(self.profile('11')['password_hash'],'')
        self.assertNotIn('id="local-conversion-11"', self.client.get('/settings/users').text)
        with closing(keep.attribution_db()) as db,db:
            db.execute("UPDATE user_profiles SET plex_access='revoked' WHERE plex_id='11'")
            db.execute("INSERT INTO user_library_permissions VALUES ('11','radarr:1')")
            self.assertEqual(db.execute('SELECT user_id FROM keep_attribution').fetchone()[0],'11')
        page = self.client.get('/settings/users').text
        self.assertIn('data-conversion-start aria-controls="local-conversion-11"', page)
        self.assertIn('aria-labelledby="conversion-title-11" hidden', page)
        self.assertIn('data-conversion-cancel>Cancel', page)
        with closing(keep.attribution_db()) as db,db:
            db.execute("DELETE FROM user_library_permissions WHERE user_id='11'")
        for unavailable in (None,snapshot):
            rejected = self.convert('11','local',unavailable,email=self.email,library_key=self.movie)
            self.assertEqual(rejected.status_code,409)
            self.assertIn('aria-labelledby="conversion-title-11">', rejected.text)
            self.assertIn('data-plex-editor hidden', rejected.text)
        with patch.object(keep,'issue_local_setup') as issue:
            self.assertEqual(self.convert('11','local',access_snapshot({'7'}),email=self.email,library_key=self.movie).status_code,302)
            uid=issue.call_args.args[0]
        self.assertEqual(self.profile(uid)['status'],'pending')
        self.assertEqual(self.profile(uid)['former_plex'],'11')
        with closing(keep.attribution_db()) as db:
            self.assertEqual(db.execute('SELECT user_id FROM keep_attribution').fetchone()[0],uid)
        self.collide()
        self.assertTrue(self.profile(uid)['plex_conflict'])

    def test_migration_runs_once_and_preserves_disabled_status(self):
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET local_sections=NULL,status='disabled' WHERE plex_id='local:abc'")
            keep.reconcile_accounts(db)
            row = db.execute("SELECT * FROM user_profiles WHERE plex_id='local:abc'").fetchone()
            self.assertEqual(set(json.loads(row['local_sections'])),{self.movie,keep.section_key('2')})
            self.assertTrue(row['account_review'])
            self.assertEqual(row['status'],'disabled')
            db.execute("UPDATE user_profiles SET local_sections='[]' WHERE plex_id='local:abc'")
            keep.reconcile_accounts(db)
            self.assertEqual(db.execute("SELECT local_sections FROM user_profiles WHERE plex_id='local:abc'").fetchone()[0],'[]')

    def test_keep_from_older_session_preserves_verified_plex_email(self):
        keep.remember_plex_user(dict(id='11', username='Alex', email='verified@example.org'),
                                access_verified=True)
        keep.record_keeper(1, '99', dict(id='11', username='Alex', email='old@example.org'))
        self.assertEqual(self.profile('11')['email'], 'verified@example.org')

    def test_disabled_local_user_cannot_receive_another_invitation(self):
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET status='disabled' WHERE plex_id='local:abc'")
        with patch.object(keep, 'send_local_setup_email') as send, self.assertRaises(LookupError):
            keep.issue_local_setup('local:abc')
        send.assert_not_called()
        self.assertIsNone(self.profile('local:abc')['invite_token_hash'])

    def test_mapping_override_and_restore(self):
        for choice,expected in [('blocked',False),('auto',True)]:
            with closing(keep.attribution_db()) as db:
                version=keep.mapping_editor(db,'radarr')['version']
            response=self.client.post('/settings/connections',data={'csrf_token':'test-csrf','action':'map-radarr',
                'mapping_version':version,'map.radarr:1':choice})
            self.assertEqual(response.status_code,200)
            if choice == 'blocked':
                self.assertIn('value="blocked" selected>Exclude from mapping</option>', response.text)
            with closing(keep.attribution_db()) as db:
                self.assertEqual(bool(keep.mapped_roots(keep.library_policy(db),{self.movie})),expected)

    def test_mapping_identifies_each_source_folder_and_plex_picker(self):
        with closing(keep.attribution_db()) as db, db:
            db.execute("""INSERT INTO media_libraries(library_key,service,external_id,name,path)
                VALUES ('sonarr:2','sonarr','2','TV Shows','/data/tv')""")
        with patch.dict('os.environ', SONARR_URL='http://sonarr', SONARR_API_KEY='test'):
            test_keep.seed_local_sections()
            page = self.client.get('/settings/connections').text
        for service, name, path in [('Radarr', 'Movies', '/movies'), ('Sonarr', 'TV Shows', '/data/tv')]:
            with self.subTest(service=service):
                self.assertIn(f'>{service} root folder</div>', page)
                self.assertIn(f'<strong>{name}</strong><bdi>{path}</bdi>', page)
                self.assertIn(f'aria-label="Plex library for {service} root folder {path}"', page)

    def test_owner_can_map_different_paths_to_a_compatible_plex_library(self):
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE media_libraries SET path='/data/films' WHERE library_key='radarr:1'")
            mapping = keep.mapping_editor(db, 'radarr')
        self.assertFalse(mapping['roots'][0]['automatic'])
        self.assertEqual(list(mapping['labels'].values()), ['Movies'])
        payload = {'csrf_token': 'test-csrf', 'action': 'map-radarr',
                   'mapping_version': mapping['version'], 'map.radarr:1': '2'}
        self.assertEqual(self.client.post('/settings/connections', data=payload).status_code, 400)
        payload['map.radarr:1'] = '1'
        saved = self.client.post('/settings/connections', data=payload)
        self.assertEqual(saved.status_code, 200)
        self.assertIn('selected>Manual · Movies</option>', saved.text)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(keep.library_policy(db)['matches']['radarr:1'], ['1'])

    def test_invalid_management_does_not_create_account(self):
        response=self.client.post('/settings/users/local',data=dict(csrf_token='test-csrf',
            full_name='Morgan',display_name='M',email='m@example.org',can_delete_media='1',library_key=self.movie))
        self.assertEqual(response.status_code,400)
        self.assertIn('Delete any title',response.text)
        with closing(keep.attribution_db()) as db:
            self.assertFalse(db.execute("SELECT 1 FROM user_profiles WHERE email='m@example.org'").fetchone())

    def test_activity_combines_deliveries_and_account_changes_across_pages(self):
        import html
        import re
        import time
        keep.notification_store()
        with closing(keep.attribution_db()) as db, db:
            db.execute("INSERT INTO notification_batches VALUES ('demo','review',100,NULL)")
            db.execute("INSERT INTO notification_runs(batch_id) VALUES ('demo')")
            db.execute("INSERT INTO notification_dispatches(batch_id,provider,destination_id,generation,state,created_at,last_attempt,error_code) VALUES ('demo','email','jamie@example.org','generation','review',?,?,'email_uncertain')",(time.time()+1,time.time()))
            db.executemany("INSERT INTO activity_log(action,description) VALUES ('user-created',?)",
                           [(f'Created account {i:02d}',) for i in range(53)])
        first = self.client.get('/settings/activity').get_data(as_text=True)
        self.assertIn('jamie@example.org', first)
        self.assertIn('The mail server did not confirm delivery.', first)
        self.assertNotIn('email_uncertain', first)
        url = html.unescape(re.search(r'data-older href="([^"]+)"', first)[1])
        second = self.client.get(url, headers={'X-Keep-History':'activity'}).get_data(as_text=True)
        self.assertNotIn('jamie@example.org', second)
        self.assertEqual(re.findall(r'Created account (\d+)', first+second),
                         [f'{i:02d}' for i in reversed(range(53))])
        filtered = self.client.get('/settings/activity?filter=deliveries').get_data(as_text=True)
        self.assertIn('jamie@example.org', filtered)
        self.assertNotIn('Created account 52', filtered)
        for keyword in ('Jamie@EXAMPLE', 'Leaving summary', 'Email', 'mail server did not confirm', 'needs review'):
            matched = self.client.get('/settings/activity', query_string={
                'filter': ['users', 'deliveries'], 'q': keyword},
                headers={'X-Keep-History': 'activity'}).text
            self.assertIn('jamie@example.org', matched)
            self.assertNotIn('Created account 52', matched)
        combined = self.client.get('/settings/activity?filter=users&filter=review').text
        self.assertIn('jamie@example.org', combined)
        self.assertIn('Created account 52', combined)
        self.assertIn('No activity matches', self.client.get(
            '/settings/activity?q=generation&filter=deliveries').text)
        self.assertIn('Created account 00', self.client.get(
            '/settings/activity?filter=users&filter=deliveries&q=account+00').text)
