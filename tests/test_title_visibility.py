"""Visibility is separate from Keep management and deletion permissions."""
from contextlib import closing
import unittest
from unittest.mock import patch

import test_keep

keep = test_keep.keep


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        test_keep.KeepTests.setUp(self)
        self.library = {'library_key': 'radarr:1', 'service': 'radarr', 'path': '/movies'}
        with closing(keep.attribution_db()) as db, db:
            db.execute("""INSERT INTO user_profiles (plex_id,auth_type,plex_checked_at)
                          VALUES ('8','plex',CURRENT_TIMESTAMP), ('local:9','local',NULL)""")
            db.execute("""INSERT INTO media_libraries (library_key, service, external_id, name, path)
                          VALUES ('radarr:1','radarr','1','Movies','/movies')""")
        self.login('8')
        self.shares = '<SharedServer userID="8" accessToken="viewer"/>'
        self.section = '<Directory key="1" type="movie" title="Movies"><Location path="/movies"/></Directory>'
        self.movie = '<Video type="movie" ratingKey="42"><Guid id="tmdb://123"/></Video>'
        self.calls = []
        self.rows = [{'mediaServerId': str(n), 'id': n, 'mediaData': {'title': name}}
                     for n, name in [(42, 'Visible movie'), (43, 'Hidden movie')]]
        for mock in (patch.object(keep, 'PLEX_ADMIN_TOKEN', 'owner-token'),
                     patch('service_discovery.read_service', side_effect=self.read),
                     patch.object(keep, 'get_collections', return_value={1: 'Movies'}),
                     patch.object(keep, 'get_collection_media', return_value={'items': self.rows}),
                     patch.object(keep, 'get_collection_exclusions', return_value={'items': self.rows}),
                     patch.object(keep, 'get_collection_delete_after_days', return_value=20)):
            mock.start()
            self.addCleanup(mock.stop)

        test_keep.seed_local_sections()

    def login(self, uid, version=0):
        with self.client.session_transaction() as session:
            session['plex_user'] = {'id': uid, 'session_version': version, 'username': 'Viewer'}

    def read(self, url, headers, **kwargs):
        token = headers['X-Plex-Token']
        self.calls.append((url, token))
        if url == 'https://plex.tv/api/servers/test/shared_servers':
            self.assertEqual(token, 'owner-token')
            return f'<MediaContainer>{self.shares}</MediaContainer>'
        self.assertTrue(url.startswith('http://plex/'))
        if url.endswith('/identity'):
            return '<MediaContainer machineIdentifier="test"/>'
        if url.endswith('/library/sections'):
            return f'<MediaContainer>{self.section}</MediaContainer>'
        if '/library/metadata/' in url or '/library/sections/1/all?' in url:
            return f'<MediaContainer size="1" librarySectionID="1">{self.movie}</MediaContainer>'
        self.fail(url)

    def grant(self, uid):
        with closing(keep.attribution_db()) as db, db:
            db.execute("INSERT INTO user_library_permissions VALUES (?, 'radarr:1')", (uid,))

    def test_viewer_token_bounds_browse_counts_and_direct_reads(self):
        for path in ('/', '/kept', '/api/media'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Visible movie', response.data)
            self.assertNotIn(b'Hidden movie', response.data)
        self.assertEqual(self.client.get('/api/counts').json, {'leaving': 1, 'kept': 1})
        self.assertTrue(all(token == 'viewer' for url, token in self.calls if url.startswith('http://plex/')))
        for path in ('/leaving/artwork/43', '/kept/artwork/43',
                     '/api/title-details/leaving/43?collection=1', '/api/title-details/kept/43?collection=1'):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_plex_browse_independent_of_manage_library(self):
        self.grant('8')
        for enabled in (1, 0):
            with closing(keep.attribution_db()) as db, db:
                db.execute("UPDATE user_profiles SET can_delete_media=? WHERE plex_id='8'", (enabled,))
            self.assertEqual(self.client.get('/api/counts').json['leaving'], 1)
        self.shares = ''
        self.assertEqual(self.client.get('/api/counts').json['leaving'], 0)

    def test_no_fallback_on_wrong_ambiguous_or_pending_identity(self):
        for share in (self.shares * 2, self.shares.replace('"8"', '"9"'),
                      self.shares.replace('/>', ' pending="1"/>'),
                      self.shares.replace('viewer', 'owner-token')):
            self.shares = share
            self.assertEqual(self.client.get('/api/media').json, {})

    def test_no_management_prompt_without_arr_even_with_old_folders(self):
        self.login('7')
        page = self.client.get('/settings/users').text
        self.assertNotIn('Radarr', page)
        self.assertNotIn('Sonarr', page)
        self.assertNotIn('name="can_delete_media"', page)
        self.assertIn('Library visibility', page)
        self.assertIn('name="library_key"', page)
        with patch.dict('os.environ', SONARR_URL='http://sonarr', SONARR_API_KEY='test'):
            page = self.client.get('/settings/users').text
            self.assertIn(
                '<p class="help details-status">Test Sonarr in Connections to discover libraries.</p>',
                page,
            )
            self.assertNotIn('Radarr', page)
            self.assertIn('name="can_delete_media"', page)

    def test_local_library_choices_explain_browsing_scope(self):
        self.login('7')
        page = self.client.get('/settings/users').get_data(as_text=True)
        self.assertEqual(page.count('<legend>Library visibility</legend>'), 2)
        self.assertEqual(page.count('name="add_recipient"'), 1)
        draft = page.split('id="local-draft"', 1)[1].split('</form>', 1)[0]
        _, scope, notifications, _ = draft.split('</fieldset>')
        self.assertIn('<legend>Library visibility</legend>', scope)
        self.assertNotIn('name="add_recipient"', scope)
        self.assertIn('<legend>Notifications</legend>', notifications)
        self.assertIn('name="add_recipient"', notifications)
        self.assertIn('Enable email notifications', notifications)
        self.assertIn('Leaving summaries and seven-day reminders', notifications)
        with patch.dict('os.environ', EMAIL_ENABLED='false'):
            page_without_email = self.client.get('/settings/users').text
            self.assertNotIn('name="add_recipient"', page_without_email)
            self.assertNotIn('<legend>Notifications</legend>', page_without_email)
        self.assertNotIn('class="library-permissions"', scope)
        local = page.split('data-local-libraries', 1)[1].split('name="library_key"', 1)[0]
        self.assertIn('Library visibility', local)
        self.assertIn('Select at least one library for this user to see in Leaving and Kept.', local)

    def test_local_grants_with_management_off_and_revocation(self):
        self.login('local:9')
        self.assertEqual(self.client.get('/api/media').json, {})
        self.login('7')
        response = self.client.post('/settings/users/local:9', data={
            'email': 'viewer@example.com', 'csrf_token': 'test-csrf',
            'library_key': keep.section_key('1'), 'can_delete_any': '1'})
        self.assertEqual(response.status_code, 302)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(tuple(db.execute("SELECT can_delete_media, can_delete_any FROM user_profiles WHERE plex_id='local:9'").fetchone()), (0, 0))
        self.login('local:9', version=1)
        self.assertEqual(self.client.get('/api/counts').json['kept'], 1)
        self.assertFalse(any('shared_servers' in url for url, _ in self.calls))
        with closing(keep.attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET local_sections='[]' WHERE plex_id='local:9'")
        self.assertEqual(self.client.get('/api/media').json, {})

    def test_local_partial_root_never_grants_entire_section(self):
        self.login('local:9')
        self.grant('local:9')
        self.section = self.section.replace('</Directory>', '<Location path="/private"/></Directory>')
        self.assertEqual(self.client.get('/api/media').json, {})

    def test_outage_never_erases_existing_protection(self):
        keep.record_keeper(1, '43', {'id': 7, 'username': 'Owner'})
        with patch('service_discovery.read_service', side_effect=ValueError):
            self.assertEqual(self.client.get('/api/counts').json, {'leaving': 0, 'kept': 0})
        with closing(keep.attribution_db()) as db:
            self.assertEqual(db.execute('SELECT media_id FROM keep_schedules').fetchone()[0], '43')

    def test_hidden_title_cannot_be_kept(self):
        with patch.object(keep, 'change_maintainerr_exclusion') as write:
            result = self.client.post('/api/keep', json={'collectionId': 1, 'mediaId': '43'},
                                      headers={'X-CSRF-Token': 'test-csrf'})
            self.assertEqual(result.status_code, 400)
            write.assert_not_called()

    def test_provider_match_requires_authorized_section_and_title(self):
        with patch.object(keep.plex_user_defaults, 'mappings', return_value={'radarr:1': ['1']}):
            access = keep.title_access('8')
        self.assertTrue(access.allows_item('radarr', 'radarr:1', {'tmdbId': 123}))
        self.assertFalse(access.allows_item('radarr', 'radarr:2', {'tmdbId': 123}))
        self.assertFalse(access.allows_item('radarr', 'radarr:1', {'tmdbId': 456}))

    def test_poster_hint_must_match_live_title_and_provider(self):
        with patch.object(keep.plex_user_defaults, 'mappings', return_value={'radarr:1': ['1']}):
            access = keep.title_access('8', only_id='42')
            wrong = keep.title_access('8', only_id='43')
        self.assertEqual(access.item_key('radarr', 'radarr:1', {'tmdbId': 123}), '42')
        self.assertFalse(access.allows_item('radarr', 'radarr:1', {'tmdbId': 124}))
        self.assertFalse(wrong.allows_item('radarr', 'radarr:1', {'tmdbId': 123}))
        self.assertFalse(any('/all?' in url for url, _ in self.calls))

    def test_short_lists_do_not_scan_the_library_or_repeat_lookups(self):
        self.assertEqual(self.client.get('/api/counts').json, {'leaving': 1, 'kept': 1})
        viewer_reads = [url for url, token in self.calls if token == 'viewer']
        self.assertEqual(viewer_reads.count('http://plex/library/metadata/42'), 1)
        self.assertFalse(any('/all?' in url for url in viewer_reads))

    def test_distinct_collections_share_one_viewer_check_per_request(self):
        with patch.object(keep, 'get_collections', return_value={1: 'Movies', 2: 'More movies'}), \
             patch.object(keep, 'get_collection_media', side_effect=lambda cid: {'items': self.rows[cid-1:cid]}):
            for path in ('/', '/kept', '/api/counts', '/api/media'):
                with self.subTest(path=path):
                    self.calls.clear()
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn(b'Hidden movie', response.data)
                    urls = [url for url, _ in self.calls]
                    self.assertEqual(len(urls), 5)
                    self.assertEqual(len(set(urls)), 5)
                    self.assertFalse(any('/all?' in url for url in urls))

    def test_large_lists_share_a_single_inventory_and_recheck_on_the_next_request(self):
        self.rows.extend({'mediaServerId': str(i), 'id': i} for i in range(100, 200))
        self.assertEqual(self.client.get('/api/counts').json, {'leaving': 1, 'kept': 1})
        self.assertEqual(sum('/all?' in url for url, _ in self.calls), 1)
        self.assertFalse(any('/metadata/' in url for url, _ in self.calls))
        self.shares = ''
        self.assertEqual(self.client.get('/api/counts').json, {'leaving': 0, 'kept': 0})

    def test_partial_checks_never_supply_a_full_inventory(self):
        with keep.app.test_request_context('/'):
            keep.session['plex_user'] = {'id': '8'}
            self.assertFalse(keep.title_access(only_id='43').allows('42'))
            self.assertTrue(keep.title_access().allows('42'))
            self.assertTrue(any('/all?' in url for url, token in self.calls if token == 'viewer'))
