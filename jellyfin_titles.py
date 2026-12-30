"""Build a viewer's title list from a paired Maintainerr and Jellyfin server."""
from concurrent.futures import ThreadPoolExecutor
import json
import time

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

    def _native(self, collection, keys, fields):
        """Constrain the query by user and folder, then prove physical membership."""
        library = collection['library']
        expected = 'Series' if collection['type'] == 'show' else 'Movie'
        token = self.admin['token']
        if self.user != self.admin['id'] and library not in self.client.user_folders(self.server, self.admin, self.user):
            raise JellyfinUnavailable()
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
        with ThreadPoolExecutor(max_workers=4) as pool:
            return {key: result[key] for key, allowed in zip(result, pool.map(belongs, result)) if allowed}

    def rows(self, cid, *, target=None, fields=''):
        collection = self.collections[cid]
        leaving, kept = memberships(self.base, cid, self.deadline)
        keys = [key for key in (*leaving, *kept) if target is None or target == key]
        if not keys:
            return [], []
        native = self._native(collection, keys, fields)

        def visible(rows):
            for key in keys:
                if key not in native or key not in rows:
                    continue
                row, raw = rows[key], native[key]
                year = raw.get('ProductionYear')
                data = dict(type=collection['type'], title=_jellyfin_text(raw.get('Name')),
                            year=year if type(year) is int and 0 < year <= 9999 else None)
                if fields:
                    ticks = raw.get('RunTimeTicks')
                    data.update(overview=raw.get('Overview') if isinstance(raw.get('Overview'), str) else None,
                                genres=raw.get('Genres'), runtime=ticks / 600000000 if
                                type(ticks) is int and 0 < ticks <= 864000000000 else None)
                yield dict(id=row['id'], mediaServerId=key, mediaData=data, addDate=row.get('addDate'),
                           native=raw, ruleGroupId=row.get('ruleGroupId'))
        return list(visible(leaving)), list(visible(kept))

    def item(self, cid, source, key, *, details=False):
        if cid not in self.collections or source not in ('leaving', 'kept') or _jellyfin_id(key) != key:
            return None
        rows = self.rows(cid, target=key, fields='Overview,Genres' if details else '')
        matches = rows[1] if source == 'kept' else rows[0]
        return matches[0] if matches else None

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
        return [dict(number=number) for number in sorted(numbers)]

    def poster(self, key):
        return self.client._request('GET', f'/Items/{key}/Images/Primary', token=self.admin['token'],
                                    params=dict(maxWidth=500, format='Jpg', quality=90), poster=True)
