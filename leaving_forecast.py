"""Read-only, bounded interpretation of the configured Leaving rules.

Only simple OR-of-AND date and zero-view rules are forecastable. Unknown rule
shapes and missing inputs never become a reassuring countdown.
"""
import json
import math
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import requests

PLEX_LOOKUP_PAGE_SIZE = 100
PLEX_LOOKUP_MAX_PAGES = 100
PLEX_LOOKUP_SECONDS = 10


class ForecastUnavailable(ValueError):
    pass


def _get_json(url, headers=None):
    with requests.get(url, headers=headers or {}, timeout=(3, 7),
                      allow_redirects=False, stream=True) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ForecastUnavailable('Service did not return success')
        body = bytearray()
        for chunk in response.iter_content(16384):
            body.extend(chunk)
            if len(body) > 1024 * 1024:
                raise ForecastUnavailable('Service response is too large')
    return json.loads(body)


def tautulli_api(settings, command, **params):
    base, key = settings('TAUTULLI_URL'), settings('TAUTULLI_API_KEY')
    if not base or not key:
        raise ForecastUnavailable('Tautulli is not connected')
    payload = _get_json(base + '/api/v2?' + urlencode({'cmd': command, **params}),
                        {'X-Api-Key': key})
    envelope = payload.get('response') if isinstance(payload, dict) else None
    if not isinstance(envelope, dict) or envelope.get('result') != 'success':
        raise ForecastUnavailable('Tautulli could not return playback data')
    return envelope.get('data')


def tautulli_thresholds(settings):
    data = tautulli_api(settings, 'get_settings', key='Monitoring')
    if not isinstance(data, dict):
        raise ForecastUnavailable('Tautulli settings are unavailable')
    monitoring = data.get('Monitoring', data)
    try:
        values = {kind: int(monitoring[key]) for kind, key in
                  (('movie', 'movie_watched_percent'), ('tv', 'tv_watched_percent'))}
    except (KeyError, ValueError, TypeError):
        raise ForecastUnavailable('Tautulli watched thresholds are unavailable') from None
    if any(not 1 <= number <= 100 for number in values.values()):
        raise ForecastUnavailable('Invalid Tautulli watched threshold')
    return values


def watched_history(settings, plex_id, kind, threshold, *, last_viewed=False, override=None):
    """Return complete qualifying history, or fail rather than call it unwatched."""
    if not str(plex_id).isdigit():
        raise ForecastUnavailable('Missing Plex media ID')
    scope = 'grandparent_rating_key' if kind == 'tv' else 'rating_key'
    # Maintainerr's lastViewedAt uses the server's grouping and watched
    # status. Only a collection override selects a percentage comparison.
    query = {scope: plex_id}
    if not last_viewed:
        query['grouping'] = 1
    use_status = last_viewed and override is None
    key = 'watched_status' if use_status else 'percent_complete'
    minimum, maximum = (1, 1) if use_status else (threshold, 100)
    rows = []
    for start in range(0, 5000, 100):
        data = tautulli_api(settings, 'get_history', **query, start=start, length=100)
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise ForecastUnavailable('Incomplete Tautulli history')
        page = data['data']
        if len(page) > 100:
            raise ForecastUnavailable('Invalid Tautulli history page')
        for row in page:
            if not isinstance(row, dict) or str(row.get(scope)) != str(plex_id):
                raise ForecastUnavailable('Unexpected Tautulli history item')
            value = row.get(key)
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                raise ForecastUnavailable('Playback evidence unavailable') from None
            if isinstance(value, bool) or not 0 <= number <= maximum:
                raise ForecastUnavailable('Invalid playback evidence')
            if number >= minimum:
                rows.append(row)
        total = data.get('recordsFiltered')
        if type(total) is int and start + len(page) >= total:
            return rows
        if len(page) < 100:
            if type(total) is int:
                raise ForecastUnavailable('Incomplete Tautulli history page')
            return rows
    raise ForecastUnavailable('Tautulli history exceeds lookup limit')


def latest_watch(rows, *, require_stop):
    """History order and session dates can disagree with a grouped play's end."""
    now = datetime.now(timezone.utc).timestamp()
    latest, viewer, percent = 0, None, None
    for row in rows:
        stopped = row.get('stopped')
        if isinstance(stopped, str) and stopped.isascii() and stopped.isdigit():
            stopped = int(stopped)
        if type(stopped) not in (int, float) or not 0 < stopped <= now:
            if require_stop:
                raise ForecastUnavailable('Playback stop unavailable')
            return None, None, None  # The count alone is still usable.
        if stopped > latest:
            latest = stopped
            viewer = str(row.get('friendly_name') or row.get('user') or 'A viewer')[:80]
            try:
                percent = float(row.get('percent_complete'))
            except (TypeError, ValueError, OverflowError):
                percent = None
    return parse_date(latest) if latest else None, viewer, percent


def read_rules(settings, collection_ids, *, jellyfin=False):
    base = settings('MAINTAINERR_URL')
    if not base:
        raise ForecastUnavailable('Maintainerr is not connected')
    payload = _get_json(base + '/api/rules')
    if not isinstance(payload, list) or len(payload) > 200:
        raise ForecastUnavailable('Invalid Maintainerr rule list')
    wanted = {int(cid) for cid in collection_ids}
    provider = 'jellyfin' if jellyfin else 'plex'
    groups = {}
    for group in payload:
        if not isinstance(group, dict) or group.get('collectionId') not in wanted:
            continue
        cid = group['collectionId']
        if cid in groups:
            raise ForecastUnavailable('Ambiguous collection')
        try:
            if not group.get('isActive') or not group.get('useRules'):
                raise ForecastUnavailable('Inactive collection')
            if group.get('mediaServerType', provider) != provider:
                raise ForecastUnavailable('Rule belongs to another media server')
            groups[cid] = parse_group(group, jellyfin=jellyfin)
        except ForecastUnavailable:
            # Retain the library for ambiguity checks even when its rules cannot run.
            groups[cid] = {'kind': {'movie': 'movie', 'show': 'tv'}.get(group.get('dataType')),
                           'library_id': str(group.get('libraryId') or ''), 'sections': []}
    if set(groups) != wanted:
        raise ForecastUnavailable('A selected collection has no active rule')
    return groups


def _positive_identifier(value):
    if type(value) not in (int, str):
        return None
    value = str(value)
    return str(int(value)) if value.isascii() and value.isdigit() and int(value) > 0 else None


def find_plex_media(settings, groups, kind, external_id, *, tmdb_id=None):
    """Require one provider-ID match across complete selected library inventories."""
    external_id = _positive_identifier(external_id)
    if kind not in ('movie', 'tv') or external_id is None:
        return None
    return match_plex_media(plex_media_index(settings, groups, kind), external_id, tmdb_id)


def match_plex_media(index, external_id, tmdb_id=None):
    primary, fallback = index
    key = _positive_identifier(external_id)
    if key is None or key in primary:
        # An ambiguous TVDB match must never be resolved by a secondary ID.
        return primary.get(key)
    return fallback.get(_positive_identifier(tmdb_id))


def plex_media_index(settings, groups, kind):
    '''Map unambiguous provider IDs after validating every inventory page.'''
    field = 'tmdb' if kind == 'movie' else 'tvdb'
    media_type = 'movie' if kind == 'movie' else 'show'
    deadline = time.monotonic() + PLEX_LOOKUP_SECONDS
    pages = 0
    libraries = {}
    matches, fallback = {}, {}
    for cid, group in groups.items():
        if group['kind'] != kind:
            continue
        library_id = _positive_identifier(group['library_id'])
        if library_id is None:
            raise ForecastUnavailable('Invalid selected Plex library')
        if library_id not in libraries:
            page, offset, total = 1, 0, None
            seen = set()
            library_matches = []
            while total is None or offset < total:
                if pages >= PLEX_LOOKUP_MAX_PAGES or time.monotonic() >= deadline:
                    raise ForecastUnavailable('Plex lookup exceeds its limit')
                query = urlencode({'page': page, 'limit': PLEX_LOOKUP_PAGE_SIZE, 'type': media_type})
                path = f'/api/media-server/library/{library_id}/content?{query}'
                payload = _get_json(settings('MAINTAINERR_URL') + path)
                pages += 1
                if time.monotonic() >= deadline:
                    raise ForecastUnavailable('Plex lookup exceeds its limit')
                if not isinstance(payload, dict) or not isinstance(payload.get('items'), list):
                    raise ForecastUnavailable('Plex library inventory is incomplete')
                count = payload.get('totalSize')
                if (type(count) is not int or count < offset or
                        type(payload.get('offset')) is not int or payload['offset'] != offset or
                        type(payload.get('limit')) is not int or payload['limit'] != PLEX_LOOKUP_PAGE_SIZE or
                        total is not None and count != total):
                    raise ForecastUnavailable('Invalid Plex library pagination')
                total = count
                rows = payload['items']
                if len(rows) != min(PLEX_LOOKUP_PAGE_SIZE, total - offset):
                    raise ForecastUnavailable('Plex library inventory is incomplete')
                for row in rows:
                    if not isinstance(row, dict) or row.get('type') != media_type:
                        raise ForecastUnavailable('Invalid Plex library item')
                    plex_id = _positive_identifier(row.get('id'))
                    if plex_id is None or plex_id in seen:
                        raise ForecastUnavailable('Invalid or repeated Plex library item')
                    seen.add(plex_id)
                    providers = row.get('providerIds', {})
                    if not isinstance(providers, dict):
                        raise ForecastUnavailable('Invalid Plex provider IDs')
                    ids = providers.get(field, [])
                    if not isinstance(ids, list) or any(_positive_identifier(value) is None for value in ids):
                        raise ForecastUnavailable('Invalid Plex provider IDs')
                    for provider_id in {_positive_identifier(value) for value in ids}:
                        library_matches.append((matches, provider_id, plex_id))
                    if kind == 'tv':
                        secondary = providers.get('tmdb', [])
                        if not isinstance(secondary, list):
                            raise ForecastUnavailable('Invalid Plex TMDB IDs')
                        tmdb_ids = {_positive_identifier(value) for value in secondary}
                        if None in tmdb_ids:
                            raise ForecastUnavailable('Invalid Plex TMDB IDs')
                        # Count every occurrence, even rows ineligible for fallback.
                        for tmdb_id in tmdb_ids:
                            candidate = plex_id if not ids and len(tmdb_ids) == 1 else None
                            library_matches.append((fallback, tmdb_id, candidate))
                offset += len(rows)
                page += 1
            libraries[library_id] = library_matches
        for target, provider_id, plex_id in libraries[library_id]:
            target[provider_id] = (cid, plex_id) if plex_id and provider_id not in target else None
    return matches, fallback


def fields(group):
    return {field for section in group['sections'] for field, _ in section}


def needs_tautulli(group):
    return bool(fields(group) & {'views', 'last_viewed'})


def thresholds_for(groups, settings):
    if any(needs_tautulli(group) for group in groups.values()):
        try:
            return tautulli_thresholds(settings)
        except (ValueError, requests.RequestException):
            pass
    return {}


# Maintainerr Plex property IDs, scoped to movie or whole-show rules.
PLEX_COUNTS = {'plex_views', 'plex_episodes', 'plex_plays', 'plex_marked', 'plex_watched'}
JELLYFIN_COUNTS = {'jf_views', 'jf_episodes', 'jf_watched'}
WATCH_COUNTS = PLEX_COUNTS | JELLYFIN_COUNTS
WATCH_FLAGS = {'plex_watched', 'jf_watched'}


def parse_group(group, *, jellyfin=False):
    """Support the currently configured OR-of-AND rule shape, not arbitrary DSL."""
    if group.get('dataType') not in ('movie', 'show'):
        raise ForecastUnavailable('Unsupported Maintainerr media type')
    constants = {(1, 0): 'arr_added', (2, 0): 'arr_added',
                 (4, 3): 'views', (4, 6): 'views',
                 (4, 4): 'last_viewed', (0, 16): 'last_episode_added',
                 (0, 0): 'plex_added', (0, 7): 'plex_last', (0, 5): 'plex_views',
                 (0, 15): 'plex_episodes', (0, 17): 'plex_plays',
                 (0, 43): 'plex_watched', (0, 45): 'plex_marked'}
    movies = {(1, 0), (4, 3), (0, 5), (0, 43)}
    shows = {(2, 0), (4, 6), (0, 15), (0, 16), (0, 17), (0, 45)}
    if jellyfin:
        # Maintainerr's Jellyfin application is 6. Never interpret another
        # provider's property IDs as Jellyfin plays or consult Tautulli.
        constants = {(6, 0): 'jf_added', (6, 5): 'jf_views', (6, 7): 'jf_last',
                     (6, 15): 'jf_episodes', (6, 16): 'jf_episode_added',
                     (6, 17): 'jf_views', (6, 42): 'jf_watched',
                     (1, 0): 'arr_added', (2, 0): 'arr_added'}
        movies = {(1, 0), (6, 5), (6, 42)}
        shows = {(2, 0), (6, 15), (6, 16), (6, 17)}
    sections = {}
    rows = group.get('rules')
    if not isinstance(rows, list) or not rows or len(rows) > 30:
        raise ForecastUnavailable('Unsupported Maintainerr rule group')
    if any(not isinstance(item, dict) or type(item.get('section')) is not int or
           type(item.get('id')) is not int for item in rows):
        raise ForecastUnavailable('Invalid Maintainerr rule')
    for row in sorted(rows, key=lambda item: (item.get('section', -1), item.get('id', -1))):
        if not isinstance(row, dict) or row.get('isActive') is not True or type(row.get('section')) is not int:
            raise ForecastUnavailable('Inactive or invalid rule in group')
        raw = row.get('ruleJson')
        try:
            rule = json.loads(raw) if isinstance(raw, str) else raw
            source = tuple(rule['firstVal'])
            field = constants[source]
            if not str(rule['action']).isdigit() or any(type(part) is not int for part in source):
                raise ForecastUnavailable('Invalid rule identifiers')
            action = int(rule['action'])
            custom = rule['customVal']
            expected_type = '3' if field in WATCH_FLAGS else '0'
            if rule.get('lastVal') is not None or str(custom.get('ruleTypeId', expected_type)) != expected_type:
                raise ForecastUnavailable('Unsupported Maintainerr operand')
            raw_value = custom['value']
            if field in WATCH_FLAGS and isinstance(raw_value, bool):
                raw_value = int(raw_value)
            if not str(raw_value).isdigit():
                raise ForecastUnavailable('Invalid comparison')
            value = int(raw_value)
            operator = rule.get('operator')
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ForecastUnavailable('Unsupported Maintainerr condition') from None
        if source in (movies if group['dataType'] == 'show' else shows):
            raise ForecastUnavailable('Rule source does not match media type')
        if field in WATCH_COUNTS:
            if action != 2 or (field in WATCH_FLAGS and value > 1):
                raise ForecastUnavailable('Unsupported play count comparison')
        elif field == 'views':
            if (action, value) != (2, 0):
                raise ForecastUnavailable('Unsupported Tautulli comparison')
        elif action != 5 or value > 100 * 365 * 86400:
            raise ForecastUnavailable('Unsupported Maintainerr comparison')
        section = sections.setdefault(row['section'], [])
        if section and str(operator) != '0':
            raise ForecastUnavailable('Unsupported rule operator')
        if not section and len(sections) > 1 and str(operator) != '1':
            raise ForecastUnavailable('Unsupported section operator')
        section.append((field, value))
    if sorted(sections) != list(range(len(sections))) or len(sections) > 4:
        raise ForecastUnavailable('Unsupported Maintainerr rule sections')
    return {'name': str(group.get('name') or ''), 'library_id': str(group.get('libraryId') or ''),
            'kind': 'movie' if group.get('dataType') == 'movie' else 'tv',
            'sections': list(sections.values()),
            'delete_after_days': (group.get('collection') or {}).get('deleteAfterDays'),
            'watch_override': (group.get('collection') or {}).get('tautulliWatchedPercentOverride')}


def parse_date(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, str) and value:
        try:
            result = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def estimate(group, values, now=None):
    """Earliest date at which any complete AND section can match."""
    now = now or datetime.now(timezone.utc)
    candidates = []
    unknown = False
    for section in group['sections']:
        gates = []
        for field, value in section:
            if field in WATCH_COUNTS:
                if values.get(field) is None:
                    raise ForecastUnavailable('Watch status unavailable')
                if values[field] != value:
                    gates = None
                    break
            elif field == 'plex_last' and field in values and values[field] is None:
                gates = None
                break
            elif field == 'views':
                if values.get('views') is None:
                    raise ForecastUnavailable('Watch history is unavailable')
                if values['views'] != 0:
                    gates = None
                    break
            else:
                if field == 'last_viewed' and field in values and values[field] is None and values.get('views') == 0:
                    gates = None  # Verified empty qualifying history cannot satisfy this path.
                    break
                date = parse_date(values.get(field))
                if date is None:
                    unknown = True
                    gates = None
                    break
                gates.append(date + timedelta(seconds=value))
        # A satisfied count-only section has no date to wait for.
        if section and gates is not None:
            candidates.append(max(gates, default=now))
    if unknown:
        raise ForecastUnavailable('A rule input is unavailable')
    if not candidates:
        return None
    eligible_at = min(candidates)
    return {'eligible_at': eligible_at, 'days': max(0, math.ceil((eligible_at - now).total_seconds() / 86400))}


def criteria(group):
    title = 'movie' if group['kind'] == 'movie' else 'show'
    episode_added = ('The newest episode was added', 'its newest episode was added')
    names = {'arr_added': (f'The {title} was added to the library', 'it was added to the library'),
             'views': ('The movie has never been watched', 'it has never been watched') if title == 'movie'
                      else ('No episode of the show has been watched', 'none of its episodes have been watched'),
             'last_viewed': (f'The {title} was last watched', 'it was last watched'),
             'last_episode_added': episode_added, 'jf_episode_added': episode_added}
    for prefix, server in (('plex', 'Plex'), ('jf', 'Jellyfin')):
        names[prefix + '_added'] = (f'The {title} was added to {server}', f'it was added to {server}')
        names[prefix + '_last'] = (f'{server} last recorded a view of the {title}', f'{server} last recorded a view')
    counts = {'plex_views': 'movie view', 'plex_plays': 'episode play',
              'jf_views': 'movie view' if title == 'movie' else 'episode play'}
    paths = []
    for section in group['sections']:
        parts = []
        for field, seconds in section:
            if field in WATCH_COUNTS:
                server = 'Jellyfin' if field in JELLYFIN_COUNTS else 'Plex'
                if field in WATCH_FLAGS:
                    parts.append(f'{server} marks the movie as ' + ('watched' if seconds else 'unwatched'))
                    continue
                plural = '' if seconds == 1 else 's'
                if field in counts:
                    unit = counts[field] + plural
                else:
                    status = 'marked watched' if field == 'plex_marked' else 'with play history'
                    unit = f'episode{plural} {status}'
                parts.append(f'{server} reports {seconds} {unit}')
                continue
            name = names[field][bool(parts)]
            if field == 'views':
                parts.append(name)
            else:
                parts.append(f'{name} {plain_duration(seconds)} ago or earlier')
        if len(parts) > 2:
            sentence = ', '.join(parts[:-1]) + ', and ' + parts[-1]
        else:
            sentence = ' and '.join(parts)
        paths.append(sentence + '.')
    return paths


def countdown_label(days):
    """Approximate long forecasts without hiding nearby day-level changes."""
    if days <= 0:
        return 'now'
    if days < 60:
        return f'in {days} ' + ('day' if days == 1 else 'days')
    months = max(1, round(days / 30.44))
    years, remainder = divmod(months, 12)
    if years and remainder:
        return f'in about {years} ' + ('year' if years == 1 else 'years') + \
               f' and {remainder} ' + ('month' if remainder == 1 else 'months')
    if years:
        return f'in about {years} ' + ('year' if years == 1 else 'years')
    return f'in about {months} ' + ('month' if months == 1 else 'months')


def plain_duration(seconds):
    """Readable approximations for guidance; eligibility uses exact seconds."""
    days = seconds / 86400
    if seconds and seconds % (365 * 86400) == 0:
        years = seconds // (365 * 86400)
        return f'{years} year' + ('s' if years != 1 else '')
    whole_years = int(days // 365)
    half_years = (whole_years + 0.5) * 365
    if whole_years >= 1 and abs(days - half_years) <= 7:
        return f'about {whole_years} and a half years' if whole_years > 1 else 'about a year and a half'
    if days >= 365:
        return f'about {days / 365:.1f} years'
    if days >= 60:
        months = max(1, round(days / 30.44))
        return f'about {months} months'
    return f'{math.ceil(days)} days'


def release_rules(settings):
    groups = _get_json(settings('MAINTAINERR_URL').rstrip('/') + '/api/rules')
    if not isinstance(groups, list) or len(groups) > 200 or not all(isinstance(g, dict) for g in groups):
        raise ForecastUnavailable('Invalid Maintainerr rules')
    return groups


def release_group(groups, collection_id, *, jellyfin_library=None):
    """Only an unambiguous whole-title rule set can authorize removing protection."""
    matches = [g for g in groups if str(g.get('collectionId')) == str(collection_id)]
    if len(matches) != 1:
        return None
    raw, = matches
    if (raw.get('isActive') is not True or raw.get('useRules') is not True or
            type(raw.get('id')) is not int or raw['id'] <= 0 or
            raw.get('collectionId') != collection_id):
        return None
    if jellyfin_library is not None:
        if (not jellyfin_library or raw.get('libraryId') != jellyfin_library
                or raw.get('mediaServerType', 'jellyfin') != 'jellyfin'):
            return None
    elif not _positive_identifier(raw.get('libraryId')):
        return None
    try:
        group = parse_group(raw, jellyfin=jellyfin_library is not None)
    except ForecastUnavailable:
        return None
    if len({r['id'] for r in raw['rules']}) != len(raw['rules']):
        return None
    # Manual marks and arbitrary count comparisons do not establish a play.
    conditions = [condition for section in group['sections'] for condition in section]
    if any(field == 'plex_marked' or (field in WATCH_COUNTS and value != 0)
           for field, value in conditions):
        return None
    if not fields(group) & (WATCH_COUNTS | {'plex_last', 'jf_last', 'views', 'last_viewed'}):
        return None
    if needs_tautulli(group) and 'tautulliWatchedPercentOverride' not in (raw.get('collection') or {}):
        return None
    return raw, group


def scoped_exclusion(settings, raw, key):
    """A global exclusion, a child exclusion or a second row is never ours to remove."""
    url = settings('MAINTAINERR_URL').rstrip('/') + '/api/rules/exclusion?'
    entries = _get_json(url + urlencode({'mediaServerId': key}))
    if not isinstance(entries, list):
        raise ForecastUnavailable('Invalid exclusions')
    if any(type(row.get('ruleGroupId')) is not int for row in entries):
        return None
    rows = [row for row in entries if row['ruleGroupId'] == raw['id']]
    if len(rows) == 1:
        row, = rows
        if (type(row.get('id')) is int and row['id'] > 0 and
                str(row.get('mediaServerId')) == key and row.get('parent') in (None, key)
                and row.get('type') == raw['dataType']):
            return row['id']


def release_verdict(group, key, stats, plays, now):
    """Check Maintainerr's full OR of ANDs, including short-circuited sections.

    Require a real negative comparison on every path and a playback comparison
    that the holder's own qualifying play defeats. Never use a forecast as proof.
    """
    if not isinstance(stats, list) or len(stats) != 1:
        return False
    result, = stats
    sections = result.get('sectionResults')
    if (str(result.get('mediaServerId')) != key or result.get('result') is not False or
            not isinstance(sections, list) or len(sections) != len(group['sections'])):
        return False
    watched = False
    for index, (section, rules) in enumerate(zip(sections, group['sections'])):
        checks = section.get('ruleResults')
        if (section.get('id') != index or section.get('result') is not False or
                (index and section.get('operator') != 'OR') or
                not isinstance(checks, list) or not 0 < len(checks) <= len(rules)):
            return False
        # A short-circuit must not mask an unavailable external date source.
        if any(field == 'arr_added' for field, _ in rules[len(checks):]):
            return False
        for i, (check, (field, value)) in enumerate(zip(checks, rules)):
            actual, target = check.get('firstValue'), check.get('secondValue')
            passed = i < len(checks) - 1
            if (actual is None or target is None or check.get('firstValueReason') or
                    check.get('secondValueReason') or check.get('result') is not passed or
                    (i and check.get('operator') != 'AND')):
                return False
            source = 'tautulli' if field in ('views', 'last_viewed') else 'plex'
            if field.startswith('jf_'):
                source = 'jellyfin'
            if field in WATCH_COUNTS or field == 'views':
                valid = type(actual) is bool if field in WATCH_FLAGS else type(actual) is int and actual >= 0
                if (check.get('action') != 'equals' or target != 0 or
                        not valid or (actual == 0) != passed):
                    return False
                if not passed and plays.get(source):
                    watched = True
            else:
                date, boundary = parse_date(actual), parse_date(target)
                if (check.get('action') != 'before' or not date or not boundary or date > now or
                        abs((now - boundary).total_seconds() - value) > 60 or (date < boundary) != passed):
                    return False
                if field in ('plex_last', 'jf_last', 'last_viewed') and not passed:
                    play = plays.get(source)
                    if not play or not boundary < play <= now:
                        return False
                    # Maintainerr serializes Jellyfin's higher precision timestamps
                    # as UTC milliseconds. Match that exact representation only.
                    if play > date and not (
                            field == 'jf_last' and date > boundary and
                            actual == play.isoformat(timespec='milliseconds').replace('+00:00', 'Z')):
                        return False
                    watched = True
    return watched


def rule_test(settings, raw, key):
    # Maintainerr runs its comparator on the given title without changing
    # membership or taking the protection off, even for an excluded title.
    response = requests.post(settings('MAINTAINERR_URL').rstrip('/') + '/api/rules/test',
                             json={'mediaId': key, 'rulegroupId': raw['id']},
                             timeout=(2, 6), allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if (response.status_code not in (200, 201) or not isinstance(data, dict)
            or type(data.get('code')) is not int or data['code'] != 1):
        raise ForecastUnavailable('Rule test unavailable')
    return data.get('result')


def confirm_release(settings, raw, group, key, plays, now):
    return release_verdict(group, key, rule_test(settings, raw, key), plays, now)


def jellyfin_values(group, key, stats, now):
    """Read a complete rule test for display. Short-circuited sections cannot establish a forecast."""
    if (not isinstance(stats, list) or len(stats) != 1 or not isinstance(stats[0], dict)
            or stats[0].get('mediaServerId') != key):
        raise ForecastUnavailable('Wrong title')
    sections = stats[0].get('sectionResults')
    values = {}
    if not isinstance(sections, list) or len(sections) != len(group['sections']):
        raise ForecastUnavailable('Incomplete sections')
    for index, (section, rules) in enumerate(zip(sections, group['sections'])):
        if not isinstance(section, dict) or type(section.get('id')) is not int:
            raise ForecastUnavailable('Invalid section')
        checks = section.get('ruleResults')
        if (section.get('id') != index or (index and section.get('operator') != 'OR')
                or not isinstance(checks, list) or len(checks) != len(rules)):
            raise ForecastUnavailable('Incomplete rule results')
        for i, (check, (field, value)) in enumerate(zip(checks, rules)):
            if not isinstance(check, dict):
                raise ForecastUnavailable('Invalid rule result')
            actual, target = check.get('firstValue'), check.get('secondValue')
            if (check.get('firstValueReason') or check.get('secondValueReason')
                    or (i and check.get('operator') != 'AND')):
                raise ForecastUnavailable('Missing rule input')
            if field in JELLYFIN_COUNTS:
                # Maintainerr can return a boolean observation with a numeric boolean operand.
                if (field == 'jf_watched' and check.get('secondValueName') == 'boolean'
                        and type(target) is int and target in (0, 1)):
                    target = bool(target)
                valid = type(actual) is bool if field in WATCH_FLAGS else type(actual) is int and actual >= 0
                if (not valid or check.get('action') != 'equals'
                        or type(target) is not type(actual) or target != value):
                    raise ForecastUnavailable('Unverified watch count')
                passed = actual == value
            else:
                if isinstance(actual, bool) or isinstance(target, bool):
                    raise ForecastUnavailable('Invalid date')
                actual, target = parse_date(actual), parse_date(target)
                if (check.get('action') != 'before' or not actual or actual > now or not target
                        or abs((now - target).total_seconds() - value) > 60):
                    raise ForecastUnavailable('Unverified comparison date')
                passed = actual < target
            if check.get('result') is not passed or values.setdefault(field, actual) != actual:
                raise ForecastUnavailable('Inconsistent comparison')
    return values
