"""Keep and Jellyfin must agree on the viewer, manager root, path and title identity."""
from threading import Barrier
import unittest
from unittest.mock import patch

import requests

import test_jellyfin as setup
import test_jellyfin_users as accounts
import test_jellyfin_titles as titles
from test_keep import keep


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = f = titles.TitleTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.owner, self.member = f.owner, f.member
        self.show = 'a' * 32
        f.items[titles.MOVIE].update(Path='/media/movies/Shore/shore.mkv', ProviderIds={'Tmdb': '32'})
        f.items[titles.KEPT].update(Path='/media/movies/Bay/bay.mkv', ProviderIds={'Tmdb': '33'})
        f.items[self.show] = dict(Id=self.show, ServerId=setup.SERVER, Type='Series',
                                  ProviderIds={'Tvdb': '88'}, Path='/media/shows/Island', Name='Island')
        f.folders[self.show] = accounts.SHOWS
        self.pages = {accounts.MOVIES: [f.items[titles.MOVIE], f.items[titles.KEPT]],
                      accounts.SHOWS: [f.items[self.show]]}
        self.movie = dict(id=7, title='North Shore', hasFile=True, tmdbId=32, path='/media/movies/Shore',
                          year=2001, rootFolderPath='/media/movies', sizeOnDisk=2048)
        self.series = dict(id=9, title='Island', tvdbId=88, path='/media/shows/Island',
                           rootFolderPath='/media/shows', statistics=dict(episodeFileCount=1))
        self.rows = {'radarr': [self.movie, dict(self.movie, id=8, title='Twilight Bay', tmdbId=33,
                                               path='/media/movies/Bay')], 'sonarr': [self.series]}
        f.t.http.side_effect = self.respond
        self.inventory = self.enterContext(patch.object(keep.media_services, 'list_media',
            side_effect=lambda s, _: self.rows[s]))
        self.enterContext(patch.object(keep.media_services, 'get_media',
            side_effect=lambda s, n, _: next(i for i in self.rows[s] if i['id'] == n)))
        self.enterContext(patch.object(keep.media_services, 'artwork', return_value=(titles.JPEG, 'image/jpeg')))
        self.enterContext(patch.object(keep.media_services, 'delete_media', side_effect=AssertionError))
        self.enterContext(patch.object(keep, 'title_forecast', side_effect=AssertionError('Plex forecast')))
        self.queries = []
        self.watches = {}

    def respond(self, method, url, **kwargs):
        query = kwargs.get('params', {})
        if url == setup.BASE + '/Items' and query.get('enableUserData'):
            items = []
            for key in query['ids'].split(','):
                raw = self.fixture.items[key]
                self.assertEqual(query['parentId'], self.fixture.folders[key])
                state = dict(ItemId=key, Played=False, PlayCount=0, UnplayedItemCount=10)
                state.update(self.watches.get((query['userId'], key), {}))
                items.append(dict(raw, UserData=state, RecursiveItemCount=10))
            return setup.reply(dict(Items=items))
        if url == setup.BASE + '/Items' and 'ids' not in query:
            self.assertEqual(method, 'GET')
            folder = query['parentId']
            self.queries.append(query)
            rows = self.pages[folder]
            if isinstance(rows, Exception):
                raise rows
            start = query['startIndex']
            return setup.reply(dict(TotalRecordCount=len(rows), Items=rows[start:start + query['limit']]))
        return self.fixture.respond(method, url, **kwargs)

    def grant(self, **values):
        directory = self.fixture.directory
        form = directory.member_form(can_delete_media='1', library_key='radarr:1', **values)
        self.assertEqual(directory.submit(form).status_code, 302)

    def test_folder_reads_overlap_and_skip_unavailable_managers(self):
        self.fixture.directory.managers()
        both = Barrier(2, timeout=3)
        original = keep.jellyfin_titles.ManagerAccess._load

        def load(access, folder, movie):
            both.wait()
            return original(access, folder, movie)

        with patch.object(keep.jellyfin_titles.ManagerAccess, '_load', load):
            page = self.owner.get('/library')
            self.assertIn('North Shore', page.text)
            self.assertIn('Island', page.text)
        self.assertCountEqual([q['parentId'] for q in self.queries], [accounts.MOVIES, accounts.SHOWS])
        self.queries.clear()

        def offline(service, _):
            if service == 'sonarr':
                raise requests.Timeout()
            return self.rows[service]

        self.inventory.side_effect = offline
        page = self.owner.get('/library', headers={'Cache-Control': 'no-cache'})
        self.assertIn('Could not load Shows', page.text)
        self.assertIn('North Shore', page.text)
        self.assertEqual([q['parentId'] for q in self.queries], [accounts.MOVIES])

    def test_poster_rechecks_access_without_saving_unusable_manager_metadata(self):
        self.fixture.directory.managers()
        with patch.object(keep.artwork_cache.ArtworkCache, 'remember_inventory') as inventory, \
                patch.object(keep.artwork_cache.ArtworkCache, 'remember_item') as item:
            self.assertIn('North Shore', self.owner.get('/library').text)
            url = '/library/artwork/radarr/7'
            self.assertEqual(self.owner.get(url).status_code, 200)
            self.pages[accounts.MOVIES] = []
            self.assertEqual(self.owner.get(url).status_code, 404)
            inventory.assert_not_called()
            item.assert_not_called()

    def test_owner_and_member_grants_are_independent(self):
        self.assertEqual(self.owner.get('/library').status_code, 403)
        self.inventory.assert_not_called()
        self.fixture.directory.managers(automatic=False)
        # This member was synced at sign-in, before the owner changed defaults.
        self.assertEqual(self.fixture.directory.submit(self.fixture.directory.member_form()).status_code, 302)
        self.assertEqual(self.member.get('/library').status_code, 403)
        page = self.owner.get('/library')
        self.assertEqual(page.status_code, 200)
        for title in ('Island', 'North Shore', 'Twilight Bay'):
            self.assertIn(title, page.text)
        self.assertNotIn('/media/movies/', page.text)
        self.assertNotIn(setup.TOKEN, page.text)
        self.assertIn('no-store', page.headers['Cache-Control'])
        self.assertEqual({q['userId'] for q in self.queries}, {setup.ADMIN})
        self.queries.clear()
        self.grant(can_delete_any='1')
        page = self.member.get('/library')
        self.assertEqual(page.status_code, 200)
        self.assertIn('North Shore', page.text)
        self.assertNotIn('Island', page.text)
        self.assertEqual({(q['userId'], q['parentId']) for q in self.queries}, {(accounts.MEMBER, accounts.MOVIES)})
        self.assertEqual(self.member.get('/api/title-details/sonarr/9').status_code, 404)
        self.assertEqual(self.member.get('/library/artwork/sonarr/9').status_code, 404)
        for path in ('/api/title-details/radarr/7?view=core', '/library/artwork/radarr/7'):
            self.assertEqual(self.member.get(path).status_code, 200)
        self.fixture.directory.member['Policy']['EnabledFolders'] = [accounts.SHOWS]
        for path in ('/library', '/api/title-details/radarr/7', '/library/artwork/radarr/7'):
            self.assertIn(self.member.get(path).status_code, (403, 404))

    def test_missing_or_ambiguous_evidence_never_authorizes_a_title(self):
        self.fixture.directory.managers()
        self.assertIn('North Shore', self.owner.get('/library').text)
        self.fixture.folders[titles.MOVIE] = accounts.SHOWS
        self.assertEqual(self.owner.get('/api/title-details/radarr/7').status_code, 404)
        self.fixture.folders[titles.MOVIE] = accounts.MOVIES
        row = self.fixture.items[titles.MOVIE]
        for rows in ([row, dict(row, Id='b'*32)], [dict(row, ProviderIds={})], [dict(row, Type='Episode')],
                     [dict(row, ServerId='d'*32)], [dict(row, IsVirtualItem=True)],
                     [dict(row, Path='/media/movies/Other/shore.mkv')], [row, row], requests.Timeout()):
            self.pages[accounts.MOVIES] = rows
            self.assertNotIn('North Shore', self.owner.get('/library').text)
            self.assertEqual(self.owner.get('/library/artwork/radarr/7').status_code, 404)
        self.pages[accounts.MOVIES] = [row]
        for changes in (dict(tmdbId=True), dict(rootFolderPath='/media/shows'), dict(path='/media/movies'),
                        dict(path='/media/movies/../movies/Shore')):
            with patch.dict(self.movie, changes):
                self.assertEqual(self.owner.get('/api/title-details/radarr/7').status_code, 404)

    def test_request_only_grants_never_expose_unattributed_media(self):
        self.fixture.directory.managers(automatic=False)
        self.grant()
        self.assertNotIn('North Shore', self.member.get('/library').text)
        self.assertEqual(self.member.get('/api/title-details/radarr/7').status_code, 404)
        self.assertEqual(self.member.get('/library/artwork/radarr/7').status_code, 404)

    def test_watch_filters_require_complete_evidence_and_use_the_signed_in_viewer(self):
        self.fixture.directory.managers()
        self.watches[accounts.MEMBER, titles.MOVIE] = dict(Played=True, PlayCount=1)
        self.watches[setup.ADMIN, self.show] = dict(UnplayedItemCount=8)
        self.watches[setup.ADMIN, titles.KEPT] = dict(PlayCount=None)
        personal = '/api/library/filters/personal'
        unseen = '/api/library/filters/unseen'
        self.assertIn('Based on my Jellyfin account', self.owner.get('/library').text)
        self.assertEqual(self.owner.get(personal).json,
                         dict(state='partial', values={'radarr:7': True, 'sonarr:9': False}))
        self.assertEqual(self.owner.get(unseen).json,
                         dict(state='partial', values={'radarr:7': False, 'sonarr:9': False}))
        self.watches.clear()
        self.grant(can_delete_any='1')
        self.watches[accounts.MEMBER, titles.MOVIE] = dict(Played=True, PlayCount=1)
        self.assertEqual(self.member.get(personal).json,
                         dict(state='ready', values={'radarr:7': False, 'radarr:8': True}))
        self.assertEqual(self.owner.get(unseen).json,
                         dict(state='partial', values={'radarr:7': False, 'radarr:8': True}))
        self.assertNotIn('sonarr:9', self.member.get(unseen).json['values'])

    def delete(self, client, **changes):
        client.get('/')
        with client.session_transaction() as session:
            csrf = session['csrf_token']
        payload = {'service': 'radarr', 'itemId': 7, 'libraryKey': 'radarr:1', **changes}
        return client.post('/api/library/delete', headers={'X-CSRF-Token': csrf}, json=payload)

    def test_active_and_unselected_protection_block_even_the_owner(self):
        self.fixture.directory.managers()
        self.assertIn('Kept', self.owner.get('/api/title-details/radarr/8?view=status').text)
        self.assertIn('Leaving', self.owner.get('/api/title-details/radarr/7?view=status').text)
        self.assertEqual(self.delete(self.owner, itemId=8).status_code, 409)
        self.fixture.t.api[self.fixture.lookup] = [dict(ruleGroupId=999, mediaServerId=titles.MOVIE)]
        self.assertEqual(self.delete(self.owner).status_code, 409)
        self.fixture.t.api[self.fixture.lookup] = []
        self.fixture.directory.sql('INSERT INTO jellyfin_keep_bindings VALUES (?,?,?,?,?,?,?)',
                                   '613', titles.MOVIE, setup.SERVER, 'old', accounts.MOVIES, 992, 1)
        self.assertEqual(self.delete(self.owner).status_code, 409)
        keep.media_services.delete_media.assert_not_called()

    def test_authorization_rechecked_before_writing(self):
        self.fixture.directory.managers()
        self.grant(can_delete_any='1')
        original = keep.media_matches_active_keep

        def revoke(*args):
            self.fixture.directory.member['Policy']['EnabledFolders'] = []
            return original(*args)

        with patch.object(keep, 'media_matches_active_keep', side_effect=revoke):
            self.assertIn(self.delete(self.member).status_code, (403, 404))
        keep.media_services.delete_media.assert_not_called()

    def test_revoked_delete_any_during_confirmation_cannot_skip_request_check(self):
        self.fixture.directory.managers()
        self.grant(can_delete_any='1')
        original = keep.jellyfin_titles.ManagerAccess.confirm
        initial = None

        def revoke(access, *args):
            nonlocal initial
            result = original(access, *args)
            if initial is None:
                initial = access
            elif access is not initial:
                self.fixture.directory.sql('UPDATE user_profiles SET can_delete_any=0 WHERE plex_id=?', accounts.UID)
            return result

        with patch.object(keep.jellyfin_titles.ManagerAccess, 'confirm', revoke):
            self.assertIn(self.delete(self.member).status_code, (403, 404))
        self.assertFalse(self.fixture.directory.profile()['can_delete_any'])
        keep.media_services.delete_media.assert_not_called()

    def test_disposable_movie_only_cleans_its_exact_membership(self):
        self.fixture.directory.managers()
        def leave(url, *, params, **kwargs):
            self.assertEqual(url, self.fixture.t.address + '/api/collections/media')
            self.assertEqual(params, dict(mediaId=titles.MOVIE, collectionId=1))
            self.fixture.t.api[titles.MEDIA].update(items=[], totalSize=0)
            return setup.reply(dict(code=1))
        with (patch.object(keep.media_services, 'delete_media') as remove,
              patch.object(keep.media_services, 'wait_for_file_removal') as disk,
              patch.object(requests, 'delete', side_effect=leave) as cleanup):
            result = self.delete(self.owner)
            self.assertEqual(result.status_code, 200, result.json)
            remove.assert_called_once_with('radarr', 7, keep.connection_value)
            disk.assert_called_once()
            cleanup.assert_called_once()
        self.assertTrue(self.fixture.t.api[titles.EXCLUSIONS]['items'])

    def test_season_preview_cannot_cross_a_native_identity_change(self):
        self.fixture.directory.managers()
        entry = dict(fingerprint='revision', episodes=3, bytes=4096)
        with patch.object(keep.media_services, 'season_inventory', return_value={1: entry}):
            preview = self.owner.get('/api/library/sonarr/9/seasons')
            self.assertEqual(preview.status_code, 200)
            key = 'e' * 32
            self.fixture.folders[key] = accounts.SHOWS
            self.pages[accounts.SHOWS] = [dict(self.pages[accounts.SHOWS][0], Id=key)]
            result = self.delete(self.owner, service='sonarr', libraryKey='sonarr:2', itemId=9,
                                 seasons=[1], previewToken=preview.json['token'])
            self.assertEqual(result.status_code, 409, result.json)
            self.assertTrue(result.json['refreshRequired'])

    def test_local_account_uses_explicit_manager_permission_and_only_selected_folders(self):
        import re
        self.fixture.directory.managers()
        page = self.owner.get('/settings/users')
        form = self.fixture.directory.form('invite', full_name='Alex', email='alex@example.test',
                                           library_key=accounts.MOVIES, can_delete_media='1')
        form['revision'] = self.fixture.t.field(page, 'revision')
        self.assertEqual(self.fixture.directory.submit(form).status_code, 400)
        result = self.fixture.directory.submit(dict(form, can_delete_any='1'))
        self.assertEqual(result.status_code, 200)
        path = re.search(r'(/auth/local/setup/[-\w]+)', result.text)[1]
        guest = keep.app.test_client()
        csrf = self.fixture.t.field(guest.get(path), 'csrf_token')
        password = 'test account password'
        guest.post(path, data=dict(csrf_token=csrf, password=password, confirm_password=password))
        page = guest.get('/library')
        self.assertEqual(page.status_code, 200)
        self.assertIn('North Shore', page.text)
        self.assertNotIn('Island', page.text)
        self.assertNotIn('id="personal"', page.text)
        self.assertEqual(guest.get('/api/library/filters/personal').status_code, 403)
        self.assertEqual(guest.get('/api/title-details/sonarr/9').status_code, 404)
        self.fixture.directory.sql("UPDATE user_profiles SET can_delete_media=0 WHERE auth_type='local'")
        self.assertEqual(guest.get('/library').status_code, 403)

    def test_forecast_uses_only_the_visible_native_key_and_matching_rule(self):
        from datetime import datetime, timedelta, timezone
        from test_leaving_forecast import rule
        import time
        self.fixture.directory.managers()
        self.fixture.t.api[titles.MEDIA].update(totalSize=0, items=[])
        self.fixture.group.update(isActive=True, useRules=True, rules=[rule([6, 7], 5, 864000, 0, None, 1)])
        now = datetime.now(timezone.utc)
        check = dict(firstValue=(now - timedelta(days=4)).isoformat(), action='before',
                     secondValue=(now - timedelta(days=10)).isoformat(), result=False)
        stats = [dict(mediaServerId=titles.MOVIE, sectionResults=[dict(id=0, ruleResults=[check])])]
        self.enterContext(patch.object(keep, '_forecast_jobs', {}))
        with patch('requests.post', return_value=setup.reply(dict(code=1, result=stats))) as compare:
            response = self.owner.get('/api/library/forecasts')
            self.assertEqual(response.json['state'], 'pending')
            for _ in range(10):
                time.sleep(.01)
                response = self.owner.get('/api/library/forecasts')
                if response.json['state'] != 'pending':
                    break
            self.assertEqual(response.json['dates'], {'radarr:7': (now + timedelta(days=6)).timestamp()})
            self.assertEqual(compare.call_args.kwargs['json']['mediaId'], titles.MOVIE)
            self.assertIn('May qualify for Leaving', self.owner.get('/api/title-details/radarr/7?view=status').text)
            self.fixture.group.update(libraryId=accounts.SHOWS)
            self.assertFalse(self.owner.get('/api/library/forecasts').json['dates'])
