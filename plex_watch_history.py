"""Read Plex metadata and aggregate history without retaining playback records."""
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import requests

from leaving_forecast import (ForecastUnavailable, PLEX_COUNTS, _get_json, _positive_identifier,
                              fields, needs_tautulli, parse_date, tautulli_api)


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
        if path.startswith('/library/metadata/') and 'librarySectionID' in container:
            for row in rows:
                row.setdefault('librarySectionID', container['librarySectionID'])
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


# Shared bounds across simultaneous filter jobs. Never submit work back to the
# parent filter pool, which can already be busy serving both watch filters.
_plex_reads = ThreadPoolExecutor(max_workers=4, thread_name_prefix='watch-plex')
_tautulli_reads = ThreadPoolExecutor(max_workers=2, thread_name_prefix='watch-tautulli')


def _tautulli_pages(settings, deadline):
    """Check the total first, then consume a bounded window in offset order."""
    def fetch(start):
        if time.monotonic() >= deadline:
            raise ForecastUnavailable('Tautulli history timeout')
        data = tautulli_api(settings, 'get_history', start=start, length=300, grouping=0,
                            include_activity=0)
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise ForecastUnavailable('Missing Tautulli history')
        return _number(data.get('recordsFiltered')), data['data']

    total, first = fetch(0)
    if total > 300000 or len(first) > min(total, 300) or (total and not first):
        raise ForecastUnavailable('Incomplete Tautulli history')
    yield first
    if len(first) == total:
        return
    # A server returning fewer rows than requested may cap page lengths.
    # Keep advancing by the actual number returned on those servers.
    if len(first) < 300:
        start = len(first)
        while start < total:
            count, rows = fetch(start)
            if count != total or not 0 < len(rows) <= min(300, total - start):
                raise ForecastUnavailable('Incomplete Tautulli history')
            yield rows
            start += len(rows)
        return
    offsets = range(300, total, 300)
    for offset, (count, rows) in zip(offsets, _tautulli_reads.map(fetch, offsets, buffersize=2)):
        if count != total or len(rows) != min(300, total - offset):
            raise ForecastUnavailable('Incomplete Tautulli history')
        yield rows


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
    seen = set()
    for rows in _tautulli_pages(settings, deadline):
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
    return keys, guids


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


def _provider_ids(row, kind, show_ids):
    """Both watch filters use the same identity rules, independent of playback."""
    guids = {g['id'] for g in row.get('Guid') or []
             if isinstance(g, dict) and isinstance(g.get('id'), str)}
    tmdb = {g[7:] for g in guids if g.startswith('tmdb://')}
    if kind == 'movie':
        return tmdb
    tvdb = {g[7:] for g in guids if g.startswith('tvdb://')}
    # Only fall back when Plex omits TVDB entirely. Preserve multiple matches
    # so callers can mark ambiguous titles as unknown.
    if tvdb or not show_ids or len(tmdb) != 1:
        return tvdb
    key = next(iter(tmdb))
    return show_ids.get(key, set()) if _positive_identifier(key) == key else set()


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

    libraries = {}
    for section in sections:
        if not isinstance(section, dict):
            raise ForecastUnavailable('Invalid Plex library')
        kind = section.get('type')
        if kind not in targets:
            continue
        key = _number(section.get('key'), positive=True)
        if key in libraries:
            raise ForecastUnavailable('Repeated Plex library')
        libraries[key] = kind

    def scan(key):
        kind = libraries[key]
        show = kind == 'show'
        matches, seen, ambiguous = {}, set(), set()
        for row in _pages(settings, f'/library/sections/{key}/all',
                          {'type': 2 if show else 1, 'includeGuids': 1}, deadline):
            if row.get('type') != kind or str(row.get('librarySectionID', key)) != str(key):
                raise ForecastUnavailable('Unexpected Plex library item')
            plex_id = str(_number(row.get('ratingKey'), positive=True))
            if plex_id in seen:
                raise ForecastUnavailable('Repeated Plex library item')
            seen.add(plex_id)
            ids = _provider_ids(row, kind, show_ids)
            if len(ids) == 1:
                provider = next(iter(ids))
                if provider in targets[kind]:
                    matches[plex_id] = ((kind, provider), row.get('guid'), _marked_played(row),
                                        row.get('leafCount', 0))
            elif len(ids) > 1:
                ambiguous.update((kind, provider) for provider in ids.intersection(targets[kind]))
        watched = {}
        if matches:
            try:
                watched = history(settings, library=key, by_show=show, deadline=deadline, page_size=400)
            except requests.RequestException:
                watched = None
            except ValueError:
                # A failed rollup cannot establish absence. Verify each candidate directly.
                watched = {None: True}
        return key, matches, ambiguous, watched

    # Start Plex while Tautulli is paging through its own history. Do not
    # cache playback or share a result between accounts or filter selections.
    scans = _plex_reads.map(scan, libraries, buffersize=4)
    played, guids = _tautulli_plays(settings, deadline)
    check_episodes = any(guid.startswith('plex://episode/') for guid in guids)
    result, direct, episode_checks = {}, [], []

    def record(target, flag):
        # A play on any copy wins. An incomplete copy blocks a positive match.
        if target not in result or flag is False or result[target] is True:
            result[target] = flag

    for key, matches, ambiguous, watched in scans:
        for target in ambiguous:
            record(target, None)
        candidates = {}
        for plex_id, (target, guid, marked, count) in matches.items():
            if watched is None:
                record(target, None)
            elif marked or plex_id in played or guid in guids or plex_id in watched:
                record(target, False)
            else:
                candidates[plex_id] = count
        if not candidates:
            continue
        unresolved = None in watched
        if libraries[key] == 'show' and check_episodes:
            counts = {k: _number(v) for k, v in candidates.items()}
            episode_checks.append((key, counts, matches, unresolved))
        else:
            for plex_id in candidates:
                if unresolved:
                    direct.append((plex_id, matches[plex_id][0]))
                else:
                    record(matches[plex_id][0], True)

    def verify_episodes(task):
        key, counts, matches, unresolved = task
        episodes = _episode_matches(settings, key, counts, guids, deadline)
        return [(k, matches[k][0], episodes.get(k), unresolved) for k in counts]

    for batch in _plex_reads.map(verify_episodes, episode_checks, buffersize=4):
        for plex_id, target, played_episode, unresolved in batch:
            if played_episode is None:
                record(target, None)
            elif not played_episode and unresolved:
                direct.append((plex_id, target))
            else:
                record(target, not played_episode)

    def verify(item):
        plex_id, target = item
        try:
            return target, not history(settings, item=plex_id, deadline=deadline)
        except (ValueError, requests.RequestException):
            return target, None

    # Deleted items and missing parents are common in older libraries. Check
    # only unresolved copies and keep the number of in-flight rollups bounded.
    for target, flag in _plex_reads.map(verify, direct, buffersize=4):
        record(target, flag)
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


def personal_unwatched(settings, rows, deadline):
    """Read Plex's own viewer state in batches, using only the viewer's credential.

    A movie's zero viewCount is often omitted. Request only unplayed movies
    explicitly. A partially watched show can still have unplayed episodes, so
    require a positive episode inventory and an explicit zero viewedLeafCount.
    """
    base = settings('PLEX_SERVER_URL').rstrip('/')
    token = settings('PLEX_ADMIN_TOKEN')
    headers = {'Accept': 'application/json', 'X-Plex-Token': token}
    if not base or not token:
        raise ForecastUnavailable('Missing Plex viewer')
    catalog = _get_json(base + '/library/sections', headers).get('MediaContainer') or {}
    sections = catalog.get('Directory')
    if (not isinstance(sections, list) or _number(catalog.get('size')) != len(sections)
            or _number(catalog.get('totalSize', len(sections))) != len(sections)
            or _number(catalog.get('offset', 0))):
        raise ForecastUnavailable('Incomplete Plex libraries')

    # Map only the already authorized inventory. A shared account may see
    # different copies of the same title in different libraries.
    wanted, show_ids = {}, {}
    for key, (kind, external, tmdb, allowed) in rows.items():
        if kind in ('movie', 'show') and _positive_identifier(external) == external:
            wanted.setdefault((kind, external), []).append((key, allowed))
            if kind == 'show' and tmdb:
                show_ids.setdefault(tmdb, set()).add(external)
    libraries, sources = set(), []
    for section in sections:
        kind = section.get('type')
        sid = str(_number(section.get('key'), positive=True))
        if sid in libraries:
            raise ForecastUnavailable('Repeated Plex section')
        libraries.add(sid)
        if not any(k == kind and any(scope is None or sid in scope for _, scope in entries)
                   for (k, _), entries in wanted.items()):
            continue
        sources.append((sid, kind))

    def scan(source):
        sid, kind = source
        seen, flags = set(), {}
        params = {'type': 1 if kind == 'movie' else 2, 'includeGuids': 1, 'includeUserState': 1}
        path = '/library/sections/' + sid + '/all'
        movies = {}
        for row in _pages(settings, path, params, deadline):
            rid = str(_number(row.get('ratingKey'), positive=True))
            if rid in seen or row.get('type') != kind or str(row.get('librarySectionID', sid)) != sid:
                raise ForecastUnavailable('Unexpected Plex item')
            seen.add(rid)
            ids = _provider_ids(row, kind, show_ids)
            matches = [k for external in ids for k, scope in wanted.get((kind, external), ())
                       if scope is None or sid in scope]
            if not matches:
                continue
            if len(ids) != 1:
                flag = None
            elif _marked_played(row):
                flag = False
            elif kind == 'show':
                flag = True if (_number(row.get('leafCount', 0)) and
                                row.get('viewedLeafCount') is not None) else None
            elif 'viewCount' in row:
                flag = True
            else:
                movies[rid] = matches
                continue
            for key in matches:
                if key not in flags or flag is False or flags[key] is True:
                    flags[key] = flag
        if movies:
            # Keep missing evidence distinct from a known played title.
            unwatched = set()
            for row in _pages(settings, path, {**params, 'unwatched': 1}, deadline):
                rid = str(_number(row.get('ratingKey'), positive=True))
                if (row.get('type') != 'movie' or str(row.get('librarySectionID', sid)) != sid
                        or rid not in seen or rid in unwatched or _number(row.get('viewCount', 0))):
                    raise ForecastUnavailable('Unexpected Plex watch filter response')
                unwatched.add(rid)
            for rid, matches in movies.items():
                for key in matches:
                    if key not in flags or flags[key] is True:
                        flags[key] = rid in unwatched
        return seen, flags

    seen, flags = set(), {}
    for ids, values in _plex_reads.map(scan, sources, buffersize=4):
        if not seen.isdisjoint(ids):
            raise ForecastUnavailable('Repeated Plex item across libraries')
        seen.update(ids)
        for key, flag in values.items():
            if key not in flags or flag is False or flags[key] is True:
                flags[key] = flag
    return {key: flag for key, flag in flags.items() if flag is not None}


def _holder_plex_play(settings, key, show, account, cutoff, now, deadline):
    params = {'metadataItemID': key, 'sort': 'viewedAt:desc'}
    latest = None
    for row in _pages(settings, '/status/sessions/history/all', params, deadline):
        if str(row.get('accountID')) != account:
            continue
        if show:
            parent = _positive_identifier(row.get('grandparentRatingKey'))
            path = row.get('grandparentKey')
            if path is not None and path != '/library/metadata/' + key:
                continue
            if (row.get('type') != 'episode' or not _positive_identifier(row.get('ratingKey')) or
                    (parent is not None and parent != key) or (not parent and not path)):
                continue
        elif row.get('type') != 'movie' or str(row.get('ratingKey')) != key:
            continue
        stamp = parse_date(_number(row.get('viewedAt'), positive=True))
        if cutoff < stamp <= now and (latest is None or stamp > latest):
            latest = stamp
    return latest


def _holder_tautulli_play(settings, key, show, uid, override, cutoff, now, deadline):
    identity = tautulli_api(settings, 'get_server_identity')
    if not settings('PLEX_MACHINE_IDENTIFIER') or identity.get('machine_identifier') != settings('PLEX_MACHINE_IDENTIFIER'):
        raise ForecastUnavailable('Tautulli server mismatch')
    if override is not None and not 1 <= _number(override) <= 100:
        raise ForecastUnavailable('Invalid Tautulli threshold')
    scope = 'grandparent_rating_key' if show else 'rating_key'
    seen, total, latest = set(), None, None
    while len(seen) < 5000 and time.monotonic() < deadline:
        data = tautulli_api(settings, 'get_history', start=len(seen), length=100, grouping=0,
                            include_activity=0, **{scope: key})
        rows, count = data.get('data'), _number(data.get('recordsFiltered'))
        if (not isinstance(rows, list) or len(rows) > 100 or len(seen) + len(rows) > count or
                (total is not None and count != total) or (not rows and count)):
            break
        total = count
        for row in rows:
            event = _number(row.get('row_id'), positive=True)
            if event in seen or str(row.get(scope)) != key or row.get('media_type') != ('episode' if show else 'movie'):
                raise ForecastUnavailable('Unexpected Tautulli history')
            seen.add(event)
            if str(row.get('user_id')) != uid:
                continue
            if override is None:
                watched = str(row.get('watched_status')) == '1'
            else:
                watched = int(override) <= _number(row.get('percent_complete')) <= 100
            if watched:
                start = parse_date(_number(row.get('started'), positive=True))
                end = parse_date(_number(row.get('stopped'), positive=True))
                if cutoff < start < end <= now and (latest is None or end > latest):
                    latest = end
        if len(seen) == total:
            return latest
    raise ForecastUnavailable('Incomplete Tautulli history')


def holder_playback(settings, group, key, uid, admin_id, cutoff, now, deadline):
    """Return qualifying times for this decision only. Never persist playback."""
    show = group['kind'] == 'tv'
    items = list(_pages(settings, '/library/metadata/' + key, {}, deadline))
    if (len(items) != 1 or str(items[0].get('ratingKey')) != key or
            items[0].get('type') != ('show' if show else 'movie') or
            str(items[0].get('librarySectionID')) != group['library_id']):
        raise ForecastUnavailable('Plex title changed')
    plays = {}
    if fields(group) & (PLEX_COUNTS | {'plex_last'}):
        # Plex Media Server reserves account 1 for its own administrator.
        if uid == '1' and uid != admin_id:
            raise ForecastUnavailable('Ambiguous Plex account')
        plays['plex'] = _holder_plex_play(settings, key, show, '1' if uid == admin_id else uid,
                                          cutoff, now, deadline)
    if needs_tautulli(group):
        plays['tautulli'] = _holder_tautulli_play(settings, key, show, uid, group['watch_override'],
                                                 cutoff, now, deadline)
    return items[0], plays if plays and all(plays.values()) else {}
