import time
import unittest
from threading import Barrier
from unittest.mock import patch

import test_keep
from test_keep import keep
import media_services
import plex_watch_history as plex
import seerr


PLEX = {'PLEX_SERVER_URL': 'http://plex', 'PLEX_ADMIN_TOKEN': 'token',
        'PLEX_MACHINE_IDENTIFIER': 'server'}
CONNECTED = dict(PLEX, TAUTULLI_URL='http://history', TAUTULLI_API_KEY='key')


def library_pages(sections, history=None, episodes=None):
    """Resolve fixture data by request, independent of library read order."""
    def read(settings, path, params, deadline, **kwargs):
        if path == '/status/sessions/history/all':
            return (history or {}).get(params['librarySectionID'], [])
        if params['type'] == 4:
            return episodes
        return sections[int(path.split('/')[3])]
    return read


class MetadataTests(unittest.TestCase):
    def test_movie_file_wins_and_shows_use_downloaded_bytes(self):
        item = {'movieFile': {'size': 25}, 'statistics': {'sizeOnDisk': 120}}
        self.assertEqual(keep.library_bytes('radarr', item), 25)
        self.assertEqual(keep.library_bytes('sonarr', item), 120)
        for value in (None, True, -7, '47'):
            self.assertIsNone(keep.library_bytes('sonarr', {'statistics': {'sizeOnDisk': value}}))

    def test_requests_require_current_verified_identity_and_approved_status(self):
        snapshot = {'state': 'current', 'requests': [
            {'kind': 'movie', 'user': 9, 'tmdb': 4, 'status': 2},
            {'kind': 'movie', 'user': 9, 'tmdb': 5, 'status': 3},
            {'kind': 'tv', 'user': 9, 'tvdb': 1, 'status': 5},
            {'kind': 'tv', 'user': 8, 'tvdb': 1, 'status': 2},
            {'kind': 'tv', 'user': 8, 'tvdb': 2, 'status': 2}]}
        identities = {9: {'plex_id': '7'}}
        self.assertEqual(seerr.requested_titles(snapshot, identities, 7), {('movie', 4), ('tv', 1)})
        self.assertIsNone(seerr.requested_titles(snapshot, identities, 1))
        self.assertIsNone(seerr.requested_titles(snapshot, {**identities, 8: identities[9]}, 7))
        self.assertIsNone(seerr.requested_titles({**snapshot, 'state': 'stale'}, identities, 7))

    @patch.object(media_services, '_request')
    def test_resolution_uses_any_known_file_and_rejects_mismatched_series(self, request):
        request.return_value.json.return_value = [
            {'seriesId': 51, 'quality': {'quality': {'resolution': 2160}}, 'mediaInfo': {'height': 2000}},
            {'seriesId': 51, 'mediaInfo': {'videoResolution': '1920x1080'}},
            {'seriesId': 51, 'mediaInfo': {'height': 720}},
            {'seriesId': 51, 'quality': {'quality': {'resolution': 576}}},
            {'seriesId': 51}]
        self.assertEqual(media_services.file_resolutions('sonarr', 51, {}.get),
                         ['1080p', '4K', '720p', 'SD'])
        self.assertEqual(media_services.resolution_label({'mediaInfo': {'height': 480}}), 'SD')
        self.assertIsNone(media_services.resolution_label({}))
        with self.assertRaises(ValueError):
            media_services.file_resolutions('sonarr', 15, {}.get)

    def test_browse_sizes_deduplicate_joined_episodes_and_skip_incomplete_files(self):
        def media(key, size):
            return [{'Part': [{'id': key, 'size': size}]}]
        movies = [{'type': 'movie', 'ratingKey': '3', 'Media': media(1, 55)},
                  {'type': 'show', 'ratingKey': '4'}, {'type': 'show', 'ratingKey': '5'},
                  {'type': 'movie', 'ratingKey': '9', 'Media': media(4, 99)}]
        episodes = [{'type': 'episode', 'grandparentRatingKey': '4', 'Media': media(key, size)}
                    for key, size in [(2, 50), (2, 50), (3, 100)]]
        with patch.object(plex, '_pages', side_effect=[movies, episodes, episodes]) as pages:
            sizes = plex.browse_sizes({}.get, {'3', '4', '5', '../other'}, time.monotonic() + 1)
        self.assertEqual(sizes, {'3': 55, '4': 150})
        self.assertEqual(pages.call_args_list[0].args[1], '/library/metadata/3,4,5')

    def test_server_history_includes_all_viewers_and_series_episodes(self):
        catalog = {'MediaContainer': {'size': 2, 'Directory': [
            {'type': 'movie', 'key': 1}, {'type': 'show', 'key': 2}]}}
        targets = {'movie': {'11', '12', '13'}, 'show': {'21', '22'}}
        def rows(kind, provider, start):
            return [{'type': kind, 'ratingKey': key, 'Guid': [{'id': f'{provider}://{key}'}]}
                    for key in [start, start + 1]]
        movies = rows('movie', 'tmdb', 11)
        shows = rows('show', 'tvdb', 21)
        history = {1: [{'ratingKey': 11, 'accountID': 8, 'viewedAt': 1}],
                   2: [{'ratingKey': 54, 'accountID': 9, 'viewedAt': 4, 'grandparentRatingKey': '22'}]}
        with patch.object(plex, '_get_json', return_value=catalog), patch.object(
            plex, '_pages', side_effect=library_pages({1: movies, 2: shows}, history)) as pages:
            flags = plex.never_watched(PLEX.get, targets, time.monotonic()+2)
        self.assertEqual(flags, {('movie', '11'): False, ('movie', '12'): True,
                                 ('show', '21'): True, ('show', '22'): False})
        for call in pages.call_args_list:
            self.assertNotIn('accountID', call.args[2])

    def test_incomplete_history_and_missing_provider_are_never_unwatched(self):
        catalog = {'MediaContainer': {'size': 1, 'Directory': [{'type': 'show', 'key': 2}]}}
        rows = [{'type': 'show', 'ratingKey': 12, 'Guid': [{'id': 'tvdb://45'}]}]
        with patch.object(plex, '_get_json', return_value=catalog), patch.object(
            plex, '_pages', side_effect=[rows, ValueError('partial'), ValueError('unavailable')]):
            flags = plex.never_watched(PLEX.get, {'show': {'45', '46'}}, time.monotonic()+2)
        self.assertEqual(flags, {})

    def test_episode_parent_path_and_missing_tvdb_id(self):
        catalog = {'MediaContainer': {'size': 1, 'Directory': [{'type': 'show', 'key': 2}]}}
        shows = [
            {'type': 'show', 'ratingKey': 12, 'Guid': [{'id': 'tmdb://55'}]},
            {'type': 'show', 'ratingKey': 13, 'Guid': [{'id': 'tmdb://56'}, {'id': 'tvdb://88'}]},
            {'type': 'show', 'ratingKey': 14, 'Guid': [{'id': 'tmdb://57'}]}]
        plays = [{'ratingKey': 70, 'grandparentKey': '/library/metadata/12', 'viewedAt': 42}]
        rows = {'sonarr:1': ('show', '45', '55'), 'sonarr:2': ('show', '46', '56'),
                'sonarr:3': ('show', '47', '57'), 'sonarr:4': ('show', '48', '57')}
        with patch.object(plex, '_get_json', return_value=catalog), patch.object(
                plex, '_pages', side_effect=[shows, plays]), patch.object(plex, 'tautulli_api') as api:
            self.assertEqual(keep.library_filter_values('unseen', rows, PLEX.get), {'sonarr:1': False})
        api.assert_not_called()

    def test_plex_play_markers_on_either_copy_beat_empty_history(self):
        catalog = {'MediaContainer': {'size': 2, 'Directory': [
            {'type': 'movie', 'key': 1}, {'type': 'movie', 'key': 2}]}}
        movies = [{'type': 'movie', 'ratingKey': i, 'Guid': [{'id': f'tmdb://{i}'}]}
                  for i in range(1, 5)]
        copies = [dict(movies[i], ratingKey=i+10, **{field: 1}) for i, field in
                  enumerate(('viewCount', 'lastViewedAt', 'viewOffset'))]
        with patch.object(plex, '_get_json', return_value=catalog), patch.object(
                plex, '_pages', side_effect=library_pages({1: movies, 2: copies})):
            flags = plex.never_watched(PLEX.get, {'movie': {'1','2','3','4'}}, time.monotonic()+2)
        self.assertEqual(flags, {('movie', str(i)): i == 4 for i in range(1, 5)})

    def test_tautulli_matches_plays_across_imports_without_matching_remakes_by_title(self):
        catalog = {'MediaContainer': {'size': 2, 'Directory': [
            {'type': 'movie', 'key': 1}, {'type': 'show', 'key': 2}]}}
        movies = [{'type': 'movie', 'ratingKey': i, 'title': 'Remake', 'guid': f'plex://movie/{i}',
                   'Guid': [{'id': f'tmdb://{i}'}]} for i in (10, 11, 12)]
        shows = [{'type': 'show', 'ratingKey': i, 'leafCount': 1, 'Guid': [{'id': f'tvdb://{i}'}]}
                 for i in (20, 21, 22, 23)]
        leaves = [{'type': 'episode', 'grandparentRatingKey': i, 'ratingKey': i+100,
                   'guid': f'plex://episode/{i}'} for i in (21, 22)]
        events = [{'row_id': 1, 'media_type': 'movie', 'rating_key': 10, 'percent_complete': 15},
                  {'row_id': 2, 'media_type': 'movie', 'rating_key': 77, 'guid': 'plex://movie/11'},
                  {'row_id': 3, 'media_type': 'episode', 'grandparent_rating_key': '20'},
                  {'row_id': 4, 'media_type': 'episode', 'grandparent_rating_key': '78',
                   'guid': 'plex://episode/21'}]
        pages = [{'recordsFiltered': 4, 'data': rows} for rows in (events[:2], events[2:])]
        with patch.object(plex, '_get_json', return_value=catalog), patch.object(
                plex, '_pages', side_effect=library_pages({1: movies, 2: shows}, episodes=leaves)) as lookup, patch.object(
                plex, 'tautulli_api', side_effect=[{'machine_identifier':'server'}, *pages]) as api:
            flags = plex.never_watched(CONNECTED.get, {'movie': {'10','11','12'},
                                       'show': {'20','21','22','23'}}, time.monotonic()+2)
        self.assertEqual(flags, {('movie','10'): False, ('movie','11'): False, ('movie','12'): True,
                                 ('show','20'): False, ('show','21'): False, ('show','22'): True})
        self.assertEqual(lookup.call_args.args[2]['show.id'], '21,22,23')
        self.assertEqual(api.call_args.kwargs['start'], 2)
        self.assertNotIn('user_id', api.call_args.kwargs)

    def test_deleted_history_rollups_overlap_and_failed_titles_stay_unknown(self):
        catalog = {'MediaContainer': {'size': 1, 'Directory': [{'type': 'movie', 'key': 1}]}}
        movies = [dict(type='movie', ratingKey=i, Guid=[dict(id=f'tmdb://{i}')]) for i in (1, 2, 3)]
        started = Barrier(3, timeout=3)

        def history(settings, **kwargs):
            if 'library' in kwargs:
                return {None: (1, 1)}
            started.wait()
            if kwargs['item'] == '3':
                raise ValueError('incomplete')
            return {} if kwargs['item'] == '1' else {'2': (1, 1)}

        with (patch.object(plex, '_get_json', return_value=catalog),
              patch.object(plex, '_pages', return_value=movies),
              patch.object(plex, 'history', side_effect=history)):
            flags = plex.never_watched(PLEX.get, {'movie': {'1', '2', '3'}}, time.monotonic()+5)
        self.assertEqual(flags, {('movie', '1'): True, ('movie', '2'): False})

    def test_parallel_history_requires_consistent_pages_and_unique_events(self):
        def api(settings, cmd, **params):
            if cmd == 'get_server_identity':
                return {'machine_identifier': 'server'}
            start = params['start']
            if start:
                started.wait()
            rows = [dict(media_type='movie', rating_key=str(i), row_id=i)
                    for i in range(start + 1, min(start + 300, 630) + 1)]
            count = 630
            if start == 600:
                if change == 'short':
                    rows.pop()
                elif change == 'repeat':
                    rows[-1]['row_id'] = 1
                elif change == 'total':
                    count += 1
            return dict(recordsFiltered=count, data=rows)

        for change in ('valid', 'short', 'repeat', 'total'):
            started = Barrier(2, timeout=3)
            with self.subTest(change=change), patch.object(plex, 'tautulli_api', side_effect=api):
                if change == 'valid':
                    keys, _ = plex._tautulli_plays(CONNECTED.get, time.monotonic()+5)
                    self.assertEqual(keys, set(map(str, range(1, 631))))
                else:
                    with self.assertRaises(ValueError):
                        plex._tautulli_plays(CONNECTED.get, time.monotonic()+5)

    def test_mismatched_or_incomplete_secondary_history_cannot_establish_never(self):
        identity = {'machine_identifier': 'server'}
        event = {'row_id': 1, 'media_type': 'movie', 'rating_key': '42'}
        first = {'recordsFiltered': 2, 'data': [event]}
        for responses in ([{'machine_identifier': 'other'}], [identity, first, first],
                          [identity, first, {'recordsFiltered': 2, 'data': []}],
                          [identity, first, {'recordsFiltered': 1, 'data': []}],
                          [identity, {'recordsFiltered': 1, 'data': [{}]}]):
            with self.subTest(responses=responses), patch.object(
                    plex, 'tautulli_api', side_effect=responses), self.assertRaises(ValueError):
                plex._tautulli_plays(CONNECTED.get, time.monotonic()+2)


class LibraryFilterRoutes(unittest.TestCase):
    setUp = test_keep.KeepTests.setUp

    def test_browse_totals_pass_only_visible_ids_and_scope_by_page(self):
        with (patch.object(keep, 'browse_lists', return_value=(
                {'a': [{'mediaServerId': 34}]}, {'a': [{'mediaServerId': 25}]})),
              patch.object(plex, 'browse_sizes', side_effect=lambda settings, keys, deadline:
                           {key: 12 for key in keys})):
            for view, key in [('leaving', '34'), ('kept', '25')]:
                response = self.client.get('/api/browse/storage/' + view)
                self.assertEqual(response.json, {'sizes': {key: 12}})
                self.assertIn('no-store', response.headers['Cache-Control'])

    def test_filter_never_reuses_removed_grants_or_invisible_titles(self):
        rows = {'sonarr:1': {'id': 1, 'tvdbId': 7, 'statistics': {'sizeOnDisk': 99}}}
        def inventory(*, filter_items):
            filter_items.update(rows)
            return []
        jobs = {}
        with (patch.object(keep, '_filter_jobs', jobs),
              patch.object(keep, 'build_library_sections', side_effect=inventory),
              patch.object(keep, 'granted_library_keys', return_value={'shows'}) as grants,
              patch.object(media_services, 'file_resolutions', return_value=['720p', '4K']) as files):
            url = '/api/library/filters/resolution'
            self.assertEqual(self.client.get(url).json['state'], 'pending')
            next(iter(jobs.values()))[1].result(timeout=3)
            for _ in range(2):
                response = self.client.get(url)
                self.assertEqual(response.json, {'state': 'ready', 'values': {'sonarr:1': ['720p', '4K']}})
                self.assertIn('no-store', response.headers['Cache-Control'])
            files.assert_called_once()
            rows.clear()
            self.assertEqual(self.client.get(url).json['values'], {})
            grants.return_value = set()
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.get('/api/library/filters/unseen').status_code, 403)
