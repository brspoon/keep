"""Jellyfin title visibility, using the same setup and sign-in as the application."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
from threading import Barrier
import time
import unittest
from unittest.mock import patch

import requests

import jellyfin_titles
import test_jellyfin as setup
import test_jellyfin_users as accounts
from test_keep import keep

MOVIE = '01234567890123456789012345678901'
KEPT = 'f' * 32
JPEG = b'\xff\xd8\xffsample'
DETAIL = '/api/title-details/leaving/jellyfin/' + MOVIE + '?collection=1'
ART = '/leaving/artwork/jellyfin/' + MOVIE + '?collection=1'
MEDIA = '/api/collections/media/1/content/1?size=100'
EXCLUSIONS = '/api/collections/exclusions/1/content/1?size=100'


class TitleTests(unittest.TestCase):
    def setUp(self):
        self.directory = accounts.DirectoryTests()
        self.addCleanup(self.directory.doCleanups)
        self.directory.setUp()
        self.owner = self.directory.owner
        self.member, _ = self.directory.auth()
        self.t = self.directory.t
        self.t.rows[0]['deleteAfterDays'] = 10
        self.items, self.folders, self.calls = {}, {}, []
        self.add(MOVIE, 'North Shore')
        self.add(KEPT, 'Twilight Bay', kept=True)
        self.group = dict(id=8, collectionId=1, dataType='movie', libraryId=accounts.MOVIES,
                          isActive=False, useRules=False)
        self.t.api['/api/rules'] = [self.group]
        self.lookup = '/api/rules/exclusion?mediaServerId=' + MOVIE
        self.t.api[self.lookup] = []
        self.t.api['/api/rules/exclusion?mediaServerId=' + KEPT] = list(self.t.api[EXCLUSIONS]['items'])
        self.t.http.side_effect = self.respond
        self.enterContext(patch.object(keep, 'browse_lists', side_effect=AssertionError('Plex browse')))
        self.enterContext(patch.object(keep, 'title_access', side_effect=AssertionError('Plex access')))
        self.enterContext(patch.object(keep, 'migrate_existing_keep_schedules', side_effect=AssertionError))
        self.enterContext(patch.object(requests, 'delete', side_effect=AssertionError))
        self.enterContext(patch.object(requests, 'post', side_effect=AssertionError))

    def add(self, key, title, kept=False):
        now = datetime.now(timezone.utc)
        self.items[key] = dict(Id=key, ServerId=setup.SERVER, Name=title, ProductionYear=2001, Type='Movie',
                               RunTimeTicks=600000000 * 91, Overview='A quiet escape.', Genres=['Drama'],
                               MediaSources=[dict(Size=2048, Path='/private/movie.mkv')])
        self.folders[key] = accounts.MOVIES
        page = self.t.api[EXCLUSIONS if kept else MEDIA]
        page['totalSize'] += 1
        page['items'].append(dict(id=len(self.items), mediaServerId=key, ruleGroupId=8, type='movie',
                                  mediaData=dict(title='Unverified title'), addDate=now.isoformat()))

    def respond(self, method, url, **kwargs):
        path = url[len(setup.BASE):]
        if path != '/Users/' + accounts.MEMBER and not path.startswith(('/Items', '/Shows/')):
            return self.t.respond(method, url, **kwargs)
        self.assertEqual((method, url), ('GET', setup.BASE + path))
        self.assertFalse(kwargs['allow_redirects'])
        self.assertIn(setup.TOKEN, kwargs['headers']['Authorization'])
        params = kwargs.get('params', {})
        self.calls.append((path, params))
        if path == '/Users/' + accounts.MEMBER:
            return setup.reply(self.directory.member)
        if path == f'/Shows/{MOVIE}/Seasons':
            return setup.reply(dict(Items=self.seasons))
        if path == '/Items':
            self.assertFalse(params['enableUserData'])
            if params.get('includeItemTypes') == 'Episode':
                self.assertEqual(params['fields'], 'MediaSources')
                self.assertEqual(params['userId'], setup.ADMIN)
                self.assertTrue(params['recursive'])
                return self.episodes(params)
            self.assertEqual(params['parentId'], self.t.rows[0]['libraryId'])
            return setup.reply(dict(Items=[self.items[k] for k in params['ids'].split(',') if k in self.items]))
        key = path.split('/')[2]
        if path.endswith('/Ancestors'):
            return setup.reply([dict(Id=self.folders[key], Type='CollectionFolder', ServerId=setup.SERVER)])
        self.assertEqual(path, f'/Items/{key}/Images/Primary')
        response = setup.reply({})
        response.headers['Content-Type'] = 'image/jpeg'
        response._content = JPEG
        return response

    def test_collection_shortcuts_use_the_same_short_names_on_leaving_and_kept(self):
        title = 'Kids Movies Leaving Jellyfin Soon'
        self.t.rows[0]['title'] = title
        with patch.object(keep, 'get_collections', return_value={1: title}):
            for path, heading in (('/', title), ('/kept', 'Kids Movies Kept')):
                with self.subTest(path=path):
                    page = self.owner.get(path).text
                    self.assertIn('<a href="#collection-1">Kids Movies</a>', page)
                    self.assertRegex(page, rf'<h2>\s*{heading}\s*</h2>')

    def test_browse_overlaps_only_visible_collections_and_rejects_partial_results(self):
        selected = {row['id']: row['title'] for row in reversed(self.t.rows)}
        original = jellyfin_titles.memberships
        started = Barrier(2, timeout=3)

        def together(base, cid, deadline):
            started.wait()
            return original(base, cid, deadline)

        with patch.object(keep, 'get_collections', return_value=selected):
            with patch.object(jellyfin_titles, 'memberships', side_effect=together):
                self.assertEqual(self.owner.get('/api/counts').json, dict(leaving=1, kept=1))
            with patch.object(jellyfin_titles, 'memberships', wraps=original) as reads:
                self.assertEqual(self.member.get('/api/counts').json, dict(leaving=1, kept=1))
                self.assertEqual([call.args[1] for call in reads.call_args_list], [1])
            self.t.api[EXCLUSIONS.replace('/1/content', '/2/content')]['totalSize'] = 1
            self.assertEqual(self.owner.get('/api/counts').status_code, 503)

    def test_owner_member_and_full_length_ids_use_the_shared_views(self):
        for client, uid in ((self.owner, setup.ADMIN), (self.member, accounts.MEMBER)):
            self.calls.clear()
            home = client.get('/')
            self.assertIn('North Shore', home.text)
            self.assertIn(DETAIL, home.text)
            self.assertIn(ART, home.text)
            self.assertNotIn('Twilight Bay', home.text)
            self.assertNotIn('Unverified title', home.text)
            self.assertIn('Twilight Bay', client.get('/kept').text)
            self.assertEqual(client.get('/api/counts').json, dict(leaving=1, kept=1))
            self.assertEqual(client.get('/api/browse/storage/leaving').json, dict(sizes={MOVIE: 2048}))
            info = client.get(DETAIL + '&view=core')
            for expected in ('North Shore', 'A quiet escape.', 'Drama', '1h 31m', 'Checking Keep status', 'data-status-url'):
                self.assertIn(expected, info.text)
            for unexpected in (setup.TOKEN, '/private/', 'from Plex', 'Request history', 'Watching alone'):
                self.assertNotIn(unexpected, home.text + info.text)
            status = client.get(DETAIL + '&view=status').text
            self.assertIn('10 days', status)
            self.assertIn('from Jellyfin. Choose Keep', status)
            image = client.get(ART)
            self.assertEqual((image.data, image.mimetype), (JPEG, 'image/jpeg'))
            for response in (home, info, image):
                self.assertTrue(response.cache_control.no_store)
            for path, params in self.calls:
                if path == '/Items' or path.endswith('/Ancestors'):
                    self.assertEqual(params['userId'], uid)

    def test_my_keeps_uses_the_provider_specific_holder(self):
        date = datetime.now(timezone.utc)
        self.directory.sql('INSERT INTO keep_attribution VALUES (?,?,?,?,?)',
                           '1', KEPT, accounts.UID, 'Avery', keep.db_timestamp(date))
        self.directory.sql('INSERT INTO keep_schedules (collection_id,media_id,expires_at) VALUES (?,?,?)',
                           '1', KEPT, keep.db_timestamp(date + timedelta(days=8)))
        self.assertIn('data-kept-by-viewer="true"', self.member.get('/kept').text)
        self.assertIn('data-kept-by-viewer="false"', self.owner.get('/kept').text)
        details = self.member.get(DETAIL.replace('leaving', 'kept').replace(MOVIE, KEPT))
        self.assertIn('Keep expires in 8 days', details.text)

    def test_unselected_wrong_view_and_wrong_library_cannot_supply_artwork_or_details(self):
        for path in (ART, DETAIL):
            self.assertEqual(self.member.get(path.replace('leaving', 'kept')).status_code, 404)
            self.assertEqual(self.member.get(path.replace('collection=1', 'collection=2')).status_code, 404)
        self.folders[MOVIE] = accounts.SHOWS
        self.assertNotIn('North Shore', self.member.get('/').text)
        self.assertEqual(self.member.get('/api/counts').json, dict(leaving=0, kept=1))
        for path in (ART, DETAIL):
            self.assertEqual(self.member.get(path).status_code, 404)
        self.assertFalse(any('Images' in path for path, _ in self.calls))

    def test_stale_directory_and_new_restrictions_hide_every_surface(self):
        for policy in (dict(EnabledFolders=[]), dict(BlockedTags=['limited']), dict(IsDisabled=True)):
            self.directory.member.update(accounts.person(**policy))
            for path in ('/', '/kept', DETAIL, ART, '/api/counts', '/api/browse/storage/leaving'):
                response = self.member.get(path)
                self.assertNotIn(b'North Shore', response.data)
                self.assertNotIn(b'Twilight Bay', response.data)
                self.assertNotEqual(response.data, JPEG)
                if path.startswith('/api/'):
                    self.assertEqual(response.status_code, 503)
        self.directory.member.update(accounts.person())
        self.directory.sql('UPDATE jellyfin_directory SET verified=0')
        self.assertEqual(self.member.get(DETAIL).status_code, 503)
        self.assertIn('verify library access', self.member.get('/').text)

    def test_wrong_identity_or_incomplete_exclusions_never_claim_all_clear(self):
        self.t.api[EXCLUSIONS]['totalSize'] = 2
        self.assertEqual(self.owner.get('/api/counts').status_code, 503)
        self.assertIn('verify which titles', self.owner.get('/').text)
        self.t.api[EXCLUSIONS]['totalSize'] = 1
        self.items[MOVIE]['ServerId'] = '9' * 32
        self.assertEqual(self.owner.get(ART).status_code, 503)
        self.t.api['/api/media-server']['machineId'] = '8' * 32
        self.assertEqual(self.member.get(DETAIL).status_code, 503)
        self.assertNotIn('North Shore', self.member.get('/').text)

    def test_recheck_local_grants_after_loading_the_poster(self):
        def change(*args):
            self.directory.sql("UPDATE user_profiles SET local_sections='[]' WHERE plex_id=?", accounts.UID)
            return JPEG
        with patch.object(jellyfin_titles.Catalog, 'poster', side_effect=change):
            self.assertEqual(self.member.get(ART).status_code, 404)

    def test_global_exclusion_overrides_leaving_and_never_offers_removal(self):
        self.t.api[EXCLUSIONS].update(totalSize=1, items=[dict(id=8, ruleGroupId=None, mediaServerId=MOVIE)])
        self.assertNotIn('North Shore', self.owner.get('/').text)
        kept = self.owner.get('/kept')
        self.assertIn('North Shore', kept.text)
        self.assertNotIn('class="keep-button remove-kept-button"', kept.text)
        self.assertEqual(self.owner.get(DETAIL).status_code, 404)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM keep_schedules').fetchone()[0], 0)

    def test_movie_storage_totals_unique_local_versions_only(self):
        sources = self.items[MOVIE]['MediaSources']
        sources.extend([dict(sources[0]), dict(Path='/private/another.mkv', Size=1024, Protocol='File')])
        for client in (self.owner, self.member):
            result = client.get('/api/browse/storage/leaving')
            self.assertEqual(result.json, {'sizes': {MOVIE: 3072}})
            self.assertTrue(result.cache_control.no_store)
        for change in [dict(Size=False), dict(Size=-1), dict(Size=0), dict(Protocol='Http'),
                       dict(Path=None), dict(Path=sources[0]['Path'])]:
            with self.subTest(change=change), patch.dict(sources[-1], change):
                self.assertEqual(self.member.get('/api/browse/storage/leaving').json, {'sizes': {}})
        self.items[MOVIE]['MediaSources'] = [dict(Size=123)]
        self.assertEqual(self.owner.get('/api/browse/storage/leaving').json, {'sizes': {MOVIE: 123}})

    def test_series_storage_checks_pages_and_counts_a_shared_episode_file_once(self):
        self.t.rows[0].update(type='show', libraryId=accounts.SHOWS)
        for key in self.items:
            self.items[key]['Type'] = 'Series'
            self.folders[key] = accounts.SHOWS
        rows = [dict(Type='Episode', Id=f'{n + 1:032x}', ServerId=setup.SERVER, SeriesId=MOVIE,
                     MediaSources=[dict(Path=f'/private/{min(n, 29)}.mkv', Size=128)]) for n in range(31)]
        pages = []

        def episodes(params):
            start = params['startIndex']
            pages.append((params['parentId'], start))
            return setup.reply(dict(TotalRecordCount=len(rows), Items=rows[start:start + params['limit']]))

        self.episodes = episodes
        self.assertEqual(self.member.get('/api/browse/storage/leaving').json, {'sizes': {}})
        self.assertEqual(self.owner.get('/').status_code, 200)
        self.assertFalse(pages)
        self.assertEqual(self.owner.get('/api/browse/storage/leaving').json, {'sizes': {MOVIE: 30 * 128}})
        self.assertEqual(pages, [(MOVIE, 0), (MOVIE, 30)])
        for change in [dict(Type='Movie'), dict(ServerId=KEPT), dict(SeriesId=KEPT), dict(Id=rows[0]['Id']),
                       dict(MediaSources=[]), dict(MediaSources=[dict(Path='/private/29.mkv', Size=999)])]:
            with self.subTest(change=change), patch.dict(rows[-1], change):
                self.assertEqual(self.owner.get('/api/browse/storage/leaving').json, {'sizes': {}})
        self.episodes = lambda params: setup.reply(dict(TotalRecordCount=2, Items=rows[:1]))
        self.assertEqual(self.owner.get('/api/browse/storage/leaving').json, {'sizes': {}})
        self.episodes = lambda params: setup.reply({}, status=503)
        self.assertEqual(self.owner.get('/api/browse/storage/kept').json, {'sizes': {}})

    def test_series_details_and_movie_only_member(self):
        self.t.rows[0].update(type='show', libraryId=accounts.SHOWS)
        for key in self.items:
            self.items[key]['Type'] = 'Series'
            self.folders[key] = accounts.SHOWS
        self.seasons = [dict(Type='Season', IndexNumber=n, SeriesId=MOVIE, ServerId=setup.SERVER)
                        for n in (0, 2, 1)]
        details = self.owner.get(DETAIL).text
        for label in ('Series', 'Specials', 'Season 1', 'Season 2'):
            self.assertIn(label, details)
        self.assertEqual(self.member.get(DETAIL).status_code, 404)
        self.assertEqual(self.member.get('/api/counts').json, dict(leaving=0, kept=0))
        self.seasons[0]['SeriesId'] = KEPT
        details = self.owner.get(DETAIL).text
        self.assertIn('North Shore', details)
        self.assertNotIn('Season 1', details)

    def test_household_account_uses_only_its_granted_folders(self):
        form = self.directory.form('invite', full_name='Alex', email='alex@example.test',
                                   library_key=accounts.MOVIES)
        invite = self.directory.submit(form)
        path = re.search(r'(/auth/local/setup/[-\w]+)', invite.text)[1]
        guest = keep.app.test_client()
        csrf = self.t.field(guest.get(path), 'csrf_token')
        password = 'fictional test password'
        guest.post(path, data=dict(csrf_token=csrf, password=password, confirm_password=password))
        self.assertIn('North Shore', guest.get(DETAIL).text)
        self.enable_changes()
        self.assertEqual(self.action(guest, duration='indefinite').status_code, 403)
        self.assertEqual(self.action(guest).status_code, 200)
        self.assertIn('data-kept-by-viewer="true"', guest.get('/kept').text)
        self.assertEqual(self.action(guest, 'remove-kept', row=75).status_code, 200)
        self.assertEqual(self.writes, ['protect', 'membership', 'release'])
        self.add(MOVIE, 'North Shore')
        self.directory.sql("UPDATE user_profiles SET local_sections=? WHERE auth_type='local'",
                           json.dumps([accounts.SHOWS]))
        self.assertEqual(guest.get(ART).status_code, 404)
        self.assertEqual(guest.get('/api/counts').json, dict(leaving=0, kept=0))
        self.assertEqual(self.action(guest).status_code, 404)

    def action(self, client, path='keep', key=MOVIE, row=1, duration='temporary', **changes):
        client.get('/')
        with client.session_transaction() as session:
            csrf = session['csrf_token']
        payload = dict(collectionId=1, mediaId=key, duration=duration)
        payload['exclusionId' if path == 'remove-kept' else 'membershipId'] = row
        payload.update(changes)
        return client.post('/api/' + path, headers={'X-CSRF-Token': csrf}, json=payload)

    def enable_changes(self):
        self.writes = []
        def post(url, *, json, timeout, allow_redirects):
            self.assertFalse(allow_redirects)
            self.assertEqual(url, self.t.address + '/api/rules/exclusion')
            self.assertEqual(json, dict(collectionId=1, mediaId=MOVIE, action=0))
            self.writes.append('protect')
            row = dict(id=75, ruleGroupId=8, type=self.t.rows[0]['type'], mediaServerId=MOVIE)
            self.t.api[EXCLUSIONS]['items'].append(row)
            self.t.api[EXCLUSIONS]['totalSize'] += 1
            self.t.api[self.lookup] = [row]
            return setup.reply(dict(code=1), 201)

        def delete(url, *, timeout, allow_redirects, params=None):
            self.assertFalse(allow_redirects)
            if url == self.t.address + '/api/collections/media':
                self.assertEqual(params, dict(mediaId=MOVIE, collectionId=1))
                self.assertTrue(self.t.api[self.lookup])
                self.writes.append('membership')
                self.t.api[MEDIA].update(totalSize=0, items=[])
            else:
                self.assertEqual(url, self.t.address + '/api/rules/exclusion/75')
                self.writes.append('release')
                self.t.api[EXCLUSIONS]['items'].pop()
                self.t.api[EXCLUSIONS]['totalSize'] -= 1
                self.t.api[self.lookup] = []
            return setup.reply(dict(code=1))
        self.enterContext(patch('requests.post', side_effect=post))
        self.enterContext(patch('requests.delete', side_effect=delete))

    def schedule(self):
        with closing(keep.attribution_db()) as db:
            return db.execute('SELECT * FROM keep_schedules WHERE media_id=?', (MOVIE,)).fetchone()

    def test_member_keep_extension_indefinite_and_removal(self):
        self.enable_changes()
        self.assertIn('data-direct-temporary="true"', self.member.get('/').text)
        self.assertNotIn('Read-only preview', self.owner.get('/').text)
        self.assertEqual(self.action(self.member, duration='indefinite').status_code, 403)
        self.assertEqual(self.action(self.member).json['status'], 'protected')
        self.assertEqual(self.writes, ['protect', 'membership'])
        self.assertEqual(self.member.get('/api/counts').json, dict(leaving=0, kept=2))
        self.assertIn('data-kept-by-viewer="true"', self.member.get('/kept').text)
        expiry = self.schedule()['expires_at']
        self.assertEqual(self.action(self.member, 'update-keep', row=75).status_code, 200)
        self.assertGreater(self.schedule()['expires_at'], expiry)
        self.assertEqual(self.action(self.member, 'update-keep', row=75).status_code, 409)
        self.assertEqual(self.action(self.member, 'update-keep', row=75, duration='indefinite').status_code, 403)
        self.assertEqual(self.action(self.owner, 'update-keep', row=75, duration='indefinite').status_code, 200)
        self.assertIsNone(self.schedule()['expires_at'])
        self.assertEqual(self.action(self.member, 'remove-kept', row=75).status_code, 200)
        self.assertEqual(self.writes, ['protect', 'membership', 'release'])
        self.assertIsNone(self.schedule())
        with closing(keep.attribution_db()) as db:
            self.assertIsNone(jellyfin_titles.saved_binding(db, 1, MOVIE))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM keep_attribution').fetchone()[0], 0)

    def test_series_without_removal_date_supports_a_temporary_keep(self):
        self.t.rows[0].update(type='show', libraryId=accounts.SHOWS, deleteAfterDays=None)
        self.group.update(dataType='show', libraryId=accounts.SHOWS)
        self.items[MOVIE]['Type'] = 'Series'
        self.folders[MOVIE] = accounts.SHOWS
        self.seasons = []
        self.enable_changes()
        info = self.owner.get(DETAIL).text
        self.assertIn('North Shore', info)
        self.assertNotIn('until possible removal', info)
        self.assertNotIn('Last viewed', info)
        self.assertEqual(self.action(self.owner).status_code, 200)
        self.assertIn('Keep expires in 30 days', self.owner.get(DETAIL.replace('leaving', 'kept')).text)
        self.assertEqual(self.action(self.member, 'remove-kept', row=75).status_code, 404)
        self.assertEqual(self.action(self.owner, 'remove-kept', row=75).status_code, 200)
        self.assertEqual(self.writes, ['protect', 'membership', 'release'])

    def test_missing_csrf_wrong_identity_and_stale_membership_cannot_write(self):
        self.assertEqual(self.owner.post('/api/keep', json={}).status_code, 403)
        for value in (True, 0, '1', None):
            self.assertEqual(self.action(self.member, row=value).status_code, 400)
        self.assertEqual(self.action(self.member, row=5).status_code, 404)
        self.assertEqual(self.action(self.member, 'remove-kept', KEPT, 2).status_code, 403)
        self.assertEqual(self.action(self.member, 'update-keep', KEPT, 2).status_code, 403)
        self.t.api[self.lookup] = [dict(id=6, ruleGroupId=None, mediaServerId=MOVIE)]
        self.assertEqual(self.action(self.owner).status_code, 502)
        self.t.api[self.lookup] = []
        self.group['libraryId'] = accounts.SHOWS
        self.assertEqual(self.action(self.owner).status_code, 502)
        self.group['libraryId'] = accounts.MOVIES
        self.folders[MOVIE] = accounts.SHOWS
        self.assertEqual(self.action(self.member).status_code, 404)
        self.assertIsNone(self.schedule())

    def test_revoked_share_is_not_a_failed_write(self):
        self.enable_changes()
        self.directory.member.update(accounts.person(EnabledFolders=[]))
        response = self.action(self.member)
        self.assertEqual(response.status_code, 403)
        self.assertIn('library access changed', response.json['error'])
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.schedule())

    def test_unconfirmed_creation_preserves_membership(self):
        for response in (setup.reply(dict(code=1), 302), setup.reply(dict(code=0)), setup.reply(dict(code=1))):
            with patch('requests.post', return_value=response):
                self.assertEqual(self.action(self.owner).status_code, 502)
            self.assertIsNone(self.schedule())
            self.assertEqual(self.t.api[MEDIA]['totalSize'], 1)

    def test_membership_not_removed_preserves_confirmed_protection_and_schedule(self):
        self.enable_changes()
        with patch('requests.delete', return_value=setup.reply(dict(code=1))):
            self.assertEqual(self.action(self.member).status_code, 502)
        self.assertEqual(self.writes, ['protect'])
        self.assertIsNotNone(self.schedule()['expires_at'])
        self.assertEqual(self.member.get('/api/counts').json, dict(leaving=0, kept=2))
        self.assertEqual(self.action(self.member).status_code, 404)

    def test_access_lost_during_creation_never_removes_membership(self):
        self.enable_changes()
        with patch.object(keep, 'jellyfin_change_current', side_effect=[True, False]):
            self.assertEqual(self.action(self.member).status_code, 403)
        self.assertEqual(self.writes, ['protect'])
        self.assertIsNone(self.schedule())
        self.assertEqual(self.t.api[MEDIA]['totalSize'], 1)

    def test_expiry_retries_offline_and_rejects_replacements(self):
        self.enable_changes()
        self.assertEqual(self.action(self.owner, duration='indefinite').status_code, 200)
        self.assertIsNone(self.schedule()['expires_at'])
        self.assertEqual(self.action(self.owner, 'update-keep', row=75).status_code, 200)
        self.directory.sql("UPDATE keep_schedules SET expires_at='2020-01-01 00:00:00'")
        now = datetime.now(timezone.utc)
        row = self.t.api[self.lookup][0]
        row['id'] = 999
        self.assertNotIn('data-kept-by-viewer="true"', self.owner.get('/kept').text)
        self.assertNotIn('Keep expires in', self.owner.get(DETAIL.replace('leaving', 'kept')).text)
        self.assertEqual(self.action(self.owner, 'remove-kept', row=999).status_code, 409)
        self.assertEqual(keep.expire_jellyfin_keeps(now), (0, 1))
        row['id'] = 75
        with patch('requests.delete', side_effect=requests.Timeout):
            self.assertEqual(keep.expire_jellyfin_keeps(now), (0, 1))
            self.assertEqual(self.action(self.owner, 'remove-kept', row=75).status_code, 502)
        self.assertIsNotNone(self.schedule())
        self.assertEqual(self.writes, ['protect', 'membership'])
        with patch.object(keep, 'expiration_alert_targets', return_value={'fixture': True}), \
             patch.object(keep, 'queue_expired_keep') as expired:
            keep.background_maintenance_once({})
            expired.assert_called_once()
            self.assertEqual(expired.call_args.args[4]['user_id'], accounts.OWNER)
        self.assertEqual(self.writes, ['protect', 'membership', 'release'])
        self.assertIsNone(self.schedule())

    def test_history_only_with_configured_service_and_native_provider_id(self):
        self.items[MOVIE]['ProviderIds'] = {'Tmdb': '42'}
        snapshot = dict(state='current', requests=[dict(id=5, user=7, kind='movie', tmdb=42, status=2)])
        with patch.dict(keep.os.environ, SEERR_URL='http://requests.test', SEERR_API_KEY='sample'), \
             patch.object(keep, 'title_request_history', return_value=(snapshot, {7: dict(display_name='Avery')})) as history:
            self.assertIn('Requested by Avery', self.owner.get(DETAIL + '&view=core').text)
            self.owner.get(DETAIL + '&view=status')
            history.assert_called_once()
            snapshot.update(state='unavailable', requests=[])
            self.assertIn('Request history is currently unavailable', self.owner.get(DETAIL).text)

    def test_jellyfin_worker_refreshes_only_configured_history_with_native_identity(self):
        from test_seerr import snapshot
        data = snapshot()
        data['users'][0].update(plex_id='', jellyfin_id=accounts.UID)
        self.items[MOVIE]['ProviderIds'] = {'Tmdb': '100'}
        with patch.object(keep.seerr.Client, 'sync_availability') as availability, \
             patch.object(keep.seerr.Client, 'snapshot', return_value=data) as refresh:
            keep.seerr_worker_once()
            refresh.assert_not_called()
            with patch.dict(keep.os.environ, SEERR_URL='http://requests.test', SEERR_API_KEY='sample'):
                keep.seerr_worker_once()
                availability.assert_not_called()
                refresh.assert_called_once()
                self.assertIn('Requested by Avery', self.owner.get(DETAIL).text)

    def test_live_rule_date_and_forecast_require_matching_evidence(self):
        from test_leaving_forecast import rule
        self.group.update(isActive=True, useRules=True, rules=[rule([6, 7], 5, 864000, 0, None, 1)])
        now = datetime.now(timezone.utc)
        check = dict(firstValue=(now - timedelta(days=4)).isoformat(), action='before',
                     secondValue=(now - timedelta(days=10)).isoformat(), result=False)
        stats = [dict(mediaServerId=KEPT, sectionResults=[dict(id=0, ruleResults=[check])])]
        path = DETAIL.replace('leaving', 'kept').replace(MOVIE, KEPT)
        with patch('requests.post', return_value=setup.reply(dict(code=1, result=stats))) as compare:
            self.owner.get(path + '&view=core')
            compare.assert_not_called()
            status = self.owner.get(path + '&view=status')
            self.assertIn('Last viewed in Jellyfin', status.text)
            self.assertIn('Based on current rules', status.text)
            self.assertIn('data-local-time="forecast-date"', status.text)
            self.assertIn((now + timedelta(days=6)).isoformat(), status.text)
            self.assertNotIn('Tautulli', status.text)
            for malformed in (None, [], dict(code=1, result=[dict(mediaServerId=KEPT, sectionResults=[None])])):
                compare.return_value = setup.reply(malformed)
                self.assertIn('Kept indefinitely', self.owner.get(path).text)
            stamp = check['firstValue']
            check['firstValue'] = True
            compare.return_value = setup.reply(dict(code=1, result=stats))
            self.assertNotIn('Last viewed in Jellyfin', self.owner.get(path).text)
            check['firstValue'] = stamp
            stats[0]['mediaServerId'] = MOVIE
            compare.return_value = setup.reply(dict(code=1, result=stats))
            self.assertNotIn('Last viewed in Jellyfin', self.owner.get(path).text)
            compare.side_effect = requests.Timeout
            self.assertIn('Kept indefinitely', self.owner.get(path).text)

    def test_shared_last_view_with_maintainerr_watched_flag(self):
        from test_leaving_forecast import rule
        self.group.update(isActive=True, useRules=True, rules=[
            rule([6, 42], 2, 1, 0, None, 1), rule([6, 7], 5, 365 * 86400, 0, 0, 2)])
        now = datetime.now(timezone.utc)
        watched = dict(firstValue=True, action='equals', secondValueName='boolean', secondValue=1, result=True)
        last = dict(operator='AND', action='before', secondValue=(now - timedelta(days=365)).isoformat(),
                    result=False)
        section = dict(id=0, ruleResults=[watched, last])
        stats = [dict(mediaServerId=KEPT, sectionResults=[section])]
        path = DETAIL.replace('leaving', 'kept').replace(MOVIE, KEPT) + '&view=status'
        with patch('requests.post') as compare:
            for age in (60, 1):
                played = now - timedelta(days=age)
                last['firstValue'] = played.isoformat()
                compare.return_value = setup.reply(dict(code=1, result=stats))
                for client in (self.owner, self.member):
                    status = client.get(path).text
                    self.assertIn('Last viewed in Jellyfin', status)
                    self.assertIn(played.isoformat(), status)
                    self.assertIn((played + timedelta(days=365)).isoformat(), status)
            for change in (dict(secondValue=0), dict(secondValue='1'), dict(secondValue=1.0),
                           dict(secondValueName='number'), dict(firstValue=1), dict(result=False)):
                section['ruleResults'] = [{**watched, **change}, last]
                compare.return_value = setup.reply(dict(code=1, result=stats))
                status = self.owner.get(path).text
                self.assertIn('Kept indefinitely', status)
                self.assertNotIn('Last viewed in Jellyfin', status)
                self.assertNotIn('forecast-date', status)

    def test_invalid_poster_content_does_not_reach_the_browser(self):
        def invalid_image(method, url, **kwargs):
            response = self.respond(method, url, **kwargs)
            if url.endswith('/Images/Primary'):
                response.headers['Content-Type'] = 'text/html'
            return response
        self.t.http.side_effect = invalid_image
        self.assertEqual(self.member.get(ART).status_code, 503)

    def test_page_boundaries_and_inconsistent_inventory(self):
        rows = [dict(id=i, mediaServerId=f'{i:032x}') for i in range(1, 102)]
        pages = [json.dumps(dict(totalSize=101, items=group)) for group in (rows[:100], rows[100:])]
        with patch('service_discovery.read_service', side_effect=pages):
            result = list(jellyfin_titles.inventory(self.t.address, 1, 'media', time.monotonic() + 5))
            self.assertEqual(result[-1][0], rows[-1]['mediaServerId'])
        with patch('service_discovery.read_service', side_effect=[pages[0], pages[0]]):
            with self.assertRaises(ValueError):
                list(jellyfin_titles.inventory(self.t.address, 1, 'media', time.monotonic() + 5))
