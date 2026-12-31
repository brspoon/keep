"""Bounded service probes. Callers must enforce setup or owner authorization and CSRF."""
import ipaddress
import json
import math
import re
import secrets
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from uuid import UUID

import requests


def read_service(url, headers=None, *, deadline=None):
    started = time.monotonic()
    if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                                 or not math.isfinite(deadline) or deadline <= started):
        raise ValueError('Service request exceeded time limit')
    supplied_deadline = deadline is not None
    deadline = min(started + 15, deadline) if supplied_deadline else started + 15
    remaining = deadline - started
    timeout = (min(3, remaining / 2), min(8, remaining / 2)) if supplied_deadline else (3, 8)
    with requests.get(url, headers=headers or {}, timeout=timeout,
                      allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise ValueError('Service did not return success')
        return _read_response(response, deadline)


def _read_response(response, deadline, limit=1024 * 1024):
    data = bytearray()
    for chunk in response.iter_content(16384):
        if time.monotonic() > deadline:
            raise ValueError('Service response exceeded time limit')
        data.extend(chunk)
        if len(data) > limit:
            raise ValueError('Service response exceeded limit')
    return bytes(data)


def _collection_rows(base_url, *, deadline=None):
    url = base_url + '/api/collections'
    rows = json.loads(read_service(url, deadline=deadline) if deadline else read_service(url))
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError('Unexpected collection response')
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Unexpected collection row')
        cid, title = row.get('id'), row.get('title')
        if type(cid) is not int or not 1 <= cid <= 999999999 or not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise ValueError('Unexpected collection identity')
        if cid in result:
            raise ValueError('Duplicate collection identity')
        result[cid] = row
    return result


class PairingError(ValueError):
    """A safe setup message, independent of the upstream response body."""


def paired_collections(base_url, provider, machine_id, libraries=None, *, include_schedule=False):
    """Only offer collections for this server. A collection's mediaServerId is not its server ID."""
    deadline = time.monotonic() + 15
    def read(path):
        return json.loads(read_service(base_url + path, deadline=deadline))

    try:
        kind = read('/api/media-server/type')
        if not isinstance(kind, dict) or kind.get('type') != provider:
            name = 'Jellyfin' if provider == 'jellyfin' else 'Plex'
            raise PairingError(f'Choose the Maintainerr instance connected to {name}.')
        status = read('/api/media-server')
        identity = status.get('machineId') if isinstance(status, dict) else None
        if provider == 'jellyfin':
            identity = _jellyfin_id(identity)
        if not machine_id or identity != machine_id:
            raise PairingError('Maintainerr is connected to a different media server. Check the address and try again.')
        rows = _collection_rows(base_url, deadline=deadline)
        result = {}
        for cid, row in rows.items():
            if row.get('mediaServerType') != provider:
                continue
            library, media = row.get('libraryId'), row.get('type')
            library_type = 'movies' if media == 'movie' else 'tvshows' if media == 'show' else None
            label = ''
            if provider == 'jellyfin':
                if not library_type:
                    continue
                try:
                    library = _jellyfin_id(library)
                except JellyfinVerificationError:
                    continue
                folder = (libraries or {}).get(library)
                if not folder or folder['type'] != library_type:
                    continue
                label = folder['name']
            elif provider == 'plex' and libraries:
                # Plex's section list is for display only. It does not define access.
                folder = libraries.get(str(library))
                if folder and folder['type'] == library_type:
                    label = folder['name']
            result[str(cid)] = {'title': row['title'], 'library': library, 'label': label, 'type': media}
            if include_schedule:
                days = row.get('deleteAfterDays')
                result[str(cid)]['days'] = days if type(days) is int and 0 <= days <= 36500 else None
        if not result:
            raise PairingError('No compatible collections found. Create a movie or TV show collection in Maintainerr, then try again.')
        return result
    except PairingError:
        raise
    except (requests.RequestException, OSError, ValueError, RecursionError, JellyfinVerificationError):
        raise PairingError('Keep couldn’t verify Maintainerr. Check its address, media server connection and availability.') from None


def discover_collections(base_url, *, plex_id=None):
    if plex_id is not None:
        return {int(cid): row['title'] for cid, row in paired_collections(base_url, 'plex', plex_id).items()}
    return {cid: row['title'] for cid, row in _collection_rows(base_url).items()}


_PLEX_LAN = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7')))


def plex_lan_url(value):
    """Never infer locality from a hostname or from Plex's local flag alone."""
    parts = urlsplit(value)
    if (parts.scheme != 'http' or not parts.hostname or '%' in parts.hostname or
            parts.path not in ('', '/') or parts.query or parts.fragment or parts.username is not None):
        raise ValueError('Invalid local Plex address')
    host = ipaddress.ip_address(parts.hostname)
    if not any(host in network for network in _PLEX_LAN):
        raise ValueError('Expected a private network address')
    address = str(host) if host.version == 4 else f'[{host}]'
    if parts.port == 0:
        raise ValueError('Invalid Plex port')
    origin = f'http://{address}' + (f':{parts.port}' if parts.port else '')
    if value.rstrip('/') != origin:
        raise ValueError('Invalid local Plex address')
    return origin


def verify_local_plex(url, token, machine_id):
    """After confirmation, check the server identity before sending the token."""
    origin = plex_lan_url(url)
    deadline = time.monotonic() + 15
    with requests.Session() as http:
        http.trust_env = False

        def read(path, headers):
            with http.get(origin + path, headers=headers, timeout=(3, 5), allow_redirects=False,
                          stream=True) as response:
                if response.status_code != 200:
                    raise ValueError('Plex did not respond')
                return ET.fromstring(_read_response(response, deadline))

        identity = read('/identity', {})
        if not machine_id or identity.tag != 'MediaContainer' or identity.get('machineIdentifier') != machine_id:
            raise ValueError('Plex machine identifier does not match')
        accounts = read('/accounts', {'X-Plex-Token': token, 'Accept': 'application/xml'})
        if accounts.tag != 'MediaContainer':
            raise ValueError('Unexpected Plex accounts response')


def test_plex(base_url, token, machine_id):
    root = ET.fromstring(read_service(base_url + '/identity', {'X-Plex-Token': token}))
    if root.tag != 'MediaContainer' or not machine_id or root.get('machineIdentifier') != machine_id:
        raise ValueError('Plex machine identifier does not match')
    # Identity can be public; accounts verifies that the token has server access.
    accounts = ET.fromstring(read_service(base_url + '/accounts', {'X-Plex-Token': token, 'Accept': 'application/xml'}))
    if accounts.tag != 'MediaContainer':
        raise ValueError('Unexpected Plex accounts response')


class JellyfinVerificationError(Exception):
    """Only fixed, user-facing messages may cross the setup boundary."""


class JellyfinUnavailable(JellyfinVerificationError):
    def __init__(self):
        super().__init__('Keep couldn’t verify Jellyfin. Check the server address and try again.')


class JellyfinUnreachable(JellyfinUnavailable):
    """A transport outage, distinct from a rejected account or identity check."""


class QuickConnectUnavailable(JellyfinVerificationError):
    def __init__(self):
        super().__init__('Quick Connect is unavailable or the code expired. Start again or use your Jellyfin password.')


def jellyfin_url(value):
    # Only accept the operator's base address. Never follow a server-supplied link.
    try:
        parts = urlsplit(value)
        if (not value or len(value) > 2048 or parts.scheme not in ('http', 'https')
                or not parts.hostname or parts.username is not None or parts.port == 0
                or any(c in value for c in '\\?#') or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
                or any(p in ('.', '..') for p in parts.path.split('/'))):
            raise ValueError
    except ValueError:
        raise JellyfinVerificationError('Enter the Jellyfin server’s HTTP or HTTPS address without credentials or a query.') from None
    return value.rstrip('/')


def _jellyfin_id(value):
    if not isinstance(value, str) or len(value) not in (32, 36):
        raise JellyfinUnavailable()
    try:
        identity = UUID(value)
    except ValueError:
        raise JellyfinUnavailable() from None
    if not identity.int or value.lower() not in (identity.hex, str(identity)):
        raise JellyfinUnavailable()
    return identity.hex


def _jellyfin_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or not value.isprintable():
        raise JellyfinUnavailable()
    return value


def _jellyfin_key(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]{16,512}', value):
        raise JellyfinUnavailable()
    return value


class JellyfinClient:
    """Bind sign-in and directory reads to the configured Jellyfin server."""

    def __init__(self, url, version, device_id=None):
        self.url = jellyfin_url(url)
        self.device = device_id or secrets.token_hex(16)
        self.authorization = (f'MediaBrowser Client="Keep", Device="Keep", '
                              f'DeviceId="{self.device}", Version="{version}"')

    def _request(self, method, path, *, token=None, poster=False, **kwargs):
        auth = self.authorization
        if token:
            auth += f', Token="{_jellyfin_key(token)}"'
        headers = {'Authorization': auth, 'Accept': 'image/jpeg' if poster else 'application/json'}
        # Don't inherit netrc credentials, cookies or proxies for operator-entered addresses.
        deadline = time.monotonic() + 10
        try:
            with requests.Session() as http:
                http.trust_env = False
                with http.request(method, self.url + path, headers=headers, timeout=(3, 6),
                                  allow_redirects=False, stream=True, **kwargs) as response:
                    if response.status_code in (401, 403, 404) and 'QuickConnect' in path:
                        raise QuickConnectUnavailable()
                    if response.status_code in (400, 401, 403) and path == '/Users/AuthenticateByName':
                        raise JellyfinVerificationError('Jellyfin couldn’t sign you in. Check your username and password.')
                    if path == '/Sessions/Logout' and response.status_code in (200, 204):
                        return
                    if method == 'DELETE' and path == '/Devices' and response.status_code == 204:
                        return
                    if response.status_code in (502, 503, 504):
                        raise JellyfinUnreachable()
                    if response.status_code != 200:
                        raise JellyfinUnavailable()
                    if poster:
                        if response.headers.get('Content-Type', '').split(';')[0].lower() != 'image/jpeg':
                            raise JellyfinUnavailable()
                        data = _read_response(response, deadline, limit=4 * 1024 * 1024)
                        if not data.startswith(b'\xff\xd8\xff'):
                            raise JellyfinUnavailable()
                        return data
                    result = json.loads(_read_response(response, deadline))
                    sequence = path in ('/Users', '/Library/VirtualFolders') or path.endswith('/Ancestors')
                    if not isinstance(result, list if sequence else dict):
                        raise JellyfinUnavailable()
                    return result
        except (requests.ConnectionError, requests.Timeout):
            raise JellyfinUnreachable() from None
        except (requests.RequestException, ValueError, RecursionError, OSError):
            raise JellyfinUnavailable() from None

    def identify(self):
        info = self._request('GET', '/System/Info/Public')
        if info.get('StartupWizardCompleted') is not True or info.get('ProductName') != 'Jellyfin Server':
            raise JellyfinVerificationError('Check that this is a Jellyfin server and that its setup is complete.')
        return {'id': _jellyfin_id(info.get('Id')), 'name': _jellyfin_text(info.get('ServerName'))}

    def initiate(self):
        result = self._request('POST', '/QuickConnect/Initiate')
        code = result.get('Code')
        if not isinstance(code, str) or not re.fullmatch('[A-Za-z0-9]{6}', code):
            raise JellyfinUnavailable()
        return {'secret': _jellyfin_key(result.get('Secret')), 'code': code}

    def approved(self, secret):
        result = self._request('GET', '/QuickConnect/Connect', params={'secret': secret})
        if result.get('Secret') != secret or type(result.get('Authenticated')) is not bool:
            raise JellyfinUnavailable()
        return result['Authenticated']

    def authenticate(self, server_id, *, owner=None, secret=None, username=None, password=None):
        if self.identify()['id'] != server_id:
            raise JellyfinVerificationError('The Jellyfin server changed. Start again and check its address.')
        if secret:
            result = self._request('POST', '/Users/AuthenticateWithQuickConnect', json={'Secret': secret})
        else:
            if not username or not username.strip() or len(username) > 256 or not password or len(password) > 4096:
                raise JellyfinVerificationError('Enter your Jellyfin username and password.')
            result = self._request('POST', '/Users/AuthenticateByName', json={'Username': username, 'Pw': password})
        token = _jellyfin_key(result.get('AccessToken'))
        try:
            if _jellyfin_id(result.get('ServerId')) != server_id or not isinstance(result.get('User'), dict):
                raise JellyfinUnavailable()
            user_id = _jellyfin_id(result['User'].get('Id'))
            if owner is not None and 'jellyfin:' + user_id != owner:
                me = self._identity(server_id, user_id, token)
                return {'member': self._account(server_id, me), 'token': token}
            return self.admin(server_id, user_id, token)
        except JellyfinVerificationError:
            self.logout(token)
            raise

    def logout(self, token):
        try:
            self._request('POST', '/Sessions/Logout', token=token)
        except JellyfinVerificationError:
            raise JellyfinVerificationError('Keep couldn’t sign out. Revoke this Keep session in Jellyfin’s Devices list.') from None

    def retire_previous_device(self, server_id, admin, previous_device):
        """Use the new owner session only, after committing a verified reconnect."""
        if (not isinstance(previous_device, str) or not re.fullmatch('[0-9a-f]{32}', previous_device)
                or previous_device == self.device or self.identify()['id'] != server_id):
            raise JellyfinUnavailable()

        def previous_present():
            listing = self._request('GET', '/Devices', token=admin['token'])
            devices = listing.get('Items')
            count = listing.get('TotalRecordCount')
            if not isinstance(devices, list) or type(count) is not int or count != len(devices):
                raise JellyfinUnavailable()
            # Jellyfin signs out all sessions sharing the supplied device ID.
            # Require a unique owner match for each of our two devices.
            found = set()
            for device in devices:
                if not isinstance(device, dict) or not isinstance(device.get('Id'), str):
                    raise JellyfinUnavailable()
                key = device['Id']
                if key not in (self.device, previous_device):
                    continue
                if (key in found or device.get('AppName') != 'Keep'
                        or _jellyfin_id(device.get('LastUserId')) != admin['id']):
                    raise JellyfinUnavailable()
                found.add(key)
            if self.device not in found:
                raise JellyfinUnavailable()
            return previous_device in found

        if previous_present():
            self._request('DELETE', '/Devices', token=admin['token'], params={'id': previous_device})
            if previous_present():
                raise JellyfinUnavailable()

    def _identity(self, server_id, user_id, token):
        me = self._request('GET', '/Users/Me', token=token)
        if _jellyfin_id(me.get('Id')) != user_id or _jellyfin_id(me.get('ServerId')) != server_id:
            raise JellyfinUnavailable()
        return me

    @staticmethod
    def _account(server_id, user):
        if not isinstance(user, dict) or _jellyfin_id(user.get('ServerId')) != server_id:
            raise JellyfinUnavailable()
        account = dict(id='jellyfin:' + _jellyfin_id(user.get('Id')),
                       name=_jellyfin_text(user.get('Name')), folders=[], state='unverified')
        policy = user.get('Policy')
        if not isinstance(policy, dict) or type(policy.get('IsDisabled')) is not bool:
            return account
        if policy['IsDisabled']:
            return dict(account, state='disabled')
        # A folder grant cannot prove item or time restrictions are satisfied.
        if (any(policy.get(k) for k in ('AccessSchedules', 'AllowedTags', 'BlockedTags', 'BlockUnratedItems'))
                or any(policy.get(k) is not None for k in ('MaxParentalRating', 'MaxParentalSubRating'))):
            return dict(account, state='restricted')
        blocked = policy.get('BlockedMediaFolders', [])
        if not isinstance(blocked, list) or type(policy.get('EnableAllFolders')) is not bool:
            return account
        try:
            # Jellyfin Folder.IsVisible checks a nonempty block list first.
            excluded = sorted({_jellyfin_id(v) for v in blocked})
            folders = None
            if not excluded and not policy['EnableAllFolders']:
                if not isinstance(policy.get('EnabledFolders'), list):
                    return account
                folders = sorted({_jellyfin_id(v) for v in policy['EnabledFolders']})
            return dict(account, state='active', folders=folders, blocked=excluded)
        except JellyfinUnavailable:
            return account

    def management_sections(self, admin):
        """Read paths only for manager mapping. Include overlaps outside the owner's shares."""
        sections = {}
        for row in self._request('GET', '/Library/VirtualFolders', token=admin['token']):
            if not isinstance(row, dict):
                raise JellyfinUnavailable()
            if row.get('CollectionType') not in ('movies', 'tvshows'):
                continue
            kind = 'movie' if row['CollectionType'] == 'movies' else 'show'
            key = _jellyfin_id(row.get('ItemId'))
            library = admin['libraries'].get(key)
            if key in sections or (library and library['type'] != row['CollectionType']):
                raise JellyfinUnavailable()
            sections[key] = dict(key=key, kind=kind, locations=row.get('Locations'))
        if not admin['libraries'].keys() <= sections.keys():
            raise JellyfinUnavailable()
        return sections

    def user_folders(self, server, admin, user):
        profile = self._request('GET', '/Users/' + _jellyfin_id(user), token=admin['token'])
        account = self._account(server, profile)
        if account['id'] != 'jellyfin:' + user or account['state'] != 'active':
            raise JellyfinUnavailable()
        return jellyfin_folders(account, admin['libraries'])

    def in_library(self, server, token, user, key, library):
        parents = self._request('GET', f'/Items/{key}/Ancestors', token=token, params=dict(userId=user))
        if any(not isinstance(row, dict) or _jellyfin_id(row.get('ServerId')) != server for row in parents):
            return False
        return [_jellyfin_id(row.get('Id')) for row in parents if row.get('Type') == 'CollectionFolder'] == [library]

    def watched_item(self, server, token, user, key, library, show):
        """Require the holder's own item and the configured physical library."""
        params = dict(userId=user, enableUserData=True, enableImages=False, recursive=True)
        response = self._request('GET', '/Items', token=token,
                                 params=dict(params, ids=key, parentId=library))
        rows = response.get('Items')
        if not isinstance(rows, list) or len(rows) != 1:
            return None
        title = rows[0]
        if (not isinstance(title, dict) or _jellyfin_id(title.get('Id')) != key
                or _jellyfin_id(title.get('ServerId')) != server
                or title.get('Type') != ('Series' if show else 'Movie')):
            return None
        if not self.in_library(server, token, user, key, library):
            return None
        item = title
        if show:
            response = self._request('GET', '/Items', token=token, params=dict(
                params, parentId=key, includeItemTypes='Episode', isPlayed=True,
                sortBy='DatePlayed', sortOrder='Descending', limit=1))
            episodes = response.get('Items')
            if not isinstance(episodes, list) or len(episodes) != 1:
                return None
            item = episodes[0]
            if (not isinstance(item, dict) or item.get('Type') != 'Episode'
                    or _jellyfin_id(item.get('ServerId')) != server
                    or _jellyfin_id(item.get('SeriesId')) != key):
                return None
        return (_jellyfin_text(title.get('Name')), _jellyfin_id(item.get('Id')),
                item.get('UserData'), item.get('RunTimeTicks'))

    def supports_resume(self, token, ticks):
        """Jellyfin can mark short videos played even when stopped partway through."""
        if type(ticks) is not int or ticks <= 0:
            return False
        config = self._request('GET', '/System/Configuration', token=token)
        minimum = config.get('MinResumeDurationSeconds')
        return type(minimum) is int and minimum >= 0 and ticks > minimum * 10_000_000

    def playback_events(self, token, user, item, since, now):
        """Read a bounded window. Only exact user and item IDs can establish a play."""
        response = self._request('GET', '/System/ActivityLog/Entries', token=token,
                                 params=dict(minDate=since.isoformat(), maxDate=now.isoformat(),
                                             itemId=item, hasUserId=True, limit=100))
        rows = response.get('Items')
        if not isinstance(rows, list) or len(rows) > 100:
            raise JellyfinUnavailable()
        for row in rows:
            if (row.get('Type') in ('VideoPlayback', 'VideoPlaybackStopped') and row.get('ItemId')
                    and _jellyfin_id(row['ItemId']) == item and _jellyfin_id(row.get('UserId')) == user):
                yield row['Type'], row.get('Date')

    def users(self, server_id, admin):
        users = {}
        owner = 'jellyfin:' + admin['id']
        for raw in self._request('GET', '/Users', token=admin['token']):
            user = self._account(server_id, raw)
            uid = user['id']
            if uid in users:
                raise JellyfinUnavailable()
            policy = raw.get('Policy')
            if uid == owner:
                if user['state'] != 'active' or policy.get('IsAdministrator') is not True:
                    raise JellyfinUnavailable()
                if not set(admin['libraries']).issubset(jellyfin_folders(user, admin['libraries'])):
                    raise JellyfinUnavailable()
            users[uid] = user
        if owner not in users:
            raise JellyfinUnavailable()
        return users

    def admin(self, server_id, user_id, token):
        me = self._identity(server_id, user_id, token)
        policy = me.get('Policy')
        if (not isinstance(policy, dict) or policy.get('IsDisabled') is not False
                or policy.get('IsAdministrator') is not True):
            raise JellyfinVerificationError('Only an active Jellyfin administrator can set up Keep. Try another account.')

        # Maintainerr uses media folder IDs. UserViews can group multiple physical libraries.
        items = self._request('GET', '/Library/MediaFolders', token=token).get('Items')
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise JellyfinUnavailable()
        account = self._account(server_id, me)
        if account['state'] != 'active':
            raise JellyfinVerificationError('Keep couldn’t verify the administrator’s library restrictions.')
        libraries = {}
        for item in items:
            if item.get('CollectionType') not in ('movies', 'tvshows'):
                continue
            key = _jellyfin_id(item.get('Id'))
            if key in libraries:
                raise JellyfinUnavailable()
            libraries[key] = {'name': _jellyfin_text(item.get('Name')), 'type': item['CollectionType']}
        allowed = jellyfin_folders(account, libraries)
        libraries = {key: library for key, library in libraries.items() if key in allowed}
        if not libraries:
            raise JellyfinVerificationError('Give this administrator access to a movie or TV show library, then try again.')
        return {'name': _jellyfin_text(me.get('Name')), 'id': user_id, 'libraries': libraries, 'token': token}


def jellyfin_folders(user, libraries):
    """Limit one verified policy to the server's known movie and show folders."""
    if user.get('state') != 'active':
        return set()
    allowed = set(libraries)
    if user['folders'] is not None:
        allowed.intersection_update(user['folders'])
    return allowed.difference(user['blocked'])
