"""Isolated directory, sign-in and permissions checks using fictional Jellyfin accounts."""
import json
import re
import time
import unittest
from contextlib import closing
from unittest.mock import patch

import requests

import jellyfin_users as users
import test_jellyfin as setup
from test_keep import keep

MEMBER = '3' * 32
UID = 'jellyfin:' + MEMBER
OWNER = 'jellyfin:' + setup.ADMIN
MOVIES, SHOWS = '1' * 32, '2' * 32
MEMBER_TOKEN = '9' * 32
ACTION = '/settings/users/jellyfin'


def person(name='Avery', uid=MEMBER, **policy):
    return dict(Name=name, Id=uid, ServerId=setup.SERVER,
                Policy={'IsDisabled': False, 'IsAdministrator': False,
                        'EnableAllFolders': False, 'EnabledFolders': [MOVIES], **policy})


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        t = self.t = setup.PairingTests('test_no_collections_and_offline_are_recoverable')
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.owner = t.client
        self.assertEqual(t.pair(t.pair(t.verified()), 'finish', collection='1').status_code, 200)
        self.member = person()
        self.people = [t.me, self.member]
        t.responses['/Users'] = self.people
        self.saved = t.store.jellyfin_connection()
        self.enterContext(patch.object(keep, 'get_plex_user_access_snapshot', side_effect=AssertionError))
        self.paths = []

    def read(self):
        with closing(keep.attribution_db()) as db:
            return users.read(db, setup.SERVER)

    def profile(self, uid=UID):
        with closing(keep.attribution_db()) as db:
            return db.execute('SELECT * FROM user_profiles WHERE plex_id=?', (uid,)).fetchone()

    def sql(self, statement, *args):
        with closing(keep.attribution_db()) as db, db:
            db.execute(statement, args)

    def worker(self):
        self.sql("UPDATE jellyfin_directory SET attempted=0")
        keep.background_maintenance_once({})

    def auth(self, quick=False, me=None):
        guest = keep.app.test_client()
        csrf = self.t.field(guest.get('/login'), 'csrf_token')
        challenge = guest.post('/login/jellyfin', data=dict(csrf_token=csrf))
        self.assertNotIn('administrator profile', challenge.text)
        key = self.t.field(challenge, 'flow')
        def respond(method, url, **kwargs):
            path = url[len(setup.BASE):]
            if path.startswith('/Users/Authenticate'):
                self.assertEqual(path, '/Users/AuthenticateWithQuickConnect' if quick else '/Users/AuthenticateByName')
                return setup.reply(dict(User=dict(Id=MEMBER), ServerId=setup.SERVER, AccessToken=MEMBER_TOKEN))
            if MEMBER_TOKEN in kwargs['headers']['Authorization']:
                self.paths.append(path)
                self.assertIn(path, ('/Users/Me', '/Sessions/Logout'))
                return setup.reply(me or self.member) if path == '/Users/Me' else setup.reply({}, 204)
            return self.t.respond(method, url, **kwargs)
        with patch.object(requests.Session, 'request', side_effect=respond):
            response = guest.post('/setup/jellyfin', data=dict(flow=key, csrf_token=csrf,
                action='check' if quick else 'password', username='Avery', password=setup.PASSWORD))
        self.assertEqual(self.paths[-2:], ['/Users/Me', '/Sessions/Logout'])
        with guest.session_transaction() as session:
            self.assertNotIn(MEMBER_TOKEN, str(dict(session)))
        return guest, response

    def submit(self, fields, **options):
        fields = fields.copy()
        uid = fields.pop('uid', '')
        action = fields.pop('action')
        if action == 'sync':
            return self.owner.post(ACTION, data=dict(fields, action=action), **options)
        if action == 'invite':
            return self.owner.post('/settings/users/local', data=fields, **options)
        path = '/settings/users/' + uid
        if action != 'save':
            path += '/access'
            fields['action'] = 'invite' if action == 'reset' else action
        return self.owner.post(path, data=fields, **options)

    def form(self, action, uid=UID, **changes):
        general = action == 'defaults'
        page = self.owner.get('/settings/general' if general else '/settings/users')
        directory = self.read()
        account = None if action in ('invite', 'defaults', 'sync') else users.view(self.profile(uid), directory, OWNER)
        fields = dict(csrf_token=self.t.field(page, 'csrf_token'), action=action, uid=uid,
                      revision=users.revision(directory, account))
        if account:
            fields['editor_version'] = fields.pop('revision')
        elif action == 'invite':
            fields['display_name'] = changes['full_name']
        return {**fields, **changes}

    def test_discover_before_login_throttle_and_preserve_choices(self):
        keep.background_maintenance_once({})
        keep.background_maintenance_once({})
        self.assertEqual(self.t.paths.count('/Users'), 1)
        self.assertIsNone(self.profile()['last_seen_at'])
        self.assertEqual(self.profile()['auth_type'], 'jellyfin')
        self.assertEqual(self.read()['users'][UID]['folders'], [MOVIES])
        page = self.owner.get('/settings/users')
        self.assertIn('Sync Jellyfin users', page.text)
        self.assertIn('Avery', page.text)
        for private in ('Plex', setup.TOKEN, setup.PASSWORD, 'Seerr', 'Radarr'):
            self.assertNotIn(private, page.text)
        self.assertIn('no-store', page.headers['Cache-Control'])
        self.sql("""UPDATE user_profiles SET display_name='My choice', email='user@example.test',
                 email_scope='[]', can_remove_any=1, theme_mode='dark', status='disabled' WHERE plex_id=?""", UID)
        self.member.update(Name='Changed name')
        self.worker()
        row = self.profile()
        self.assertEqual(row['plex_username'], 'Changed name')
        self.assertEqual((row['email'], row['email_scope'], row['display_name'], row['can_remove_any'],
                          row['theme_mode'], row['status']), ('user@example.test', '[]', 'My choice', 1, 'dark', 'disabled'))
        self.assertEqual(self.auth()[1].status_code, 403)

    def card(self, page):
        cards = re.findall(r'<article class="user-card".*?</article>', page.text, re.S)
        return next(card for card in cards if f'data-save-key="user-{UID}"' in card)

    def managers(self, *, automatic=True):
        self.enterContext(patch.dict(keep.os.environ,
            RADARR_URL='http://radarr.test', RADARR_API_KEY='sample',
            SONARR_URL='http://sonarr.test', SONARR_API_KEY='sample'))
        self.t.responses['/Library/VirtualFolders'] = [
            dict(ItemId=MOVIES, CollectionType='movies', Locations=['/media/movies']),
            dict(ItemId=SHOWS, CollectionType='tvshows', Locations=['/media/shows'])]
        self.sql("""INSERT INTO media_libraries(library_key,service,external_id,name,path)
                    VALUES ('radarr:1','radarr','1','Movies','/media/movies'),
                           ('sonarr:2','sonarr','2','Shows','/media/shows')""")
        if not automatic:
            with closing(keep.attribution_db()) as db, db:
                keep.plex_user_defaults.save_settings(db, True, False)
        self.worker()

    def member_form(self, **changes):
        page = self.owner.get('/settings/users')
        card = self.card(page)
        return dict(action='save', uid=UID, csrf_token=self.t.field(page, 'csrf_token'),
                    editor_version=re.search(r'name="editor_version" value="([^"]+)"', card)[1], **changes)

    def test_manager_settings_are_independent_of_jellyfin_browsing(self):
        self.member['Policy']['EnableAllFolders'] = True
        self.managers(automatic=False)
        card = self.card(self.owner.get('/settings/users'))
        for text in ('Manage Library access', 'Delete any title', '<small>Radarr</small>', '<small>Sonarr</small>'):
            self.assertIn(text, card)
        self.assertNotIn('Follow Jellyfin library access', card)
        self.assertNotIn('Library visibility', card)
        form = self.member_form(can_delete_media='1', library_key='radarr:1', display_name='Avery M')
        self.assertEqual(self.submit(form).status_code, 302)
        self.assertEqual(self.submit(form).status_code, 400)
        self.assertEqual(self.profile()['can_delete_media'], 1)
        self.assertEqual(self.profile()['can_delete_any'], 0)
        self.assertIsNone(self.profile()['local_sections'])
        self.assertEqual(set(users.view(self.profile(), self.read(), OWNER)['effective']), {MOVIES, SHOWS})
        card = self.card(self.owner.get('/settings/users'))
        self.assertRegex(card, r'value="radarr:1"[^>]*checked')
        self.assertNotRegex(card, r'value="sonarr:2"[^>]*checked')
        self.assertEqual(self.submit(self.member_form(can_delete_media='1', can_delete_any='1',
                                                     library_key='sonarr:2')).status_code, 302)
        self.assertEqual(self.profile()['can_delete_any'], 1)
        self.assertEqual(self.submit(self.member_form()).status_code, 302)
        self.assertEqual(self.profile()['can_delete_any'], 0)
        self.assertEqual(self.profile()['can_delete_media'], 0)
        self.assertTrue(users.view(self.profile(), self.read(), OWNER)['follow'])

    def test_automatic_manager_access_respects_verified_shares_and_manual_opt_out(self):
        self.managers()
        card = self.card(self.owner.get('/settings/users'))
        self.assertIn('Follow Jellyfin library access', card)
        self.assertRegex(card, r'name="can_delete_media"[^>]*checked[^>]*disabled')
        self.assertRegex(card, r'value="radarr:1"[^>]*checked[^>]*disabled')
        self.assertNotIn('sonarr:2', card)
        change = self.member_form(follow_jellyfin_libraries='1', display_name='Avery M')
        self.assertEqual(self.submit(dict(change, can_delete_any='1')).status_code, 400)
        self.assertEqual(self.submit(change).status_code, 302)
        self.assertEqual(self.modes(UID)['library'], 'auto')
        self.assertEqual(self.profile()['can_delete_media'], 0)
        self.assertIsNone(self.profile()['local_sections'])
        self.assertEqual(self.submit(self.member_form(can_delete_media='1', library_key='sonarr:2')).status_code, 400)
        previous = self.member_form(can_delete_media='1', library_key='radarr:1')
        self.member['Policy']['EnabledFolders'] = [SHOWS]
        self.assertEqual(self.submit(previous).status_code, 400)
        card = self.card(self.owner.get('/settings/users'))
        self.assertNotIn('radarr:1', card)
        self.assertRegex(card, r'value="sonarr:2"[^>]*checked')
        self.assertEqual(self.submit(self.member_form()).status_code, 302)
        self.worker()
        self.assertEqual(self.modes(UID)['library'], 'manual')
        self.assertNotIn('Follow Jellyfin library access', self.card(self.owner.get('/settings/users')))
        self.assertEqual(users.view(self.profile(), self.read(), OWNER)['effective'], [SHOWS])

    def test_an_unavailable_root_survives_unrelated_edits_without_expanding_access(self):
        self.member['Policy']['EnableAllFolders'] = True
        self.managers(automatic=False)
        both = ['radarr:1', 'sonarr:2']
        form = self.member_form(can_delete_media='1', library_key=both)
        self.assertEqual(self.submit(form).status_code, 302)
        folders = self.t.responses['/Library/VirtualFolders']
        folders.append(dict(ItemId='4'*32, CollectionType='movies', Locations=['/media/movies/shared']))
        card = self.card(self.owner.get('/settings/users'))
        self.assertNotIn('radarr:1', card)
        self.assertIn('sonarr:2', card)
        form = self.member_form(display_name='Al', can_delete_media='1', library_key='sonarr:2')
        self.assertEqual(self.submit(form).status_code, 302)
        with closing(keep.attribution_db()) as db:
            grants = {r[0] for r in db.execute('SELECT library_key FROM user_library_permissions WHERE user_id=?', (UID,))}
        self.assertEqual(grants, set(both))
        # Permission to delete other people's titles must never carry over to a hidden root.
        form = self.member_form(can_delete_media='1', can_delete_any='1', library_key='sonarr:2')
        self.assertEqual(self.submit(form).status_code, 400)
        self.assertFalse(self.profile()['can_delete_any'])
        folders.pop()
        self.assertRegex(self.card(self.owner.get('/settings/users')), r'value="radarr:1"[^>]*checked')
        folders.append(dict(ItemId='4'*32, CollectionType='movies', Locations=['/media/movies/shared']))
        self.assertEqual(self.submit(self.member_form()).status_code, 302)
        self.assertFalse(self.profile()['can_delete_media'])
        with closing(keep.attribution_db()) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM user_library_permissions WHERE user_id=?', (UID,)).fetchone())

    def test_unknown_manager_mapping_never_widens_or_erases_permissions(self):
        self.managers(automatic=False)
        self.assertEqual(self.submit(self.member_form(can_delete_media='1', library_key='radarr:1')).status_code, 302)
        before = self.member_form(display_name='Outdated')
        folders = self.t.responses['/Library/VirtualFolders']
        for unavailable in (requests.Timeout(), [], folders + [dict(ItemId='4'*32, CollectionType='movies',
                                                                     Locations=['/media/movies/shared'])]):
            self.t.responses['/Library/VirtualFolders'] = unavailable
            self.assertEqual(self.submit(before).status_code, 400)
            page = self.owner.get('/settings/users')
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('radarr:1', self.card(page))
            self.assertEqual(self.submit(self.member_form(library_key='radarr:1', can_delete_media='1')).status_code, 400)
            self.assertEqual(self.submit(self.member_form(display_name='New')).status_code, 302)
            self.assertEqual(self.profile()['can_delete_media'], 1)
            self.assertTrue(self.read()['fresh'])
        self.t.responses['/Library/VirtualFolders'] = folders
        self.assertRegex(self.card(self.owner.get('/settings/users')), r'value="radarr:1"[^>]*checked')
        self.assertEqual(self.profile()['display_name'], 'New')
        self.assertIsNone(self.profile()['local_sections'])

    def test_shared_admin_controls_and_keep_duration(self):
        page = self.owner.get('/settings/users')
        self.assertNotIn('Access checked every 10 minutes.', page.text)
        self.assertNotIn('Sync unavailable.', page.text)
        for control in ('class="app-header"', 'class="admin-toolbar" data-users', 'class="user-card"',
                        'href="/settings/connections"', 'href="/settings/about"',
                        'data-user-toggle', 'data-save-key="user-' + UID + '"', 'id="local-draft"',
                        'id="unsaved-dialog"'):
            self.assertIn(control, page.text)
        self.assertNotIn('data-follow-jellyfin', page.text)
        self.assertNotIn('data-jellyfin-libraries', page.text)
        self.assertNotIn('Manage Library access', page.text)
        member = self.card(page)
        self.assertNotIn('Library visibility', member)
        self.assertNotIn('Follow Jellyfin', member)
        self.assertLess(member.index('Jellyfin username:'), member.index('Last sign-in:'))
        self.assertLess(member.index('Last sign-in:'), member.index('Jellyfin access checked:'))
        self.assertRegex(member, r'Jellyfin access checked: <time [^>]*data-local-time="relative"')
        general = self.owner.get('/settings/general')
        self.assertIn('data-save-key="general-settings"', general.text)
        self.assertNotIn('data-save-key="jellyfin-user-defaults"', general.text)
        self.assertNotIn('Automatically enable email notifications', general.text)
        self.assertNotIn('name="email_enabled"', general.text)
        self.assertNotIn('name="library_enabled"', general.text)
        self.assertNotIn('Plex', general.text)
        self.assertNotIn('Follow Jellyfin library access', general.text)
        self.assertNotIn('Allow indefinite Keeps', general.text)
        self.assertNotIn('name="follow"', general.text)
        self.assertNotIn('name="indefinite"', general.text)
        self.assertIn('name="watch_release"', general.text)
        data = dict(csrf_token=self.t.field(general, 'csrf_token'), keep_duration_days='45')
        self.assertEqual(self.owner.post('/settings/general', data=data).status_code, 302)
        self.assertEqual(keep.temporary_keep_days(), 45)
        data['keep_duration_days'] = '366'
        self.assertEqual(self.owner.post('/settings/general', data=data).status_code, 400)
        self.assertEqual(keep.temporary_keep_days(), 45)

    def test_owner_can_change_watch_release_with_or_without_optional_services(self):
        def read_since():
            with closing(keep.attribution_db()) as db:
                return db.execute("SELECT watch_release_since FROM general_settings WHERE id=1").fetchone()[0]

        page = self.owner.get('/settings/general')
        self.assertIn('Automatically release temporary Keeps after watching', page.text)
        self.assertNotRegex(page.text, r'name="watch_release"[^>]* checked')
        self.assertIsNone(read_since())
        fields = dict(keep_duration_days='24', watch_release='1')
        post = lambda: self.owner.post('/settings/general', data=fields)
        self.assertEqual(post().status_code, 403)
        fields['csrf_token'] = self.t.field(page, 'csrf_token')
        guest, _ = self.auth()
        self.assertEqual(guest.post('/settings/general', data=fields).status_code, 403)
        self.assertIsNone(read_since())
        self.assertEqual(post().status_code, 302)
        first = read_since()
        self.assertTrue(first)
        self.assertRegex(self.owner.get('/settings/general').text, r'name="watch_release"[^>]* checked')
        with patch.dict(keep.os.environ, RADARR_URL='http://offline.test', RADARR_API_KEY='example'):
            fields['keep_duration_days'] = '45'
            self.assertEqual(post().status_code, 302)
            self.assertEqual(keep.temporary_keep_days(), 45)
            self.assertEqual(self.owner.post('/settings/general', data=self.form('defaults')).status_code, 302)
            self.assertEqual(read_since(), first)
        fields['keep_duration_days'] = '30'
        for value in ('true', '0', ['1','1']):
            fields['watch_release'] = value
            self.assertEqual(post().status_code, 400)
            self.assertEqual(read_since(), first)
            self.assertEqual(keep.temporary_keep_days(), 45)
        del fields['watch_release']
        self.assertEqual(post().status_code, 302)
        self.assertIsNone(read_since())
        fields['watch_release'] = '1'
        self.assertEqual(post().status_code, 302)
        self.assertGreater(read_since(), first)

    def access(self, guest):
        with guest:
            self.assertEqual(guest.get('/').status_code, 200)
            return keep.g.jellyfin_account

    def test_owner_and_member_use_keep_browse_routes_without_crossing_providers(self):
        member, _ = self.auth()
        with patch.object(keep, 'browse_lists', side_effect=AssertionError):
            for client in (self.owner, member):
                for path in ('/settings/users', '/settings/general', '/', '/kept'):
                    if client == member and path.startswith('/settings'):
                        continue
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn('id="leaving-total"', response.text)
                    self.assertIn('id="kept-total"', response.text)
                    self.assertEqual('>Admin</a>' in response.text, client == self.owner)
                    self.assertIn('id="whats-new-dialog"', response.text)
                    self.assertIn('id="preferences-open"', response.text)
                    self.assertIn('href="/help"', response.text)
                    for text in ('Connected services', 'Your Keep account', 'Manage users'):
                        self.assertNotIn(text, response.text)
                    if path in ('/', '/kept'):
                        self.assertIn(f'class="view-tab active" href="{path}"', response.text)
                        self.assertIn('class="library-ui"', response.text)
                self.assertEqual(client.get('/setup').location, '/')
        self.assertEqual(keep.app.test_client().get('/kept').location, '/login')

    def test_leaving_details_name_the_selected_media_server(self):
        with keep.app.test_request_context('/'):
            for jellyfin, server in ((False, 'Plex'), (True, 'Jellyfin')):
                keep.g.jellyfin_setup = jellyfin
                markup = keep.render_template('title_details_status.html', details={},
                                              title_status=dict(state='leaving', days=4))
                self.assertIn(f'from {server}.', markup)
                self.assertNotIn('Watching alone', markup)

    def test_guest_and_second_admin_never_get_owner_permissions(self):
        for quick in (True, False):
            self.member['Policy']['IsAdministrator'] = quick
            guest, response = self.auth(quick)
            self.assertEqual(response.location, '/')
            home = guest.get('/')
            self.assertEqual(self.access(guest)['effective'], [MOVIES])
            for private in ('Shows', 'Morgan', 'Manage users', 'Maintainerr', setup.TOKEN, setup.SECRET):
                self.assertNotIn(private, home.text)
            self.assertEqual(self.t.store.jellyfin_connection(), self.saved)
            for route in ('/settings', '/settings/general', '/settings/users', '/library', '/api/media'):
                self.assertEqual(guest.get(route).status_code, 403)
            self.assertEqual(guest.post(ACTION, data={'action': 'sync'}).status_code, 403)
            self.assertEqual(self.t.store.owner(), OWNER)

    def test_changed_policy_and_removed_user_revoke_access(self):
        guest, _ = self.auth()
        self.assertTrue(self.access(guest)['follow'])
        self.assertEqual(self.access(guest)['effective'], [MOVIES])
        self.member['Policy']['EnabledFolders'] = [MOVIES, SHOWS]
        self.worker()
        self.assertCountEqual(self.access(guest)['effective'], [MOVIES, SHOWS])
        self.member['Policy']['EnabledFolders'] = [SHOWS]
        self.worker()
        self.assertEqual(self.access(guest)['effective'], [SHOWS])
        self.people.pop()
        self.worker()
        self.assertEqual(self.profile()['session_version'], 1)
        self.people.append(self.member)
        self.worker()
        self.assertEqual(guest.get('/').location, '/login')
        self.member['Policy']['IsDisabled'] = True
        self.assertEqual(self.auth()[1].status_code, 403)

    def test_member_sees_edits_immediately_and_failed_owner_check_pauses_access(self):
        self.member['Policy'].update(EnableAllFolders=True)
        guest, _ = self.auth()
        self.assertIn(SHOWS, self.access(guest)['effective'])
        form = self.form('save', can_keep_indefinitely='1')
        self.assertEqual(self.submit(form).status_code, 302)
        account = self.access(guest)
        self.assertEqual(set(account['effective']), {MOVIES, SHOWS})
        self.assertIsNone(self.profile()['local_sections'])
        self.assertTrue(account['indefinite'])
        self.t.me['Policy']['IsAdministrator'] = False
        self.assertEqual(self.owner.get('/').status_code, 403)
        self.assertFalse(self.read()['fresh'])
        self.assertNotIn(MOVIES, self.access(guest)['effective'])

    def test_restricted_malformed_and_conflicting_accounts_fail_closed(self):
        for change in (dict(MaxParentalRating=0), dict(BlockedTags=['grown-up']), dict(AllowedTags=['Kids']),
                       dict(BlockUnratedItems=['Movie']), dict(AccessSchedules=[dict(DayOfWeek='Monday')]),
                       dict(EnabledFolders=['bad']), dict(EnableAllFolders=1), dict(IsDisabled=None),
                       dict(BlockedMediaFolders=['bad']), dict(BlockedMediaFolders='bad')):
            self.member.update(person(**change))
            self.assertEqual(self.auth()[1].status_code, 403)
        self.member.update(person())
        self.assertEqual(self.auth(me=person(EnableAllFolders=True))[1].status_code, 403)
        self.assertEqual(self.auth(me=person(IsDisabled=True))[1].status_code, 403)

    def test_blocked_folders_take_precedence_for_members_and_the_owner(self):
        self.member['Policy'].update(EnableAllFolders=True, BlockedMediaFolders=[MOVIES])
        guest, response = self.auth()
        self.assertEqual(response.location, '/')
        self.assertNotIn(MOVIES, self.access(guest)['effective'])
        self.assertIn(SHOWS, self.access(guest)['effective'])
        self.member['Policy'].update(EnableAllFolders=False, EnabledFolders=[])
        self.worker()
        self.assertNotIn(MOVIES, self.access(guest)['effective'])
        self.assertIn(SHOWS, self.access(guest)['effective'])
        self.t.me['Policy'].update(BlockedMediaFolders=[SHOWS])
        self.worker()
        self.assertEqual(list(self.read()['libraries']), [MOVIES])
        self.assertIn('No libraries', guest.get('/').text)

    def test_directory_outage_staleness_and_identity_mismatch(self):
        guest, _ = self.auth()
        self.sql('UPDATE jellyfin_directory SET verified=?, attempted=?', time.time()-901, time.time()-901)
        self.assertNotIn(MOVIES, self.access(guest)['effective'])
        for response in (requests.Timeout(), [self.member], self.people + [self.member],
                         [self.t.me, dict(self.member, ServerId='8'*32)], [dict(self.t.me, Policy=None)], {}):
            self.t.responses['/Users'] = response
            self.worker()
            self.assertFalse(self.read()['fresh'])
            self.assertNotIn(MOVIES, self.access(guest)['effective'])
            offline = self.owner.get('/settings/users')
            self.assertEqual(offline.status_code, 503)
            self.assertIn('Sync unavailable.', offline.text)
            self.assertEqual(self.profile()['plex_username'], 'Avery')
        self.t.responses['/Users'] = self.people
        self.worker()
        self.assertIn(MOVIES, self.access(guest)['effective'])
        self.t.server['Id'] = '9' * 32
        self.worker()
        self.assertEqual(self.t.paths[-1], '/System/Info/Public')
        self.assertFalse(self.read()['fresh'])
        self.assertEqual(self.owner.get('/settings/users').status_code, 403)

    def modes(self, uid):
        with closing(keep.attribution_db()) as db:
            return keep.plex_user_defaults.user_modes(db, uid)

    def test_defaults_only_apply_once_and_admin_is_protected(self):
        self.worker()
        self.assertEqual(self.modes(OWNER), dict(email='unset', library='unset'))
        self.assertEqual(self.modes(UID), dict(email='unset', library='auto'))
        # Without a manager there is no defaults form to submit.
        self.assertEqual(self.owner.post('/settings/general', data=self.form('defaults')).status_code, 400)
        self.people.append(person('Sam', '4'*32, EnableAllFolders=True))
        self.assertEqual(self.submit(self.form('sync')).status_code, 302)
        self.assertEqual(self.modes(UID), dict(email='unset', library='auto'))
        new = self.profile('jellyfin:' + '4'*32)
        self.assertEqual(self.modes(new['plex_id']), dict(email='unset', library='auto'))
        self.assertIsNone(new['local_sections'])
        self.assertCountEqual(users.view(new, self.read(), OWNER)['effective'], [MOVIES, SHOWS])
        for field in ('can_keep_indefinitely', 'can_remove_any', 'can_delete_media', 'can_delete_any'):
            self.assertEqual(new[field], 0)
        self.assertEqual(self.submit(self.form('disable', OWNER)).status_code, 400)
        self.assertEqual(self.profile(OWNER)['status'], 'active')
        self.assertEqual(self.submit(dict(action='sync')).status_code, 403)
        form = self.form('disable')
        self.t.me['Policy']['IsAdministrator'] = False
        self.assertEqual(self.submit(form).status_code, 403)
        self.assertEqual(self.profile()['status'], 'active')

    def test_sign_in_enrolls_new_member_once_and_keeps_existing_email_boundary(self):
        queue = "INSERT INTO notification_queue(collection_id,media_id,kind,received_at) VALUES (1,'42','test',1)"
        self.sql(queue)
        self.member['Name'] = 'not-an-address@example.test'
        guest, _ = self.auth()
        self.assertTrue(self.access(guest))
        self.assertEqual(self.modes(UID), dict(email='unset', library='auto'))
        self.assertFalse(self.profile()['email'])
        self.assertEqual(self.profile()['email_watermark'], 1)
        self.sql(queue)
        self.people.append(person('Sam', '4'*32))
        self.worker()
        self.assertEqual(self.profile()['email_watermark'], 1)
        self.assertEqual(self.profile('jellyfin:' + '4'*32)['email_watermark'], 2)

    def test_manager_and_email_enrollment_are_independent_of_verified_visibility(self):
        for service in ('RADARR', 'SONARR'):
            with self.subTest(service=service), patch.dict(keep.os.environ, {
                    service + '_URL': 'http://offline.test', service + '_API_KEY': 'example'}):
                page = self.owner.get('/settings/general')
                self.assertEqual(page.status_code, 200)
                self.assertIn("within their Jellyfin libraries", page.text)
                self.assertIn('Automatically enable Manage Library', page.text)
                self.assertRegex(page.text, r'name="library_enabled"[^>]* checked')
                self.assertNotIn('name="email_enabled"', page.text)
        with patch.dict(keep.os.environ, RADARR_URL='http://offline.test', RADARR_API_KEY='example'):
            form = self.form('defaults', email_enabled='1')
            self.assertEqual(self.owner.post('/settings/general', data=form).status_code, 302)
            self.assertEqual(self.read()['defaults'], dict(email_enabled=True, library_enabled=False))
            self.assertEqual(self.owner.post('/settings/general', data=form).status_code, 400)
            self.people.append(person('Sam', '4'*32))
            self.worker()
            self.assertEqual(self.modes('jellyfin:' + '4'*32), dict(email='unset', library='unset'))
            self.assertEqual(self.owner.post('/settings/general', data=self.form('defaults')).status_code, 302)
            self.people.append(person('Taylor', '5'*32))
            self.worker()
            uid = 'jellyfin:' + '5'*32
            self.assertEqual(self.modes(uid), dict(email='unset', library='unset'))
            self.assertEqual(users.view(self.profile(uid), self.read(), OWNER)['effective'], [MOVIES])
            self.people[-1]['Policy']['EnabledFolders'] = [SHOWS]
            self.worker()
            self.assertEqual(users.view(self.profile(uid), self.read(), OWNER)['effective'], [SHOWS])
        # Without a manager, ignore forged values for the hidden setting.
        response = self.owner.post('/settings/general', data=self.form('defaults', email_enabled='1', library_enabled='1'))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.read()['defaults'], dict(email_enabled=True, library_enabled=False))

    def test_defaults_preserve_overrides_and_reject_invalid_or_outdated_forms(self):
        with patch.dict(keep.os.environ, RADARR_URL='http://offline.test', RADARR_API_KEY='example'):
            self.worker()
            for fields in ({'email_enabled': 'true'}, {'library_enabled': ['1','1']},
                           {'follow': '1'}, {'indefinite': '1'}, {'revision': 'old'}):
                with self.subTest(fields=fields):
                    form = self.form('defaults', **fields)
                    self.assertEqual(self.owner.post('/settings/general', data=form).status_code, 400)
            self.assertEqual(self.read()['defaults'], dict(email_enabled=True, library_enabled=True))
        with closing(keep.attribution_db()) as db, db:
            keep.plex_user_defaults.email_override(db, '', user_id=UID)
            keep.plex_user_defaults.manual_library_override(db, UID)
        self.assertEqual(self.submit(self.form('save', can_keep_indefinitely='1')).status_code, 302)
        self.people += [person('Disabled', '5'*32, IsDisabled=True), person('Restricted', '6'*32, MaxParentalRating=1)]
        self.worker()
        self.assertEqual(self.modes(UID), dict(email='manual', library='manual'))
        self.assertEqual(self.profile()['can_keep_indefinitely'], 1)
        self.assertIsNone(self.profile()['local_sections'])
        for uid in ('5'*32, '6'*32):
            self.assertEqual(self.modes('jellyfin:' + uid), dict(email='unset', library='unset'))
        self.assertFalse(keep.granted_library_keys({'id': UID}))

    def test_cannot_grant_more_than_current_verified_libraries(self):
        self.member['Policy']['EnableAllFolders'] = True
        self.t.me['Policy'].update(EnableAllFolders=False, EnabledFolders=[MOVIES])
        self.worker()
        self.assertEqual(list(self.read()['libraries']), [MOVIES])
        form = self.form('save', library_key=SHOWS, can_keep_indefinitely='1')
        self.assertEqual(self.submit(form).status_code, 400)
        self.assertEqual(self.profile()['can_keep_indefinitely'], 0)
        # An earlier private build could narrow browsing. Preserve that restriction.
        self.sql("UPDATE user_profiles SET local_sections=? WHERE plex_id=?", json.dumps([MOVIES]), UID)
        form = self.form('save', can_keep_indefinitely='1')
        self.assertEqual(self.submit(form).status_code, 302)
        self.assertEqual(self.submit(form).status_code, 400)
        self.assertEqual(json.loads(self.profile()['local_sections']), [MOVIES])
        self.assertEqual(self.profile()['can_keep_indefinitely'], 1)
        self.t.me['Policy']['EnableAllFolders'] = True
        guest, _ = self.auth()
        self.assertNotIn(SHOWS, self.access(guest)['effective'])
        form = self.form('save')
        self.member['Policy'].update(EnableAllFolders=False, EnabledFolders=[SHOWS])
        self.assertEqual(self.submit(form).status_code, 400)
        self.assertIn('No libraries', guest.get('/').text)
        self.assertEqual(self.submit(self.form('disable')).status_code, 302)
        self.assertEqual(guest.get('/').location, '/login')
        self.assertEqual(self.submit(self.form('enable')).status_code, 302)
        self.assertEqual(self.auth()[1].status_code, 302)

    def test_household_invite_reset_and_sign_in_without_email_service(self):
        form = self.form('invite', full_name='Alex', email='alex@example.test', library_key=SHOWS)
        private = self.submit(form)
        self.assertEqual(private.status_code, 200)
        path = re.search(r'(/auth/local/setup/[-\w]+)', private.text)[1]
        guest = keep.app.test_client()
        self.assertIn('Household sign-in', guest.get('/login').text)
        self.assertNotIn('Plex', guest.get('/auth/local/forgot').text)
        csrf = self.t.field(guest.get(path), 'csrf_token')
        password = 'fictional test password'
        self.assertEqual(guest.post(path, data=dict(csrf_token=csrf, password=password, confirm_password=password)).status_code, 200)
        self.assertEqual(guest.get(path).status_code, 400)
        self.assertIn(SHOWS, self.access(guest)['effective'])
        self.assertNotIn(MOVIES, self.access(guest)['effective'])
        faq = guest.get('/help')
        self.assertEqual(faq.status_code, 200)
        self.assertIn('Jellyfin', faq.text)
        for text in ('Plex', 'Tautulli', 'Quick Connect', 'Account recovery', 'Server moved?'):
            self.assertNotIn(text, faq.text)
        guest.get('/logout')
        login = dict(csrf_token=self.t.field(guest.get('/login'), 'csrf_token'), email=form['email'])
        self.assertEqual(guest.post('/auth/local', data=dict(login, password='bad')).status_code, 401)
        self.assertEqual(guest.post('/auth/local', data=dict(login, password=password)).location, '/')
        with closing(keep.attribution_db()) as db:
            uid = db.execute("SELECT plex_id FROM user_profiles WHERE auth_type='local'").fetchone()[0]
        reset = self.submit(self.form('reset', uid))
        reset_path = re.search(r'(/auth/local/setup/[-\w]+)', reset.text)[1]
        self.assertNotEqual(reset_path, path)
        self.submit(self.form('disable', uid))
        self.assertEqual(guest.get(reset_path).status_code, 400)
        self.assertEqual(guest.get('/').location, '/login')

    def test_configured_mail_and_offline_mail(self):
        with patch.object(keep, 'email_enabled', return_value=True), patch.object(keep, 'send_local_setup_email') as send:
            for name in ('Alex', 'Jo'):
                form = self.form('invite', full_name=name, email=name+'@example.test', library_key=SHOWS)
                if name == 'Jo':
                    send.side_effect = OSError('offline')
                result = self.submit(form, follow_redirects=True)
                self.assertEqual(result.status_code, 200)
                self.assertIn('Check email settings' if name == 'Jo' else 'Email sent', result.text)
            self.assertEqual(send.call_count, 2)

    def test_concurrent_credential_rotation_discards_outdated_response(self):
        original = self.t.respond
        def rotate(method, url, **kwargs):
            if url == setup.BASE + '/Users':
                updated = dict(self.saved, device='new-device')
                self.sql("UPDATE installation_metadata SET value=? WHERE name='jellyfin_connection'", json.dumps(updated))
            return original(method, url, **kwargs)
        with patch.object(requests.Session, 'request', side_effect=rotate):
            self.worker()
        self.assertIsNone(self.profile())
        self.assertFalse(self.read()['fresh'])
