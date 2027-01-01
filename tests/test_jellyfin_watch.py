"""Jellyfin playback and Maintainerr decisions using isolated, fictional accounts."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch

import requests

import test_jellyfin as setup
from test_jellyfin_users import MEMBER, MOVIES, SHOWS, UID, person
from test_keep import keep
from test_leaving_forecast import rule


KEY = 'a' * 32
EPISODE = 'b' * 32


class JellyfinReleaseTests(unittest.TestCase):
    def setUp(self):
        t = self.t = setup.PairingTests('test_no_collections_and_offline_are_recoverable')
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.member = person(EnabledFolders=[MOVIES, SHOWS])
        t.responses['/Users'] = [t.me, self.member]
        t.http.side_effect = self.request
        self.assertEqual(t.pair(t.pair(t.verified()), 'finish', collection='1').status_code, 200)
        # General no longer needs a user directory when there are no defaults.
        self.assertEqual(keep.sync_jellyfin_access(), 2)
        page = t.client.get('/settings/general')
        self.fields = dict(csrf_token=t.field(page, 'csrf_token'), keep_duration_days='30')
        self.assertEqual(t.client.post('/settings/general', data=dict(self.fields, watch_release='1')).status_code, 302)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.play = self.now - timedelta(hours=1)
        start = keep.db_timestamp(self.now - timedelta(days=1))
        self.sql('UPDATE general_settings SET watch_release_since=?', start)
        self.sql("INSERT INTO keep_attribution VALUES ('1',?,?,'Avery',?)", KEY, UID, start)
        self.sql("INSERT INTO keep_schedules VALUES ('1',?,?,NULL,?)", KEY,
                 keep.db_timestamp(self.now + timedelta(days=1)), start)
        self.group = dict(id=12, collectionId=1, dataType='movie', libraryId=MOVIES, useRules=True,
                          isActive=True, rules=[rule([6, 5], 2, 0, 0, None, 1)])
        self.exclusion = dict(id=91, mediaServerId=KEY, ruleGroupId=12, type='movie', parent=KEY)
        self.check = dict(firstValue=1, secondValue=0, action='equals', result=False)
        self.stat = dict(mediaServerId=KEY, result=False,
                         sectionResults=[dict(id=0, ruleResults=[self.check], result=False)])
        self.data = dict(Played=True, PlayCount=1, PlaybackPositionTicks=0, LastPlayedDate=self.play.isoformat())
        self.item = dict(Id=KEY, Type='Movie', Name='Sample', UserData=self.data, ServerId=setup.SERVER,
                         RunTimeTicks=1800 * 10_000_000)
        self.config = dict(MinResumeDurationSeconds=300)
        self.folder = dict(Id=MOVIES, Type='CollectionFolder', ServerId=setup.SERVER)
        self.events = [dict(Type='VideoPlayback', Date=self.play.isoformat(), ItemId=KEY, UserId=MEMBER),
                       dict(Type='VideoPlaybackStopped', Date=(self.play+timedelta(minutes=35)).isoformat(),
                            ItemId=KEY, UserId=MEMBER)]
        self.read = self.enterContext(patch('leaving_forecast._get_json', side_effect=self.rules))
        self.test_rule = self.enterContext(patch('requests.post', return_value=Mock(
            status_code=201, json=lambda: dict(code=1, result=[self.stat]))))
        self.remove = self.enterContext(patch('requests.delete', return_value=Mock(
            status_code=200, json=lambda: dict(code=1))))
        self.enterContext(patch('app._verified_plex_reader', side_effect=AssertionError))
        self.enterContext(patch('app.plex_watch_history.holder_playback', side_effect=AssertionError))

    def request(self, method, url, **kwargs):
        path = url[len(setup.BASE):]
        if path not in ('/Items', f'/Items/{KEY}/Ancestors', '/System/ActivityLog/Entries', '/System/Configuration'):
            return self.t.respond(method, url, **kwargs)
        self.assertEqual(method, 'GET')
        self.assertEqual(url, setup.BASE + path)
        self.assertFalse(kwargs['allow_redirects'])
        self.assertIn(setup.TOKEN, kwargs['headers']['Authorization'])
        if path == '/System/Configuration':
            return setup.reply(self.config, 403 if self.config is None else 200)
        query = kwargs['params']
        if path.endswith('/Entries'):
            self.assertEqual(query['itemId'], EPISODE if self.item['Type'] == 'Series' else KEY)
            return setup.reply(dict(Items=self.events))
        self.assertEqual(query['userId'], MEMBER)
        if path.endswith('/Ancestors'):
            return setup.reply([self.folder])
        if query.get('includeItemTypes') == 'Episode':
            self.assertEqual(query['parentId'], KEY)
            return setup.reply(dict(Items=[self.episode]))
        self.assertEqual(query['ids'], KEY)
        self.assertEqual(query['parentId'], self.group['libraryId'])
        return setup.reply(dict(Items=[self.item]))

    def rules(self, url):
        if url == self.t.address + '/api/rules':
            return [self.group]
        self.assertEqual(url, self.t.address + '/api/rules/exclusion?mediaServerId=' + KEY)
        return [self.exclusion]

    def sql(self, query, *values):
        with closing(keep.attribution_db()) as db, db:
            return db.execute(query, values).fetchone()

    def schedule(self):
        return self.sql("SELECT * FROM keep_schedules WHERE collection_id='1' AND media_id=?", KEY)

    def hold(self):
        before = tuple(self.schedule())
        self.assertEqual(keep.release_watched_keeps(self.now)[0], 0)
        self.assertEqual(tuple(self.schedule()), before)
        self.remove.assert_not_called()

    def test_worker_releases_only_the_verified_collection(self):
        self.sql("INSERT INTO keep_schedules VALUES ('2',?,NULL,NULL,?)", KEY, keep.db_timestamp(self.play))
        keep.background_maintenance_once({})
        self.test_rule.assert_called_once_with(self.t.address + '/api/rules/test',
            json=dict(mediaId=KEY, rulegroupId=12), timeout=(2, 6), allow_redirects=False)
        self.remove.assert_called_once_with(self.t.address + '/api/rules/exclusion/91',
                                            timeout=(2, 4), allow_redirects=False)
        self.assertIsNone(self.schedule())
        self.assertIsNotNone(self.sql("SELECT * FROM keep_schedules WHERE collection_id='2'"))

    def test_completion_timestamp_also_matches_the_event_pair(self):
        self.data['LastPlayedDate'] = self.events[-1]['Date']
        self.assertEqual(keep.release_watched_keeps(self.now), (1, 0))

    def test_last_view_comparison_uses_maintainerr_millisecond_precision(self):
        self.group['rules'] = [rule([6, 7], 5, 86400, 0, None, 1)]
        second = self.play.strftime('%Y-%m-%dT%H:%M:%S')
        self.data['LastPlayedDate'] = second + '.0583625Z'
        self.check.update(action='before', secondValue=(self.now - timedelta(days=1)).isoformat())
        for stale in ('057', '058361', '000'):
            self.check['firstValue'] = f'{second}.{stale}Z'
            self.hold()
        self.check['firstValue'] = second + '.058Z'
        self.assertEqual(keep.release_watched_keeps(self.now), (1, 0))

    def test_short_movie_can_look_complete_after_a_partial_play(self):
        for ticks in (None, True, '650000000', 0, 65 * 10_000_000):
            with self.subTest(ticks=ticks), patch.dict(self.item, RunTimeTicks=ticks):
                self.hold()
        for minimum in (None, False, -1, '300', 1800, 2400):
            with self.subTest(minimum=minimum), patch.dict(self.config, MinResumeDurationSeconds=minimum):
                self.hold()
        self.config.clear()
        self.hold()
        self.config = None
        self.hold()
        self.test_rule.assert_not_called()
        self.config = dict(MinResumeDurationSeconds=60)
        self.item['RunTimeTicks'] = 65 * 10_000_000
        self.assertEqual(keep.release_watched_keeps(self.now), (1, 0))

    def test_verified_episode_and_show_inactivity(self):
        self.t.rows[0].update(libraryId=SHOWS, type='show')
        self.group.update(dataType='show', libraryId=SHOWS, rules=[rule([6, 7], 5, 86400, 0, None, 1)])
        self.check.update(firstValue=self.play.isoformat(), action='before',
                          secondValue=(self.now-timedelta(days=1)).isoformat())
        self.exclusion.update(type='show')
        self.item.update(Type='Series')
        self.folder.update(Id=SHOWS)
        self.episode = dict(Type='Episode', ServerId=setup.SERVER, Id=EPISODE, SeriesId='c'*32,
                            RunTimeTicks=65 * 10_000_000, UserData=self.data)
        for event in self.events:
            event.update(ItemId=EPISODE)
        self.hold()
        self.episode['SeriesId'] = KEY
        self.hold()
        self.episode['RunTimeTicks'] = 1500 * 10_000_000
        self.assertEqual(keep.release_watched_keeps(self.now), (1, 0))

    def test_incomplete_play_wrong_identity_manual_mark_or_stale_event(self):
        for obj, field, value in (
                (self.item, 'Id', 'c'*32), (self.item, 'ServerId', 'c'*32), (self.folder, 'Id', SHOWS),
                (self.data, 'Played', False), (self.data, 'PlaybackPositionTicks', 900),
                (self.data, 'PlayCount', 0), (self.data, 'LastPlayedDate', self.now.isoformat()),
                (self.events[0], 'UserId', setup.ADMIN), (self.events[1], 'ItemId', None),
                (self.events[1], 'Date', (self.now+timedelta(days=1)).isoformat())):
            with self.subTest(field=field), patch.dict(obj, {field: value}):
                self.hold()
        self.events.clear()
        self.hold()
        self.test_rule.assert_not_called()

    def test_access_and_rule_checks(self):
        for obj, field, value in (
                (self.member['Policy'], 'IsDisabled', True), (self.member['Policy'], 'EnabledFolders', [SHOWS]),
                (self.member['Policy'], 'MaxParentalRating', 12), (self.t.api['/api/media-server'], 'machineId', 'c'*32),
                (self.group, 'libraryId', SHOWS), (self.group, 'rules', [rule([0, 5], 2, 0, 0, None, 1)]),
                (self.group, 'rules', [rule([4, 3], 2, 0, 0, None, 1)]),
                (self.exclusion, 'ruleGroupId', 999), (self.stat, 'result', True),
                (self.check, 'firstValue', None), (self.check, 'firstValueReason', 'Unavailable')):
            with self.subTest(field=field), patch.dict(obj, {field: value}):
                self.hold()
        self.sql("UPDATE user_profiles SET local_sections='[]' WHERE plex_id=?", UID)
        self.hold()

    def test_off_local_or_indefinite_skips_remote_work(self):
        self.sql("UPDATE keep_schedules SET expires_at=NULL")
        self.hold()
        self.sql("UPDATE keep_schedules SET expires_at=?", keep.db_timestamp(self.now+timedelta(days=1)))
        self.sql("UPDATE user_profiles SET auth_type='local' WHERE plex_id=?", UID)
        self.hold()
        self.sql("UPDATE user_profiles SET auth_type='jellyfin' WHERE plex_id=?", UID)
        self.sql("UPDATE general_settings SET watch_release_since=NULL")
        self.hold()
        self.read.assert_not_called()

    def test_play_must_follow_both_keep_and_opt_in(self):
        later = keep.db_timestamp(self.play + timedelta(seconds=30))
        self.sql("UPDATE general_settings SET watch_release_since=?", later)
        self.hold()
        self.sql("UPDATE general_settings SET watch_release_since=?", keep.db_timestamp(self.play-timedelta(days=1)))
        self.sql("UPDATE keep_schedules SET created_at=?", later)
        self.hold()
        self.test_rule.assert_not_called()

    def test_rule_outage_and_revocation_during_test(self):
        self.test_rule.side_effect = requests.Timeout()
        self.hold()
        def revoke(*args, **kwargs):
            self.member['Policy']['EnabledFolders'] = []
            return self.test_rule.return_value
        self.test_rule.side_effect = revoke
        self.hold()

    def test_opt_out_during_check_prevents_release(self):
        def disable(*args, **kwargs):
            self.sql('UPDATE general_settings SET watch_release_since=NULL')
            return self.test_rule.return_value
        self.test_rule.side_effect = disable
        self.hold()

    def test_failed_removal_preserves_local_state(self):
        self.remove.return_value = Mock(status_code=200, json=lambda: dict(code=0))
        self.assertEqual(keep.release_watched_keeps(self.now), (0, 1))
        self.remove.assert_called_once()
        self.assertIsNotNone(self.schedule())
