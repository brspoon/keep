"""Read Plex metadata and aggregate history without retaining playback records."""
import time
from urllib.parse import urlencode

import requests

from leaving_forecast import ForecastUnavailable, _get_json, _positive_identifier


def _number(value, *, positive=False):
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit():
        raise ForecastUnavailable('Invalid Plex number')
    number = int(value)
    if positive and not number:
        raise ForecastUnavailable('Missing Plex identifier or date')
    return number


def _pages(settings, path, params, deadline):
    base, token = settings('PLEX_SERVER_URL'), settings('PLEX_ADMIN_TOKEN')
    if not base or not token:
        raise ForecastUnavailable('Plex unavailable')
    headers = {'Accept': 'application/json', 'X-Plex-Token': token}
    offset, total = 0, None
    for _ in range(100):
        if time.monotonic() >= deadline:
            break
        query = urlencode({**params, 'X-Plex-Container-Start': offset, 'X-Plex-Container-Size': 100})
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
                ('totalSize' not in container and size >= 100)):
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


def history(settings, *, library=None, item=None, deadline=None):
    """Leaf rating key -> (play count, latest timestamp), including all accounts."""
    key, value = ('librarySectionID', library) if library is not None else ('metadataItemID', item)
    params = {'sort': 'viewedAt:desc', key: _number(value, positive=True)}
    summary = {}
    seen = set()
    for row in _pages(settings, '/status/sessions/history/all', params, deadline or time.monotonic() + 10):
        # Plex retains plays after a library item disappears. They still
        # count for the show's last view, but cannot match a current episode.
        if 'ratingKey' not in row and 'key' not in row and row.get('historyKey'):
            leaf = None
        else:
            leaf = str(_number(row.get('ratingKey'), positive=True))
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
