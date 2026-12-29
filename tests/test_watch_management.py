"""Personal Library filtering and opt-in early expiration, using offline service fixtures."""
import os
from threading import Barrier
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import requests

import plex_watch_history as plex
import test_keep
from test_keep import keep
from test_leaving_forecast import rule


class WatchTests(unittest.TestCase):
    def setUp(self):
        test_keep.KeepTests.setUp(self)
        settings = patch.dict(os.environ, PLEX_ADMIN_TOKEN='private', MAINTAINERR_URL='http://maintainerr',
                              TAUTULLI_URL='', TAUTULLI_API_KEY='', EMAIL_ENABLED='false')
        settings.start()
        self.addCleanup(settings.stop)
        self.addCleanup(self.sql, 'UPDATE general_settings SET watch_release_since=NULL')
        self.sql('UPDATE general_settings SET watch_release_since=NULL')

    def sql(self, query, *params):
        with closing(keep.attribution_db()) as db, db:
            return [tuple(row) for row in db.execute(query, params)]

    def mock(self, target, **kwargs):
        p = patch(target, **kwargs)
        self.addCleanup(p.stop)
        return p.start()


class PersonalWatchTests(WatchTests):
    def test_private_credential_per_user_with_no_cross_viewer_fallback(self):
        rows = {'radarr:2': ('movie', '200', '', ['1']), 'radarr:3': ('movie', '301', '', ['2'])}
        config = dict(keep._plex_sync_connection(), viewer='7')
        self.mock('service_discovery.read_service', return_value=b'<MediaContainer machineIdentifier="test"/>')
        owner = self.mock('app.get_plex_user', return_value={'id': '7'})
        share = self.mock('plex_library_access.viewer_credential', return_value='shared')
        self.mock('plex_watch_history._get_json', return_value={'MediaContainer': {
            'size': 1, 'Directory': [{'key': 1, 'type': 'movie'}]}})

        def titles(settings, path, params, deadline):
            self.assertEqual(path, '/library/sections/1/all')
            watched = settings('PLEX_ADMIN_TOKEN') == 'private'
            return [{'type': 'movie', 'ratingKey': 2, 'Guid': [{'id': 'tmdb://200'}], 'viewCount': int(watched)},
                    {'type': 'movie', 'ratingKey': 3, 'Guid': [{'id': 'tmdb://301'}], 'viewCount': 0}]

        pages = self.mock('plex_watch_history._pages', side_effect=titles)
        self.assertEqual(keep.personal_filter(rows, config), {'radarr:2': False})
        self.assertEqual(keep.personal_filter(rows, dict(config, viewer='9')), {'radarr:2': True})
        share.return_value = 'private'
        owner.return_value = {'id': '8'}
        for viewer in ('7', '9'):
            with self.assertRaises(ValueError):
                keep.personal_filter(rows, dict(config, viewer=viewer))
        self.assertEqual(pages.call_count, 2)

    def test_batched_omitted_counts_shows_and_missing_evidence(self):
        self.mock('plex_watch_history._get_json', return_value={'MediaContainer': {
            'size': 2, 'Directory': [{'key': 1, 'type': 'movie'}, {'key': 2, 'type': 'show'}]}})
        movie = dict(type='movie', ratingKey=2, Guid=[{'id': 'tmdb://2'}])
        show = dict(type='show', ratingKey=3, Guid=[{'id': 'tvdb://3'}], leafCount=7)
        rows = {str(k): ('movie' if k < 3 else 'show', str(k), '', None) for k in range(1, 6)}
        started = Barrier(2, timeout=3)
        def section(settings, path, params, deadline):
            if not params.get('unwatched'):
                started.wait()
            if path == '/library/sections/1/all':
                return [movie]
            return [show, dict(show, ratingKey=4, Guid=[{'id': 'tvdb://4'}], viewedLeafCount=1),
                    dict(show, ratingKey=5, Guid=[{'id': 'tvdb://5'}], viewedLeafCount=0)]

        pages = self.mock('plex_watch_history._pages', side_effect=section)
        self.assertEqual(plex.personal_unwatched(keep.connection_value, rows, time.monotonic()+2),
                         {'2': True, '4': False, '5': True})
        self.assertEqual(pages.call_count, 3)
        self.assertEqual([call.args[1] for call in pages.call_args_list if call.args[2].get('unwatched')],
                         ['/library/sections/1/all'])

    def test_personal_cross_section_duplicates_and_permissions(self):
        self.mock('plex_watch_history._get_json', return_value={'MediaContainer': {
            'size': 2, 'Directory': [{'key': 1, 'type': 'movie'}, {'key': 2, 'type': 'movie'}]}})
        rows = {'all': ('movie', '7', '', None), 'first': ('movie', '7', '', ['1'])}
        def section(settings, path, params, deadline):
            first = path == '/library/sections/1/all'
            return [dict(type='movie', ratingKey=1 if first or duplicate else 2,
                         Guid=[{'id': 'tmdb://7'}], viewCount=0 if first else 1)]

        self.mock('plex_watch_history._pages', side_effect=section)
        duplicate = False
        self.assertEqual(plex.personal_unwatched(keep.connection_value, rows, time.monotonic()+2),
                         {'all': False, 'first': True})
        duplicate = True
        with self.assertRaises(ValueError):
            plex.personal_unwatched(keep.connection_value, rows, time.monotonic()+2)

    def test_watch_filters_agree_on_show_identity_and_report_partial_only_when_needed(self):
        # Plex can return a TMDB ID alone even for a fully matched Sonarr show.
        items = {'sonarr:1': dict(id=1, tvdbId=45, tmdbId=55)}
        show = dict(type='show', ratingKey=12, Guid=[{'id': 'tmdb://55'}],
                    leafCount=115, viewedLeafCount=0)
        jobs = {}

        def build(*, filter_items):
            filter_items.update(items)
            return []

        self.mock('app._filter_jobs', new=jobs)
        self.mock('app.build_library_sections', side_effect=build)
        self.mock('app.granted_library_keys', return_value={'shows'})
        self.mock('service_discovery.read_service', return_value=b'<MediaContainer machineIdentifier="test"/>')
        self.mock('app.get_plex_user', return_value={'id': '7'})
        self.mock('plex_watch_history._get_json', return_value={'MediaContainer': {
            'size': 1, 'Directory': [{'key': 2, 'type': 'show'}]}})
        pages = self.mock('plex_watch_history._pages', return_value=[show])
        self.mock('plex_watch_history.history', return_value={})

        def check(field, expected):
            jobs.clear()
            pages.reset_mock()
            url = '/api/library/filters/' + field
            self.assertEqual(self.client.get(url).json['state'], 'pending')
            next(iter(jobs.values()))[1].result(timeout=3)
            self.assertEqual(self.client.get(url).json, {
                'state': 'ready' if len(expected) == len(items) else 'partial', 'values': expected})
            pages.assert_called_once()  # No additional per-title requests.

        for field in ('unseen', 'personal'):
            with self.subTest(field=field):
                show.update(Guid=[{'id': 'tmdb://55'}], viewedLeafCount=0)
                check(field, {'sonarr:1': True})
                # A watched copy must win even when both copies lack TVDB.
                pages.return_value.append(dict(show, ratingKey=13, viewedLeafCount=1))
                check(field, {'sonarr:1': False})
                pages.return_value.pop()
                show['viewedLeafCount'] = 1
                check(field, {'sonarr:1': False})
                show['Guid'].append({'id': 'tvdb://88'})
                check(field, {})  # Never override a conflicting TVDB identity.
                show['Guid'].pop()
                items['sonarr:2'] = dict(id=2, tvdbId=46, tmdbId=55)
                check(field, {})  # Two distinct shows claim the same TMDB ID.
                del items['sonarr:2']

    def test_personal_tmdb_match_requires_access_and_explicit_episode_state(self):
        self.mock('plex_watch_history._get_json', return_value={'MediaContainer': {
            'size': 2, 'Directory': [{'key': 1, 'type': 'show'}, {'key': 2, 'type': 'show'}]}})
        rows = {'allowed': ('show', '45', '55', ['2']), 'other': ('show', '45', '55', ['1'])}
        show = dict(type='show', ratingKey=12, Guid=[{'id': 'tmdb://55'}], leafCount=5)

        def titles(settings, path, params, deadline):
            return [show] if path == '/library/sections/2/all' else []

        self.mock('plex_watch_history._pages', side_effect=titles)

        def flags():
            return plex.personal_unwatched(keep.connection_value, rows, time.monotonic()+2)

        self.assertEqual(flags(), {})
        show.update(viewedLeafCount=0)
        self.assertEqual(flags(), {'allowed': True})
        show['Guid'].append({'id': 'tmdb://56'})
        self.assertEqual(flags(), {})

    def test_library_only_on_demand_and_offline(self):
        items = {'radarr:7': {'id': 7, 'tmdbId': 8, 'sizeOnDisk': 99}}

        def build(*, filter_items=None):
            if filter_items is not None:
                filter_items.update(items)
            return []

        jobs = {}
        self.mock('app._filter_jobs', new=jobs)
        inventory = self.mock('app.build_library_sections', side_effect=build)
        grants = self.mock('app.granted_library_keys', return_value={'movies'})
        personal = self.mock('app.personal_filter', side_effect=requests.Timeout)
        empty = {cid: [] for cid in keep.get_collections()}
        self.mock('app.browse_lists', return_value=(empty, empty))
        for page in ('/', '/kept', '/library'):
            response = self.client.get(page)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b'Not watched by me' in response.data, page == '/library')
        personal.assert_not_called()
        inventory.reset_mock()
        url = '/api/library/filters/personal'
        self.assertEqual(self.client.get(url).json['state'], 'pending')
        next(iter(jobs.values()))[1].exception(timeout=3)
        response = self.client.get(url)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(response.json, {'state': 'unavailable', 'values': {}})
        inventory.assert_called_once()
        grants.return_value = set()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_local_identity_hidden(self):
        with keep.app.test_request_context('/library'):
            keep.session['plex_user'] = {'id': '7'}
            keep.g.keep_account_type = 'local'
            self.assertIsNone(keep.personal_viewer())


class ReleaseTests(WatchTests):
    def setUp(self):
        super().setUp()
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.start = self.now - timedelta(days=2)
        self.play = self.now - timedelta(hours=2)
        self.sql("INSERT INTO keep_attribution VALUES ('1','42','7','Alex',?)", keep.db_timestamp(self.start))
        self.sql("INSERT INTO keep_schedules VALUES ('1','42',?,NULL,?)",
                 keep.db_timestamp(self.now + timedelta(days=12)), keep.db_timestamp(self.start))
        self.enable()
        self.group = dict(id=12, collectionId=1, libraryId='1', isActive=True, useRules=True,
                          dataType='movie', rules=[rule([0, 5], 2, 0, 0, None, 1)],
                          collection={'tautulliWatchedPercentOverride': None})
        self.exclusion = dict(id=91, mediaServerId='42', ruleGroupId=12, type='movie', parent='42')
        self.item = dict(type='movie', ratingKey='42', librarySectionID=1, title='Sample')
        self.event = dict(type='movie', ratingKey='42', accountID=1, viewedAt=int(self.play.timestamp()))
        self.count = dict(firstValue=1, secondValue=0, action='equals', result=False)
        self.last = dict(firstValue=self.play.isoformat(), secondValue=(self.now - timedelta(days=30)).isoformat(),
                         action='before', result=False)
        self.stat = dict(mediaServerId='42', result=False,
                         sectionResults=[dict(id=0, ruleResults=[self.count], result=False)])
        self.server = self.mock('service_discovery.read_service', return_value=b'<MediaContainer machineIdentifier="test"/>')
        self.mock('app.get_plex_user', return_value={'id': '7'})
        self.get = self.mock('leaving_forecast._get_json', side_effect=self.read)
        self.pages = self.mock('plex_watch_history._pages',
                               side_effect=lambda settings, path, *a: [self.item if '/metadata/' in path else self.event])
        self.test_rule = self.mock('requests.post', return_value=Mock(
            status_code=201, json=lambda: dict(code=1, result=[self.stat])))
        self.delete.return_value = Mock(status_code=200, json=lambda: dict(code=1))

    def read(self, url):
        if url == 'http://maintainerr/api/rules':
            return [self.group]
        self.assertEqual(url, 'http://maintainerr/api/rules/exclusion?mediaServerId=42')
        return [self.exclusion, dict(self.exclusion, id=92, ruleGroupId=14)]

    def enable(self):
        self.sql('UPDATE general_settings SET watch_release_since=?', (self.now - timedelta(days=1)).isoformat())

    def schedules(self):
        return self.sql('SELECT * FROM keep_schedules ORDER BY collection_id')

    def hold(self):
        before = self.schedules()
        self.assertEqual(keep.expire_due_keeps(self.now)['released'], 0)
        self.assertEqual(self.schedules(), before)
        self.delete.assert_not_called()

    def release(self):
        self.assertEqual(keep.expire_due_keeps(self.now), {'released': 1, 'missing': 0, 'failed': 0})
        self.test_rule.assert_called_once_with('http://maintainerr/api/rules/test',
            json={'mediaId': '42', 'rulegroupId': 12}, timeout=(2, 6), allow_redirects=False)
        self.delete.assert_called_once_with('http://maintainerr/api/rules/exclusion/91',
                                            timeout=(2, 4), allow_redirects=False)
        self.assertFalse(self.sql("SELECT * FROM keep_attribution WHERE collection_id='1'"))
        self.assertFalse(self.sql("SELECT * FROM keep_schedules WHERE collection_id='1'"))

    def test_plex_only_preserves_other_collections_and_indefinite(self):
        self.sql("INSERT INTO keep_schedules VALUES ('3','42',NULL,NULL,?)", keep.db_timestamp(self.start))
        self.sql("INSERT INTO keep_attribution VALUES ('3','42','7','Alex',?)", keep.db_timestamp(self.start))
        self.release()
        self.assertEqual(self.schedules()[0][:3], ('3', '42', None))
        self.assertEqual(self.sql("SELECT collection_id FROM keep_attribution"), [('3',)])

    def test_enable_boundaries_off_and_no_backfill(self):
        data = dict(keep_duration_days='30', csrf_token='test-csrf')
        self.assertEqual(self.client.post('/settings/general', data=data).status_code, 302)
        self.hold()
        self.server.assert_not_called()
        data['watch_release'] = '1'
        for attempt in range(2):
            self.assertEqual(self.client.post('/settings/general', data=data).status_code, 302)
            since = self.sql('SELECT watch_release_since FROM general_settings')
            if attempt == 0:
                first = since
            self.assertEqual(first, since)
        self.now += timedelta(seconds=2)
        self.hold()
        self.test_rule.assert_not_called()

    def test_wrong_account_earlier_future_and_unauthorized(self):
        original = self.event
        for change in [dict(accountID=7), dict(accountID=8), dict(viewedAt=int(self.start.timestamp())),
                       dict(viewedAt=int(self.now.timestamp()+1)), dict(ratingKey=77)]:
            self.event = dict(original, **change)
            self.hold()
        self.event = original
        self.sql("UPDATE user_profiles SET plex_access='revoked' WHERE plex_id='7'")
        self.hold()
        self.test_rule.assert_not_called()

    def test_one_episode_can_defeat_inactivity_rule(self):
        self.group.update(dataType='show', rules=[rule([0, 7], 5, 30*86400, 0, None, 1)])
        self.item['type'] = self.exclusion['type'] = 'show'
        self.event.update(type='episode', ratingKey='55', grandparentRatingKey='99')
        self.stat['sectionResults'][0]['ruleResults'] = [self.last]
        self.hold()
        self.event['grandparentRatingKey'] = '42'
        self.release()

    def test_all_rule_paths_and_operands_required(self):
        self.group['rules'].append(rule([0, 7], 5, 30*86400, 1, 1, 2))
        self.hold()
        second = dict(id=1, operator='OR', ruleResults=[self.last], result=True)
        self.stat['sectionResults'].append(second)
        self.hold()
        second['result'] = False
        self.last['firstValueReason'] = 'Could not load'
        self.hold()
        del self.last['firstValueReason']
        self.test_rule.reset_mock()
        self.release()

    def test_unsupported_or_overlapping_rules_missing_exclusion_and_source_outage(self):
        self.group['rules'].append(rule([8, 111], 2, 0, 0, 0, 2))
        self.hold()
        self.group['rules'].pop()
        self.get.side_effect = lambda url: [self.group, self.group]
        self.hold()
        self.get.side_effect = self.read
        self.exclusion['ruleGroupId'] = None
        self.hold()
        self.exclusion['ruleGroupId'] = 12
        self.server.side_effect = requests.Timeout
        self.hold()
        self.test_rule.assert_not_called()

    def test_changed_opt_in_before_commit(self):
        def stop(*a, **kw):
            self.sql('UPDATE general_settings SET watch_release_since=NULL')
            return self.test_rule.return_value
        self.test_rule.side_effect = stop
        self.hold()
        self.test_rule.assert_called_once()

    def test_rejected_removal_keeps_local_records(self):
        self.delete.return_value.json = lambda: dict(code=0)
        before = self.schedules()
        self.assertEqual(keep.expire_due_keeps(self.now)['failed'], 1)
        self.assertEqual(self.schedules(), before)

    def test_release_allows_independent_writes_but_serializes_protection(self):
        def confirm(*args, **kwargs):
            with self.assertRaises(keep.KeepMutationBusy), keep.keep_mutation_lock():
                self.fail('Keep mutation lock missing')
            with closing(keep.attribution_db()) as db, db:
                db.execute('PRAGMA busy_timeout=0')
                db.execute("UPDATE user_profiles SET theme_mode='dark' WHERE plex_id='7'")
            return self.delete.return_value

        self.delete.side_effect = confirm
        self.release()
        self.assertEqual(self.sql("SELECT theme_mode FROM user_profiles WHERE plex_id='7'"), [('dark',)])

    def test_confirmation_never_erases_a_replacement_schedule(self):
        new_date = keep.db_timestamp(self.now + timedelta(days=30))
        def confirm(*args, **kwargs):
            self.sql('UPDATE keep_schedules SET expires_at=?', new_date)
            return self.delete.return_value

        self.delete.side_effect = confirm
        self.assertEqual(keep.expire_due_keeps(self.now)['failed'], 1)
        self.assertEqual(self.schedules()[0][2], new_date)
        self.assertEqual(self.sql('SELECT user_id FROM keep_attribution'), [('7',)])

    def test_tautulli_rule_respects_override_and_outage(self):
        self.group.update(rules=[rule([4, 3], 2, 0, 0, None, 1)])
        self.group['collection']['tautulliWatchedPercentOverride'] = 90
        event = dict(row_id=3, media_type='movie', rating_key='42', user_id=7,
                     watched_status=1, percent_complete=89, started=int(self.play.timestamp()-5000),
                     stopped=int(self.play.timestamp()))
        api = self.mock('plex_watch_history.tautulli_api', side_effect=requests.Timeout)
        self.hold()
        api.side_effect = lambda settings, cmd, **kw: ({'machine_identifier': 'test'}
            if cmd == 'get_server_identity' else {'recordsFiltered': 1, 'data': [event]})
        self.hold()
        event.update(percent_complete=90)
        self.release()

    def test_non_owner_needs_their_own_play_and_access(self):
        self.sql("""INSERT INTO user_profiles
                    (plex_id, plex_username, auth_type, status, plex_access, plex_checked_at)
                    VALUES ('8','Sam','plex','active','active',CURRENT_TIMESTAMP)""")
        self.sql("UPDATE keep_attribution SET user_id='8'")
        self.hold()
        self.event['accountID'] = 8
        access = self.mock('app.title_access')
        access.return_value.allows.return_value = False
        self.hold()
        access.assert_called_once_with('8', fresh=True, only_id='42')
        access.return_value.allows.return_value = True
        self.release()

    def test_local_and_unattributed_keeps_do_not_trigger_lookups(self):
        self.sql("UPDATE user_profiles SET auth_type='local' WHERE plex_id='7'")
        self.hold()
        self.sql("DELETE FROM keep_attribution")
        self.hold()
        self.server.assert_not_called()

    def test_earlier_play_after_opt_in_but_before_keep_and_conversion(self):
        self.sql('UPDATE general_settings SET watch_release_since=?', (self.start - timedelta(days=1)).isoformat())
        self.event['viewedAt'] = int(self.start.timestamp()) - 1
        self.hold()
        self.sql('UPDATE keep_schedules SET expires_at=NULL')
        keep.record_keeper(1, '42', {'id': 7, 'username': 'Alex'}, now=self.now - timedelta(minutes=12))
        self.event['viewedAt'] = int(self.play.timestamp())
        self.hold()
        self.test_rule.assert_not_called()

    def test_renewal_during_rule_test_wins(self):
        new_date = keep.db_timestamp(self.now + timedelta(days=30))
        def renew(*a, **kw):
            self.sql('UPDATE keep_schedules SET expires_at=?', new_date)
            return self.test_rule.return_value
        self.test_rule.side_effect = renew
        self.assertEqual(keep.expire_due_keeps(self.now)['released'], 0)
        self.assertEqual(self.schedules()[0][2], new_date)
        self.delete.assert_not_called()

    def test_external_age_source_must_be_verified_and_rule_must_stay_current(self):
        self.group['rules'] = [rule([1, 0], 5, 30*86400, 0, None, 1), rule([0, 5], 2, 0, 0, 0, 2)]
        date = dict(self.last, firstValue=None, result=True)
        self.stat['sectionResults'][0]['ruleResults'] = [date, dict(self.count, operator='AND')]
        self.hold()
        date['firstValue'] = (self.now - timedelta(days=50)).isoformat()
        self.get.side_effect = [[self.group], [self.exclusion], [dict(self.group, isActive=False)]]
        self.hold()
        self.get.side_effect = self.read
        self.test_rule.reset_mock()
        self.release()

    def test_no_override_uses_tautulli_watched_status(self):
        self.group['rules'] = [rule([4, 4], 5, 30*86400, 0, None, 1)]
        self.stat['sectionResults'][0]['ruleResults'] = [self.last]
        event = dict(row_id=99, user_id=7, media_type='movie', rating_key=42,
                     started=int(self.play.timestamp()-3600), stopped=int(self.play.timestamp()),
                     percent_complete=99, watched_status=0)
        def read(settings, cmd, **kw):
            if cmd == 'get_server_identity':
                return {'machine_identifier': 'test'}
            self.assertEqual(kw['grouping'], 0)
            return {'data': [event], 'recordsFiltered': 1}
        self.mock('plex_watch_history.tautulli_api', side_effect=read)
        self.hold()
        event['watched_status'] = 1
        self.release()

    def test_notification_uses_actual_end_without_playback_details(self):
        self.mock('app.notification_enabled_providers', return_value=['email'])
        self.mock('app.keep_alert_targets', return_value={('email', 'owner@example.com'): Mock(collections=[1])})
        queue = self.mock('notifications.Store.queue_expiry')
        self.release()
        queue.assert_called_once()
        item = queue.call_args.args[-2]
        self.assertEqual(item['expires_at'], keep.db_timestamp(self.now))
        self.assertNotIn('viewedAt', item)
        self.assertNotIn('accountID', item)

    def test_expiration_stays_on_schedule_if_remote_exclusion_changes(self):
        self.get.side_effect = [[self.group], [self.exclusion], [self.group], [dict(self.exclusion, id=103)]]
        self.hold()
        self.test_rule.assert_called_once()

    def test_identity_mismatch_and_foreign_library_do_not_evaluate_rule(self):
        self.server.return_value = b'<MediaContainer machineIdentifier="other"/>'
        self.hold()
        self.server.return_value = b'<MediaContainer machineIdentifier="test"/>'
        self.item['librarySectionID'] = 2
        self.hold()
        self.test_rule.assert_not_called()

    def test_no_playback_work_for_indefinite_keeps(self):
        self.sql('UPDATE keep_schedules SET expires_at=NULL')
        self.hold()
        self.server.assert_not_called()
        self.get.assert_not_called()

    def test_malformed_preference_does_not_change_activation(self):
        before = self.sql('SELECT * FROM general_settings')
        for value in ('yes', ['1', '1']):
            data = dict(keep_duration_days='14', csrf_token='test-csrf', watch_release=value)
            self.assertEqual(self.client.post('/settings/general', data=data).status_code, 400)
        self.assertEqual(self.sql('SELECT * FROM general_settings'), before)

    def test_larger_batches_rotate_and_share_rule_snapshot(self):
        for key in range(50, 60):
            self.sql("""INSERT INTO keep_schedules SELECT collection_id, ?, expires_at,
                        extension_available_at, created_at FROM keep_schedules WHERE media_id='42'""", str(key))
            self.sql("""INSERT INTO keep_attribution SELECT collection_id, ?, user_id, username,
                        kept_at FROM keep_attribution WHERE media_id='42'""", str(key))
        observed = set()
        def no_plays(settings, group, key, *args):
            observed.add(key)
            return {}, {}
        self.mock('plex_watch_history.holder_playback', side_effect=no_plays)
        self.hold()
        self.assertEqual(len(observed), 8)
        self.hold()
        self.assertEqual(len(observed), 11)
        self.assertEqual(self.get.call_count, 2)
