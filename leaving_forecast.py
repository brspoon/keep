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


def watched_history(settings, plex_id, kind, threshold):
    """Return complete qualifying history, or fail rather than call it unwatched."""
    if not str(plex_id).isdigit():
        raise ForecastUnavailable('Missing Plex media ID')
    scope = 'grandparent_rating_key' if kind == 'tv' else 'rating_key'
    rows = []
    for start in range(0, 5000, 100):
        data = tautulli_api(settings, 'get_history', **{scope: plex_id},
                            start=start, length=100, grouping=1)
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise ForecastUnavailable('Incomplete Tautulli history')
        page = data['data']
        if len(page) > 100:
            raise ForecastUnavailable('Invalid Tautulli history page')
        for row in page:
            if not isinstance(row, dict) or str(row.get(scope)) != str(plex_id):
                raise ForecastUnavailable('Unexpected Tautulli history item')
            try:
                percent = float(row['percent_complete'])
            except (KeyError, TypeError, ValueError):
                raise ForecastUnavailable('Playback percentage unavailable') from None
            if percent >= threshold:
                rows.append(row)
        total = data.get('recordsFiltered')
        if type(total) is int and start + len(page) >= total:
            return rows
        if len(page) < 100:
            return rows
    raise ForecastUnavailable('Tautulli history exceeds lookup limit')


def read_rules(settings, collection_ids):
    base = settings('MAINTAINERR_URL')
    if not base:
        raise ForecastUnavailable('Maintainerr is not connected')
    payload = _get_json(base + '/api/rules')
    if not isinstance(payload, list) or len(payload) > 200:
        raise ForecastUnavailable('Invalid Maintainerr rule list')
    wanted = {int(cid) for cid in collection_ids}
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
            groups[cid] = parse_group(group)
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


def parse_group(group):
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
            expected_type = '3' if field == 'plex_watched' else '0'
            if rule.get('lastVal') is not None or str(custom.get('ruleTypeId', expected_type)) != expected_type:
                raise ForecastUnavailable('Unsupported Maintainerr operand')
            raw_value = custom['value']
            if field == 'plex_watched' and isinstance(raw_value, bool):
                raw_value = int(raw_value)
            if not str(raw_value).isdigit():
                raise ForecastUnavailable('Invalid comparison')
            value = int(raw_value)
            operator = rule.get('operator')
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ForecastUnavailable('Unsupported Maintainerr condition') from None
        if source in (movies if group['dataType'] == 'show' else shows):
            raise ForecastUnavailable('Rule source does not match media type')
        if field in PLEX_COUNTS:
            if action != 2 or (field == 'plex_watched' and value > 1):
                raise ForecastUnavailable('Unsupported Plex count comparison')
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
            if field in PLEX_COUNTS:
                if values.get(field) is None:
                    raise ForecastUnavailable('Plex watch status unavailable')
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
        if gates:
            candidates.append(max(gates))
        elif gates is not None and any(field in PLEX_COUNTS for field, _ in section):
            candidates.append(now)
    if unknown:
        raise ForecastUnavailable('A rule input is unavailable')
    if not candidates:
        return None
    eligible_at = min(candidates)
    return {'eligible_at': eligible_at, 'days': max(0, math.ceil((eligible_at - now).total_seconds() / 86400))}


def criteria(group):
    title = 'movie' if group['kind'] == 'movie' else 'show'
    names = {'arr_added': (f'The {title} was added to the library', 'it was added to the library'),
             'views': ('The movie has never been watched', 'it has never been watched') if title == 'movie'
                      else ('No episode of the show has been watched', 'none of its episodes have been watched'),
             'last_viewed': (f'The {title} was last watched', 'it was last watched'),
             'last_episode_added': ('The newest episode was added', 'its newest episode was added')}
    names['plex_added'] = (f'The {title} was added to Plex', 'it was added to Plex')
    names['plex_last'] = (f'Plex last recorded a view of the {title}', 'Plex last recorded a view')
    counts = {'plex_views': 'movie views', 'plex_plays': 'episode plays',
              'plex_episodes': 'episodes with play history', 'plex_marked': 'episodes marked watched'}
    paths = []
    for section in group['sections']:
        parts = []
        for field, seconds in section:
            if field == 'plex_watched':
                parts.append('Plex marks the movie as ' + ('watched' if seconds else 'unwatched'))
                continue
            if field in counts:
                parts.append(f'Plex reports {seconds} {counts[field]}')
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
