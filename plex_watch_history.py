"""Read Plex metadata and aggregate history without retaining playback records."""
import time
from urllib.parse import urlencode

import requests

from leaving_forecast import ForecastUnavailable, _get_json, _positive_identifier, tautulli_api


def _number(value, *, positive=False):
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit():
        raise ForecastUnavailable('Invalid Plex number')
    number = int(value)
    if positive and not number:
        raise ForecastUnavailable('Missing Plex identifier or date')
    return number


def _pages(settings, path, params, deadline, *, page_size=100):
    base, token = settings('PLEX_SERVER_URL'), settings('PLEX_ADMIN_TOKEN')
    if not base or not token:
        raise ForecastUnavailable('Plex unavailable')
    headers = {'Accept': 'application/json', 'X-Plex-Token': token}
    offset, total = 0, None
    for _ in range(100):
        if time.monotonic() >= deadline:
            break
        query = urlencode({**params, 'X-Plex-Container-Start': offset, 'X-Plex-Container-Size': page_size})
        data = _get_json(base.rstrip('/') + path + '?' + query, headers)
        container = data.get('MediaContainer') if isinstance(data, dict) else None
        if not isinstance(container, dict):
            raise ForecastUnavailable('Invalid Plex response')
        rows = container.get('Metadata', [])
        size = _number(container.get('size'))
        if path == '/status/sessions/history/all' and 'totalSize' not in container:
            raise ForecastUnavailable('Unverifiable Plex history total')
        count = _number(container.get('totalSize', size))
        if (not isinstance(rows, list) or len(rows) != size or
                any(not isinstance(row, dict) for row in rows) or
                _number(container.get('offset', 0)) != offset or
                (total is not None and count != total) or offset + size > count or
                ('totalSize' not in container and size >= page_size)):
            raise ForecastUnavailable('Incomplete Plex response')
        yield from rows
        total = count
        offset += size
        if offset == total:
            return
        if not size:
            break
    raise ForecastUnavailable('Incomplete Plex pagination')


def last_episode_added(root):
    """Maintainerr uses the last numbered episode of the highest season."""
    episodes = root.findall('Video')
    if (not episodes or _number(root.get('offset', 0)) != 0 or
            any(_number(root.get(field, len(episodes))) != len(episodes)
                for field in ('size', 'totalSize'))):
        raise ForecastUnavailable('Incomplete Plex episode list')

    def position(episode):
        return _number(episode.get('parentIndex')), _number(episode.get('index'))

    latest = max(episodes, key=position)
    return _number(latest.get('addedAt'), positive=True)


def history(settings, *, library=None, item=None, deadline=None, by_show=False, page_size=100):
    """Leaf rating key -> (play count, latest timestamp), including all accounts."""
    key, value = ('librarySectionID', library) if library is not None else ('metadataItemID', item)
    params = {'sort': 'viewedAt:desc', key: _number(value, positive=True)}
    summary = {}
    seen = set()
    for row in _pages(settings, '/status/sessions/history/all', params, deadline or time.monotonic() + 10,
                      page_size=page_size):
        # Plex retains plays after a library item disappears. They still
        # count for the show's last view, but cannot match a current episode.
        if 'ratingKey' not in row and 'key' not in row and row.get('historyKey'):
            leaf = None
        else:
            leaf = str(_number(row.get('ratingKey'), positive=True))
        if by_show:
            leaf = _positive_identifier(row.get('grandparentRatingKey'))
            # Plex also returns the show as a metadata path without a rating key.
            path = row.get('grandparentKey')
            if not leaf and isinstance(path, str) and path.startswith('/library/metadata/'):
                leaf = _positive_identifier(path.removeprefix('/library/metadata/'))
        stamp = _number(row.get('viewedAt'), positive=True)
        if 'historyKey' in row:
            event = str(row['historyKey'])
            if event in seen:
                raise ForecastUnavailable('Repeated Plex history entry')
            seen.add(event)
        count, latest = summary.get(leaf, (0, 0))
        summary[leaf] = (count + 1, max(latest, stamp))
    return summary


def inputs(settings, plex_id, kind, fields, snapshot=None):
    key = _positive_identifier(plex_id)
    if not key:
        raise ForecastUnavailable('Invalid Plex item')
    path = '/library/metadata/' + key
    deadline = time.monotonic() + 10
    values = {}
    if fields & {'plex_added', 'plex_last', 'plex_views', 'plex_watched', 'plex_marked'}:
        rows = list(_pages(settings, path, {}, deadline))
        if (len(rows) != 1 or str(rows[0].get('ratingKey')) != key or
                rows[0].get('type') != ('movie' if kind == 'movie' else 'show')):
            raise ForecastUnavailable('Plex metadata mismatch')
        metadata = rows[0]
        if 'plex_added' in fields:
            values['plex_added'] = _number(metadata.get('addedAt'), positive=True)
        if 'plex_marked' in fields:
            values['plex_marked'] = _number(metadata.get('viewedLeafCount', 0))

    # Ask Plex for the show rollup directly. Deleted episodes may still have history.
    direct = None
    if fields & {'plex_last', 'plex_views', 'plex_watched'}:
        if kind == 'movie' and snapshot is not None:
            count, latest = snapshot.get(key, (0, 0))
        else:
            direct = history(settings, item=key, deadline=deadline)
            if kind == 'movie' and set(direct) - {key}:
                raise ForecastUnavailable('Unexpected movie history')
            count = sum(n for n, _ in direct.values())
            latest = max((stamp for _, stamp in direct.values()), default=0)
        if 'plex_last' in fields:
            values['plex_last'] = max(latest, _number(metadata.get('lastViewedAt', 0))) or None
        if fields & {'plex_views', 'plex_watched'}:
            values['plex_views'] = max(count, _number(metadata.get('viewCount', 0)))
            values['plex_watched'] = int(values['plex_views'] > 0)

    if fields & {'plex_episodes', 'plex_plays'}:
        events = snapshot if snapshot is not None else direct
        if events is None:
            events = history(settings, item=key, deadline=deadline)
        episodes = set()
        for row in _pages(settings, path + '/allLeaves', {}, deadline):
            leaf = str(_number(row.get('ratingKey'), positive=True))
            if row.get('type') != 'episode' or leaf in episodes:
                raise ForecastUnavailable('Invalid Plex episode')
            episodes.add(leaf)
        values['plex_episodes'] = len(episodes.intersection(events))
        values['plex_plays'] = sum(events[leaf][0] for leaf in episodes if leaf in events)
    return values


def _tautulli_plays(settings, deadline):
    """Collect playback identifiers only. Even an unfinished play rules out 'never'."""
    keys, guids = set(), set()
    if not (settings('TAUTULLI_URL') or settings('TAUTULLI_API_KEY')):
        return keys, guids
    identity = tautulli_api(settings, 'get_server_identity')
    server = settings('PLEX_MACHINE_IDENTIFIER')
    if not server or not isinstance(identity, dict) or identity.get('machine_identifier') != server:
        raise ForecastUnavailable('Tautulli server mismatch')

    # Read across users and libraries, including plays predating a re-import.
    # Ungrouped history has one unique row ID per event.
    seen, total = set(), None
    while len(seen) < 300000 and time.monotonic() < deadline:
        data = tautulli_api(settings, 'get_history', start=len(seen), length=300, grouping=0,
                            include_activity=0)
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise ForecastUnavailable('Missing Tautulli history')
        count = _number(data.get('recordsFiltered'))
        rows = data['data']
        if ((total is not None and count != total) or len(rows) > 300 or
                len(seen) + len(rows) > count or (not rows and len(seen) != count)):
            raise ForecastUnavailable('Incomplete Tautulli history')
        total = count
        for row in rows:
            if not isinstance(row, dict) or not row.get('media_type'):
                raise ForecastUnavailable('Invalid Tautulli history')
            event = _number(row.get('row_id'), positive=True)
            if event in seen:
                raise ForecastUnavailable('Repeated Tautulli history entry')
            seen.add(event)
            kind = row['media_type']
            if kind not in ('movie', 'episode'):
                continue
            key = _positive_identifier(row.get('rating_key' if kind == 'movie' else 'grandparent_rating_key'))
            guid = row.get('guid')
            if key:
                keys.add(key)
            if isinstance(guid, str) and guid.startswith('plex://' + kind + '/'):
                guids.add(guid)
            elif not key:
                raise ForecastUnavailable('Unidentified Tautulli play')
        if len(seen) == total:
            return keys, guids
    raise ForecastUnavailable('Incomplete Tautulli pagination')


def _episode_matches(settings, section, shows, guids, deadline):
    # When a series is removed and re-added, both show and episode keys can
    # change. An episode GUID still identifies the same episode across imports.
    result = {}
    ids = list(shows)
    for start in range(0, len(ids), 32):
        batch = ids[start:start + 32]
        episodes = {key: set() for key in batch}
        played = set()
        try:
            params = {'type': 4, 'show.id': ','.join(batch), 'includeMedia': 0}
            for row in _pages(settings, f'/library/sections/{section}/all', params, deadline, page_size=200):
                key = _positive_identifier(row.get('grandparentRatingKey'))
                if row.get('type') != 'episode' or key not in episodes:
                    raise ForecastUnavailable('Unexpected episode')
                episodes[key].add(_number(row.get('ratingKey'), positive=True))
                if row.get('guid') in guids or _marked_played(row):
                    played.add(key)
            for key, leaves in episodes.items():
                if leaves and len(leaves) == shows[key]:
                    result[key] = key in played
        except (ValueError, requests.RequestException):
            continue
    return result


def _marked_played(row):
    return any(_number(row.get(field, 0)) for field in (
        'viewCount', 'viewedLeafCount', 'lastViewedAt', 'viewOffset'))


def never_watched(settings, targets, deadline, *, show_ids=None):
    """Return only server-wide booleans. Every matching copy must have complete history."""
    base, token = settings('PLEX_SERVER_URL'), settings('PLEX_ADMIN_TOKEN')
    if not base or not token:
        raise ForecastUnavailable('Plex unavailable')
    response = _get_json(base.rstrip('/') + '/library/sections',
                         {'Accept': 'application/json', 'X-Plex-Token': token})
    catalog = response.get('MediaContainer') or {}
    sections = catalog.get('Directory')
    if (not isinstance(sections, list) or len(sections) != _number(catalog.get('size'))
            or _number(catalog.get('totalSize', len(sections))) != len(sections)
            or _number(catalog.get('offset', 0))):
        raise ForecastUnavailable('Incomplete Plex library list')

    played, guids = _tautulli_plays(settings, deadline)
    check_episodes = any(guid.startswith('plex://episode/') for guid in guids)
    result, seen_sections = {}, set()
    for section in sections:
        if not isinstance(section, dict):
            raise ForecastUnavailable('Invalid Plex library list')
        kind = section.get('type')
        if kind not in targets:
            continue
        key = _number(section.get('key'), positive=True)
        if key in seen_sections:
            raise ForecastUnavailable('Repeated Plex library')
        seen_sections.add(key)
        show = kind == 'show'
        prefix = 'tvdb://' if show else 'tmdb://'
        matches, seen, marked, counts = {}, set(), set(), {}
        for row in _pages(settings, f'/library/sections/{key}/all',
                          {'type': 2 if show else 1, 'includeGuids': 1}, deadline):
            if row.get('type') != kind or str(row.get('librarySectionID', key)) != str(key):
                raise ForecastUnavailable('Unexpected Plex library item')
            plex_id = str(_number(row.get('ratingKey'), positive=True))
            if plex_id in seen:
                raise ForecastUnavailable('Repeated Plex library item')
            seen.add(plex_id)
            ids = {guid['id'][len(prefix):] for guid in row.get('Guid') or []
                   if isinstance(guid, dict) and str(guid.get('id')).startswith(prefix)}
            # Some Plex shows have only a TMDB ID. Never override a TVDB match
            # or infer identity from a title that could also belong to a remake.
            if show and not ids and show_ids:
                for guid in row.get('Guid') or []:
                    value = guid.get('id') if isinstance(guid, dict) else None
                    if isinstance(value, str) and value.startswith('tmdb://'):
                        ids.update(show_ids.get(value[7:], ()))
            if len(ids) == 1:
                provider = ids.pop()
                if provider in targets[kind]:
                    matches[plex_id] = (kind, provider)
                    if plex_id in played or row.get('guid') in guids or _marked_played(row):
                        marked.add(plex_id)
                    elif show and check_episodes:
                        counts[plex_id] = _number(row.get('leafCount', 0))
            elif len(ids) > 1:
                for provider in ids.intersection(targets[kind]):
                    result[kind, provider] = None
        if not matches:
            continue
        try:
            watched = history(settings, library=key, by_show=show, deadline=deadline, page_size=400)
        except requests.RequestException:
            for target in matches.values():
                result[target] = None
            continue
        except ValueError:
            # A library history that hit the pagination limit cannot prove no plays.
            watched = {None: True}
        candidates = {k: count for k, count in counts.items() if k not in watched}
        episodes = _episode_matches(settings, key, candidates, guids, deadline)
        for plex_id, target in matches.items():
            unseen = plex_id not in marked and plex_id not in watched
            if unseen and plex_id in candidates:
                unseen = not episodes[plex_id] if plex_id in episodes else None
            try:
                if unseen and None in watched:
                    # A deleted item or missing parent requires a direct rollup.
                    unseen = not history(settings, item=plex_id, deadline=deadline)
            except (ValueError, requests.RequestException):
                unseen = None
            # A play on any copy wins. Otherwise one incomplete copy rules out
            # a positive "never watched" match even if another has zero plays.
            if target not in result or unseen is False or result[target] is True:
                result[target] = unseen
    return {target: flag for target, flag in result.items() if flag is not None}


def _part_bytes(rows):
    """A multi-episode file can occur on several Plex episode records."""
    parts = {}
    for row in rows:
        if not row.get('Media'):
            raise ForecastUnavailable('Missing Plex media')
        for media in row['Media']:
            if not media.get('Part'):
                raise ForecastUnavailable('Missing Plex file')
            for part in media['Part']:
                identity = part.get('file') or _number(part.get('id'), positive=True)
                size = _number(part.get('size'))
                if parts.setdefault(identity, size) != size:
                    raise ForecastUnavailable('Conflicting file sizes')
    if not parts:
        raise ForecastUnavailable('No files')
    return sum(parts.values())


def browse_sizes(settings, keys, deadline):
    """Resolve visible movie and show IDs in batches, without exposing file paths."""
    result = {}
    shows = []
    ids = sorted({key for key in keys if _positive_identifier(key) == key})
    for start in range(0, len(ids), 32):
        batch = ids[start:start + 32]
        try:
            rows = list(_pages(settings, '/library/metadata/' + ','.join(batch), {}, deadline))
        except (ValueError, requests.RequestException):
            continue
        for row in rows:
            key = str(row.get('ratingKey'))
            if key not in batch:
                continue
            if row.get('type') == 'show':
                shows.append(key)
            elif row.get('type') == 'movie':
                try:
                    result[key] = _part_bytes([row])
                except (TypeError, AttributeError, ValueError):
                    pass
    for key in shows:
        if time.monotonic() >= deadline:
            break
        try:
            rows = list(_pages(settings, f'/library/metadata/{key}/allLeaves', {}, deadline))
            if all(row.get('type') == 'episode' and str(row.get('grandparentRatingKey')) == key for row in rows):
                result[key] = _part_bytes(rows)
        except (TypeError, AttributeError, ValueError, requests.RequestException):
            continue
    return result
