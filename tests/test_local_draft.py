"""User card creation, requester matching and ordering."""
from contextlib import closing
import json
import time
import unittest
from unittest.mock import patch

import test_keep
import test_seerr

keep = test_keep.keep


class LocalDraftTests(unittest.TestCase):
    def setUp(self):
        token = keep._settings_snapshot.set(None)
        self.addCleanup(keep._settings_snapshot.reset, token)
        test_keep.KeepTests.setUp(self)
        config = patch.dict('os.environ', RADARR_URL='http://radarr', RADARR_API_KEY='test',
                            SEERR_URL='http://seerr', SEERR_API_KEY='test')
        config.start()
        self.addCleanup(config.stop)
        test_keep.seed_local_sections()
        keep.seerr_store()
        scope = keep.seerr.namespace(keep.connection_value)
        with closing(keep.attribution_db()) as db, db:
            db.execute("DELETE FROM seerr_links")
            db.execute("UPDATE user_profiles SET full_name='Zoe Owner'")
            db.execute("INSERT INTO user_profiles(plex_id,full_name) VALUES ('8','Alice Guest'), ('9','Ted Guest')")
            db.execute("INSERT INTO media_libraries(library_key,service,external_id,name,path) VALUES ('radarr:1','radarr',1,'Movies','/movies')")
            db.execute("INSERT OR REPLACE INTO seerr_cache VALUES (?,?,?,0)",
                       (scope, json.dumps(test_seerr.snapshot()), time.time()))
        self.fields = dict(email='new@example.org', full_name='Bob Guest', display_name='Bob',
                           seerr_id='11', seerr_scope=scope, library_key=keep.section_key('1'),
                           can_keep_indefinitely='1', can_remove_any='1', can_delete_media='1',
                           csrf_token='test-csrf')
        invite = patch.object(keep, 'issue_local_setup')
        self.invite = invite.start()
        self.addCleanup(invite.stop)
        self.addCleanup(self.clear_cache, scope)

    def clear_cache(self, scope):
        with closing(keep.attribution_db()) as db, db:
            db.execute('DELETE FROM seerr_cache WHERE scope=?', (scope,))
            db.execute('DELETE FROM seerr_links WHERE scope=?', (scope,))

    def create(self, **changes):
        return self.client.post('/settings/users/local', data={**self.fields, **changes})

    def test_invite_after_all_changes_and_owner_pinned(self):
        def verify(uid):
            with closing(keep.attribution_db()) as db:
                row = db.execute("SELECT * FROM user_profiles WHERE plex_id=?", (uid,)).fetchone()
                self.assertEqual([row[k] for k in ('can_keep_indefinitely','can_remove_any','can_delete_media','can_delete_any')], [1,1,1,0])
                self.assertEqual(db.execute("SELECT local_sections FROM user_profiles WHERE plex_id=?", (uid,)).fetchone()[0], json.dumps([keep.section_key('1')]))
                self.assertEqual(db.execute("SELECT seerr_id FROM seerr_links WHERE keep_id=?", (uid,)).fetchone()[0], 11)
        self.invite.side_effect = verify
        self.assertEqual(self.create().status_code, 302)
        uid = self.invite.call_args.args[0]
        page = self.client.get('/settings/users').get_data(as_text=True)
        positions = [page.index(f'id="user-editor-{key}"') for key in ('7','8',uid,'9')]
        self.assertEqual(positions, sorted(positions))
        self.assertIn(f'id="user-editor-{uid}" data-reopen', page)
        self.assertIn('value="11" selected', page)
        self.assertNotIn('value="10" selected', page)

    def test_conflict_rolls_back_and_retains_draft(self):
        for changes in (dict(seerr_id='10'), dict(seerr_scope='changed'), dict(seerr_id='999')):
            response = self.create(**changes)
            self.assertEqual(response.status_code, 409)
            self.assertIn(b'value="Bob Guest"', response.data)
            self.assertNotIn(b'id="local-draft" hidden', response.data)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM user_profiles WHERE auth_type='local'").fetchone()[0], 0)
            self.assertFalse(db.execute("SELECT * FROM user_library_permissions").fetchall())
        self.invite.assert_not_called()

    def test_duplicate_link_rejected_and_unlink_preserves_grants(self):
        self.assertEqual(self.create().status_code, 302)
        uid = self.invite.call_args.args[0]
        self.assertEqual(self.create(email='second@example.org').status_code, 409)
        path = '/settings/users/' + uid
        data = dict(self.fields, seerr_id='', previous_link='11')
        self.assertEqual(self.client.post(path, data=data).status_code, 400)
        data['can_delete_media'] = ''
        self.assertEqual(self.client.post(path, data=data).status_code, 302)
        self.assertEqual(self.client.post(path, data=data).status_code, 409)
        with closing(keep.attribution_db()) as db:
            self.assertIsNone(db.execute("SELECT * FROM seerr_links").fetchone())
            self.assertEqual(db.execute('SELECT can_delete_any FROM user_profiles WHERE plex_id=?', (uid,)).fetchone()[0], 0)

    def test_initial_subscription_is_limited_to_selected_libraries(self):
        with patch.object(keep.plex_user_defaults, 'mappings', return_value={'radarr:1': ['1']}), \
                patch.object(keep.plex_defaults_email, 'collection_mappings',
                             return_value={1: ['1'], 3: ['2'], 5: ['1', '2']}):
            self.assertEqual(self.create(add_recipient='1').status_code, 302)
        with closing(keep.attribution_db()) as db:
            topics = db.execute("SELECT collection_id FROM recipient_subscriptions WHERE email=? AND enabled=1",
                                (self.fields['email'],)).fetchall()
            self.assertEqual([row[0] for row in topics], [1])

    def test_stale_snapshot_preserves_saved_link_on_unrelated_edit(self):
        self.assertEqual(self.create().status_code, 302)
        uid = self.invite.call_args.args[0]
        with closing(keep.attribution_db()) as db, db:
            db.execute('UPDATE seerr_cache SET updated=0 WHERE scope=?', (self.fields['seerr_scope'],))
        page = self.client.get('/settings/users')
        self.assertIn(b'Unavailable account #11', page.data)
        data = dict(self.fields, previous_link='11', display_name='Bob G')
        self.assertEqual(self.client.post('/settings/users/' + uid, data=data).status_code, 302)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(db.execute('SELECT seerr_id FROM seerr_links WHERE keep_id=?', (uid,)).fetchone()[0], 11)

    def test_only_available_accounts_and_current_link_appear(self):
        self.assertEqual(self.create().status_code, 302)
        uid = self.invite.call_args.args[0]
        self.assertEqual(self.create(email='second@example.org', seerr_id='',can_delete_media='').status_code, 302)
        page = self.client.get('/settings/users').get_data(as_text=True)
        choices = [part.split('</select>', 1)[0] for part in page.split('<select name="seerr_id"')[1:]]
        self.assertEqual(len(choices), 3)
        self.assertFalse(any('value="10"' in options for options in choices))
        self.assertEqual(sum('value="11"' in options for options in choices), 1)
        self.assertIn('value="11" selected', page.split(f'id="user-editor-{uid}"')[1].split('</select>')[0])
        conflict = self.create(email='third@example.org')
        self.assertEqual(conflict.status_code, 409)
        draft = conflict.get_data(as_text=True).split('<select name="seerr_id"')[1].split('</select>')[0]
        self.assertNotIn('value="11"', draft)
        self.assertIn('Not linked', draft)
        self.assertEqual(self.client.post('/settings/users/' + uid, data=dict(
            self.fields, previous_link='11', seerr_id='', can_delete_media='')).status_code, 302)
        page = self.client.get('/settings/users').get_data(as_text=True)
        self.assertIn('value="11"', page.split('<select name="seerr_id"')[1].split('</select>')[0])

    def test_library_required_with_or_without_seerr_or_management(self):
        for seerr_id in ('', '11'):
            for manage in ('', '1'):
                with self.subTest(seerr=seerr_id, manage=manage):
                    fields = dict(self.fields, seerr_id=seerr_id, can_delete_media=manage)
                    fields.pop('library_key')
                    result = self.client.post('/settings/users/local', data=fields)
                    self.assertEqual(result.status_code, 400)
                    self.assertIn(keep.LIBRARY_REQUIRED.encode(), result.data)
                    self.assertIn(b'value="Bob Guest"', result.data)
        self.invite.assert_not_called()

    def test_edit_cannot_remove_last_library_or_change_link_on_failure(self):
        self.assertEqual(self.create(can_delete_media='').status_code, 302)
        uid = self.invite.call_args.args[0]
        for seerr_id in ('', '11'):
            for manage in ('', '1'):
                fields = dict(self.fields, previous_link='11', seerr_id=seerr_id, can_delete_media=manage)
                fields.pop('library_key')
                result = self.client.post('/settings/users/' + uid, data=fields)
                self.assertEqual(result.status_code, 400)
                self.assertIn(keep.LIBRARY_REQUIRED.encode(), result.data)
        with closing(keep.attribution_db()) as db:
            self.assertEqual(db.execute('SELECT can_delete_media FROM user_profiles WHERE plex_id=?', (uid,)).fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT local_sections FROM user_profiles WHERE plex_id=?', (uid,)).fetchone()[0], json.dumps([keep.section_key('1')]))
            self.assertEqual(db.execute('SELECT seerr_id FROM seerr_links WHERE keep_id=?', (uid,)).fetchone()[0], 11)
