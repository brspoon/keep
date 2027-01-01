"""Render the real browsing templates against an isolated, offline test database."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from flask import render_template

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (1, 2)]
from test_keep import KeepTests, keep, seed_local_sections


def render_pages():
    case = KeepTests()
    case.setUp()
    try:
        with case.client.session_transaction() as session:
            session['plex_user'] = {'id': 7, 'username': 'Alex', 'thumb': ''}
        sections, groups = [], []
        for index, (name, service, kind) in enumerate(
                [('Movies', 'radarr', 'movie'), ('Shows', 'sonarr', 'show')], 1):
            library, browse = [], []
            for number in range(1, 13):
                key = index * 100 + number
                title = f'{name} {number:02}'
                library.append(dict(id=key, service=service, title=title, year=2026,
                                    can_delete=True, library_key=str(index), bytes=2**30,
                                    size='1 GB', added='', badge=None))
                browse.append(dict(id=key, mediaServerId=str(key), days_left=4, can_manage=True,
                                   keep_next_temporary=datetime.now(timezone.utc),
                                   mediaData=dict(title=title, year=2026, type=kind),
                                   image_path=f'/poster/{key}'))
            sections.append(dict(name=name, library_key=str(index), items=library, storage='12 GB'))
            groups.append(dict(id=index, name=name + ' Leaving Plex Soon', items=browse))
        pages = {}
        seed_local_sections()
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Unexpected network')), \
                patch.object(keep, 'announcement_seen', return_value=True), \
                patch.object(keep.keep_address, 'view', return_value=dict(
                    current='http://keep.test:5000', local='http://keep.test:5000', public=False)), \
                patch.object(keep, 'build_library_sections', return_value=sections), \
                patch.object(keep, 'granted_library_keys', return_value=['radarr:1', 'sonarr:1']), \
                patch.object(keep, 'browse_lists', return_value=({}, {})), \
                patch.object(keep, 'build_review_collections', return_value=groups), \
                patch.object(keep, 'build_kept_collections', return_value=groups):
            for path in ['/', '/kept', '/library', '/preferences?fragment=1', '/settings/api-reference',
                         '/settings/general', '/settings/users', '/help']:
                result = case.client.get(path)
                assert result.status_code == 200, (path, result.status_code)
                pages[path] = result.get_data(as_text=True)
        with keep.app.test_request_context():
            history = dict(freshness='current', label='Requested by Alex', state='known')
            for kind, title in [('movie', 'Movies 01'), ('tv', 'Shows 01')]:
                details = dict(title=title, kind=kind, year=2026, runtime='2h 7m', genres=['Adventure'],
                               overview='An expedition to an island.' if kind == 'movie' else
                               'A team of explorers searches for a lost city. ' * 32,
                               seasons=[dict(number=n, history=history) for n in range(1, 13)])
                pages[kind] = render_template('title_details.html', details=details, history=history,
                                              title_status={}, show_requests=True,
                                              status_pending=True, status_url='/live')
            pages['/live'] = render_template('title_details_status.html', details=details,
                                             title_status=dict(state='leaving', days=4,
                                                               played='2026-12-10', viewer='Alex'))
            details['overview'] = 'An expedition to an island.'
            pages['library_series'] = render_template('title_details.html', details=details, history=history,
                title_status={}, show_requests=True, status_pending=True, status_url='/live')
            pages['forecast'] = render_template('title_details_status.html', details=details,
                keep_status='Not kept', title_status=dict(state='', played='2026-12-10', viewer='Alex',
                    forecast=dict(days=0, eligible_at='2026-12-11T00:00:00Z')))
            status = dict(state='leaving', days=None)
            pages['unscheduled'] = render_template('title_details.html', details=details,
                title_status=status, show_requests=False, status_pending=True, status_url='/live')
            pages['facts'] = render_template('title_details_status.html', details=details, title_status=status)
        return pages
    finally:
        case.doCleanups()


if __name__ == '__main__':
    print(json.dumps(render_pages()))
