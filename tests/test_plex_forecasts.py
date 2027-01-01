import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import requests
import leaving_forecast as forecast
import plex_watch_history as plex
from test_keep import keep
from test_leaving_forecast import rule

CONFIG = {'PLEX_SERVER_URL': 'http://plex', 'PLEX_ADMIN_TOKEN': 'secret',
          'MAINTAINERR_URL': 'http://maintainerr'}
DAY = 86400
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
STAMP = int(NOW.timestamp())


def group(*rows, kind='movie'):
    return forecast.parse_group({'name': 'Test', 'dataType': kind, 'libraryId': 7,
                                 'rules': list(rows), 'collection': {}})


def page(*rows, **extra):
    extra.setdefault('totalSize', len(rows))
    return {'MediaContainer': {'size': len(rows), 'Metadata': list(rows), **extra}}


def movie(**extra):
    return page({'type': 'movie', 'ratingKey': '42', **extra})


def event(key='42', stamp=STAMP, user=1):
    return {'ratingKey': key, 'viewedAt': stamp, 'accountID': user}


class PlexHistoryTests(unittest.TestCase):
    def test_shared_plays_and_manual_marks_use_maximum_not_sum(self):
        for native, latest, views in [(0, STAMP, 2), (STAMP + 10, STAMP + 10, 3)]:
            pages = [movie(lastViewedAt=native, viewCount=3 if native else 1),
                     page(event(user=2), totalSize=2),
                     page(event(stamp=STAMP - DAY), totalSize=2, offset=1)]
            with patch.object(plex, '_get_json', side_effect=pages) as fetch:
                values = plex.inputs(CONFIG.get, 42, 'movie', {'plex_views', 'plex_last'})
            self.assertEqual(values['plex_last'], latest)
            self.assertEqual(values['plex_views'], views)
            url, headers = fetch.call_args.args
            self.assertIn('metadataItemID=42', url)
            self.assertIn('Container-Start=1', url)
            self.assertNotIn('secret', url)
            self.assertEqual(headers['X-Plex-Token'], 'secret')

    def test_manual_watch_without_playback(self):
        with patch.object(plex, '_get_json', side_effect=[movie(viewCount=1, lastViewedAt=STAMP), page()]):
            values = plex.inputs(CONFIG.get, 42, 'movie', {'plex_watched', 'plex_last'})
        self.assertEqual((values['plex_watched'], values['plex_last']), (1, STAMP))

    def test_empty_history_allows_unwatched_path_only(self):
        rules = group(rule([0, 0], 5, DAY, 0, None, 1), rule([0, 5], 2, 0, 0, 0, 2),
                      rule([0, 7], 5, 10 * DAY, 1, 1, 3))
        with patch.object(plex, '_get_json', side_effect=[movie(addedAt=STAMP), {'MediaContainer': {'size': 0, 'totalSize': 0}}]):
            values = plex.inputs(CONFIG.get, 42, 'movie', forecast.fields(rules))
        self.assertEqual(forecast.estimate(rules, values, NOW)['days'], 1)
        values.update(plex_views=1, plex_last=STAMP)
        self.assertEqual(forecast.estimate(rules, values, NOW)['days'], 10)

    def test_untrusted_responses_cannot_mean_unwatched(self):
        for bad in [{}, page(totalSize=1), page(size=2), page(event('99')),
                    page(event(stamp=None)), page(event(), offset=1),
                    page(event(), totalSize=2), page(event(), size=False)]:
            with self.subTest(bad=bad), patch.object(plex, '_get_json', side_effect=[movie(), bad, page()]):
                with self.assertRaises(forecast.ForecastUnavailable):
                    plex.inputs(CONFIG.get, 42, 'movie', {'plex_views'})

    def test_history_page_change_or_repeat_is_rejected(self):
        first = page(dict(event(), historyKey='a'), totalSize=2)
        for second in (page(event(), offset=1, totalSize=3),
                       page(dict(event(), historyKey='a'), offset=1, totalSize=2)):
            with patch.object(plex, '_get_json', side_effect=[first, second]):
                with self.assertRaises(forecast.ForecastUnavailable):
                    plex.history(CONFIG.get, library=7)

    def test_show_uses_current_episodes_for_counts_but_full_history_for_last_view(self):
        pages = [page({'ratingKey': '42', 'type': 'show', 'viewedLeafCount': 2}),
                 page(event('3', STAMP + 1), event('1'), event('1', user=2)),
                 page({'ratingKey': '1', 'type': 'episode'}, {'ratingKey': '2', 'type': 'episode'})]
        with patch.object(plex, '_get_json', side_effect=pages):
            result = plex.inputs(CONFIG.get, 42, 'tv', {'plex_last', 'plex_episodes', 'plex_plays', 'plex_marked'})
        self.assertEqual(result, {'plex_last': STAMP + 1, 'plex_episodes': 1,
                                  'plex_plays': 2, 'plex_marked': 2})

    def test_removed_episode_still_contributes_to_show_date(self):
        pages = [page({'ratingKey': '42', 'type': 'show'}),
                 page({'historyKey': 'old', 'viewedAt': STAMP}),
                 page({'ratingKey': '1', 'type': 'episode'})]
        with patch.object(plex, '_get_json', side_effect=pages):
            result = plex.inputs(CONFIG.get, 42, 'tv', {'plex_last', 'plex_episodes'})
        self.assertEqual(result['plex_last'], STAMP)
        self.assertEqual(result['plex_episodes'], 0)

    def test_history_requires_total_on_every_page_for_library_and_item(self):
        for scope in ({'library': 7}, {'item': 42}):
            for pages in [[{'MediaContainer': {'size': 0}}],
                          [{'MediaContainer': {'size': 1, 'Metadata': [event()]}}],
                          [page(event(), totalSize=2),
                           {'MediaContainer': {'size': 1, 'offset': 1, 'Metadata': [event()]}}]]:
                with self.subTest(scope=scope, pages=pages), patch.object(plex, '_get_json', side_effect=pages):
                    with self.assertRaises(forecast.ForecastUnavailable):
                        plex.history(CONFIG.get, **scope)

    def test_date_only_skips_all_history(self):
        with patch.object(plex, '_get_json', side_effect=[movie(addedAt=STAMP)]) as fetch:
            self.assertEqual(plex.inputs(CONFIG.get, 42, 'movie', {'plex_added'}), {'plex_added': STAMP})
            self.assertEqual(fetch.call_count, 1)


class ForecastIntegrationTests(unittest.TestCase):
    def title(self, rules, config=CONFIG):
        with (patch.object(keep, 'connection_value', side_effect=config.get),
              patch.object(keep, 'get_collections', return_value={1: 'Movies'}),
              patch.object(forecast, 'read_rules', return_value={1: rules}),
              patch.object(keep.media_services, 'list_media', side_effect=AssertionError('unexpected Arr lookup'))):
            return keep.title_forecast({'kind': 'movie', 'external_id': 10},
                                       'leaving', 42, 1, membership_row={'mediaServerId': '42'})

    def test_library_and_title_agree_without_tautulli(self):
        rules = group(rule([0, 7], 5, DAY, 0, None, 1))
        rules['watch_override'] = 80
        inputs = [('radarr', 1, 'movie', '10', None, None)]
        with (patch.object(forecast, 'tautulli_thresholds', side_effect=AssertionError),
              patch.object(forecast, 'watched_history', side_effect=AssertionError),
              patch.object(forecast, 'plex_media_index', return_value=({'10': (1, '42')}, {})),
              patch.object(plex, '_get_json', side_effect=[movie(), page(event()), page(event(), totalSize=1), movie()]) as fetch):
            title = self.title(rules)
            dates = keep.library_estimates(inputs, CONFIG.get, {1: rules}, {})
        self.assertIn('librarySectionID=7', fetch.call_args_list[2].args[0])
        self.assertEqual(title['plex_played'], NOW)
        self.assertIsNone(title['viewer'])
        self.assertEqual(dates[inputs[0]], title['forecast']['eligible_at'].timestamp())
        self.assertEqual(dates[inputs[0]], STAMP + DAY)

    def test_library_endpoint_allows_missing_tautulli_credentials(self):
        rules = group(rule([0, 0], 5, DAY, 0, None, 1))
        with (keep.app.test_request_context('/api/library/forecasts'),
              patch.object(keep, '_forecast_jobs', {}),
              patch.object(keep, 'connection_value', side_effect=CONFIG.get),
              patch.object(keep, 'user_capabilities', return_value={'delete_media': True, 'delete_any': True}),
              patch.object(keep, 'granted_library_keys', return_value={'radarr:1'}),
              patch.object(keep, 'get_collections', return_value={1: 'Movies'}),
              patch.object(keep, 'build_library_sections', side_effect=lambda forecast_inputs:
                           forecast_inputs.append(('radarr', 1, 'movie', '10', None, None))),
              patch.object(forecast, 'read_rules', return_value={1: rules}),
              patch.object(forecast, 'tautulli_thresholds', side_effect=AssertionError),
              patch.object(keep._forecast_pool, 'submit') as submit):
            keep.session['plex_user'] = {'id': 7}
            self.assertEqual(keep.library_forecasts().json['state'], 'pending')
            self.assertEqual(submit.call_args.args[-1], {})

    def test_failed_sweep_falls_back_and_outage_does_not_predict(self):
        rules = group(rule([0, 5], 2, 0, 0, None, 1))
        rows = [('radarr', 1, 'movie', '10', None, None)]
        for final, success in [(page(), True), (requests.Timeout(), False),
                               ({'MediaContainer': {'size': 0}}, False)]:
            with (patch.object(forecast, 'plex_media_index', return_value=({'10': (1, '42')}, {})),
                  patch.object(plex, '_get_json', side_effect=[requests.Timeout(), movie(), final])):
                self.assertEqual(bool(keep.library_estimates(rows, CONFIG.get, {1: rules}, {})), success)

    def test_tautulli_is_never_replaced_with_plex(self):
        rules = group(rule([4, 4], 5, DAY, 0, None, 1))
        with patch.object(plex, 'inputs', side_effect=AssertionError):
            self.assertIn('Tautulli', self.title(rules)['reason'])
            rules['watch_override'] = 90
            with (patch.object(forecast, 'tautulli_thresholds', return_value={'movie': 85}),
                  patch.object(forecast, 'watched_history', side_effect=AssertionError)):
                self.assertIsNone(self.title(rules, dict(CONFIG, TAUTULLI_URL='a', TAUTULLI_API_KEY='b'))['forecast'])

    def test_mixed_rule_keeps_separate_dates_and_live_threshold(self):
        rules = group(rule([4, 4], 5, DAY, 0, None, 1), rule([0, 7], 5, DAY, 0, 0, 2))
        with (patch.object(forecast, 'tautulli_thresholds', return_value={'movie': 85}),
              patch.object(forecast, 'watched_history', return_value=[{'date': STAMP - 60, 'stopped': STAMP, 'user': 'Alex'}]) as history,
              patch.object(plex, '_get_json', side_effect=[movie(), page(event(stamp=STAMP + DAY))])):
            result = self.title(rules, dict(CONFIG, TAUTULLI_URL='a', TAUTULLI_API_KEY='b'))
        self.assertEqual(history.call_args.args[-1], 85)
        self.assertEqual(result['viewer'], 'Alex')
        self.assertEqual(result['played'], NOW)
        self.assertEqual(result['forecast']['eligible_at'].timestamp(), STAMP + 2 * DAY)

    def test_bad_collection_and_tautulli_failure_do_not_hide_other_dates(self):
        groups = [{'collectionId': cid, 'isActive': True, 'useRules': True, 'dataType': 'movie',
                   'libraryId': cid, 'rules': [rule(source, 5, DAY, 0, None, 1)]}
                  for cid, source in enumerate(([0, 0], [4, 4], [0, 999]), 1)]
        with patch.object(forecast, '_get_json', return_value=groups):
            rules = forecast.read_rules(CONFIG.get, [1, 2, 3])
        self.assertEqual(rules[3]['sections'], [])
        with patch.object(forecast, 'tautulli_thresholds', side_effect=requests.Timeout()):
            thresholds = forecast.thresholds_for(rules, CONFIG.get)
        rows = [('radarr', i, 'movie', str(i), None, None) for i in range(1, 4)]
        index = ({str(i): (i, '42') for i in range(1, 4)}, {})
        with (patch.object(forecast, 'plex_media_index', return_value=index),
              patch.object(plex, '_get_json', side_effect=[movie(addedAt=STAMP)])):
            self.assertEqual(keep.library_estimates(rows, CONFIG.get, rules, thresholds), {rows[0]: STAMP + DAY})

    def test_tautulli_sort_uses_only_qualifying_plays_and_preserves_override_guard(self):
        rows = [('radarr', 1, 'movie', '10', None, None)]
        rules = group(rule([4, 4], 5, DAY, 0, None, 1))
        data = {'recordsFiltered': 2, 'data': [
            {'rating_key': '42', 'date': STAMP - 60, 'stopped': STAMP, 'watched_status': 1, 'percent_complete': 85},
            {'rating_key': '42', 'date': STAMP, 'stopped': STAMP + DAY, 'watched_status': 0.75, 'percent_complete': 84}]}
        with (patch.object(forecast, 'plex_media_index', return_value=({'10': (1, '42')}, {})),
              patch.object(forecast, 'tautulli_api', return_value=data) as api,
              patch.object(plex, '_get_json', side_effect=AssertionError)):
            for override, expected in [(None, True), (85, True), (90, False)]:
                rules['watch_override'] = override
                dates = keep.library_estimates(rows, CONFIG.get, {1: rules}, {'movie': 85})
                self.assertEqual(dates, {rows[0]: STAMP + DAY} if expected else {})
            self.assertEqual(api.call_count, 2)

    def test_last_viewed_uses_latest_qualifying_stop_for_title_and_sort(self):
        rules = group(rule([4, 4], 5, 365 * DAY, 0, None, 1))
        config = dict(CONFIG, TAUTULLI_URL='a', TAUTULLI_API_KEY='b')
        rows = [('radarr', 1, 'movie', '10', None, None)]
        plays = [
            dict(rating_key='42', date=STAMP - 200, stopped=str(STAMP + 50),
                 watched_status='1', percent_complete=82, user='Alex'),
            dict(rating_key='42', date=STAMP, stopped=STAMP + 10,
                 watched_status=1, percent_complete=90, user='Sam'),
            dict(rating_key='42', date=STAMP + 60, stopped=STAMP + 100,
                 watched_status=.75, percent_complete=96, user='Chris')]
        with (patch.object(forecast, 'tautulli_thresholds', return_value={'movie': 85}),
              patch.object(forecast, 'plex_media_index', return_value=({'10': (1, '42')}, {})),
              patch.object(forecast, 'tautulli_api', return_value={'data': plays, 'recordsFiltered': 3}) as api):
            for override, viewer, offset in [(None, 'Alex', 50), (85, 'Chris', 100)]:
                rules['watch_override'] = override
                result = self.title(rules, config)
                self.assertNotIn('grouping', api.call_args.kwargs)
                self.assertEqual(result['viewer'], viewer)
                self.assertEqual(result['threshold'], override)
                self.assertEqual(result['played'].timestamp(), STAMP + offset)
                expected = STAMP + offset + 365 * DAY
                self.assertEqual(result['forecast']['eligible_at'].timestamp(), expected)
                self.assertEqual(keep.library_estimates(rows, config.get, {1: rules}, {'movie': 85}),
                                 {rows[0]: expected})
            rules['watch_override'] = None
            for key, bad in [('stopped', None), ('stopped', 0), ('stopped', 'bad'), ('stopped', True),
                             ('stopped', 10**14), ('watched_status', None), ('watched_status', 'nan')]:
                with self.subTest(key=key, bad=bad), patch.dict(plays[0], {key: bad}):
                    self.assertIsNone(self.title(rules, config)['forecast'])
                    self.assertEqual(keep.library_estimates(rows, config.get, {1: rules}, {'movie': 85}), {})

    def test_plex_watched_status_and_relative_date_types(self):
        watched = rule([0, 43], 2, False, 0, None, 1)
        watched['ruleJson'] = {'firstVal': [0, 43], 'action': 2, 'customVal': {'ruleTypeId': 3, 'value': '0'}}
        parsed = group(watched)
        self.assertEqual(forecast.estimate(parsed, {'plex_watched': 0}, NOW)['days'], 0)
        self.assertIsNone(forecast.estimate(parsed, {'plex_watched': 1}, NOW))
        watched['ruleJson'] = {'firstVal': [0, 7], 'action': 5, 'customVal': {'ruleTypeId': 1, 'value': STAMP}}
        with self.assertRaises(forecast.ForecastUnavailable):
            group(watched)

    def test_tautulli_unwatched_or_plex_age_uses_earliest_matching_path(self):
        rules = group(rule([4, 3], 2, 0, 0, None, 1), rule([0, 0], 5, 30 * DAY, 1, 1, 2))
        for views, days in [(0, 0), (1, 30)]:
            values = {'views': views, 'plex_added': STAMP}
            self.assertEqual(forecast.estimate(rules, values, NOW)['days'], days)
        with self.assertRaises(forecast.ForecastUnavailable):
            forecast.estimate(rules, {'plex_added': STAMP}, NOW)

    def test_unwatched_only_is_eligible_now_but_and_still_waits(self):
        unwatched = rule([4, 6], 2, 0, 0, None, 1)
        rules = group(unwatched, kind='show')
        self.assertEqual(forecast.estimate(rules, {'views': 0}, NOW)['eligible_at'], NOW)
        self.assertIsNone(forecast.estimate(rules, {'views': 1}, NOW))
        rules = group(unwatched, rule([0, 0], 5, DAY, 0, 0, 2), kind='show')
        self.assertEqual(forecast.estimate(rules, {'views': 0, 'plex_added': STAMP}, NOW)['days'], 1)

    def test_episode_age_uses_highest_season_then_episode_even_after_backfills(self):
        rules = group(rule([0, 16], 5, 30 * DAY, 0, None, 1), kind='show')
        xml = f"""<MediaContainer size="4">
            <Video parentIndex="2" index="10" addedAt="{STAMP - 20 * DAY}"/>
            <Video parentIndex="2" index="9" addedAt="{STAMP - DAY}"/>
            <Video parentIndex="1" index="12" addedAt="{STAMP}"/>
            <Video parentIndex="0" index="99" addedAt="{STAMP}"/>
        </MediaContainer>"""
        result = {}
        with patch.object(keep.requests, 'get', return_value=Mock(content=xml.encode())):
            keep.apply_leaving_estimate(result, CONFIG.get, rules, 42, 'tv', None, None)
        self.assertEqual(result['forecast']['eligible_at'].timestamp(), STAMP + 10 * DAY)

    def test_incomplete_episode_order_or_date_suppresses_estimate(self):
        rules = group(rule([0, 16], 5, DAY, 0, None, 1), kind='show')
        for attrs in ['index="2" addedAt="123"', 'parentIndex="2" addedAt="123"',
                      'parentIndex="2" index="2"']:
            xml = f'<MediaContainer><Video parentIndex="1" index="1" addedAt="123"/><Video {attrs}/></MediaContainer>'
            with patch.object(keep.requests, 'get', return_value=Mock(content=xml.encode())):
                with self.assertRaises(forecast.ForecastUnavailable):
                    keep.apply_leaving_estimate({}, CONFIG.get, rules, 42, 'tv', None, None)

    def test_incomplete_history_does_not_show_unwatched_in_title_details(self):
        rules = group(rule([0, 5], 2, 0, 0, None, 1))
        with patch.object(plex, '_get_json', side_effect=[movie(), {'MediaContainer': {'size': 0}}]):
            self.assertIsNone(self.title(rules)['forecast'])

    def test_partial_episode_list_cannot_determine_latest_episode(self):
        rules = group(rule([0, 16], 5, DAY, 0, None, 1), kind='show')
        xml = b'<MediaContainer size="1" totalSize="2"><Video parentIndex="1" index="1" addedAt="123"/></MediaContainer>'
        with patch.object(keep.requests, 'get', return_value=Mock(content=xml)):
            with self.assertRaises(forecast.ForecastUnavailable):
                keep.apply_leaving_estimate({}, CONFIG.get, rules, 42, 'tv', None, None)

    def test_rule_media_types_and_operators(self):
        for prop, kind in [(5, 'show'), (15, 'movie'), (43, 'show'), (17, 'movie'), (45, 'movie')]:
            with self.assertRaises(forecast.ForecastUnavailable):
                group(rule([0, prop], 2, 0, 0, None, 1), kind=kind)
        for prop in [15, 17, 45]:
            rules = group(rule([0, prop], 2, 0, 0, None, 1), kind='show')
            self.assertIn('Plex', forecast.criteria(rules)[0])
        with self.assertRaises(forecast.ForecastUnavailable):
            group(rule([0, 7], 6, DAY, 0, None, 1))
