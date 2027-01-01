"""Explicit deployment origins and browser-cookie policy.

HTTPS remains the default, including when an HTTPS proxy forwards plain HTTP.
Local HTTP must be selected by the operator and use a private IPv4 address.
"""
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from flask import current_app, jsonify, redirect, request, session
from flask.sessions import SecureCookieSessionInterface


MODES = ("https", "lan-http")
LAN_NETWORKS = tuple(ipaddress.ip_network(value) for value in
                     ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"))


def private_ipv4(value):
    try:
        address = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, TypeError):
        return False
    return any(address in network for network in LAN_NETWORKS)


def validate_origin(value, mode="https"):
    """Return a canonical origin without inferring transport from a request."""
    if mode not in MODES:
        raise ValueError("KEEP_TRANSPORT_MODE must be https or lan-http")
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("KEEP_URL must be an origin without a path")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise ValueError("KEEP_URL contains an invalid address or port") from error
    scheme = "http" if mode == "lan-http" else "https"
    if (parsed.scheme.lower() != scheme or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or
            parsed.query or parsed.fragment or parsed.path not in ("", "/") or
            any(char.isspace() or ord(char) < 32 for char in value) or
            not re.fullmatch(r"[A-Za-z0-9.:-]+", parsed.hostname)):
        raise ValueError(f"KEEP_URL must contain only an {scheme.upper()} origin")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("KEEP_URL contains an invalid port")
    if mode == "lan-http" and not private_ipv4(parsed.hostname):
        raise ValueError("Local HTTP requires a private or loopback IPv4 address")
    return f"{scheme}://{parsed.netloc}".rstrip("/")


def cookie_policy(mode="https", origin=""):
    """Reject an unsafe deployment before issuing session cookies."""
    if mode not in MODES:
        raise ValueError("KEEP_TRANSPORT_MODE must be https or lan-http")
    # Legacy installations can start without a URL and configure it later.
    # Local HTTP cannot enable non-Secure cookies without a validated origin.
    if origin or mode == "lan-http":
        validate_origin(origin, mode)
    return mode == "https"


# The browser checks the proposed origin. Keep never fetches a submitted URL.
def browser_id(csrf):
    return hashlib.sha256(csrf.encode()).hexdigest()


def origin(value, local=False):
    """Match browser origin serialization, including the default port."""
    value = validate_origin(value.strip(), 'lan-http' if local else 'https')
    parts = urlsplit(value)
    host = parts.hostname
    if ':' in host:
        host = '[' + host + ']'
    port = parts.port
    if port and port != (80 if local else 443):
        host += f':{port}'
    return parts.scheme + '://' + host


def local_url(base):
    if base.lower().startswith('http://'):
        return origin(base, True)
    host = os.environ.get('KEEP_BIND_ADDRESS') or '127.0.0.1'
    if not private_ipv4(host):
        return ''
    try:
        return origin(f"http://{host}:{os.environ.get('KEEP_PORT') or '5000'}", True)
    except ValueError:
        return ''


def view(state):
    local = local_url(state['base'])
    public = state['url'].lower().startswith('https://')
    current = state['url'].rstrip('/')
    if current:
        current = origin(current, not public)
    return dict(current=current, public=public, local=local,
                loopback=local.startswith('http://127.'), revision=state['revision'])


def proposed(state, mode, value):
    info = view(state)
    if mode == 'local' and info['local'] and not (info['loopback'] and info['public']):
        return info['local']
    if mode == 'public' and len(value) <= 300 and not any(c in value for c in '?#'):
        url = origin(value)
        host = urlsplit(url).hostname
        if (len(host) <= 253 and '.' in host and not host.split('.')[-1].isdigit()
                and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                        for label in host.split('.'))):
            return url
    raise ValueError('Enter an HTTPS domain without a path, query or password.')


def matches_host(url):
    if not url:
        return False
    host = request.environ.get('HTTP_HOST', '').lower()
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    expected = parts.netloc.lower()
    default = ':443' if parts.scheme == 'https' else ':80'
    return host.removesuffix(default) == expected.removesuffix(default)


class AddressSessions(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        return request.environ.get('keep.secure', super().get_cookie_secure(app))

    def save_session(self, app, session, response):
        if not request.environ.get('keep.no_cookie'):
            super().save_session(app, session, response)


def guard(state):
    """A proposed host can only run its own short-lived owner sign-in."""
    request.environ['keep.address'] = state
    url = state['url']
    secure = (url.startswith('https://') if state['managed']
              else current_app.config['SESSION_COOKIE_SECURE'])
    request.environ['keep.secure'] = secure
    if request.endpoint in ('address_probe', 'address_start'):
        request.environ['keep.no_cookie'] = True
        return
    pending = session.get('address_pending')
    if pending and matches_host(pending['target']) and pending['expires'] > time.time() and (
            pending['revision'] == state['revision'] and pending['base'] == state['base']):
        if request.endpoint in ('plex_callback', 'verify_jellyfin_setup', 'pair_maintainerr', 'static'):
            request.environ['keep.secure'] = pending['target'].startswith('https://')
            return
    if matches_host(url):
        return
    host = request.environ.get('HTTP_HOST', '').lower().split(':')[0]
    if host in ('127.0.0.1', 'localhost') and (request.endpoint == 'health' or not state['managed']):
        return
    # Retain existing HTTPS proxy compatibility until an owner switches.
    if not state['managed'] and current_app.config['KEEP_TRANSPORT_MODE'] == 'https':
        return
    request.environ['keep.no_cookie'] = True
    return 'Open Keep at its configured address.', 400


def challenge(store, state, target, csrf):
    proof = secrets.token_urlsafe(32)
    source = view(state)['current']
    data = dict(target=target, source=source, proof=proof, browser=browser_id(csrf),
                base=state['base'], revision=state['revision'])
    key = store.put_flow('address-check:' + target, 'address-check', data)
    return jsonify(url=target + '/keep-address/check/' + key, key=key, target=target)


def probe(store, key):
    # Bind the response to this installation, the exact destination and the
    # initiating browser. The probe has no account or setup authority.
    host = request.environ.get('HTTP_HOST', '').lower()
    try:
        local = private_ipv4(host.split(':')[0])
        target = origin(('http://' if local else 'https://') + host, local)
    except ValueError:
        return '', 404
    flow = store.take_flow(key, 'address-check:' + target, consume=False)
    if not flow or flow[0] != 'address-check' or not matches_host(flow[1]['target']):
        return '', 404
    data = flow[1]
    if local:
        # HTTPS pages cannot fetch an HTTP destination. Navigate back with
        # the proof in a fragment, which stays out of access logs.
        return redirect(data['source'] + '/settings/general#local-check=' + key + '.' + data['proof'])
    response = jsonify(proof=data['proof'])
    response.headers['Access-Control-Allow-Origin'] = data['source']
    return response


def verified(store, state, target, csrf, consume=False):
    flow = store.take_flow(request.form.get('key', ''), 'address-check:' + target, consume=consume)
    if not flow or flow[0] != 'address-check':
        return False
    data = flow[1]
    return (data['target'] == target and data['revision'] == state['revision']
            and data['base'] == state['base'] and data['browser'] == browser_id(csrf)
            and hmac.compare_digest(data['proof'].encode(), request.form.get('proof', '').encode()))


def handoff(store, state, target, owner, setup):
    change = dict(target=target, owner=owner, revision=state['revision'],
                  base=state['base'], expires=time.time() + 600)
    key = store.put_flow('address-start:' + target, 'address-start', dict(change=change, setup=setup))
    return redirect(target + '/keep-address/start#' + key, 303)


def take_handoff(store, state):
    target = request.headers.get('Origin', '')
    if not target.startswith(('https://', 'http://')) or not matches_host(target):
        return None
    flow = store.take_flow(request.form.get('key', ''), 'address-start:' + target)
    if not flow or flow[0] != 'address-start':
        return None
    change = flow[1]['change']
    if (change['target'] != target or change['owner'] != store.owner()
            or change['base'] != state['base'] or change['revision'] != state['revision']
            or change['expires'] <= time.time()):
        return None
    request.environ['keep.no_cookie'] = False
    request.environ['keep.secure'] = target.startswith('https://')
    session.clear()
    session['address_pending'] = change
    return flow[1]
