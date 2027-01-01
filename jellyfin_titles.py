"""Build a viewer's title list from a paired Maintainerr and Jellyfin server."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import re
import time

import requests

import jellyfin_users
import leaving_forecast
import plex_library_access
import service_discovery
from service_discovery import (JellyfinClient, JellyfinUnavailable, PairingError, _jellyfin_id,
                               _jellyfin_text, paired_collections)


def inventory(base, cid, kind, deadline):
    """Reject a partial or changing page set, especially for exclusions."""
    seen = set()
    total = None
    for page in range(1, 101):
        url = f'{base}/api/collections/{kind}/{cid}/content/{page}?size=100'
        payload = json.loads(service_discovery.read_service(url, deadline=deadline))
        if not isinstance(payload, dict) or not isinstance(payload.get('items'), list):
            raise ValueError('Invalid collection page')
        size, rows = payload.get('totalSize'), payload['items']
        if (type(size) is not int or not 0 <= size <= 10000 or total not in (None, size)
                or len(rows) != min(100, size - len(seen))):
            raise ValueError('Incomplete collection')
        total = size
        for row in rows:
            if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0
                    or row['id'] in seen or row.get('collectionId', cid) != cid):
                raise ValueError('Invalid collection item')
            seen.add(row['id'])
            yield _jellyfin_id(row.get('mediaServerId')), row
        if len(seen) == total:
            return
    raise ValueError('Collection exceeds page limit')


def memberships(base, cid, deadline):
    # Maintainerr includes global exclusions in multiple collections. They
    # suppress Leaving, but must never become a collection's editable Keep.
    kept, leaving = {}, {}
    for key, row in inventory(base, cid, 'exclusions', deadline):
        if key in kept:
            kept[key] = dict(row, ruleGroupId=None)
        else:
            kept[key] = row
    for key, row in inventory(base, cid, 'media', deadline):
        if key in leaving:
            raise ValueError('Duplicate collection membership')
        if key not in kept:
            leaving[key] = row
    return leaving, kept


def _file_bytes(rows):
    """Count distinct versions once, including a file shared by several episodes."""
    files = {}
    for row in rows:
        if row.get('PartCount', 1) != 1:
            raise ValueError('Incomplete multipart title')
        sources = row.get('MediaSources')
        if not isinstance(sources, list) or not sources:
            raise ValueError('Missing file information')
        for source in sources:
            if (not isinstance(source, dict) or source.get('Protocol', 'File') != 'File'
                    or source.get('IsRemote')):
                raise ValueError('Unknown file source')
            size, path = source.get('Size'), source.get('Path')
            if not path and row.get('Type') == 'Movie' and len(sources) == 1:
                path = row['Id']
            if type(size) is not int or size <= 0 or not isinstance(path, str) or not path.strip():
                raise ValueError('Missing file size or identity')
            if files.setdefault(path, size) != size:
                raise ValueError('Conflicting file sizes')
    if not files:
        raise ValueError('No files')
    return sum(files.values())


def _unwatched(row, key, movie):
    data = row.get('UserData')
    if not isinstance(data, dict) or _jellyfin_id(data.get('ItemId')) != key:
        return None
    played, count = data.get('Played'), data.get('PlayCount')
    if type(played) is not bool or type(count) is not int or count < 0:
        return None
    if played or count:
        return False
    if movie:
        return True
    total, left = row.get('RecursiveItemCount'), data.get('UnplayedItemCount')
    if type(total) is int and total > 0 and type(left) is int and 0 <= left <= total:
        return left == total
    return None


class ManagerAccess:
    """Request-local title identities from verified Jellyfin shares and manager roots."""

    def __init__(self, connection, version, viewer, management):
        self.client = JellyfinClient(connection['url'], version, connection['device'])
        self.server = connection['server']['id']
        self.admin = connection['admin']
        self.user = self.admin['id'] if viewer['local'] else viewer['uid'].removeprefix('jellyfin:')
        self.deadline = time.monotonic() + 20
        self.roots = {}
        self.index = {}
        self.pending = {}
        grants = jellyfin_users.management_grants(management)
        if not grants:
            return
        folders = set(viewer['effective']).intersection(self.admin['libraries'])
        if self.user != self.admin['id']:
            folders.intersection_update(self.client.user_folders(self.server, self.admin, self.user))
        for root in management['libraries']:
            key = root['library_key']
            if grants.get(key) in folders:
                self.roots[key] = (root, grants[key])

    def _rows(self, folder, movie):
        """Never use a partial page set as proof that an identity is unique."""
        expected = 'Movie' if movie else 'Series'
        seen = set()
        total = None
        limit = 100
        while time.monotonic() < self.deadline:
            params = dict(userId=self.user, parentId=folder, recursive=True, includeItemTypes=expected,
                          fields='ProviderIds,Path', enableUserData=False, enableImages=False,
                          startIndex=len(seen), limit=limit)
            page = self.client._request('GET', '/Items', token=self.admin['token'], params=params)
            count, rows = page.get('TotalRecordCount'), page.get('Items')
            if (type(count) is not int or not 0 <= count <= 100000 or total not in (None, count)
                    or not isinstance(rows, list) or len(rows) != min(limit, count - len(seen))):
                raise JellyfinUnavailable()
            total = count
            for row in rows:
                if (not isinstance(row, dict) or row.get('Type') != expected
                        or _jellyfin_id(row.get('ServerId')) != self.server):
                    raise JellyfinUnavailable()
                native = _jellyfin_id(row.get('Id'))
                if native in seen:
                    raise JellyfinUnavailable()
                seen.add(native)
                yield native, row
            if len(seen) == total:
                return
        raise JellyfinUnavailable()

    def _load(self, folder, movie):
        by_id = {}
        for native, row in self._rows(folder, movie):
            ids = row.get('ProviderIds')
            external = ids.get('Tmdb' if movie else 'Tvdb') if isinstance(ids, dict) else None
            if not isinstance(external, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', external):
                continue
            if external in by_id or row.get('IsVirtualItem') or row.get('LocationType') in ('Remote', 'Virtual'):
                by_id[external] = None
                continue
            try:
                directory = plex_library_access.manager_directory(row.get('Path'), movie_file=movie)
            except ValueError:
                by_id[external] = None
            else:
                by_id[external] = (native, directory)
        return by_id

    def prepare_folders(self, pool, keys):
        """Overlap verified folder reads for this page only. Never share a viewer's index."""
        for key in keys:
            if key not in self.roots:
                continue
            root, folder = self.roots[key]
            if folder not in self.index and folder not in self.pending:
                self.pending[folder] = pool.submit(self._load, folder, root['service'] == 'radarr')

    def item_key(self, service, library_key, item):
        if library_key not in self.roots:
            return None
        root, folder = self.roots[library_key]
        if service != root['service'] or service not in ('radarr', 'sonarr'):
            return None
        movie = service == 'radarr'
        external = item.get('tmdbId' if movie else 'tvdbId')
        if type(external) is not int or not 0 < external < 10**20:
            return None
        try:
            directory = plex_library_access.manager_item_path(root['path'], item)
        except ValueError:
            return None
        if folder not in self.index:
            pending = self.pending.get(folder)
            self.index[folder] = pending.result() if pending else self._load(folder, movie)
        found = self.index[folder].get(str(external))
        return found[0] if found and found[1] == directory else None

    def allows_item(self, service, library_key, item):
        return self.item_key(service, library_key, item) is not None

    def unwatched(self, targets, *, personal):
        """Return only proven booleans for the already-authorized manager inventory."""
        if personal:
            viewers = {self.user: set(self.admin['libraries'])}
        else:
            users = self.client.users(self.server, self.admin)
            viewers = {uid.removeprefix('jellyfin:'): service_discovery.jellyfin_folders(profile, self.admin['libraries'])
                       for uid, profile in users.items()}
        if not viewers:
            return {}
        results = {}
        for folder, entries in targets.items():
            if folder not in {root[1] for root in self.roots.values()}:
                continue
            movie = self.admin['libraries'][folder]['type'] == 'movies'
            seen = {key: [] for key in entries}
            for user, allowed in viewers.items():
                if folder not in allowed:
                    continue
                for offset in range(0, len(entries), 50):
                    if time.monotonic() >= self.deadline:
                        raise JellyfinUnavailable()
                    batch = list(entries)[offset:offset+50]
                    params = dict(userId=user, parentId=folder, ids=','.join(batch), recursive=True,
                                  enableImages=False, enableUserData=True, fields='RecursiveItemCount')
                    page = self.client._request('GET', '/Items', token=self.admin['token'], params=params)
                    rows = page.get('Items')
                    if not isinstance(rows, list) or len(rows) > len(batch):
                        raise JellyfinUnavailable()
                    returned = set()
                    for row in rows:
                        if (not isinstance(row, dict) or row.get('Type') != ('Movie' if movie else 'Series')
                                or _jellyfin_id(row.get('ServerId')) != self.server):
                            raise JellyfinUnavailable()
                        key = _jellyfin_id(row.get('Id'))
                        if key not in batch or key in returned:
                            raise JellyfinUnavailable()
                        returned.add(key)
                        flag = _unwatched(row, key, movie)
                        if flag is not None:
                            seen[key].append(flag)
            for key, flags in seen.items():
                if False in flags or len(flags) == len(viewers):
                    results[entries[key]] = all(flags)
        return results

    def confirm(self, service, library_key, item):
        """Recheck physical membership for an individual title on a fresh request."""
        key = self.item_key(service, library_key, item)
        if not key or time.monotonic() >= self.deadline:
            return None
        if self.client.in_library(self.server, self.admin['token'], self.user, key, self.roots[library_key][1]):
            return key
        return None


class LibraryAccessChanged(JellyfinUnavailable):
    """The current Jellyfin policy no longer grants a previously visible library."""


class Catalog:
    """Request-local inventory. Never share viewer permissions or metadata across requests."""

    def __init__(self, connection, version, base, selected, viewer):
        self.client = JellyfinClient(connection['url'], version, connection['device'])
        self.server = connection['server']['id']
        self.admin = connection['admin']
        self.user = self.admin['id'] if viewer['local'] else viewer['uid'].removeprefix('jellyfin:')
        self.base = base.rstrip('/')
        self.deadline = time.monotonic() + 20
        current = paired_collections(self.base, 'jellyfin', self.server, self.admin['libraries'],
                                     include_schedule=True)
        if not selected or any(current.get(str(cid), {}).get('title') != title for cid, title in selected.items()):
            raise PairingError('A selected collection has changed or is unavailable. Check Maintainerr.')
        self.collections = {cid: current[str(cid)] for cid in selected
                            if current[str(cid)]['library'] in viewer['effective']}

    def _native(self, collection, keys, fields, *, workers=4):
        """Constrain the query by user and folder, then prove physical membership."""
        library = collection['library']
        expected = 'Series' if collection['type'] == 'show' else 'Movie'
        token = self.admin['token']
        if self.user != self.admin['id'] and library not in self.client.user_folders(self.server, self.admin, self.user):
            raise LibraryAccessChanged()
        result = {}
        for offset in range(0, len(keys), 50):
            if time.monotonic() >= self.deadline:
                raise JellyfinUnavailable()
            batch = keys[offset:offset + 50]
            params = dict(userId=self.user, parentId=library, recursive=True, ids=','.join(batch),
                          includeItemTypes=expected, enableImages=False, enableUserData=False)
            if fields:
                params['fields'] = fields
            rows = self.client._request('GET', '/Items', token=token, params=params).get('Items')
            if not isinstance(rows, list) or len(rows) > len(batch):
                raise JellyfinUnavailable()
            for raw in rows:
                if not isinstance(raw, dict) or raw.get('Type') != expected or _jellyfin_id(raw.get('ServerId')) != self.server:
                    raise JellyfinUnavailable()
                key = _jellyfin_id(raw.get('Id'))
                if key not in batch or key in result:
                    raise JellyfinUnavailable()
                result[key] = raw

        def belongs(key):
            if time.monotonic() >= self.deadline:
                raise JellyfinUnavailable()
            return self.client.in_library(self.server, token, self.user, key, library)

        if len(result) <= 1:
            return {key: row for key, row in result.items() if belongs(key)}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return {key: result[key] for key, allowed in zip(result, pool.map(belongs, result)) if allowed}

    def visible_email_items(self, items):
        # Expired titles can already be absent from Maintainerr. Verify Jellyfin
        # membership and identity directly, including the user's current grants.
        visible = {}
        for cid in {item.get('collection_id') for item in items if item.get('collection_id') in self.collections}:
            keys = {row['media_id'] for row in items if row.get('collection_id') == cid
                    and isinstance(row.get('media_id'), str) and re.fullmatch(r'[0-9a-f]{32}', row['media_id'])}
            for key, raw in self._native(self.collections[cid], sorted(keys), '').items():
                visible[cid, key] = raw
        result = []
        for item in items:
            raw = visible.get((item.get('collection_id'), item.get('media_id')))
            if (raw and item.get('title') == _jellyfin_text(raw.get('Name'))
                    and (item.get('year') is None or item['year'] == raw.get('ProductionYear'))):
                result.append(item)
        return result

    def browse(self, *, storage=None, providers=False):
        """Overlap independent collections within the existing four-read budget."""
        workers = 2 if len(self.collections) > 1 else 1

        def load(cid):
            fields = 'ProviderIds' if providers else ''
            if storage and self.collections[cid]['type'] == 'movie':
                fields = 'MediaSources'
            leaving, kept = self.rows(cid, fields=fields, workers=4 // workers)
            if storage:
                for item in kept if storage == 'kept' else leaving:
                    item['bytes'] = self.storage_bytes(item)
            return cid, (leaving, kept)

        if workers == 1:
            return dict(map(load, self.collections))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='jellyfin-browse') as pool:
            return dict(pool.map(load, self.collections))

    def rows(self, cid, *, target=None, fields='', workers=4):
        collection = self.collections[cid]
        leaving, kept = memberships(self.base, cid, self.deadline)
        keys = [key for key in (*leaving, *kept) if target is None or target == key]
        if not keys:
            return [], []
        native = self._native(collection, keys, fields, workers=workers)

        def visible(rows):
            for key in keys:
                if key not in native or key not in rows:
                    continue
                row, raw = rows[key], native[key]
                year = raw.get('ProductionYear')
                data = dict(type=collection['type'], title=_jellyfin_text(raw.get('Name')),
                            year=year if type(year) is int and 0 < year <= 9999 else None)
                if fields:
                    providers = raw.get('ProviderIds')
                    if isinstance(providers, dict):
                        for field, name in (('tmdbId', 'Tmdb'), ('tvdbId', 'Tvdb')):
                            value = providers.get(name)
                            if isinstance(value, str) and value.isascii() and value.isdigit():
                                data[field] = value
                    ticks = raw.get('RunTimeTicks')
                    data.update(overview=raw.get('Overview') if isinstance(raw.get('Overview'), str) else None,
                                genres=raw.get('Genres'), runtime=ticks / 600000000 if
                                type(ticks) is int and 0 < ticks <= 864000000000 else None)
                yield dict(id=row['id'], mediaServerId=key, mediaData=data, addDate=row.get('addDate'),
                           native=raw, ruleGroupId=row.get('ruleGroupId'), parent=row.get('parent'),
                           exclusionType=row.get('type'))
        protected = list(visible(kept))
        for item in protected:
            item['binding'] = (str(cid), item['mediaServerId'], self.server, self.base,
                               collection['library'], item['ruleGroupId'], item['id'])
        return list(visible(leaving)), protected

    def item(self, cid, source, key, *, details=False):
        if cid not in self.collections or source not in ('leaving', 'kept') or _jellyfin_id(key) != key:
            return None
        rows = self.rows(cid, target=key, fields='Overview,Genres,ProviderIds' if details else '')
        matches = rows[1] if source == 'kept' else rows[0]
        return matches[0] if matches else None

    def _episodes(self, key):
        """Read complete, viewer-scoped episode pages, including specials."""
        seen = set()
        total = None
        limit = 30
        while time.monotonic() < self.deadline:
            params = dict(userId=self.user, parentId=key, recursive=True, includeItemTypes='Episode',
                          fields='MediaSources', enableImages=False, enableUserData=False,
                          startIndex=len(seen), limit=limit)
            page = self.client._request('GET', '/Items', token=self.admin['token'], params=params)
            count, rows = page.get('TotalRecordCount'), page.get('Items')
            if (type(count) is not int or not 0 < count <= 10000 or total not in (None, count)
                    or not isinstance(rows, list) or len(rows) != min(limit, count - len(seen))):
                raise ValueError('Incomplete episode inventory')
            total = count
            for row in rows:
                if (not isinstance(row, dict) or row.get('Type') != 'Episode'
                        or _jellyfin_id(row.get('ServerId')) != self.server
                        or _jellyfin_id(row.get('SeriesId')) != key):
                    raise ValueError('Episode identity changed')
                episode = _jellyfin_id(row.get('Id'))
                if episode in seen:
                    raise ValueError('Duplicate episode')
                seen.add(episode)
                yield row
            if len(seen) == count:
                return
        raise ValueError('Episode inventory timed out')

    def storage_bytes(self, item):
        key = item['mediaServerId']
        try:
            if item['mediaData']['type'] == 'show':
                return _file_bytes(self._episodes(key))
            return _file_bytes([item['native']])
        except (JellyfinUnavailable, ValueError, requests.RequestException):
            # Don't report a partial series or discard unrelated titles' known sizes.
            return None

    def seasons(self, key):
        payload = self.client._request('GET', f'/Shows/{key}/Seasons', token=self.admin['token'],
                                       params=dict(userId=self.user, enableImages=False, enableUserData=False))
        rows = payload.get('Items')
        if not isinstance(rows, list):
            raise JellyfinUnavailable()
        numbers = set()
        for row in rows:
            if (not isinstance(row, dict) or row.get('Type') != 'Season'
                    or _jellyfin_id(row.get('ServerId')) != self.server
                    or _jellyfin_id(row.get('SeriesId')) != key):
                raise JellyfinUnavailable()
            number = row.get('IndexNumber')
            if type(number) is int and number >= 0:
                numbers.add(number)
        return sorted(numbers)

    def poster(self, key):
        return self.client._request('GET', f'/Items/{key}/Images/Primary', token=self.admin['token'],
                                    params=dict(maxWidth=500, format='Jpg', quality=90), poster=True)

    def protected(self, db, key):
        """Check the exact title, including Keeps outside today's selected collections."""
        key = _jellyfin_id(key)
        saved = db.execute("""SELECT 1 FROM keep_schedules WHERE media_id=?
                              UNION ALL SELECT 1 FROM keep_attribution WHERE media_id=?
                              UNION ALL SELECT 1 FROM jellyfin_keep_bindings WHERE media_id=? LIMIT 1""",
                           (key, key, key)).fetchone()
        if saved:
            return True
        # Global and unselected rule groups can protect the title too.
        raw = service_discovery.read_service(self.base + '/api/rules/exclusion?mediaServerId=' + key,
                                             deadline=self.deadline)
        if json.loads(raw) != []:
            return True
        for cid in self.collections:
            if any(native == key for native, _ in inventory(self.base, cid, 'exclusions', self.deadline)):
                return True
        return False

    def matching_collections(self, folder):
        return [cid for cid, info in self.collections.items() if info['library'] == folder]

    def remove_deleted(self, folder, key):
        """Only remove matching native memberships after the manager confirmed file removal."""
        for cid in self.matching_collections(folder):
            current, kept = memberships(self.base, cid, self.deadline)
            if key in kept:
                raise ValueError('Keep protection changed')
            if key not in current:
                continue
            response = requests.delete(self.base + '/api/collections/media',
                                       params=dict(mediaId=key, collectionId=cid),
                                       timeout=10, allow_redirects=False)
            if (response.status_code not in (200, 204)
                    or any(k == key for k, _ in inventory(self.base, cid, 'media', self.deadline))):
                raise ValueError('Leaving membership still present')

    def group(self, cid, *, groups=None):
        """Manual collections can have inactive rules and still support scoped Keeps."""
        if groups is None:
            groups = json.loads(service_discovery.read_service(self.base + '/api/rules', deadline=self.deadline))
        if not isinstance(groups, list) or len(groups) > 200 or not all(isinstance(g, dict) for g in groups):
            raise ValueError('Invalid rules')
        matches = [g for g in groups if str(g.get('collectionId')) == str(cid)]
        collection = self.collections[cid]
        if len(matches) != 1:
            raise ValueError('Ambiguous collection')
        group, = matches
        if (type(group.get('id')) is not int or group['id'] <= 0 or type(group['collectionId']) is not int
                or group.get('dataType') != collection['type'] or group.get('libraryId') != collection['library']
                or group.get('mediaServerType', 'jellyfin') != 'jellyfin'):
            raise ValueError('Wrong collection scope')
        return group

    def exclusion(self, group, key):
        """Return the exact scoped row or None. Ambiguous protection blocks writes."""
        url = self.base + '/api/rules/exclusion?mediaServerId=' + key
        rows = json.loads(service_discovery.read_service(url, deadline=self.deadline))
        if not isinstance(rows, list):
            raise ValueError('Invalid exclusion response')
        match = None
        for row in rows:
            if (not isinstance(row, dict) or row.get('mediaServerId') != key
                    or type(row.get('ruleGroupId')) is not int or row['ruleGroupId'] <= 0
                    or type(row.get('id')) is not int or row['id'] <= 0):
                raise ValueError('Unverified or global exclusion')
            if row['ruleGroupId'] == group['id']:
                if match or row.get('type') != group['dataType'] or row.get('parent') not in (None, key):
                    raise ValueError('Ambiguous exclusion')
                match = row['id']
        return match

    def binding(self, group, key, exclusion):
        """An expiry or edit must never retarget a replacement exclusion."""
        return (str(group['collectionId']), key, self.server, self.base, group['libraryId'], group['id'], exclusion)

    def confirm_scope(self, group, item):
        key = item['mediaServerId']
        if (item['ruleGroupId'] != group['id'] or item['exclusionType'] != group['dataType']
                or item['parent'] not in (None, key) or self.exclusion(group, key) != item['id']):
            raise ValueError('Keep changed')
        return self.binding(group, key, item['id'])

    def protect(self, group, key):
        cid = group['collectionId']
        response = requests.post(self.base + '/api/rules/exclusion', timeout=10, allow_redirects=False,
                                 json=dict(mediaId=key, collectionId=cid, action=0))
        confirm_change(response)
        exclusion = self.exclusion(group, key)
        if not exclusion:
            raise ValueError('Protection was not confirmed')
        return self.binding(group, key, exclusion)

    def remove_membership(self, group, key, exclusion):
        # Remove only the Leaving membership. Never run rules or delete media.
        cid = group['collectionId']
        response = requests.delete(self.base + '/api/collections/media', params=dict(mediaId=key, collectionId=cid),
                                   timeout=10, allow_redirects=False)
        if (response.status_code not in (200, 204)
                or any(k == key for k, _ in inventory(self.base, cid, 'media', self.deadline))
                or self.exclusion(group, key) != exclusion):
            raise ValueError('Membership change failed')

    def release(self, group, key, exclusion):
        response = requests.delete(f'{self.base}/api/rules/exclusion/{exclusion}',
                                   timeout=(2, 4), allow_redirects=False)
        confirm_change(response)
        if self.exclusion(group, key) is not None:
            raise ValueError('Protection still present')

    def forecast_groups(self):
        """Only a unique active rule for the exact physical library can supply a date."""
        groups = json.loads(service_discovery.read_service(self.base + '/api/rules', deadline=self.deadline))
        verified = {}
        for cid, info in self.collections.items():
            folder = info['library']
            if len(self.matching_collections(folder)) != 1:
                continue
            try:
                raw = self.group(cid, groups=groups)
                if raw.get('isActive') is True and raw.get('useRules') is True:
                    leaving_forecast.parse_group(raw, jellyfin=True)
                    verified[folder] = raw
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
        return verified

    def status(self, cid, key, result):
        """Only display dates and counts supported by this collection's actual comparisons."""
        raw = self.group(cid)
        if raw.get('isActive') is not True or raw.get('useRules') is not True:
            return
        group = leaving_forecast.parse_group(raw, jellyfin=True)
        stats = leaving_forecast.rule_test({'MAINTAINERR_URL': self.base}.get, raw, key)
        values = leaving_forecast.jellyfin_values(group, key, stats, datetime.now(timezone.utc))
        if values.get('jf_last'):
            result['jellyfin_played'] = values['jf_last']
        if result['state'] != 'leaving':
            result['forecast'] = leaving_forecast.estimate(group, values)


def manager_estimates(inputs, settings, rules):
    """Run bounded rule comparisons without retaining credentials or raw playback data."""
    dates = {}
    deadline = time.monotonic() + 90
    for row in inputs:
        if time.monotonic() >= deadline:
            break
        _, _, folder, key = row
        raw = rules.get(folder)
        if not raw:
            continue
        try:
            group = leaving_forecast.parse_group(raw, jellyfin=True)
            stats = leaving_forecast.rule_test(settings, raw, key)
            values = leaving_forecast.jellyfin_values(group, key, stats, datetime.now(timezone.utc))
            forecast = leaving_forecast.estimate(group, values)
            if forecast:
                dates[row] = forecast['eligible_at'].timestamp()
        except (requests.RequestException, OSError):
            break
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return dates


def confirm_change(response):
    if response.status_code not in (200, 201):
        raise ValueError('Maintainerr change failed')
    body = response.json()
    if not isinstance(body, dict) or type(body.get('code')) is not int or body['code'] != 1:
        raise ValueError('Maintainerr did not confirm the change')


def init_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jellyfin_keep_bindings (
        collection_id TEXT NOT NULL, media_id TEXT NOT NULL, server TEXT NOT NULL,
        maintainerr TEXT NOT NULL, library TEXT NOT NULL, rule_group INTEGER NOT NULL,
        exclusion INTEGER NOT NULL, PRIMARY KEY(collection_id, media_id))""")


def saved_binding(db, cid, key):
    row = db.execute("""SELECT collection_id, media_id, server, maintainerr, library, rule_group, exclusion
                         FROM jellyfin_keep_bindings WHERE collection_id=? AND media_id=?""",
                     (str(cid), key)).fetchone()
    return tuple(row) if row else None


def bind(db, binding):
    if binding:
        db.execute("""INSERT OR REPLACE INTO jellyfin_keep_bindings
                      (collection_id, media_id, server, maintainerr, library, rule_group, exclusion)
                      VALUES (?, ?, ?, ?, ?, ?, ?)""", binding)


def forget(db, cid, key):
    target = (str(cid), key)
    db.execute('DELETE FROM jellyfin_keep_bindings WHERE collection_id=? AND media_id=?', target)
    db.execute('DELETE FROM keep_schedules WHERE collection_id=? AND media_id=?', target)
    db.execute('DELETE FROM keep_attribution WHERE collection_id=? AND media_id=?', target)
