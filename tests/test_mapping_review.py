"""Folder discovery, operator feedback, and permission boundaries."""
from contextlib import closing
import json
import os
from unittest import TestCase
from unittest.mock import Mock, patch

import test_keep
from test_plex_access_lease import access_snapshot

keep = test_keep.keep


def folder(service, number, path):
    return dict(key=f'{service}:{number}', external_id=str(number), service=service,
                path=path, name=path.rsplit('/', 1)[-1])


class MappingReview(TestCase):
    def setUp(self):
        test_keep.KeepTests.setUp(self)
        env = patch.dict(os.environ, RADARR_URL='http://radarr', RADARR_API_KEY='test',
                         SONARR_URL='http://sonarr', SONARR_API_KEY='test', PLEX_ADMIN_TOKEN='test')
        env.start()
        self.addCleanup(env.stop)
        self.movie = test_keep.seed_local_sections()
        self.refresh('radarr', '/movies')
        self.refresh('sonarr', '/tv')
        with closing(keep.attribution_db()) as db, db:
            db.execute("""INSERT INTO user_profiles(plex_id,email,auth_type,can_delete_media,
                can_delete_any,local_sections) VALUES ('local:abc','alex@example.org','local',1,1,?)""",
                       (json.dumps([self.movie]),))

    def refresh(self, service, *paths):
        rows = [folder(service, i, path) for i, path in enumerate(paths, 1)]
        with patch.object(keep.media_services, 'discover_libraries', return_value=rows):
            keep.refresh_media_libraries(service)

    def version(self, service):
        with closing(keep.attribution_db()) as db:
            return keep.mapping_editor(db, service)['version']

    def save(self, service, *choices, version=None):
        fields = {f'map.{service}:{i}': v for i, v in enumerate(choices, 1)}
        return self.client.post('/settings/connections', data=dict(
            csrf_token='test-csrf', action='map-' + service,
            mapping_version=version or self.version(service), **fields))

    def connections(self):
        return self.client.get('/settings/connections').text

    def test_owner_can_resolve_one_service_at_a_time_and_exclude_unknown_folders(self):
        self.refresh('radarr', '/movies', '/downloads/kids')
        self.refresh('sonarr', '/series')
        with patch.object(keep.media_services, 'discover_libraries') as read:
            page = self.connections()
            self.assertIn('2 library mappings need review', page)
            self.assertEqual(page.count('>NEEDS REVIEW</span>'), 2)
            self.assertEqual(page.count('data-mapping-issue="missing"'), 2)
            self.assertEqual(page.count('class="review-note mapping-reason"'), 2)
            for key in ('radarr:2', 'sonarr:1'):
                self.assertIn(f'aria-describedby="issue-{key}"', page)
                self.assertLess(page.index(f'id="issue-{key}"'), page.index(f'id="map-{key}"'))
            self.assertIn('aria-label="Admin, needs review"', self.client.get('/settings/users').text)
            read.assert_not_called()
        with closing(keep.attribution_db()) as db:
            self.assertEqual(keep.mapped_roots(keep.library_policy(db), {self.movie}), {'radarr:1'})
        response = self.save('radarr', 'auto', 'blocked')
        self.assertIn('1 library mapping needs review', response.text)
        self.assertIn('selected>Exclude from mapping', response.text)
        response = self.save('sonarr', '2')
        self.assertNotIn('id="review-mappings"', response.text)
        self.assertNotIn('class="review-note mapping-reason"', response.text)
        self.assertNotIn('aria-label="Admin, needs review"', self.client.get('/settings/users').text)
        self.assertNotIn('>NEEDS REVIEW</span>', response.text)

    def test_owner_alert_never_appears_for_another_viewer(self):
        self.refresh('radarr', '/other')
        self.assertIn('aria-label="Admin, needs review"', self.client.get('/help').text)
        with self.client.session_transaction() as state:
            state['plex_user'] = {'id': 'local:abc', 'auth_type': 'local', 'username': 'Alex',
                                  'thumb': '', 'session_version': 0}
        with patch.object(keep, 'owner_review_summary', side_effect=AssertionError('Owner only')):
            response = self.client.get('/help')
            self.assertEqual(response.status_code, 200)
            self.assertIn('id="account-menu"', response.text)
            self.assertNotIn('aria-label="Admin, needs review"', response.text)
            self.assertNotIn('data-owner-review', response.text)

    def test_changed_manual_path_does_not_fall_back_or_get_excluded_by_another_edit(self):
        self.assertEqual(self.save('radarr', '1').status_code, 200)
        previous = self.version('radarr')
        self.refresh('radarr', '/movies/moved', '/external')
        self.assertEqual(self.save('radarr', '1', version=previous).status_code, 400)
        page = self.save('radarr', 'review', 'blocked').text
        self.assertIn('data-mapping-issue="changed"', page)
        self.assertIn('1 library mapping needs review', page)
        with closing(keep.attribution_db()) as db:
            self.assertFalse(keep.mapped_roots(keep.library_policy(db), {self.movie}))
            self.assertEqual(db.execute("SELECT section_keys FROM plex_user_default_mappings WHERE library_key='radarr:1'").fetchone()[0], '["1"]')
        self.assertNotIn('id="review-mappings"', self.save('radarr', 'auto', 'blocked').text)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(keep.mapped_roots(keep.library_policy(db), {self.movie}), {'radarr:1'})

    def test_plex_sync_detects_ambiguous_overlap_and_recovery_without_an_arr_test(self):
        with closing(keep.attribution_db()) as db:
            proof = json.loads(db.execute('SELECT payload FROM plex_user_default_proof').fetchone()[0])
        proof['sections']['3'] = dict(key='3', name='Kids', kind='movie', locations=['/movies/kids'])
        with patch.object(keep, 'get_plex_user_access_snapshot', side_effect=lambda: access_snapshot({'7'})), \
                patch.object(keep, 'get_plex_library_access_snapshot', return_value=(proof, keep.plex_defaults_scope(), [])):
            keep.sync_plex_user_access()
            self.assertIn('data-mapping-issue="ambiguous"', self.connections())
            del proof['sections']['3']
            keep.sync_plex_user_access()
            self.assertNotIn('id="review-mappings"', self.connections())

    def test_unavailable_proof_does_not_invent_failures_or_clear_an_override(self):
        self.save('radarr', 'blocked')
        with closing(keep.attribution_db()) as db, db:
            db.execute('UPDATE plex_user_default_proof SET valid=0')
        page = self.connections()
        self.assertNotIn('id="review-mappings"', page)
        self.assertIn('Waiting for verified Plex libraries', page)
        test_keep.seed_local_sections()
        self.assertIn('selected>Exclude from mapping', self.connections())

    def test_existing_alert_survives_plex_outage_without_using_stale_evidence_for_access(self):
        self.refresh('radarr', '/unmatched')
        with closing(keep.attribution_db()) as db, db:
            db.execute('UPDATE plex_user_default_proof SET valid=0')
        with patch.object(keep, 'library_policy', side_effect=AssertionError('Menu must use saved count')):
            self.assertIn('aria-label="Admin, needs review"', self.client.get('/help').text)
        self.assertIn('data-mapping-issue="pending"', self.connections())
        self.assertIn('1 library mapping needs review', self.connections())
        self.assertFalse(keep.granted_library_keys({'id': 'local:abc'}))

    def test_unmatched_roots_suspend_delegated_access_and_repair_preserves_existing_choices(self):
        with closing(keep.attribution_db()) as db, db:
            db.execute("INSERT INTO user_profiles(plex_id,can_delete_media) VALUES ('8',1)")
            db.execute("INSERT INTO user_library_permissions VALUES ('8','radarr:1')")
        for uid in ('8', 'local:abc'):
            self.assertEqual(keep.granted_library_keys({'id':uid}), {'radarr:1'})
        self.save('radarr', 'blocked')
        for uid in ('8', 'local:abc'):
            self.assertFalse(keep.granted_library_keys({'id':uid}))
        self.assertEqual(keep.granted_library_keys({'id':'7'}), {'radarr:1','sonarr:1'})
        self.save('radarr', 'auto')
        for uid in ('8', 'local:abc'):
            self.assertEqual(keep.granted_library_keys({'id':uid}), {'radarr:1'})

    def test_verified_catalog_without_tv_can_still_exclude_sonarr(self):
        with closing(keep.attribution_db()) as db, db:
            proof = json.loads(db.execute('SELECT payload FROM plex_user_default_proof').fetchone()[0])
            del proof['sections']['2']
            keep.plex_user_defaults.reconcile(db, proof=proof, scope=keep.plex_defaults_scope(), owner_id='7')
        self.assertIn('No compatible Plex libraries', self.connections())
        self.assertNotIn('id="review-mappings"', self.save('sonarr', 'blocked').text)

    def test_monitor_refreshes_changed_inventory_and_keeps_last_good_on_failure(self):
        jobs = Mock()
        jobs.requested.return_value = False
        jobs.run.side_effect = lambda job, fn, **kw: fn()
        rows = [folder('radarr', 1, '/movies'), folder('radarr', 2, '/unmatched')]
        with patch.object(keep, 'job_store', return_value=jobs), \
                patch.object(keep.connection_monitor, 'SERVICES', ('radarr',)), \
                patch.object(keep.connection_settings, 'automatic_due', return_value=True), \
                patch.object(keep.media_services, 'test_connection', return_value={'version': '1'}), \
                patch.object(keep.media_services, 'discover_libraries', side_effect=[rows, ValueError(), rows[:1]]):
            keep.connection_monitor_once()
            self.assertIn('1 library mapping needs review', self.connections())
            keep.connection_monitor_once()
            self.assertIn('/unmatched', self.connections())
            keep.connection_monitor_once()
            self.assertNotIn('id="review-mappings"', self.connections())

    def test_setup_queues_configured_services_only(self):
        with patch.object(keep, 'job_store') as factory, patch.dict(os.environ, SONARR_API_KEY=''):
            self.assertTrue(keep.queue_mapping_checks(('radarr', 'sonarr')))
            self.assertEqual([c.args[0] for c in factory.return_value.request_run.call_args_list],
                             ['probe-radarr', 'plex-access-sync'])

    def test_manual_test_distinguishes_healthy_connection_from_unmatched_folder(self):
        with patch.object(keep.media_services, 'test_connection', return_value={'version':'1'}), \
                patch.object(keep.media_services, 'discover_libraries', return_value=[folder('radarr', 1, '/new')]):
            page = self.client.post('/settings/connections', data={'action':'radarr','csrf_token':'test-csrf'}).text
        self.assertIn('connection succeeded.', page)
        self.assertIn('1 mapping needs review.', page)
        self.assertIn('1 library mapping needs review', page)

    def test_malformed_or_concurrently_replaced_snapshot_does_not_erase_grants(self):
        with closing(keep.attribution_db()) as db, db:
            db.execute("INSERT INTO user_library_permissions VALUES ('local:abc','radarr:1')")
        with patch.object(keep.media_services, '_request') as request:
            for invalid in ({'id': 2}, {'id': True, 'path': '/new'}, {'id': 1, 'path': '/duplicate'},
                            {'id': 2, 'path': 'relative'}, {'id': 3, 'path': '/movies/../hidden'}):
                request.return_value.json.return_value = [{'id': 1, 'path': '/replaced'}, invalid]
                with self.assertRaises(ValueError):
                    keep.refresh_media_libraries('radarr')
        def during_read(service, getter):
            os.environ['RADARR_URL'] = 'http://another-radarr'
            return []
        with patch.object(keep.media_services, 'discover_libraries', side_effect=during_read):
            with self.assertRaises(ValueError):
                keep.refresh_media_libraries('radarr')
        with closing(keep.attribution_db()) as db:
            self.assertTrue(db.execute("SELECT * FROM user_library_permissions").fetchone())
        self.refresh('radarr', '/moved')
        with closing(keep.attribution_db()) as db:
            self.assertFalse(db.execute("SELECT * FROM user_library_permissions").fetchone())
