"""Bounded service probes. Callers must enforce setup or owner authorization and CSRF."""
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


def _read_response(response, deadline):
    data = bytearray()
    for chunk in response.iter_content(16384):
        if time.monotonic() > deadline:
            raise ValueError('Service response exceeded time limit')
        data.extend(chunk)
        if len(data) > 1024 * 1024:
            raise ValueError('Service response exceeded limit')
    return bytes(data)


def discover_collections(base_url):
    rows = json.loads(read_service(base_url + '/api/collections'))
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
        result[cid] = title
    return result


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
    """Verify Jellyfin administrator access for one short-lived setup challenge."""

    def __init__(self, url, version, device_id=None):
        self.url = jellyfin_url(url)
        self.device = device_id or secrets.token_hex(16)
        self.authorization = (f'MediaBrowser Client="Keep", Device="Keep setup", '
                              f'DeviceId="{self.device}", Version="{version}"')

    def _request(self, method, path, *, token=None, **kwargs):
        auth = self.authorization
        if token:
            auth += f', Token="{_jellyfin_key(token)}"'
        headers = {'Authorization': auth, 'Accept': 'application/json'}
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
                    if response.status_code != 200:
                        raise JellyfinUnavailable()
                    result = json.loads(_read_response(response, deadline))
                    if not isinstance(result, dict):
                        raise JellyfinUnavailable()
                    return result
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

    def verify_admin(self, server_id, *, secret=None, username=None, password=None):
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
            me = self._request('GET', '/Users/Me', token=token)
            if _jellyfin_id(me.get('Id')) != user_id or _jellyfin_id(me.get('ServerId')) != server_id:
                raise JellyfinUnavailable()
            policy = me.get('Policy')
            if (not isinstance(policy, dict) or policy.get('IsDisabled') is not False
                    or policy.get('IsAdministrator') is not True):
                raise JellyfinVerificationError('Only an active Jellyfin administrator can set up Keep. Try another account.')
            views = self._request('GET', '/UserViews', token=token, params={'includeExternalContent': 'false'})
            items = views.get('Items')
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise JellyfinUnavailable()
            # This is a display summary only. Library membership never grants title access.
            libraries = [{'name': _jellyfin_text(item.get('Name')), 'type': item['CollectionType']}
                         for item in items if item.get('CollectionType') in ('movies', 'tvshows')]
            return {'name': _jellyfin_text(me.get('Name')), 'libraries': libraries}
        finally:
            # Verification does not enroll this device or retain an administrator credential.
            try:
                self._request('POST', '/Sessions/Logout', token=token)
            except JellyfinVerificationError:
                raise JellyfinVerificationError('Keep couldn’t close the test session. Revoke “Keep setup” in Jellyfin’s Devices list.') from None
