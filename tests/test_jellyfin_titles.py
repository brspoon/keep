"""Jellyfin title visibility, using the same setup and sign-in as the application."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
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
            for expected in ('North Shore', 'A quiet escape.', 'Drama', '1h 31m', '10 days', 'from Jellyfin'):
                self.assertIn(expected, info.text)
            for unexpected in (setup.TOKEN, '/private/', 'from Plex', 'Request history', 'Watching alone'):
                self.assertNotIn(unexpected, home.text + info.text)
            self.assertIn('10 days', client.get(DETAIL + '&view=status').text)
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
        self.directory.sql("UPDATE user_profiles SET local_sections=? WHERE auth_type='local'",
                           json.dumps([accounts.SHOWS]))
        self.assertEqual(guest.get(ART).status_code, 404)
        self.assertEqual(guest.get('/api/counts').json, dict(leaving=0, kept=0))

    def test_no_writes_in_the_read_only_checkpoint(self):
        for client in (self.owner, self.member):
            self.assertIn('class="keep-button new-keep-button" disabled', client.get('/').text)
            with client.session_transaction() as session:
                csrf = session['csrf_token']
            for path in ('/api/keep', '/api/remove-kept', '/api/update-keep'):
                result = client.post(path, headers={'X-CSRF-Token': csrf},
                                     json=dict(collectionId=1, mediaId=MOVIE, exclusionId=2, duration='temporary'))
                self.assertEqual(result.status_code, 403)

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
