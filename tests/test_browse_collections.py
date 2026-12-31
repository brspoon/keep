from concurrent.futures import Future
import copy
import re
import threading
import unittest
from html.parser import HTMLParser
from unittest.mock import patch

import test_keep

keep = test_keep.keep


class AlphabetMarkup(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.current_section = None
        self.in_heading = False
        self.sections = {}
        self.category_links = []
        self.scripts = []
        self.feed(page)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == 'section' and attrs.get('id', '').startswith(('collection-', 'library-')):
            self.current_section = attrs['id']
            self.sections[self.current_section] = {'attrs': attrs, 'headings': [], 'titles': []}
        if self.current_section and tag == 'h2':
            self.in_heading = True
            self.sections[self.current_section]['headings'].append('')
        if self.current_section and tag == 'article' and 'card' in attrs.get('class', '').split():
            self.sections[self.current_section]['titles'].append(attrs.get('data-title'))
        if tag == 'a' and attrs.get('href', '').startswith(('#collection-', '#library-')):
            self.category_links.append(attrs['href'])
        if tag == 'script':
            self.scripts.append(attrs.get('src', ''))

    def handle_data(self, text):
        if self.current_section and self.in_heading:
            self.sections[self.current_section]['headings'][-1] += text

    def handle_endtag(self, tag):
        if tag == 'section':
            self.current_section = None
        if tag == 'h2':
            if self.current_section and self.in_heading:
                self.sections[self.current_section]['headings'][-1] = \
                    self.sections[self.current_section]['headings'][-1].strip()
            self.in_heading = False


class BrowseCollectionsTests(unittest.TestCase):
    setUp = test_keep.KeepTests.setUp

    def page(self, path, items):
        def collection(collection_id):
            return {'items': copy.deepcopy(items if collection_id == self.cid else [])}

        with patch.object(keep, 'get_collection_media', side_effect=collection), \
             patch.object(keep, 'get_collection_exclusions', side_effect=collection), \
             patch.object(keep, 'get_collection_delete_after_days', return_value=30):
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_leaving_and_kept_hide_empty_collections_and_jump_buttons(self):
        for path in ('/', '/kept'):
            with self.subTest(path=path):
                page = self.page(path, [self.item])
                self.assertEqual(re.findall(r'<section id="collection-([^\"]+)"', page),
                                 [str(self.cid)])
                self.assertEqual(re.findall(r'href="#collection-([^\"]+)"', page),
                                 [str(self.cid)])
                self.assertRegex(page, r'id="browse-empty"[^>]* hidden')
                self.assertNotIn('Checking size', page)
                self.assertIn('class="storage browse-storage"', page)
                self.assertIn('<i aria-hidden="true"></i><span class="storage-size"></span>', page)

    def test_small_collections_keep_distinct_headings_and_flag_only_near_departures(self):
        for size in (2, 3):
            groups = [
                {'id': str(index), 'name': name, 'items': [
                    {**self.item, 'days_left': days, 'image_path': ''}
                    for days in (1, 4, None)[:size]]}
                for index, name in enumerate(('Documentaries', 'Concerts'), 1)]
            with patch.object(keep, 'get_collection_media', return_value={'items': []}), \
                 patch.object(keep, 'build_review_collections', return_value=groups), \
                 patch.object(keep, 'get_collection_exclusions', return_value={'items': []}):
                page = self.client.get('/').get_data(as_text=True)
            self.assertNotIn('data-compact', page)
            self.assertEqual(page.count('<section id="collection-'), 2)
            self.assertEqual(page.count('data-urgent'), 2)
            self.assertEqual(page.count('aria-label="1 day remaining"'), 2)
            self.assertIn('Documentaries', page)
            self.assertIn('Concerts', page)

    def test_empty_browse_pages_render_one_page_note_and_no_collections(self):
        for path, note in (('/', 'The coast is clear'), ('/kept', 'Nothing kept just yet')):
            with self.subTest(path=path):
                page = self.page(path, [])
                self.assertNotIn('<section id="collection-', page)
                self.assertNotIn('class="section-nav"', page)
                self.assertIn(f'<h2 data-browse-empty-title>{note}</h2>', page)
                self.assertNotRegex(page, r'id="browse-empty"[^>]* hidden')
                self.assertNotIn('No titles are currently', page)

    def test_browse_pages_opt_in_to_desktop_transitions_before_the_shell_stylesheet(self):
        for path in ('/', '/kept', '/library'):
            with self.subTest(path=path):
                page = self.library_page([]) if path == '/library' else self.page(path, [])
                head = page.split('</head>', 1)[0]
                self.assertIn('/static/keep-shell.css', head)
                early = head.split('/static/keep-shell.css', 1)[0]
                self.assertRegex(early, r'@media\s*\(min-width:\s*761px\) and \(hover:\s*hover\) and '
                                        r'\(prefers-reduced-motion:\s*no-preference\)\s*\{\s*'
                                        r'@view-transition\s*\{\s*navigation:\s*auto;')

    def test_leaving_and_kept_use_library_case_insensitive_title_year_order(self):
        items = [{**self.item, 'mediaServerId': str(index),
                  'mediaData': {'title': title, 'year': year}}
                 for index, (title, year) in enumerate((('Zulu', 2026), ('beta', 2025),
                                                        ('Alpha', 2024), ('alpha', 2023)))]
        for path in ('/', '/kept'):
            with self.subTest(path=path):
                page = self.page(path, items)
                self.assertEqual(re.findall(r'class="title-details-name"[^>]*>([^<]+)', page),
                                 ['alpha', 'Alpha', 'beta', 'Zulu'])

    def test_browse_alphabet_context_and_title_metadata_preserve_escaped_names(self):
        title = '"Alpha <Beta> & Gamma"'
        item = {**self.item, 'mediaData': {'title': title, 'year': 2026}}
        for path, context in (('/', 'Movies Leaving Plex Soon'), ('/kept', 'Movies Kept')):
            with self.subTest(path=path):
                page = self.page(path, [item])
                markup = AlphabetMarkup(page)
                self.assertEqual(list(markup.sections), [f'collection-{self.cid}'])
                section = markup.sections[f'collection-{self.cid}']
                self.assertEqual(section['titles'], [title])
                self.assertIn('data-alphabet-section', section['attrs'])
                self.assertEqual(section['headings'], [context])
                self.assertEqual(markup.category_links, [f'#collection-{self.cid}'])
                self.assertNotIn('data-alphabet-nav', page)
                self.assertNotIn('alphabet-picker', page)
                self.assertEqual([src for src in markup.scripts if '/keep-alphabet.js?' in src],
                                 [f'/static/keep-alphabet.js?v={keep.STATIC_VERSION}'])

    def library_page(self, sections):
        with patch.object(keep, 'granted_library_keys', return_value=['radarr:1']), \
             patch.object(keep, 'build_library_sections', return_value=sections):
            response = self.client.get('/library')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_missing_or_null_titles_sort_like_library_untitled_fallback(self):
        test_keep.grant_test_titles(self, 1, 2, 3, 4)
        items = [{**self.item, 'mediaServerId': '1', 'mediaData': {'title': 'Zulu'}},
                 {**self.item, 'mediaServerId': '2', 'mediaData': {'title': None, 'year': 2026}},
                 {**self.item, 'mediaServerId': '3', 'mediaData': {'title': 'Alpha'}},
                 {**self.item, 'mediaServerId': '4', 'mediaData': {'year': 2025}}]
        for build in (keep.build_review_collections, keep.build_kept_collections):
            with self.subTest(builder=build.__name__), keep.app.test_request_context('/'), \
                 patch.object(keep, 'get_collections', return_value={self.cid: 'Movies'}), \
                 patch.object(keep, 'get_collection_media', return_value={'items': copy.deepcopy(items)}), \
                 patch.object(keep, 'get_collection_exclusions', return_value={'items': copy.deepcopy(items)}), \
                 patch.object(keep, 'get_collection_delete_after_days', return_value=30):
                self.assertEqual([item['mediaServerId'] for item in build()[0]['items']],
                                 ['3', '4', '2', '1'])

    def test_library_overlaps_inventory_and_membership_without_sharing_session(self):
        libraries = [{'service': service, 'library_key': service, 'name': service}
                     for service in ('radarr', 'sonarr')]
        ready = threading.Barrier(3, timeout=3)

        def inventory(service, settings):
            self.assertEqual(settings('RADARR_URL'), 'http://snapshot')
            ready.wait()
            if service == 'sonarr':
                raise ValueError('offline')
            return []

        def membership():
            ready.wait()
            return {}

        with (
            keep.app.test_request_context('/library'),
            patch.object(keep, 'media_libraries', return_value=libraries),
            patch.object(keep, 'granted_library_keys', return_value={'radarr', 'sonarr'}),
            patch.object(keep, 'user_capabilities', return_value={'delete_any': True}),
            patch.object(keep, 'library_artwork_cache'),
            patch.object(keep, 'leaving_membership', side_effect=membership),
            patch.object(keep.media_services, 'list_media', side_effect=inventory),
        ):
            token = keep._settings_snapshot.set({'RADARR_URL': 'http://snapshot'})
            try:
                sections = keep.build_library_sections()
            finally:
                keep._settings_snapshot.reset(token)
        self.assertEqual([bool(section['error']) for section in sections], [False, True])

    def test_forecast_inventory_rechecks_visibility_without_rebuilding_cards(self):
        libraries = [dict(service='radarr', library_key='movies', path='/movies', name='Movies')]
        movies = [dict(id=i, tmdbId=i, path=f'/movies/{i}', hasFile=True, added='2026-01-01')
                  for i in range(1, 6)]
        membership = {
            ('movie', '1'): dict(state='leaving', collection_id=1, row={}),
            ('movie', '2'): dict(state='kept', collection_id=1, row={}),
            ('movie', '3'): None,  # Ambiguous membership cannot be estimated.
        }
        with (
            keep.app.test_request_context('/api/library/forecasts'),
            patch.object(keep, 'media_libraries', return_value=libraries),
            patch.object(keep, 'granted_library_keys', return_value={'movies'}),
            patch.object(keep, 'user_capabilities', return_value={'delete_media': True, 'delete_any': True}),
            patch.object(keep, 'title_access') as access,
            patch.object(keep.media_services, 'list_media', return_value=movies),
            patch.object(keep, 'leaving_membership', return_value=membership) as membership_check,
            patch.object(keep, 'library_artwork_cache') as artwork,
            patch.object(keep, 'get_collection_delete_after_days') as retention,
            patch.object(keep, 'library_bytes') as sizes,
        ):
            access.return_value.allows_item.side_effect = lambda service, key, item: item['id'] != 5
            inputs = []
            keep.build_library_sections(forecast_inputs=inputs)
            self.assertEqual(inputs, [('radarr', 4, 'movie', '4', '2026-01-01', None)])
            membership[('movie', '4')] = dict(state='leaving', collection_id=1, row={})
            inputs = []
            keep.build_library_sections(forecast_inputs=inputs)
            self.assertEqual(inputs, [])
            self.assertEqual(membership_check.call_count, 2)
            self.assertEqual(access.return_value.allows_item.call_count, 10)
            artwork.assert_not_called()
            retention.assert_not_called()
            sizes.assert_not_called()

    def test_forecasts_reuse_only_current_visible_inputs_and_rules(self):
        rows = [('radarr', 1, 'movie', '10', '2026-01-01', None)]
        rules = {1: {'sections': [[('views', 0)]]}}
        thresholds = {'movie': 85}
        jobs = {}
        dates = Future()

        def inventory(forecast_inputs):
            forecast_inputs.extend(rows)

        with (
            keep.app.test_request_context('/api/library/forecasts'),
            patch.object(keep, '_forecast_jobs', jobs),
            patch.object(keep._forecast_pool, 'submit', return_value=dates) as submit,
            patch.object(keep, 'user_capabilities', return_value={'delete_media': True, 'delete_any': True}),
            patch.object(keep, 'granted_library_keys', return_value={'radarr:1'}) as grants,
            patch.object(keep, 'connection_value', return_value='configured'),
            patch.object(keep, 'get_collections', return_value={1: 'Movies'}),
            patch.object(keep, 'build_library_sections', side_effect=inventory) as build,
            patch.object(keep.leaving_forecast, 'read_rules', return_value=rules),
            patch.object(keep.leaving_forecast, 'tautulli_thresholds', return_value=thresholds),
        ):
            keep.session['plex_user'] = {'id': 7}
            get = keep.library_forecasts
            self.assertEqual(get().json['state'], 'pending')
            self.assertEqual(get().json['state'], 'pending')
            self.assertEqual(build.call_count, 1)
            dates.set_result({rows[0]: 100})
            self.assertEqual(get().json['dates'], {'radarr:1': 100})
            self.assertEqual(submit.call_count, 1)
            thresholds['movie'] = 90
            self.assertEqual(get().json['state'], 'pending')
            rules[1]['sections'] = []
            self.assertEqual(get().json['state'], 'pending')
            rows[0] = ('radarr', 2, 'movie', '20', '2026-02-01', None)
            self.assertEqual(get().json['state'], 'pending')
            self.assertEqual(get().json['dates'], {})
            keep.session['plex_user'] = {'id': 8}
            self.assertEqual(get().json['state'], 'pending')
            grants.return_value = set()
            self.assertEqual(get(), ('', 403))
            self.assertEqual(submit.call_count, 5)

    def test_manage_library_only_renders_sections_and_links_with_items(self):
        item = {'id': 1, 'title': 'Alpha', 'year': 2026, 'service': 'radarr',
                'library_key': 'radarr:2', 'size': '1 GB', 'episode_count': None,
                'can_delete': True, 'badge': None}
        sections = [{'library_key': 'radarr:1', 'name': 'Empty', 'items': [],
                     'error': '', 'access_unavailable': False},
                    {'library_key': 'radarr:2', 'name': 'Movies', 'items': [item],
                     'error': '', 'access_unavailable': False}]
        page = self.library_page(sections)
        self.assertNotIn('<h2>Empty</h2>', page)
        self.assertEqual(re.findall(r'<section id="library-([^\"]+)"', page), ['1'])
        self.assertEqual(re.findall(r'href="#library-([^\"]+)"', page), ['1'])

    def test_library_alphabet_context_is_independent_for_each_rendered_section(self):
        def section(name, key, title, item_id):
            return {'library_key': key, 'name': name, 'error': '', 'access_unavailable': False,
                    'items': [{'id': item_id, 'title': title, 'year': 2026, 'service': 'radarr',
                               'library_key': key, 'size': '1 GB', 'episode_count': None,
                               'can_delete': True, 'badge': None}]}

        page = self.library_page([
            section('Movies & More', 'radarr:1', 'Alpha', 1),
            section('Shows', 'radarr:2', 'Zulu', 2),
        ])
        markup = AlphabetMarkup(page)
        self.assertEqual(list(markup.sections), ['library-1', 'library-2'])
        for section_id, name, title in (('library-1', 'Movies & More', 'Alpha'),
                                        ('library-2', 'Shows', 'Zulu')):
            rendered = markup.sections[section_id]
            self.assertEqual(rendered['titles'], [title])
            self.assertIn('data-alphabet-section', rendered['attrs'])
            self.assertEqual(rendered['headings'], [name])
        self.assertEqual(markup.category_links, ['#library-1', '#library-2'])
        self.assertNotIn('data-alphabet-nav', page)
        self.assertNotIn('alphabet-picker', page)
        self.assertEqual([src for src in markup.scripts if '/keep-alphabet.js?' in src],
                         [f'/static/keep-alphabet.js?v={keep.STATIC_VERSION}'])

    def test_manage_library_empty_and_unavailable_have_distinct_notes(self):
        section = {'library_key': 'radarr:1', 'name': 'Movies', 'items': [],
                   'error': '', 'access_unavailable': False}
        page = self.library_page([section])
        self.assertNotIn('class="section-nav"', page)
        self.assertNotIn('<section id="library-', page)
        self.assertNotRegex(page, r'id="browse-empty"[^>]* hidden')
        self.assertIn('No downloaded movies or shows are available here right now.', page)
        page = self.library_page([{**section, 'error': 'Offline'}])
        self.assertIn('Could not load Movies.', page)
        self.assertIn('role="alert"', page)
        self.assertRegex(page, r'id="browse-empty"[^>]* hidden')
        page = self.library_page([{**section, 'access_unavailable': True}])
        self.assertIn('Your requests can’t be verified right now', page)
        self.assertRegex(page, r'id="browse-empty"[^>]* hidden')

    def test_library_filter_resets_share_the_same_icon_and_label(self):
        page = self.library_page([])
        for name in ('clear-applied', 'clear-desk', 'clear-phone'):
            with self.subTest(name=name):
                self.assertEqual(page.count(f'id="{name}"'), 1)
                button = page.split(f'id="{name}"', 1)[1].split('</button>', 1)[0]
                self.assertIn('aria-hidden="true"', button)
                self.assertIn('</svg>', button)
                self.assertTrue(button.strip().endswith('Clear filters'))

    def test_no_matches_uses_a_separate_hidden_browse_note(self):
        for path in ('/', '/kept', '/library'):
            with self.subTest(path=path):
                page = self.library_page([]) if path == '/library' else self.page(path, [self.item])
                self.assertEqual(page.count('id="browse-empty"'), 1)
                self.assertEqual(page.count('id="search-empty"'), 1)
                note = page.split('id="search-empty"', 1)[1].split('</div>', 1)[0]
                self.assertRegex(note, r'class="empty browse-empty" role="status"[^>]* hidden>')
                self.assertIn('class="browse-empty-icon" src="/static/keep-icon.svg?', note)
                self.assertIn('<h2 data-browse-empty-title>Nothing made the cut</h2>', note)
                self.assertIn('Try a different search or remove a filter.' if path == '/library'
                              else 'Try a different title or year.', note)


if __name__ == '__main__':
    unittest.main()
