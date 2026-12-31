"""Budget upstream reads and test concurrency without wall-clock assertions."""
from collections import Counter
from contextlib import closing
import os
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

import test_keep
import title_details

keep = test_keep.keep


class BrowsePerformanceTests(unittest.TestCase):
    def setUp(self):
        test_keep.KeepTests.setUp(self)
        title_details._cache.clear()
        self.addCleanup(title_details._cache.clear)
        self.row = {'mediaServerId': '42', 'mediaData': {'title': 'Example', 'type': 'movie', 'year': 2020}}

    def test_collections_overlap_and_exclusions_are_used_once_per_request(self):
        # Require both workers to be inside the upstream read at once.
        started = Barrier(2, timeout=5)
        excluded = False

        def read(url, **kwargs):
            self.assertTrue(url.startswith('http://selected.test/api/collections/'))
            kind, cid = url.split('/')[5:7]
            if kind == 'media':
                started.wait()
            items = [self.row] if cid == '1' and (kind == 'media' or excluded) else []
            return Mock(json=lambda: {'items': items})

        with (patch.object(keep, 'get_collections', return_value={1: 'Movies', 3: 'Shows'}),
              patch.object(keep.connection_settings, 'snapshot', return_value={'MAINTAINERR_URL': 'http://selected.test'}),
              patch.object(keep.requests, 'get', side_effect=read) as get):
            self.assertEqual(self.client.get('/api/counts').json, {'leaving': 1, 'kept': 0})
            excluded = True
            self.assertEqual(self.client.get('/api/counts').json, {'leaving': 0, 'kept': 1})
        reads = Counter(tuple(call.args[0].split('/')[5:7]) for call in get.call_args_list)
        self.assertEqual(reads, {(kind, cid): 2 for kind in ('media', 'exclusions') for cid in ('1', '3')})

    def test_compiled_view_is_reused_but_titles_and_counts_are_fresh(self):
        keep.browse_template.cache_clear()
        with (patch.object(keep, 'get_collections', return_value={1: 'Movies', 3: 'Shows'}),
              patch.object(keep, 'get_collection_media', side_effect=lambda cid: {'items': [self.row] if cid == 1 else []}) as media,
              patch.object(keep, 'get_collection_exclusions', return_value={'items': []}),
              patch.object(keep, 'get_collection_delete_after_days', return_value=14) as days):
            first = self.client.get('/').text
            self.assertIn('data-title="Example"', first)
            self.assertIn('fetchpriority="high"', first)
            media.side_effect = lambda cid: {'items': []}
            second = self.client.get('/').text
            self.assertNotIn('data-title="Example"', second)
            self.assertIn('id="leaving-total" aria-live="polite">0', second)
            days.assert_called_once_with(1)
            self.assertEqual(keep.browse_template.cache_info().misses, 1)

    def test_kept_storage_only_reads_visible_exclusions(self):
        with (patch.object(keep, 'get_collection_media') as media,
              patch.object(keep, 'get_collection_exclusions', return_value={'items': [self.row]}),
              patch.object(keep, 'title_access', return_value=Mock(allows=lambda key: False)),
              patch.object(keep.plex_watch_history, 'browse_sizes', return_value={}) as sizes):
            self.assertEqual(self.client.get('/api/browse/storage/kept').json, {'sizes': {}})
            self.assertEqual(sizes.call_args.args[1], set())
            media.assert_not_called()

    def test_detail_reads_overlap_and_a_new_exclusion_overrides_cached_metadata(self):
        started = Barrier(2, timeout=5)
        excluded = False

        def read(url, **kwargs):
            if '/media-server/meta/' in url:
                return Mock(json=lambda: self.row['mediaData'])
            started.wait()
            items = [self.row] if '/media/' in url or excluded else []
            return Mock(json=lambda: {'items': items})

        url = f'/api/title-details/leaving/42?collection={self.cid}&view='
        with (patch.object(keep.requests, 'get', side_effect=read) as get,
              patch.object(keep, 'owner_review_summary') as review):
            self.assertEqual(self.client.get(url + 'core').status_code, 200)
            excluded = True
            self.assertEqual(self.client.get(url + 'status').status_code, 404)
            self.assertEqual(get.call_count, 5)
            review.assert_not_called()

    def test_poster_hits_still_require_access_and_are_scoped_and_short_lived(self):
        path = '/kept/artwork/42'
        access = Mock()
        access.allows.return_value = True
        with (patch.object(keep, 'title_access', return_value=access),
              patch.object(keep, 'get_kept_item_poster', return_value='https://example.org/a.jpg') as poster,
              patch.object(title_details, 'time') as clock):
            clock.monotonic.return_value = 1
            self.assertEqual(self.client.get(path).status_code, 302)
            self.assertEqual(self.client.get('/leaving/artwork/42').status_code, 302)
            access.allows.return_value = False
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(poster.call_count, 1)
            access.allows.return_value = True
            with patch.object(keep, 'MAINTAINERR_URL', 'https://other.test'):
                self.assertEqual(self.client.get(path).status_code, 302)
            clock.monotonic.return_value = 62
            poster.return_value = None
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(poster.call_count, 4)
            self.assertEqual(access.allows.call_count, 6)

    def test_poster_cache_does_not_cross_accounts(self):
        with closing(keep.attribution_db()) as db, db:
            db.execute("""INSERT INTO user_profiles
                (plex_id, plex_username, auth_type, status, plex_access, plex_checked_at)
                VALUES ('9', 'viewer', 'plex', 'active', 'active', CURRENT_TIMESTAMP)""")
        with (patch.object(keep, 'title_access', return_value=Mock(allows=lambda key: True)),
              patch.object(keep, 'get_kept_item_poster', side_effect=['https://example.org/a.jpg', None]) as poster):
            self.assertEqual(self.client.get('/kept/artwork/42').status_code, 302)
            with self.client.session_transaction() as session:
                session.clear()
                session['plex_user'] = {'id': 9, 'username': 'viewer'}
            self.assertEqual(self.client.get('/kept/artwork/42').status_code, 404)
            self.assertEqual(poster.call_count, 2)

    def test_library_counts_are_filtered_even_if_inventory_is_offline(self):
        library = {'library_key': 'radarr:1', 'service': 'radarr', 'path': '/movies', 'name': 'Movies'}
        with (patch.object(keep, 'MAINTAINERR_URL', 'https://selected.test'),
              patch.object(keep, 'get_collections', return_value={1: 'Movies'}),
              patch.object(keep, 'get_collection_media', return_value={'items': [self.row]}),
              patch.object(keep, 'get_collection_exclusions', return_value={'items': [{'mediaServerId': '18'}]}),
              patch.object(keep, 'title_access', return_value=Mock(allows=lambda key: key == '42')),
              patch.object(keep, 'granted_library_keys', return_value={'radarr:1'}),
              patch.object(keep, 'media_libraries', return_value=[library]),
              patch.object(keep.media_services, 'list_media', side_effect=keep.requests.Timeout)):
            result = self.client.get('/library')
        self.assertEqual(result.status_code, 200)
        self.assertIn('id="leaving-total" aria-live="polite">1', result.text)
        self.assertIn('id="kept-total" aria-live="polite">0', result.text)

    def test_private_builds_invalidate_cached_assets_without_changing_the_release(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temp:
            root = Path(temp)
            css = root / 'toolbar.css'
            css.write_text('a {}')
            first = keep.static_version('3.0.0-beta.1', root)
            self.assertEqual(first, keep.static_version('3.0.0-beta.1', root))
            css.write_text('b {}')
            self.assertNotEqual(first, keep.static_version('3.0.0-beta.1', root))
            self.assertEqual(keep.static_version('2.40.3', root), '2.40.3')
        if keep.APP_VERSION != keep.STATIC_VERSION:
            with self.client.get('/static/keep-shell.css?v=' + keep.APP_VERSION) as response:
                self.assertNotIn('immutable', response.headers['Cache-Control'])

    def test_only_versioned_static_assets_skip_revalidation(self):
        with (patch.object(keep.connection_settings, 'snapshot') as snapshot,
              patch.object(keep.onboarding, 'cleanup') as cleanup):
            for query, expected in [('', False), ('?v=old', False), ('?v=' + keep.STATIC_VERSION, True)]:
                with self.client.get('/static/keep-theme.js' + query) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual('immutable' in response.headers['Cache-Control'], expected)
            snapshot.assert_not_called()
            cleanup.assert_not_called()


class LibraryPreparationTests(unittest.TestCase):
    def setUp(self):
        test_keep.KeepTests.setUp(self)
        self.headers = {'X-Keep-Prepare': 'library'}
        self.library = {'service': 'radarr', 'name': 'Movies', 'path': '/movies', 'library_key': 'radarr:1'}
        self.movie = {'id': 1, 'title': 'Example', 'year': 2024, 'hasFile': True,
                      'path': '/movies/example', 'tmdbId': 42, 'movieFile': {'size': 2**30}}
        self.enterContext(patch.dict(os.environ, RADARR_URL='http://example.test', RADARR_API_KEY='test'))
        self.enterContext(patch.object(keep, '_owner_inventory', keep.artwork_cache.OwnerInventory()))
        self.enterContext(patch.object(keep, 'library_artwork_cache'))
        self.enterContext(patch.object(keep, 'media_libraries', return_value=[self.library]))
        self.grants = self.enterContext(patch.object(keep, 'granted_library_keys', return_value={'radarr:1'}))
        self.membership = self.enterContext(patch.object(keep, 'leaving_membership', return_value={}))
        self.inventory = self.enterContext(patch.object(keep.media_services, 'list_media', return_value=[self.movie]))

    def prepare(self):
        result = self.client.get('/api/library/prepare', headers=self.headers)
        self.assertEqual((result.status_code, result.data), (204, b''))
        self.assertIn('no-store', result.headers['Cache-Control'])

    def test_only_the_owner_may_prepare_granted_services(self):
        self.assertEqual(self.client.get('/api/library/prepare').status_code, 404)
        with patch.object(keep, 'is_owner', return_value=False):
            self.assertEqual(self.client.get('/api/library/prepare', headers=self.headers).status_code, 404)
        self.grants.return_value = set()
        self.prepare()
        self.inventory.assert_not_called()

    def test_first_visit_reuses_inventory_but_rechecks_membership_and_access(self):
        self.prepare()
        self.membership.assert_not_called()
        self.assertIn('data-title="Example"', self.client.get('/library').text)
        self.membership.return_value = {('movie', '42'): {'collection_id': 1, 'row': {}, 'state': 'kept'}}
        second = self.client.get('/library').text
        self.assertIn('data-state="kept"', second)
        self.assertIn('1.0 GB', second)
        self.assertEqual(self.inventory.call_count, 1)
        self.grants.return_value = set()
        self.assertEqual(self.client.get('/library').status_code, 403)

    def test_reload_changes_and_deletions_bypass_saved_inventory(self):
        self.prepare()
        self.inventory.return_value = []
        self.assertNotIn('data-title="Example"', self.client.get('/library', headers={'Cache-Control':'max-age=0'}).text)
        self.assertEqual(self.inventory.call_count, 2)
        self.library['path'] = '/other'
        self.client.get('/library')
        self.assertEqual(self.inventory.call_count, 3)
        with patch.object(keep, 'perform_library_deletion', return_value=('', 502)):
            result = self.client.post('/api/library/delete', json={}, headers={'X-CSRF-Token': 'test-csrf'})
            self.assertEqual(result.status_code, 502)
        self.client.get('/library')
        self.assertEqual(self.inventory.call_count, 4)

    def test_failed_preparation_does_not_poison_navigation(self):
        self.inventory.side_effect = [keep.requests.Timeout(), [self.movie]]
        self.prepare()
        self.assertIn('data-title="Example"', self.client.get('/library').text)
        self.assertEqual(self.inventory.call_count, 2)

    def test_prepared_rows_cannot_authorize_details_or_supply_forecasts_and_filters(self):
        self.prepare()
        with patch.object(keep.media_services, 'get_media', return_value=dict(self.movie, path='/unshared')):
            self.assertEqual(self.client.get('/api/title-details/radarr/1?view=core').status_code, 404)
        self.inventory.return_value = []
        with keep.app.test_request_context('/library'):
            keep.session['plex_user'] = {'id': 7, 'username': 'owner'}
            inputs, filters = [], {}
            keep.build_library_sections(forecast_inputs=inputs)
            keep.build_library_sections(filter_items=filters)
            self.assertEqual((inputs, filters), ([], {}))
        self.assertEqual(self.inventory.call_count, 3)
