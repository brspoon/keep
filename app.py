from flask import Flask, jsonify, render_template, render_template_string, request, redirect, session, url_for, has_request_context, g

def get_client_ip():
    return request.remote_addr or "unknown"
import requests
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import islice
from urllib.parse import urlencode, urlsplit
from onboarding import NotificationEmailVerification, Onboarding, JellyfinRecovery, RecoveryError, DeliveryError, digest as bootstrap_digest
from connection_settings import (ConnectionSettings, CONNECTION_FIELDS, EMAIL_FIELDS, SECRETS, PLEX_FIELDS,
                                 SERVICE_URL_PORTS, split_service_url, service_url_from_form,
                                 connection_open_services, validate as validate_setting)
import deployment_transport as keep_address
import media_services
import leaving_forecast
import plex_watch_history
import artwork_cache
import discord_webhook
import seerr
import connection_monitor
import background_jobs
from dataclasses import dataclass, field
import release_updates
import notifications
import notification_settings
import notifications_routes
import notifications_app
import pushover
import email_templates
import api_v1
import helper_retirement
import plex_library_access
import plex_user_defaults
import jellyfin_users
import jellyfin_titles
import plex_defaults_email
MASKED_CONNECTION_FIELDS = tuple(name for name in SECRETS if name != 'PUSHOVER_APP_TOKEN') + ("PLEX_MACHINE_IDENTIFIER",)
from contextvars import ContextVar
from service_discovery import (JellyfinClient, JellyfinVerificationError, JellyfinUnreachable, QuickConnectUnavailable,
                               _jellyfin_id, discover_collections, paired_collections, PairingError, test_plex,
                               plex_lan_url, verify_local_plex)
import smtplib
import os
os.umask(0o077)
import errno
import socket
import ssl
import secrets
import json
import sqlite3
import time
import sys
import platform
import uuid
import html
import re
import hashlib
import math
import fcntl
from itsdangerous import URLSafeTimedSerializer, BadSignature
import xml.etree.ElementTree as ET
from contextlib import closing, contextmanager
from functools import lru_cache, wraps
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# Read release metadata once per process, independent of the working directory.
APP_VERSION = Path(__file__).with_name("VERSION").read_text(encoding="utf-8").strip()
if not APP_VERSION:
    raise RuntimeError("VERSION must contain the application release number")

def static_version(version, root):
    """Private builds can share a prerelease number while shipping different assets."""
    if '-' not in version:
        return version
    digest = hashlib.sha256()
    for path in sorted(root.rglob('*')):
        if path.suffix in {'.css', '.js', '.svg', '.png'} and path.is_file():
            digest.update(path.relative_to(root).as_posix().encode() + b'\0')
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return f'{version}-{digest.hexdigest()[:16]}'


STATIC_VERSION = static_version(APP_VERSION, Path(__file__).with_name('static'))
app = Flask(__name__)


def branded_error_page(status_code, retry_url='/', is_action=False):
    """Render recovery UI without invoking DB-backed template context processors."""
    response = app.response_class(app.jinja_env.get_template('error.html').render(
        app_version=STATIC_VERSION, theme_mode=getattr(g, 'keep_theme_mode', 'system'),
        status_code=status_code, retry_url=retry_url, is_action=is_action), mimetype='text/html')
    response.status_code = status_code
    response.headers['Cache-Control'] = 'no-store'
    return response


def missing_page(error):
    if request.path == '/api/v1' or request.path.startswith('/api/v1/'):
        return api_v1.error_response(404, 'not_found', 'Not Found.')
    if (request.path == '/api' or request.path.startswith('/api/') or request.is_json
            or request.accept_mimetypes.best_match(('text/html', 'application/json')) == 'application/json'):
        response = jsonify(error='Page not found.')
        response.status_code = 404
        response.headers['Cache-Control'] = 'no-store'
        return response
    return branded_error_page(404)


@app.errorhandler(500)
def unexpected_error(error):
    """A safe fallback that does not depend on DB-backed context processors."""
    if request.path == '/api/v1' or request.path.startswith('/api/v1/'):
        return api_v1.error_response(500, 'internal_error', 'Keep could not complete the request. Check the current state before retrying.')
    if request.path.startswith('/api/') or request.is_json:
        response = jsonify(error='Something went wrong. Check the latest state before trying again.')
    else:
        retry_url = request.path if request.method == 'GET' and not request.path.startswith('/auth/') else '/'
        return branded_error_page(500, retry_url=retry_url, is_action=request.method != 'GET')
    response.status_code = 500
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    if request.path.startswith('/keep-address'):
        response.headers['Cache-Control'] = 'no-store'
        # The handoff form must retain its same-origin Origin header.
        response.headers['Referrer-Policy'] = ('same-origin' if request.endpoint == 'address_start'
                                              and request.method == 'GET' else 'no-referrer')
    if (request.endpoint == 'static' and response.status_code == 200
            and request.args.get('v') == STATIC_VERSION
            and request.path.endswith(('.css', '.js', '.svg', '.png'))):
        response.headers['Cache-Control'] = 'private, max-age=31536000, immutable'
    if request.path.startswith(('/settings/connections', '/setup', '/auth/plex', '/login')) or getattr(g, 'jellyfin_setup', False):
        response.headers['Cache-Control'] = 'no-store'
    return response


@app.context_processor
def release_context():
    context = {"app_version": STATIC_VERSION, "release_version": APP_VERSION, "theme_mode": "system"}
    context['jellyfin'] = getattr(g, 'jellyfin_setup', False)
    if context['jellyfin']:
        context.update(capabilities={}, owner=False, granted_libraries=(),
                       plex_user={'username': getattr(g, 'jellyfin_account', {}).get('name', ''), 'thumb': ''})
    context['server_name'] = 'Jellyfin' if context['jellyfin'] else 'Plex'
    context['theme_mode'] = getattr(g, 'keep_theme_mode', 'system')
    # Details and the address handoff have no navigation, badges or Preferences menu.
    if request.endpoint in ('get_title_details', 'jellyfin_details') or (
            request.endpoint == 'address_start' and request.method == 'GET'):
        return context
    user = current_user()
    if user:
        profile = current_profile()
        if profile:
            context['theme_mode'] = profile['theme_mode']
        capabilities = user_capabilities()
        context.update(plex_user=user, owner=is_owner(), capabilities=capabilities,
                       granted_libraries=granted_library_keys(capabilities=capabilities), csrf_token=get_csrf_token(),
                       keep_duration_days=temporary_keep_days(),
                       announcement_version=ANNOUNCEMENT_VERSION,
                       announcement_unread=bool(profile and not announcement_seen(profile['plex_id'])))
        if capabilities['delete_media'] and context['granted_libraries']:
            context['personal_watch'] = personal_viewer() is not None
        if context['owner']:
            review = owner_review_summary()
            context.update(owner_review=review, review_sections=review.sections,
                           mapping_review_count=review.mappings)
        if context['jellyfin']:
            context['count_scope'] = 'live'
            return context
        context["count_scope"] = hashlib.sha256(("header:" + context["csrf_token"]).encode()).hexdigest()[:24]
    return context


app.secret_key = os.environ["FLASK_SECRET_KEY"]
if len(app.secret_key) < 32:
    raise RuntimeError("FLASK_SECRET_KEY must contain at least 32 random characters")
KEEP_TRANSPORT_MODE = os.environ.get("KEEP_TRANSPORT_MODE", "https")
try:
    secure_session_cookie = keep_address.cookie_policy(KEEP_TRANSPORT_MODE, os.environ.get("KEEP_URL", ""))
except ValueError as error:
    raise RuntimeError(str(error)) from error
app.config.update(
    MAX_CONTENT_LENGTH=1024 * 1024,
    KEEP_TRANSPORT_MODE=KEEP_TRANSPORT_MODE,
    SESSION_COOKIE_SECURE=secure_session_cookie,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
)
app.session_interface = keep_address.AddressSessions()

MAINTAINERR_URL = ""
SMTP_HOST = ""
SMTP_PORT = 465
SMTP_USER = ""
SMTP_FROM = ""
SMTP_SENDER_NAME = "Keep"
SMTP_SECURITY = "ssl"
EMAIL_ENABLED = "false"
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD")
KEEP_WEBHOOK_SECRET = os.environ.get("KEEP_WEBHOOK_SECRET", "")
KEEP_URL = os.environ.get("KEEP_URL", "")
PLEX_CLIENT_IDENTIFIER = os.environ.get("PLEX_CLIENT_IDENTIFIER", "Keep")
PLEX_PRODUCT = "Keep"
PLEX_AUTH_BASE = "https://app.plex.tv/auth"
PLEX_API_BASE = "https://plex.tv/api/v2"
PLEX_SERVER_URL = os.environ.get("PLEX_SERVER_URL", "").rstrip("/")
PLEX_MACHINE_IDENTIFIER = os.environ.get("PLEX_MACHINE_IDENTIFIER", "")
PLEX_OWNER_ID = os.environ.get("PLEX_OWNER_ID", "")
if PLEX_OWNER_ID and not re.fullmatch(r"[1-9][0-9]*", PLEX_OWNER_ID):
    raise RuntimeError("Set PLEX_OWNER_ID to the operator-selected Plex account ID before starting Keep")
PLEX_ADMIN_TOKEN = os.environ.get("PLEX_ADMIN_TOKEN", "")
PLEX_ACCESS_SYNC_SECONDS = int(os.environ.get("PLEX_ACCESS_SYNC_SECONDS", "900"))
PLEX_ACCESS_LEASE_SECONDS = 24 * 60 * 60
LOCAL_SETUP_SECONDS = 24 * 60 * 60
PASSWORD_MIN_LENGTH = 15
TEMPORARY_KEEP_DAYS = 30
TEMPORARY_KEEP_MIGRATION = "temporary-keeps-v1"
COLLECTIONS = {}
RECIPIENT_COLLECTION_IDS = ()
password_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
DUMMY_PASSWORD_HASH = password_hasher.hash(secrets.token_urlsafe(32))




KEEP_DB_PATH = os.environ.get("KEEP_DB_PATH", "/app/data/keep.sqlite3")

connection_settings = None
onboarding = None
def owner_id():
    return onboarding.owner()



_settings_snapshot = ContextVar('keep_settings', default=None)


def connection_editor_fields():
    labels = dict(zip(CONNECTION_FIELDS + EMAIL_FIELDS, (
        'Maintainerr URL', 'Plex server URL', 'Plex machine identifier', 'Plex administrator token',
        'Radarr URL', 'Radarr API key', 'Sonarr URL', 'Sonarr API key',
        'Seerr URL', 'Seerr API key', 'Tautulli URL', 'Tautulli API key',
        'Email delivery', 'SMTP host', 'SMTP port', 'SMTP encryption', 'SMTP username',
        'SMTP password', 'Sender email address', 'Sender display name')))
    fields = [{"name": name, "label": labels[name], "managed": name in os.environ and name not in PLEX_FIELDS,
               "secret": name in MASKED_CONNECTION_FIELDS,
               "removable": name in SECRETS,
               "configured": name in MASKED_CONNECTION_FIELDS and bool(connection_value(name)),
               "value": "" if name in MASKED_CONNECTION_FIELDS else connection_value(name)}
              for name in CONNECTION_FIELDS + EMAIL_FIELDS]
    return {field['name']:field for field in fields}


def server_identity(connection):
    if not connection:
        return ''
    return connection['server']['id'], connection['url'], connection['admin']['id']


def connection_value(name):
    if name == 'KEEP_URL' and has_request_context() and 'keep.address' in request.environ:
        return request.environ['keep.address']['url']
    if name == 'JELLYFIN_SERVER':
        connection = onboarding.jellyfin_connection() if owner_id().startswith('jellyfin:') else None
        return server_identity(connection)
    snapshot = _settings_snapshot.get()
    fallback = globals().get(name, '')
    value = snapshot.get(name, fallback) if snapshot is not None else connection_settings.get(name, fallback)
    if name == 'KEEP_URL':
        return onboarding.keep_address(value)['url']
    return value


def get_collections():
    raw = connection_value('KEEP_COLLECTIONS')
    return {int(key): label for key, label in json.loads(raw).items()} if raw else COLLECTIONS


def recipient_collection_ids():
    return tuple(get_collections())


def email_enabled():
    return connection_value('EMAIL_ENABLED') == 'true'


def email_delivery_configured():
    return email_enabled() and all((connection_value(key) or '').strip() for key in ('SMTP_HOST', 'SMTP_FROM'))


def notification_actor():
    profile = current_profile()
    user = current_user()
    return notification_settings.Actor(str(user.get('id', '')),
        bool(profile and profile['status'] == 'active' and plex_account_access_active(profile)),
        bool(profile and str(profile['plex_id']) == owner_id()),
        session_version=user.get('session_version', -1))


def notification_settings_store(*, initialize=False):
    return notification_settings.Settings(KEEP_DB_PATH, initialize=initialize,
        connections=connection_settings, owner_id=owner_id,
        profile_access=plex_account_access_active)


def notification_store(*, read_only=False):
    if read_only:
        return notifications.Store(KEEP_DB_PATH, initialize=False)
    store = app.extensions.get('keep_notifications')
    if store is None or store.path != Path(KEEP_DB_PATH):
        store = notifications.Store(KEEP_DB_PATH)
        app.extensions['keep_notifications'] = store
    return store


def notification_enabled_providers():
    return notification_runtime().enabled_providers()


def notification_jobs_enabled():
    # The reminder and delivery workers also serve non-email channels.
    if email_enabled():
        return True
    if not has_request_context():
        return bool(notification_enabled_providers())
    if 'keep.notifications_enabled' not in request.environ:
        request.environ['keep.notifications_enabled'] = bool(notification_enabled_providers())
    return request.environ['keep.notifications_enabled']


@app.before_request
def load_settings_snapshot():
    # Keep the origin stable for the entire request. Other workers see a
    # confirmed change on their next read without a process restart.
    state = onboarding.keep_address(connection_settings.get('KEEP_URL', KEEP_URL))
    denied = keep_address.guard(state)
    if denied or request.endpoint in ('static', 'address_probe'):
        return denied
    onboarding.cleanup()
    # Nested requests can share the application context (g), but not the
    # request. Restore exactly the snapshot each request replaced.
    request.environ['keep.settings_token'] = _settings_snapshot.set(connection_settings.snapshot())


@app.teardown_request
def release_settings_snapshot(error=None):
    token = request.environ.pop('keep.settings_token', None)
    if token is not None:
        _settings_snapshot.reset(token)



def attribution_db():
    db = sqlite3.connect(KEEP_DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    return db






def short_keeper_name(full_name):
    parts = full_name.split()
    if len(parts) > 1:
        return f"{parts[0]} {parts[-1][0].upper()}"
    return parts[0] if parts else ""


def get_keeper_names():
    with closing(attribution_db()) as db:
        return {
            row["plex_id"]: row["display_name"] or row["plex_username"]
            for row in db.execute("SELECT plex_id, plex_username, display_name FROM user_profiles")
        }


def plex_account_access_active(profile):
    """Bound Plex-derived access by the most recent positive verification."""
    if not profile:
        return False
    if profile['auth_type'] != 'plex':
        return True
    if profile['plex_access'] != 'active':
        return False
    if str(profile['plex_id']) == owner_id():
        return True
    try:
        checked = datetime.fromisoformat(profile['plex_checked_at'])
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - checked).total_seconds()
    except (TypeError, ValueError):
        return False
    return 0 <= age < PLEX_ACCESS_LEASE_SECONDS


def hold_plex_identity(db, uid, username, email):
    """Never take over an existing local account based on an email match."""
    if uid == owner_id():
        return False
    matches = db.execute("""SELECT * FROM user_profiles WHERE auth_type='local'
        AND (former_plex=? OR (?<>'' AND lower(email)=lower(?)) OR plex_conflict IS NOT NULL)""",
        (uid, email, email)).fetchall()
    for row in matches:
        conflict = json.loads(row['plex_conflict'] or '{}')
        if conflict.get('id') == uid and conflict.get('ignored'):
            return True
    for row in matches:
        if row['former_plex'] == uid or (email and row['email'].lower() == email.lower()):
            conflict = dict(id=uid, username=username, email=email)
            db.execute('UPDATE user_profiles SET plex_conflict=? WHERE plex_id=?',
                       (json.dumps(conflict), row['plex_id']))
            return True
    return False


def plex_profile_email(db, uid, email):
    if email and db.execute('SELECT 1 FROM user_profiles WHERE lower(email)=lower(?) AND plex_id<>?',
                            (email,uid)).fetchone():
        db.execute("UPDATE user_profiles SET account_review=? WHERE plex_id=?",
                   ('Plex email already in use. Resolve the duplicate address and sync Plex again.',uid))
        return ''
    db.execute("UPDATE user_profiles SET account_review='' WHERE plex_id=? AND account_review LIKE 'Plex email %'", (uid,))
    return email


def remember_plex_user(user, *, access_verified=False, from_keep=False):
    if user.get("auth_type") == "local":
        with closing(attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET last_seen_at = CURRENT_TIMESTAMP WHERE plex_id = ?",
                       (str(user["id"]),))
        return
    with closing(attribution_db()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=?',
                             (str(user['id']),)).fetchone()
        uid = str(user['id'])
        if not profile and hold_plex_identity(db, uid, user.get('username',''), user.get('email') or ''):
            return False
        if profile and profile['auth_type'] != 'plex':
            return False
        if profile and from_keep:
            # A Keep action can carry an older session address than the last verified sync.
            user = dict(user, email=profile['email'])
        if profile and access_verified:
            user = dict(user, email=plex_profile_email(db, uid, user.get('email') or profile['email']))
            if profile['email'] != user['email']:
                retire_email(db,profile['email'],user['email'])
        if not profile and access_verified and uid != owner_id():
            address = plex_profile_email(db,uid,user.get('email') or '')
            if address:
                retire_email(db,address)
            user = dict(user,email=address)
        expired = bool(access_verified and profile and profile['plex_access'] == 'active'
                       and not plex_account_access_active(profile))
        db.execute("""
            INSERT INTO user_profiles(plex_id, plex_username, email, last_seen_at,
                                      plex_access, plex_checked_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP, 'active',
                    CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE NULL END)
            ON CONFLICT(plex_id) DO UPDATE SET
                plex_username = excluded.plex_username,
                email = excluded.email,
                last_seen_at = CURRENT_TIMESTAMP,
                plex_access = CASE WHEN ? THEN 'active' ELSE user_profiles.plex_access END,
                plex_checked_at = CASE WHEN ? THEN CURRENT_TIMESTAMP
                                       ELSE user_profiles.plex_checked_at END,
                session_version = user_profiles.session_version + ?
        """, (str(user["id"]), user.get("username") or "", user.get("email") or "",
              int(access_verified), int(access_verified), int(access_verified), int(expired)))
        if profile is None and access_verified and owner_id() and str(user['id']) != owner_id():
            db.execute('UPDATE user_profiles SET email_watermark=? WHERE plex_id=?',(plex_user_defaults.queue_watermark(db),uid))
            plex_user_defaults.enroll_new_users(db, [str(user['id'])], owner_id(), email_available=email_delivery_configured())
    if profile is None and access_verified and owner_id() and str(user['id']) != owner_id():
        try:
            job_store().request_run('plex-access-sync')
        except sqlite3.Error:
            app.logger.warning('Plex defaults will refresh at the next scheduled account sync')


def mark_plex_access(plex_id, access):
    """Record an authoritative Plex access result and invalidate active sessions on change."""
    if access not in ("active", "revoked"):
        raise ValueError("Invalid Plex access state")
    with closing(attribution_db()) as db, db:
        row = db.execute("""SELECT plex_access FROM user_profiles
            WHERE plex_id = ? AND auth_type = 'plex'""", (str(plex_id),)).fetchone()
        if not row:
            return False
        changed = row["plex_access"] != access
        db.execute("""UPDATE user_profiles SET plex_access = ?, plex_checked_at = CURRENT_TIMESTAMP,
            session_version = session_version + ? WHERE plex_id = ?""",
            (access, int(changed), str(plex_id)))
    return changed


def _plex_sync_connection(*, fresh=False):
    values = connection_settings.snapshot() if fresh else None
    return {'owner': owner_id(), **{name: (values.get(name, globals().get(name, ''))
        if values is not None else connection_value(name)) for name in PLEX_FIELDS}}


def _plex_sync_scope(connection):
    return hashlib.sha256(json.dumps(connection, sort_keys=True).encode()).hexdigest()


def plex_defaults_scope():
    """Bind derived access to the exact current server and integration settings."""
    values = connection_settings.snapshot()
    names = PLEX_FIELDS + ('RADARR_URL', 'RADARR_API_KEY', 'SONARR_URL',
        'SONARR_API_KEY', 'MAINTAINERR_URL', 'KEEP_COLLECTIONS')
    configuration = {'owner': owner_id(), **{name: values.get(name, globals().get(name, ''))
                                           for name in names}}
    return hashlib.sha256(json.dumps(configuration, sort_keys=True).encode()).hexdigest()


def get_plex_library_access_snapshot(snapshot):
    """Read bounded library proofs without holding a database write transaction."""
    from service_discovery import read_service
    connection = _plex_sync_connection(fresh=True)
    scope = plex_defaults_scope()
    deadline = min(time.monotonic() + 45, snapshot['started'] + 55)
    headers = {**plex_headers(), 'Accept': 'application/xml',
               'X-Plex-Token': connection['PLEX_ADMIN_TOKEN']}

    def read(url):
        if time.monotonic() >= deadline:
            raise ValueError('Plex library refresh exceeded its deadline')
        root = ET.fromstring(read_service(url, headers, deadline=deadline))
        if time.monotonic() >= deadline:
            raise ValueError('Plex library refresh exceeded its deadline')
        return root

    try:
        proof = plex_library_access.collect({name: connection[name] for name in
            ('PLEX_SERVER_URL', 'PLEX_MACHINE_IDENTIFIER')}, read,
            snapshot['authorized'] - {connection['owner']})
        if connection != _plex_sync_connection(fresh=True) or scope != plex_defaults_scope():
            return None, None, []
        rows = []
        base = connection_value('MAINTAINERR_URL')
        if base:
            try:
                rows = json.loads(read_service(base.rstrip('/') + '/api/collections', deadline=deadline))
                if not isinstance(rows, list) or len(rows) > 200:
                    rows = []
            except (requests.RequestException, ValueError, TypeError):
                rows = []
        if scope != plex_defaults_scope() or time.monotonic() >= deadline:
            return None, None, []
        return proof, scope, rows
    except (requests.RequestException, ET.ParseError, ValueError, TypeError):
        app.logger.warning('Plex library access is unavailable; automatic defaults deferred')
        return None, scope, []


def _plex_sync_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value):
        raise ValueError('Invalid Plex account identity')
    return value


def _plex_sync_text(value, limit):
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > limit or any(ord(char) < 32 for char in value):
        raise ValueError('Invalid Plex account metadata')
    return ' '.join(value.split())


def get_plex_user_access_snapshot():
    """Read one bounded, server-scoped access/identity snapshot; failures grant nothing."""
    from service_discovery import read_service
    started = time.monotonic()
    deadline = started + 45
    try:
        connection = _plex_sync_connection()
        if (not all(connection.values())
                or connection != _plex_sync_connection(fresh=True)):
            return None
        owner = _plex_sync_id(connection['owner'])
        headers = {**plex_headers(), 'Accept': 'application/xml',
                   'X-Plex-Token': connection['PLEX_ADMIN_TOKEN']}

        def read(url):
            if time.monotonic() >= deadline:
                raise ValueError('Plex user refresh exceeded its deadline')
            root = ET.fromstring(read_service(url, headers))
            if time.monotonic() >= deadline or root.tag != 'MediaContainer' or len(root) > 5000:
                raise ValueError('Invalid Plex user response')
            return root

        identity = read(connection['PLEX_SERVER_URL'] + '/identity')
        if identity.get('machineIdentifier') != connection['PLEX_MACHINE_IDENTIFIER']:
            raise ValueError('Plex server identity changed')
        accounts = read(connection['PLEX_SERVER_URL'] + '/accounts')
        shared = read('https://plex.tv/api/users/')
        authorized, account_ids, seen, profiles = {owner}, set(), set(), {}
        for account in accounts:
            if account.tag != 'Account':
                raise ValueError('Invalid Plex account response')
            # PMS includes a local system account numbered zero. It is not a
            # Plex account identity and must never authorize or import a user.
            account_id = '0' if account.get('id') == '0' else _plex_sync_id(account.get('id'))
            if account_id in account_ids:
                raise ValueError('Duplicate Plex account identity')
            account_ids.add(account_id)
        # Preserve existing access-proof semantics for known server accounts.
        # Server account history alone never imports a new Keep profile.
        authorized.update(account_ids - {'0'})
        for user in shared:
            if user.tag != 'User':
                raise ValueError('Invalid Plex user response')
            user_id = _plex_sync_id(user.get('id'))
            if user_id in seen:
                raise ValueError('Duplicate Plex user identity')
            seen.add(user_id)
            username = _plex_sync_text(user.get('username'), 200)
            if '@' in username:
                username = ''
            email = _plex_sync_text(user.get('email'), 254)
            if email and not valid_email_address(email):
                raise ValueError('Invalid Plex account email')
            machines, active = set(), False
            for server in user:
                if server.tag != 'Server':
                    raise ValueError('Invalid Plex user server response')
                machine = server.get('machineIdentifier')
                if not machine or machine in machines:
                    raise ValueError('Ambiguous Plex server identity')
                machines.add(machine)
                if machine != connection['PLEX_MACHINE_IDENTIFIER']:
                    continue
                pending = server.get('pending')
                if pending not in ('0', '1'):
                    raise ValueError('Plex share acceptance cannot be verified')
                if pending == '1':
                    continue
                all_libraries = server.get('allLibraries')
                libraries = server.get('numLibraries')
                if (all_libraries not in ('0', '1') or
                        (libraries is not None and not re.fullmatch(r'[0-9]{1,6}', libraries)) or
                        (all_libraries == '0' and libraries is None)):
                    raise ValueError('Plex shared libraries cannot be verified')
                active = all_libraries == '1' or int(libraries or '0') > 0
            if active:
                authorized.add(user_id)
                if username and user_id != owner:
                    profiles[user_id] = {'username': username, 'email': email}
        if connection != _plex_sync_connection(fresh=True):
            return None
        return {'authorized': authorized, 'profiles': profiles,
                'scope': _plex_sync_scope(connection), 'started': started}
    except (requests.RequestException, ET.ParseError, ValueError, TypeError, sqlite3.Error):
        app.logger.error('Could not refresh Plex user access')
        return None


def get_authorized_plex_user_ids():
    """Return current access IDs, preserving the existing ID-only caller contract."""
    snapshot = get_plex_user_access_snapshot()
    return snapshot['authorized'] if snapshot is not None else None


def _plex_snapshot_current(snapshot):
    if (not isinstance(snapshot, dict) or set(snapshot) != {'authorized', 'profiles', 'scope', 'started'}
            or not isinstance(snapshot['authorized'], set) or not isinstance(snapshot['profiles'], dict)
            or type(snapshot['started']) not in (int, float)):
        return False
    try:
        if owner_id() not in snapshot['authorized'] or not set(snapshot['profiles']) <= snapshot['authorized']:
            return False
        for user_id in snapshot['authorized']:
            _plex_sync_id(user_id)
        for user_id, identity in snapshot['profiles'].items():
            if (user_id == owner_id() or not isinstance(identity, dict)
                    or set(identity) != {'username', 'email'}):
                return False
            username, email = identity['username'], identity['email']
            if (not username or '@' in username or _plex_sync_text(username, 200) != username
                    or _plex_sync_text(email, 254) != email or (email and not valid_email_address(email))):
                return False
        age = time.monotonic() - snapshot['started']
        return (math.isfinite(age) and 0 <= age < 60
                and snapshot['scope'] == _plex_sync_scope(_plex_sync_connection(fresh=True)))
    except (ValueError, TypeError, sqlite3.Error):
        return False


def sync_plex_user_access():
    snapshot = get_plex_user_access_snapshot()
    if snapshot is None:
        with closing(attribution_db()) as db, db:
            plex_user_defaults.reconcile(db, proof=None, scope=plex_defaults_scope(),
                                         owner_id=owner_id())
        return None
    proof, proof_scope, collection_rows = get_plex_library_access_snapshot(snapshot)
    seerr_store()
    changes, imported, updated, new_ids = [], [], set(), []
    with closing(attribution_db()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if not _plex_snapshot_current(snapshot):
            plex_user_defaults.reconcile(db, proof=None, scope=plex_defaults_scope(),
                                         owner_id=owner_id())
            return None
        authorized = snapshot['authorized']
        existing = {user_id: db.execute('SELECT * FROM user_profiles WHERE plex_id=?',
                                      (user_id,)).fetchone() for user_id in snapshot['profiles']}
        if any(user and user['auth_type'] != 'plex' for user in existing.values()):
            # Reject the entire snapshot before any write; never reinterpret a
            # local account or partially import a conflicting set of identities.
            app.logger.error('Plex discovery conflicts with an existing account')
            plex_user_defaults.reconcile(db, proof=None, scope=plex_defaults_scope(),
                                         owner_id=owner_id())
            return None
        for user_id, identity in snapshot['profiles'].items():
            user = existing[user_id]
            username, email = identity['username'], identity['email']
            if not user:
                if hold_plex_identity(db, user_id, username, email):
                    continue
                db.execute("""INSERT INTO user_profiles
                    (plex_id, plex_username, email, auth_type, status, plex_access,
                     plex_checked_at, plex_sync_visible)
                    VALUES (?, ?, ?, 'plex', 'active', 'active', CURRENT_TIMESTAMP, 1)""",
                    (user_id, username, email))
                if email and not plex_profile_email(db,user_id,email):
                    db.execute("UPDATE user_profiles SET email='' WHERE plex_id=?",(user_id,))
                elif email:
                    retire_email(db,email)
                db.execute('UPDATE user_profiles SET email_watermark=? WHERE plex_id=?',(plex_user_defaults.queue_watermark(db),user_id))
                imported.append(username)
                new_ids.append(user_id)
                updated.add(user_id)
            else:
                next_email = plex_profile_email(db, user_id, email or user['email'])
                if user['email'] != next_email:
                    retire_email(db,user['email'],next_email)
                if user['plex_username'] != username or user['email'] != next_email:
                    db.execute('UPDATE user_profiles SET plex_username=?, email=? WHERE plex_id=?',
                               (username, next_email, user_id))
                    updated.add(user_id)
        users = db.execute("SELECT * FROM user_profiles WHERE auth_type = 'plex'").fetchall()
        for user in users:
            is_authorized = str(user['plex_id']) in authorized
            if (not is_authorized and not user['plex_sync_visible']
                    and plex_account_access_active(user)):
                continue
            next_access = 'active' if is_authorized else 'revoked'
            changed = user['plex_access'] != next_access
            db.execute("""UPDATE user_profiles SET plex_access = ?,
                plex_checked_at = CURRENT_TIMESTAMP, plex_sync_visible = ?,
                session_version = session_version + ? WHERE plex_id = ?""",
                (next_access, int(is_authorized or user['plex_sync_visible']),
                 int(changed or (is_authorized and not plex_account_access_active(user))), user['plex_id']))
            if changed:
                changes.append((user['display_name'] or user['plex_username'] or user['plex_id'], next_access))
                updated.add(user['plex_id'])
        current_scope = plex_defaults_scope()
        plex_user_defaults.enroll_new_users(db, new_ids, owner_id(), email_available=email_delivery_configured())
        plex_user_defaults.reconcile(db,
            proof=proof if proof_scope == current_scope else None,
            scope=current_scope, owner_id=owner_id(), new_user_ids=new_ids)
        plex_defaults_email.seed_collection_mappings(db, collection_rows,
            scope=current_scope, collection_ids=recipient_collection_ids())
        plex_defaults_email.reconcile(db, scope=current_scope,
            collection_ids=recipient_collection_ids())
        if proof and proof_scope == current_scope:
            reconcile_accounts(db)
    for label in imported:
        log_activity('plex-user-discovered', f'Discovered Plex user {label}',
                     actor={'username': 'Keep access sync'})
    for label, access in changes:
        description = (f'Restored Plex access for {label}' if access == 'active'
                       else f'Marked {label} as no longer having Plex access')
        log_activity('plex-access-changed', description, actor={'username': 'Keep access sync'})
    return len(updated)


def local_session_user(profile):
    return {
        "id": profile["plex_id"],
        "username": profile["display_name"] or profile["full_name"] or profile["email"],
        "email": profile["email"],
        "thumb": "",
        "auth_type": "local",
        "session_version": profile["session_version"],
    }


def token_digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def persistent_rate_limit(action, limit, window_seconds):
    """Return a 429 response after a per-client fixed-window limit is exhausted."""
    now = int(time.time())
    window_started = now - (now % window_seconds)
    client_key = hashlib.sha256(
        f"{app.secret_key}\0{get_client_ip()}".encode("utf-8")
    ).hexdigest()
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT window_started, attempts FROM auth_rate_limits
            WHERE action = ? AND client_key = ?""", (action, client_key)).fetchone()
        if not row or row["window_started"] != window_started:
            attempts = 1
            db.execute("""INSERT INTO auth_rate_limits(action, client_key, window_started, attempts)
                VALUES (?, ?, ?, 1) ON CONFLICT(action, client_key) DO UPDATE SET
                window_started = excluded.window_started, attempts = 1""",
                (action, client_key, window_started))
        else:
            attempts = row["attempts"] + 1
            db.execute("""UPDATE auth_rate_limits SET attempts = ?
                WHERE action = ? AND client_key = ?""", (attempts, action, client_key))
        db.execute("DELETE FROM auth_rate_limits WHERE window_started < ?",
                   (now - 24 * 60 * 60,))
    if attempts <= limit:
        return None
    response = app.make_response(("Too many requests. Please try again later.", 429))
    response.headers["Retry-After"] = str(max(1, window_started + window_seconds - now))
    return response


def activity_actor(user=None):
    if user is None:
        user = current_user() if has_request_context() else {}
    return (
        str(user.get("id") or ""),
        user.get("display_name") or user.get("username") or user.get("email") or "System",
    )


def log_activity(action, description, actor=None):
    actor_id, actor_name = activity_actor(actor)
    try:
        with closing(attribution_db()) as db, db:
            return db.execute("""INSERT INTO activity_log(actor_id, actor_name, action, description)
                VALUES (?, ?, ?, ?)""", (actor_id, actor_name, action, description)).lastrowid
    except sqlite3.Error:
        app.logger.error("Could not record activity %s", action)


def queue_keep_action(activity_id, kind, collection_id, item, title, days=None):
    """Snapshot successful user actions only for an opted-in owner."""
    if not activity_id:
        return
    try:
        settings = notification_settings_store()
        push_ready = settings.installation_view()['ready']
        if not push_ready and not settings.enabled_channels():
            return
        collections = get_collections()
        actor_id, _ = activity_actor()
        payload = dict(actor_id=actor_id, owner_id=str(owner_id()), collection_id=collection_id)
        targets = settings.channel_destinations(collections)
        if push_ready:
            targets.extend(settings.destinations(available_collections=collections))
        if not any(notifications.Store.allows_keep(t, kind, payload) for t in targets):
            return
        with closing(attribution_db()) as db:
            profile = db.execute("SELECT display_name, plex_username, auth_type FROM user_profiles WHERE plex_id=?",
                                 (actor_id,)).fetchone()
        actor = profile['display_name'] if profile else None
        if not actor and profile and profile['auth_type'] in ('plex', 'jellyfin'):
            actor = profile['plex_username']
        label = ' '.join(str(title).split())[:160]
        year = (item.get('mediaData') or {}).get('year')
        if type(year) is int and 1800 <= year <= 9999:
            label += f' ({year})'
        payload.update(actor=' '.join((actor or 'Keep user').split())[:60], title=label,
                       collection=' '.join(collections[collection_id].split())[:100], days=days)
        payload.update(poster_url=discord_webhook.poster(item.get('image_path')), poster_id=item.get('mediaServerId'))
        notification_store().queue_keep(activity_id, kind, payload)
    except Exception:
        # A notification failure must never turn a completed Keep into a failed request.
        app.logger.error('Could not queue Keep activity notification')


@app.template_test('calendar_date')
def is_calendar_date(value):
    return isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) is not None


@app.template_filter('ui_instant')
def ui_instant(value):
    """Normalize instants for HTML. SQLite timestamps without an offset are UTC."""
    if is_calendar_date(value):
        return None
    try:
        return leaving_forecast.parse_date(value)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def relative_timestamp(value):
    if not value:
        return "Never"
    moment = ui_instant(value)
    if moment is None:
        return "Unknown"
    seconds = max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))
    if seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} hr ago"
    return "1 day ago" if seconds < 172800 else f"{seconds // 86400} days ago"


def invite_expiry_label(value):
    if not value:
        return "No setup link pending"
    seconds = int(value - time.time())
    if seconds <= 0:
        return "Setup link expired"
    if seconds < 3600:
        return f"Setup link expires in {max(1, seconds // 60)} min"
    return f"Setup link expires in {(seconds + 3599) // 3600} hr"


def get_local_user_by_token(token):
    digest = token_digest(token)
    with closing(attribution_db()) as db:
        return db.execute("""SELECT * FROM user_profiles
            WHERE auth_type = 'local' AND invite_token_hash = ?
              AND invite_expires_at > ?""", (digest, time.time())).fetchone()


def current_user():
    """Keep identity for this request. Preserve the existing Plex session format."""
    if getattr(g, 'jellyfin_setup', False):
        return getattr(g, 'header_user', None) or {}
    return session.get('plex_user') or {}


def is_owner():
    user = current_user()
    owner = owner_id()
    return bool(owner) and str(user.get("id")) == owner


def current_owner_session():
    if not is_owner():
        return False
    if getattr(g, 'jellyfin_setup', False):
        return jellyfin_viewer_current(g.jellyfin_connection, g.jellyfin_account)
    with closing(attribution_db()) as db:
        profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=?', (owner_id(),)).fetchone()
    user = current_user()
    return bool(profile and profile['status'] == 'active' and profile['auth_type'] == 'plex'
                and profile['plex_access'] == 'active'
                and user.get('session_version', 0) == profile['session_version'])


def can_remove_any_keep(user=None):
    user = user or current_user()
    plex_id = str(user.get("id") or "")
    if not plex_id:
        return False
    if owner_id() and plex_id == owner_id():
        return True
    with closing(attribution_db()) as db:
        profile = db.execute(
            "SELECT can_remove_any FROM user_profiles WHERE plex_id = ?", (plex_id,)
        ).fetchone()
    return bool(profile and profile["can_remove_any"])


def user_capabilities(user=None):
    user = user or current_user()
    user_id = str(user.get("id") or "")
    installation_owner = owner_id()
    owner = bool(installation_owner) and user_id == installation_owner
    if not user_id:
        return {"owner": False, "keep_indefinitely": False,
                "manage_any": False, "remove_any": False, "delete_media": False, "delete_any": False}
    with closing(attribution_db()) as db:
        profile = db.execute("""SELECT can_keep_indefinitely, can_remove_any,
            can_delete_media, can_delete_any FROM user_profiles WHERE plex_id = ?""", (user_id,)).fetchone()
        automatic = (automatic_plex_library_keys(db, user_id)
                     if profile and not owner and not installation_owner.startswith('jellyfin:') else set())
    if (profile and not owner and installation_owner.startswith('jellyfin:')
            and has_request_context() and getattr(g, 'jellyfin_account', None)
            and user_id == g.jellyfin_account['uid']):
        automatic = granted_library_keys(user)
    manage_any = owner or bool(profile and profile["can_remove_any"])
    return {
        "owner": owner,
        "keep_indefinitely": owner or bool(profile and profile["can_keep_indefinitely"]),
        "manage_any": manage_any,
        # Retained for compatibility with existing templates and callers.
        "remove_any": manage_any,
        "delete_media": owner or bool(profile and profile["can_delete_media"]) or bool(automatic),
        "delete_any": owner or bool(profile and profile["can_delete_media"] and profile["can_delete_any"]),
    }


def can_keep_indefinitely(user=None):
    return user_capabilities(user)["keep_indefinitely"]


def section_key(section):
    return 'plex:' + connection_value('PLEX_MACHINE_IDENTIFIER') + ':' + section


def management_configured():
    return any(connection_settings.configured(service,connection_value) for service in ('radarr','sonarr'))


def library_policy(db, *, include_share_counts=False):
    scope = plex_defaults_scope()
    services = {name for name in ('radarr', 'sonarr')
                if connection_settings.configured(name, connection_value)}
    roots = [dict(row) for row in db.execute(
        'SELECT * FROM media_libraries ORDER BY name COLLATE NOCASE, library_key')
        if row['service'] in services]
    proof, matches, decisions = plex_user_defaults.mapping_snapshot(db, roots, scope)
    catalog = proof['sections'] if proof else None
    # Library visibility comes from Plex sections, independent of Manage Library
    # permissions and the number of Radarr or Sonarr folders mapped to them.
    share_counts = {uid: len(share['sections']) for uid, share in proof['users'].items()
                    if not share['restricted']} if include_share_counts and proof else {}
    sections = {section_key(k): dict(library_key=section_key(k), name=v['name'],
                service='Movies' if v['kind']=='movie' else 'TV shows', kind=v['kind'], id=k,
                managed=any(ids == [k] for ids in matches.values())) for k,v in (catalog or {}).items()}
    return dict(sections=sections, roots=roots, matches=matches, services=services, scope=scope,
                catalog=catalog, decisions=decisions, share_counts=share_counts,
                seerr=connection_settings.configured('seerr', connection_value))


@dataclass
class OwnerReview:
    """Owner attention indicators derived from local state. Never used for authorization."""

    accounts: dict = field(default_factory=dict)
    upgrade: int = 0
    mappings: int = 0
    connections: dict = field(default_factory=dict)
    notifications: dict = field(default_factory=dict)
    activity: int = 0
    jobs: list = field(default_factory=list)

    @property
    def sections(self):
        return {name: count for name, count in (
            ('users', len(self.accounts) + bool(self.upgrade)),
            ('connections', self.mappings + len(self.connections)),
            ('notifications', len(self.notifications)),
            ('activity', self.activity), ('jobs', len(self.jobs)),
        ) if count}


def review_libraries(policy):
    """Cache section keys only. The header must not parse every Plex user's grants."""
    # A suspended grant caused by an excluded or unresolved folder isn't a
    # separate account issue. Include only services with eligible folders.
    pending = {root['service'] for root in policy['roots']
               if policy['decisions'].get(root['library_key'], {}).get('mode') in ('blocked', 'review')
               or policy['decisions'].get(root['library_key'], {}).get('issue')}
    return {key: (True if section['managed'] else
                  None if ('radarr' if section['kind'] == 'movie' else 'sonarr') in pending else False)
            for key, section in policy['sections'].items()}


def account_reviews(db, sections):
    issues = {}
    for row in db.execute("""SELECT plex_id, auth_type, account_review, plex_conflict,
                             local_sections, can_delete_media, status FROM user_profiles
                             WHERE auth_type='local' OR account_review != '' OR plex_conflict != ''"""):
        try:
            conflict = json.loads(row['plex_conflict'] or '{}')
            selected = sections.keys() & json.loads(row['local_sections'] or '[]')
        except (TypeError, ValueError):
            issues[row['plex_id']] = 'Check the saved account and library selections.'
            continue
        reason = row['account_review']
        if isinstance(conflict, dict) and conflict and not conflict.get('ignored'):
            reason = 'A Plex account matches this local user. Review the sign-in options below.'
        elif not reason and row['auth_type'] == 'local' and sections and row['status'] != 'disabled':
            if not selected:
                reason = LIBRARY_REQUIRED
            elif (row['can_delete_media'] and any(sections.values())
                  and all(sections[key] is False for key in selected)):
                # A pending folder match belongs under Connections. Prompt for an
                # account change only if there is a usable alternative.
                reason = 'Review management access. No selected library has a verified mapping.'
        if reason:
            issues[row['plex_id']] = reason
    return issues


def service_reviews(db, settings, getter, push, owner):
    providers, connections = {}, {}
    if getter('EMAIL_ENABLED') == 'true' and (
            not settings.configured('email', getter) or not getter('SMTP_FROM')):
        providers['email'] = 'Check the SMTP settings and sender address.'
    if push['configuration_error'] or push['enabled'] and not push['configured']:
        providers['pushover'] = push['configuration_error'] or 'Add a Pushover app token or turn off Pushover.'
    elif push['ready'] and db.execute("""SELECT 1 FROM pushover_preferences
            WHERE user_id=? AND enabled=1 AND user_key=''""", (owner,)).fetchone():
        providers['pushover'] = 'Enter your Pushover user key or turn off personal delivery.'
    for service, fingerprint in settings.unresolved_failures(db).items():
        if service not in ('plex','jellyfin','maintainerr','radarr','sonarr','seerr','tautulli','email'):
            continue
        if (settings.configured(service, getter) and
                fingerprint == settings.connection_fingerprint(service, getter)):
            target = providers if service == 'email' else connections
            target.setdefault(service, 'SMTP checks failed repeatedly. Check your email settings, save any changes, then select Test SMTP.'
                              if service == 'email' else 'Repeated checks failed. Verify the connection settings and test again.')
    return connections, providers


def record_mapping_reviews(db, policy):
    """Keep the menu inexpensive. These counts are never used to grant access."""
    if policy['catalog'] is None:
        return
    counts = Counter(row['service'] for row in policy['roots']
                     if policy['decisions'].get(row['library_key'], {}).get('issue'))
    db.execute('''INSERT OR REPLACE INTO plex_user_default_mapping_reviews
                  (id, scope, radarr, sonarr, sections) VALUES (1, ?, ?, ?, ?)''',
               (policy['scope'], counts['radarr'], counts['sonarr'],
                json.dumps(review_libraries(policy))))


def previous_mapping_reviews(db, scope):
    return db.execute('''SELECT radarr, sonarr FROM plex_user_default_mapping_reviews
                         WHERE id=1 AND scope=?''', (scope,)).fetchone()


def owner_review_summary():
    """One read per owner request, without probes or reading the full activity history."""
    if 'keep.review' in request.environ:
        return request.environ['keep.review']
    if not is_owner():
        return OwnerReview()
    with closing(attribution_db()) as db:
        db.execute('BEGIN')
        if getattr(g, 'jellyfin_setup', False):
            mappings = 0
            sections = dict.fromkeys(g.jellyfin_account['effective'])
        else:
            cached = db.execute("""SELECT radarr + sonarr, sections FROM plex_user_default_mapping_reviews
                                   WHERE id=1 AND scope=?""", (plex_defaults_scope(),)).fetchone()
            if cached and cached[1] is not None:
                mappings, sections = cached[0], json.loads(cached[1])
            else:
                # Before the first worker check after an upgrade.
                policy = library_policy(db)
                mappings = sum(bool(row['issue']) for row in policy['decisions'].values())
                sections = review_libraries(policy)
        review = OwnerReview(mappings=request.environ.get('keep.mapping_reviews', mappings))
        review.accounts = account_reviews(db, sections)
        upgrade = db.execute('SELECT unmatched FROM account_upgrade WHERE reviewed=0').fetchone()
        review.upgrade = upgrade[0] if upgrade else 0
        owner = owner_id()
        review.connections, review.notifications = service_reviews(db, connection_settings,
            connection_value, notification_settings_store().installation_view(db=db), owner)
        review.activity = notifications.activity_review_count(db, owner)
        review.jobs = background_jobs.job_issues(db, connection_settings, connection_value,
            review.connections, review.notifications, heartbeat_path=DIGEST_WORKER_HEARTBEAT_PATH,
            grace=notifications.JOB_FAILURE_GRACE_SECONDS, notifications_enabled=notification_jobs_enabled,
            jellyfin=owner.startswith('jellyfin:'))
    request.environ['keep.review'] = review
    return review


def mapping_editor(db, service, *, save=False, policy=None):
    policy = policy or library_policy(db)
    roots = [dict(row) for row in policy['roots'] if row['service'] == service]
    kind = 'movie' if service == 'radarr' else 'show'
    choices = sorted((v for v in policy['sections'].values() if v['kind'] == kind),
                     key=lambda item: item['name'].casefold())
    names = Counter(item['name'].casefold() for item in choices)
    labels = {item['id']: (f"{item['name']} (#{item['id']})" if names[item['name'].casefold()] > 1
                           else item['name']) for item in choices}
    scope, catalog = policy['scope'], policy['catalog']
    ready = catalog is not None
    for row in roots:
        decision = policy['decisions'].get(row['library_key'])
        if not decision:
            ready = False
            continue
        row['mode'] = decision['mode']
        row['issue'] = decision['issue']
        row['automatic'] = ', '.join(labels[k] for k in decision['automatic'])
    signature = [(r['library_key'], r['path'], r.get('mode')) for r in roots]
    version = hashlib.sha256(json.dumps([scope,catalog,signature],sort_keys=True).encode()).hexdigest()
    if save:
        if not roots or not ready or version != request.form.get('mapping_version'):
            raise ValueError('Refresh Plex libraries and review mappings again.')
        overrides, edited = {}, []
        for row in roots:
            key = row['library_key']
            values = request.form.getlist('map.' + key)
            if row['mode'] == 'review' and values == ['review']:
                continue
            if len(values) != 1 or (values[0] not in ('auto', 'blocked') and values[0] not in labels):
                raise ValueError('Select one compatible Plex library per folder.')
            edited.append(row)
            value = values[0]
            if value == 'blocked':
                overrides[key] = []
            elif value != 'auto':
                overrides[key] = [value]
        plex_user_defaults.save_mappings(db, overrides, edited, scope)
    reviews = sum(bool(row.get('issue')) for row in roots)
    if not ready and roots:
        previous = previous_mapping_reviews(db, scope)
        reviews = previous[service] if previous else 0
    return dict(roots=roots, choices=choices, labels=labels, version=version, ready=ready,
                reviews=reviews)


def mapped_roots(policy, keys):
    return {key for key, ids in policy['matches'].items()
            if len(ids) == 1 and section_key(ids[0]) in keys}


def local_problem(policy, keys, manage, any_title, linked, *, require_mapping=True):
    if not keys:
        return LIBRARY_REQUIRED
    if not keys <= policy['sections'].keys():
        return 'Plex libraries changed or are unavailable. Sync Plex users and review the selections.'
    if manage and require_mapping and not mapped_roots(policy, keys):
        return 'Select a Plex library mapped to Radarr or Sonarr, or turn off Manage Library access.'
    if manage and not any_title and not (linked and policy['seerr']):
        return ('Link a Seerr account or enable Delete any title to grant Manage Library access.'
                if policy['seerr'] else 'Enable Delete any title to grant Manage Library access without Seerr.')
    return ''


def editor_version(profile, grants):
    fields = ('email','full_name','display_name','auth_type','status','can_keep_indefinitely',
              'can_remove_any','can_delete_media','can_delete_any','local_sections','account_review','plex_conflict','plex_access','session_version')
    return hashlib.sha256(json.dumps(([profile[k] for k in fields], sorted(grants))).encode()).hexdigest()


def check_local_save(db, uid, keys, manage, any_title, address):
    policy = library_policy(db)
    if db.execute('SELECT 1 FROM user_profiles WHERE lower(email)=lower(?) AND plex_id<>?',
                  (address,uid)).fetchone():
        raise AccountError('Another account uses that email address.', 'email')
    linked = db.execute('SELECT 1 FROM seerr_links WHERE keep_id=? AND scope=?',
                        (uid,seerr.namespace(connection_value))).fetchone()
    issue = local_problem(policy,keys,manage,any_title,linked)
    if issue:
        raise AccountError(issue, 'seerr_id' if issue.startswith(('Link','Enable')) else 'libraries')
    db.execute("UPDATE user_profiles SET local_sections=?,account_review='' WHERE plex_id=?",
               (json.dumps(sorted(keys)),uid))
    refresh_email_choices(db,db.execute('SELECT * FROM user_profiles WHERE plex_id=?',(uid,)).fetchone())
    return {policy['sections'][k]['id'] for k in keys}


class AccountError(ValueError):
    def __init__(self, message, field):
        super().__init__(message)
        self.field = field


def media_libraries():
    with closing(attribution_db()) as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM media_libraries ORDER BY name COLLATE NOCASE, service"
        )]


def granted_library_keys(user=None, *, capabilities=None):
    if owner_id().startswith('jellyfin:'):
        if not has_request_context() or not getattr(g, 'jellyfin_account', None):
            return set()
        if user and user.get('id') != g.jellyfin_account['uid']:
            return set()
        access = jellyfin_manager_access()
        return set(access.roots) if access else set()
    user = user or current_user()
    user_id = str(user.get("id") or "")
    capabilities = capabilities or user_capabilities(user)
    if not capabilities["delete_media"]:
        return set()
    with closing(attribution_db()) as db:
        services = {name for name in ('radarr', 'sonarr')
                    if connection_settings.configured(name, connection_value)}
        available = {key for key, service in db.execute("SELECT library_key, service FROM media_libraries")
                     if service in services}
        if capabilities.get("owner"):
            return available
        local = db.execute("SELECT local_sections FROM user_profiles WHERE plex_id=? AND auth_type='local'", (user_id,)).fetchone()
        if local and local[0] is not None:
            return mapped_roots(library_policy(db), set(json.loads(local[0])))
        manual = {row[0] for row in db.execute(
            "SELECT library_key FROM user_library_permissions WHERE user_id = ?", (user_id,)
        )}
        if manual:
            # Keep the owner's choices, but don't advertise or authorize
            # unmapped folders while a Plex library can't be verified.
            manual.intersection_update(library_policy(db)['matches'])
        automatic = automatic_plex_library_keys(db, user_id)
        return (manual | automatic) & available


def automatic_plex_library_keys(db, user_id):
    try:
        if plex_user_defaults.user_modes(db, user_id)['library'] != 'auto':
            return set()
        return plex_user_defaults.auto_library_keys(db, user_id, plex_defaults_scope(),
            libraries=media_libraries())
    except (ValueError, sqlite3.Error):
        return set()


def plex_user_library_editor_state(db, profile, libraries, *, scope=None):
    user_id = str(profile['plex_id'])
    mode = plex_user_defaults.user_modes(db, user_id)['library']
    scope = scope or plex_defaults_scope()
    manual = {row[0] for row in db.execute(
        'SELECT library_key FROM user_library_permissions WHERE user_id=?', (user_id,))}
    automatic = plex_user_defaults.auto_library_keys(db, user_id, scope, libraries=libraries)
    stamp = hashlib.sha256(json.dumps({'id': user_id, 'mode': mode, 'scope': scope,
        'manual': sorted(manual), 'automatic': sorted(automatic),
        'delete_media': profile['can_delete_media'], 'delete_any': profile['can_delete_any']},
        sort_keys=True).encode()).hexdigest()
    return {'mode': mode, 'manual': manual, 'automatic': automatic, 'generation': stamp}


def queue_mapping_checks(services):
    """Queue discovery and a fresh Plex catalog without delaying setup on optional services."""
    configured = [key for key in ('radarr', 'sonarr') if connection_settings.configured(key, connection_value)]
    if not configured:
        return False
    try:
        jobs = job_store()
        for service in configured:
            if service in services:
                jobs.request_run('probe-' + service,
                                 scope=connection_settings.connection_fingerprint(service, connection_value))
        if owner_id().startswith('jellyfin:'):
            jobs.request_run('jellyfin-access-sync')
        elif connection_settings.configured('plex', connection_value):
            jobs.request_run('plex-access-sync')
        return True
    except (sqlite3.Error, OSError):
        app.logger.warning('Library mapping refresh deferred to the next scheduled checks')
        return False


def refresh_media_libraries(service, getter=None):
    getter = getter or connection_value
    fingerprint = connection_settings.connection_fingerprint(service, getter)

    def inventory(db):
        return dict(db.execute('SELECT library_key, path FROM media_libraries WHERE service=?', (service,)))

    with closing(attribution_db()) as db:
        before = inventory(db)
    libraries = media_services.discover_libraries(service, getter)
    current = {library['key']: library['path'] for library in libraries}
    with closing(attribution_db()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        settings = connection_settings.snapshot()
        fresh = lambda key: settings.get(key, globals().get(key, ''))
        if (connection_settings.connection_fingerprint(service, fresh) != fingerprint
                or inventory(db) != before):
            raise ValueError('Connection or folders changed during discovery')
        # A service can reuse a folder ID for a different path. An explicit
        # account grant for the old folder must not transfer to its replacement.
        changed = [(key,) for key, path in before.items() if current.get(key) != path]
        db.executemany('DELETE FROM user_library_permissions WHERE library_key=?', changed)
        db.executemany('DELETE FROM media_libraries WHERE library_key=?',
                       ((key,) for key in before.keys() - current.keys()))
        for library in libraries:
            db.execute("""INSERT INTO media_libraries
                (library_key, service, external_id, name, path, last_seen_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(library_key) DO UPDATE SET name=excluded.name,
                    path=excluded.path, last_seen_at=CURRENT_TIMESTAMP""",
                (library["key"], library["service"], library["external_id"],
                 library["name"], library["path"]))
        if not owner_id().startswith('jellyfin:'):
            record_mapping_reviews(db, library_policy(db))
    return libraries


def db_timestamp(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def temporary_keep_days():
    if has_request_context() and 'keep_duration_days' in g:
        return g.keep_duration_days
    with closing(attribution_db()) as db:
        row = db.execute('SELECT keep_duration_days, watch_release_since FROM general_settings WHERE id=1').fetchone()
    days = row['keep_duration_days'] if row else TEMPORARY_KEEP_DAYS
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError('Keep duration must be a whole number between 1 and 365 days')
    if has_request_context():
        g.keep_duration_days = days
        g.watch_release_since = row['watch_release_since'] if row else None
    return days


def temporary_keep_expiry(now=None, *, days=None):
    now = now or datetime.now(timezone.utc)
    days = temporary_keep_days() if days is None else days
    return db_timestamp(now + timedelta(days=days))


def record_keeper(collection_id, media_id, user, duration="temporary", now=None, *, days=None, binding=None):
    if duration not in {"temporary", "indefinite"}:
        raise ValueError("unsupported keep duration")
    if binding is None:
        remember_plex_user(user, from_keep=True)
    now = now or datetime.now(timezone.utc)
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        attribution = db.execute("""
            INSERT INTO keep_attribution (collection_id, media_id, user_id, username, kept_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(collection_id, media_id) DO NOTHING
        """, (str(collection_id), str(media_id), str(user["id"]),
              user.get("username") or "Plex user", db_timestamp(now)))
        db.execute("""
            INSERT INTO keep_schedules
                (collection_id, media_id, created_at, expires_at, extension_available_at)
            VALUES (?, ?, ?, ?, NULL)
            ON CONFLICT(collection_id, media_id) DO UPDATE SET
                created_at=CASE WHEN keep_schedules.expires_at IS NULL
                    THEN excluded.created_at ELSE keep_schedules.created_at END,
                expires_at=excluded.expires_at, extension_available_at=NULL
        """, (str(collection_id), str(media_id), db_timestamp(now),
              temporary_keep_expiry(now, days=days) if duration == "temporary" else None))
        jellyfin_titles.bind(db, binding)
        return bool(attribution.rowcount)


def can_manage_keep(collection_id, media_id, user=None):
    user = user or current_user()
    if can_remove_any_keep(user):
        return True
    with closing(attribution_db()) as db:
        keeper = db.execute("""SELECT user_id FROM keep_attribution
            WHERE collection_id = ? AND media_id = ?""",
            (str(collection_id), str(media_id))).fetchone()
    return bool(keeper and keeper["user_id"] == str(user.get("id") or ""))


def can_remove_keep(collection_id, media_id, user=None):
    return can_remove_any_keep(user) or can_manage_keep(collection_id, media_id, user)


def keep_migration_started_at():
    with closing(attribution_db()) as db:
        row = db.execute("SELECT started_at FROM keep_migrations WHERE name = ?",
                         (TEMPORARY_KEEP_MIGRATION,)).fetchone()
    return datetime.strptime(row["started_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def migrate_existing_keep_schedules(exclusions_by_collection=None):
    """Give every exclusion present at upgrade a fresh, one-time 30-day keep."""
    with closing(attribution_db()) as db:
        migration = db.execute("SELECT * FROM keep_migrations WHERE name = ?",
                               (TEMPORARY_KEEP_MIGRATION,)).fetchone()
    if migration and migration["completed_at"]:
        return 0

    if exclusions_by_collection is None:
        exclusions_by_collection = {
            collection_id: get_collection_exclusions(collection_id).get("items", [])
            for collection_id in get_collections()
        }

    expires_at = temporary_keep_expiry(keep_migration_started_at(), days=TEMPORARY_KEEP_DAYS)
    migrated = 0
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        migration = db.execute("SELECT completed_at FROM keep_migrations WHERE name = ?",
                               (TEMPORARY_KEEP_MIGRATION,)).fetchone()
        if migration and migration["completed_at"]:
            return 0
        for collection_id, items in exclusions_by_collection.items():
            for item in items:
                # Collection feeds also include global exclusions. Leave those
                # operator-owned protections outside Keep's automatic lifecycle.
                if "ruleGroupId" in item and item.get("ruleGroupId") is None:
                    continue
                media_id = item.get("mediaServerId")
                if media_id is None:
                    continue
                cursor = db.execute("""
                    INSERT OR IGNORE INTO keep_schedules(collection_id, media_id, expires_at)
                    VALUES (?, ?, ?)
                """, (str(collection_id), str(media_id), expires_at))
                migrated += cursor.rowcount
        db.execute("UPDATE keep_migrations SET completed_at=CURRENT_TIMESTAMP WHERE name = ?",
                   (TEMPORARY_KEEP_MIGRATION,))

    if migrated:
        expiry_date = datetime.strptime(expires_at, "%Y-%m-%d %H:%M:%S").strftime("%B %d, %Y")
        log_activity(
            "keeps-migrated",
            f"Converted {migrated} existing keeps to 30-day keeps expiring {expiry_date}",
            actor={"username": "Keep maintenance worker"},
        )
    return migrated


def get_csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def plex_headers():
    return {
        "Accept": "application/json",
        "X-Plex-Product": PLEX_PRODUCT,
        "X-Plex-Client-Identifier": PLEX_CLIENT_IDENTIFIER,
    }


@app.route("/auth/plex", methods=["GET", "POST"])
def plex_login():
    if request.method == "GET":
        return render_template("setup.html", mode="login", csrf_token=get_csrf_token())
    csrf_error = require_form_csrf()
    if csrf_error:
        return csrf_error
    return begin_plex_flow("login")


def begin_plex_flow(purpose, extra=None):
    if purpose == "login" and not owner_id():
        return redirect("/setup")
    try:
        state = request.environ['keep.address']
        change = (extra or {}).get('change')
        url = change['target'] if change else connection_value('KEEP_URL')
        mode = app.config['KEEP_TRANSPORT_MODE']
        if change or state['managed']:
            mode = 'https' if url.startswith('https://') else 'lan-http'
        origin = keep_address.validate_origin(url, mode)
    except ValueError:
        return "Configure KEEP_URL for the selected HTTPS or local HTTP deployment before connecting Plex.", 400
    limited = persistent_rate_limit("plex-login", 10, 60)
    if limited:
        return limited
    try:
        response = requests.post(f"{PLEX_API_BASE}/pins", headers=plex_headers(),
                                 data={"strong": "true"}, timeout=10, allow_redirects=False)
        response.raise_for_status()
        pin = response.json()
        pin_id, code = pin["id"], pin["code"]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return "Plex authentication is temporarily unavailable. Please try again.", 503
    binding = secrets.token_urlsafe(32)
    session["plex_binding"] = binding
    state = onboarding.put_flow(binding, purpose, {"pin": pin_id, "code": code, **(extra or {})})
    callback = origin + '/auth/plex/callback?' + urlencode({'state': state})
    return redirect(PLEX_AUTH_BASE + '#?' + urlencode({
        'clientID': PLEX_CLIENT_IDENTIFIER, 'code': code,
        'context[device][product]': PLEX_PRODUCT, 'forwardUrl': callback}))


@app.route("/auth/plex/callback")
def plex_callback():
    flow = onboarding.take_flow(request.args.get("state", ""), session.pop("plex_binding", ""))
    if not flow:
        return "Plex login session expired or already used. Please try again.", 400
    purpose, payload = flow
    pin_id = payload['pin']
    change = payload.get('change')
    if change and not valid_address_login(change):
        return 'This address change expired. Open your current Keep address.', 409
    if purpose == 'connect' and (not current_owner_session() or payload.get('owner') != owner_id()):
        return "Owner authorization required.", 403

    try:
        response = requests.get(
            f"{PLEX_API_BASE}/pins/{pin_id}",
            headers=plex_headers(),
            params={"code": payload["code"]},
            allow_redirects=False,
            timeout=10,
        )
        response.raise_for_status()
        pin = response.json()
    except (requests.RequestException, ValueError):
        session.clear()
        return "Plex authentication could not be completed. Please try again.", 503

    auth_token = pin.get("authToken") if isinstance(pin, dict) else None

    if not auth_token:
        return "Plex authentication has not completed yet. Please try signing in again.", 401

    plex_user = get_plex_user(auth_token)

    if not plex_user:
        session.clear()
        return "Plex authentication could not be verified. Please try again.", 503

    if purpose == 'address' and (not change or str(plex_user['id']) != change['owner']):
        return 'Sign in with the Keep owner’s Plex account. Your address is unchanged.', 403
    if purpose in ('bootstrap', 'connect'):
        if purpose == 'connect' and str(plex_user['id']) != owner_id():
            return "Sign in with the existing Keep owner's Plex account.", 403
        try:
            resources = owned_plex_servers(auth_token)
            if not resources and purpose == 'bootstrap':
                return "Plex didn’t return a usable server for this owner. Check the account, server ownership and advertised addresses, then retry.", 400
            if purpose == 'bootstrap':
                onboarding.claim(payload['bootstrap'], str(plex_user['id']), change)
                remember_plex_user(plex_user, access_verified=True)
                session.clear()
                session['plex_user'] = plex_user
                session.permanent = True
            binding = secrets.token_urlsafe(32)
            session['plex_selection_binding'] = binding
            session['plex_selection'] = onboarding.put_flow(binding, 'selection',
                {'owner': owner_id(), 'servers': resources})
            return redirect('/settings/connections/plex/select')
        except (ValueError, requests.RequestException):
            return "Plex ownership or server discovery could not be verified. Start again.", 400

    if not plex_user["id"] or (str(plex_user["id"]) != owner_id() and not plex_user_has_server_access(auth_token)):
        if plex_user["id"]:
            mark_plex_access(plex_user["id"], "revoked")
        session.clear()
        return render_auth_page(
            title="Access denied",
            message="This Plex account doesn’t have access to Keep. Sign in with an account that has access to this Plex server.",
            button_label="Back to sign in",
            button_url=url_for("login"),
            footnote="If you think you should have access, contact the server owner.",
        ), 403

    remembered_user = {
        "id": plex_user["id"],
        "username": plex_user["username"],
        "email": plex_user["email"],
        "thumb": plex_user["thumb"],
    }
    if remember_plex_user(remembered_user, access_verified=True) is False:
        session.clear()
        return 'Sign-in unavailable. Contact the Keep owner to review your account.', 403
    with closing(attribution_db()) as db:
        profile = db.execute("SELECT * FROM user_profiles WHERE plex_id = ?",
                             (str(plex_user["id"]),)).fetchone()
    if (profile and profile["status"] == "disabled"
            and str(profile["plex_id"]) != owner_id()):
        session.clear()
        return render_auth_page(
            title="Access disabled",
            message="Your Keep account has been disabled by the owner.",
            button_label="Back to sign in",
            button_url=url_for("login"),
            footnote="Contact the server owner if you think this is a mistake.",
        ), 403

    if purpose == 'address':
        if not profile or profile['status'] != 'active' or profile['auth_type'] != 'plex':
            return 'Owner sign-in required.', 403
        try:
            onboarding.change_address(change)
        except ValueError as error:
            return str(error), 409
    session.clear()
    session.permanent = True
    remembered_user["session_version"] = profile["session_version"] if profile else 0
    session["plex_user"] = remembered_user
    log_activity("login", "Signed in with Plex")
    if purpose == 'address':
        return address_saved()

    return redirect("/")




def get_plex_user(auth_token):
    try:
        response = requests.get(
            f"{PLEX_API_BASE}/user",
            headers={
                **plex_headers(),
                "X-Plex-Token": auth_token,
            },
            timeout=10, allow_redirects=False,
        )
        response.raise_for_status()
        user = response.json()
    except (requests.RequestException, ValueError):
        return None

    if not isinstance(user, dict) or not re.fullmatch(r"[1-9][0-9]*", str(user.get("id", ""))):
        return None
    return {
        "id": str(user.get("id", "")),
        "username": user.get("username", ""),
        "email": user.get("email", ""),
        "thumb": user.get("thumb", ""),
    }



def plex_user_has_server_access(auth_token):
    try:
        response = requests.get(
            f"{PLEX_API_BASE}/resources",
            headers={
                **plex_headers(),
                "X-Plex-Token": auth_token,
            },
            timeout=10,
        )
        response.raise_for_status()
        resources = response.json()
    except (requests.RequestException, ValueError):
        return False

    return any(
        resource.get("clientIdentifier") == connection_value('PLEX_MACHINE_IDENTIFIER')
        and "server" in resource.get("provides", "").split(",")
        for resource in resources
    )



@app.before_request
def require_keep_auth():
    if request.endpoint in ('static', 'health', 'address_probe', 'address_start'):
        return None
    installed_owner = owner_id()
    if request.endpoint == 'edit_address' and not installed_owner:
        return None
    g.jellyfin_setup = installed_owner.startswith('jellyfin:')
    if g.jellyfin_setup:
        if request.endpoint in ('jellyfin_login', 'verify_jellyfin_setup', 'recover_jellyfin'):
            return None
        if request.endpoint == 'setup':
            return redirect('/')
        if request.endpoint in ('plex_login', 'plex_callback', 'connect_plex', 'select_plex',
                                'settings_plex_user_sync', 'convert_account', 'pair_maintainerr'):
            return 'This action requires a Plex installation.', 403
    if request.path == '/api/v1' or request.path.startswith('/api/v1/'):
        return None  # The supported API independently authenticates Bearer keys.
    public_paths = {
        "/health",
        "/login",
        "/logout",
        "/auth/plex",
        "/auth/plex/callback",
        "/auth/local",
        "/auth/local/forgot",
        "/api/webhooks/maintainerr",
    }

    if request.path in ("/setup", "/setup/jellyfin", "/setup/maintainerr") and not installed_owner:
        return None
    if (request.path in public_paths or request.path.startswith("/auth/local/setup/")
            or request.path.startswith("/static/")):
        return None

    if not installed_owner:
        return redirect("/setup")
    if g.jellyfin_setup:
        denied = authenticate_jellyfin(installed_owner)
        if denied is not None:
            return denied
        if request.path.startswith('/settings') and not is_owner():
            return owner_denied()
        # Legacy numeric routes resolve Plex rating keys, even for the owner.
        if request.endpoint in ('media', 'kept_artwork', 'leaving_artwork') or (
                request.endpoint == 'get_title_details' and request.view_args['source'] not in media_services.SERVICES):
            return 'This endpoint requires a Plex media ID.', 403
        if request.endpoint in ('delete_library_media', 'library_filter', 'library_forecasts',
                                'prepare_library', 'library_seasons', 'library_artwork'):
            if not granted_library_keys():
                return jsonify(error='Library access unavailable.'), 403
        return None
    user = session.get("plex_user")
    if not user:
        return redirect(url_for("login"))
    with closing(attribution_db()) as db:
        profile = db.execute("SELECT * FROM user_profiles WHERE plex_id = ?",
                             (str(user.get("id") or ""),)).fetchone()
    invalid = not profile or profile["status"] != "active"
    if profile and not plex_account_access_active(profile):
        invalid = True
    stored_version = user.get("session_version")
    if profile and stored_version is not None and profile["session_version"] != stored_version:
        invalid = True
    if invalid:
        session.clear()
        return redirect(url_for("login"))
    g.keep_account_type = profile["auth_type"]
    g.keep_identity_review = bool(profile["plex_conflict"] or profile["account_review"])
    g.keep_theme_mode = profile["theme_mode"]
    if stored_version is None:
        session["plex_user"]["session_version"] = profile["session_version"]
    if user.get("auth_type") == "local":
        session["plex_user"] = local_session_user(profile)
    if request.path == "/" and is_owner() and onboarding.pending():
        return redirect("/setup")



@app.route("/login")
def login():
    if getattr(g, 'jellyfin_setup', False):
        if session.get('jellyfin_owner') == owner_id() or session.get('jellyfin_member') or session.get('plex_user'):
            return redirect('/')
        return jellyfin_login_page()
    if not owner_id():
        return redirect("/setup")
    if session.get("plex_user"):
        return redirect(url_for("home"))

    return render_auth_page(local_login=True)


@app.route("/auth/local/forgot", methods=["GET", "POST"])
def forgot_local_password():
    if not email_enabled():
        return render_auth_page(title="Contact the Keep owner", message="Email is disabled. Ask the owner for a private password reset link.", button_label="Back to sign in", button_url="/login")
    page_options = {
        "title": "Reset password",
        "message": "Enter the email address for your household Keep account.",
        "footnote": "Password reset is available for active household accounts.",
        "forgot_password": True,
    }
    if request.method == "GET":
        return render_auth_page(**page_options)

    limited = persistent_rate_limit("forgot-password", 5, 60 * 60)
    if limited:
        return limited

    csrf_error = require_form_csrf()
    if csrf_error:
        return csrf_error

    email_address = request.form.get("email", "").strip().lower()
    with closing(attribution_db()) as db:
        profile = db.execute("""SELECT * FROM user_profiles
            WHERE auth_type = 'local' AND status = 'active'
              AND password_hash != '' AND lower(email) = ?""",
            (email_address,)).fetchone()

    if profile:
        try:
            issue_local_setup(profile["plex_id"], reset=True)
            log_activity("password-reset-requested", "Requested a password-reset link",
                         actor=dict(profile))
        except Exception:
            app.logger.error("Could not send requested local password reset for %s",
                                 profile["plex_id"])

    return render_auth_page(**page_options, reset_requested=True)


@app.post("/auth/local")
def local_login():
    limited = persistent_rate_limit("local-login", 5, 60)
    if limited:
        return limited
    csrf_error = require_form_csrf()
    if csrf_error:
        return csrf_error
    email_address = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    with closing(attribution_db()) as db:
        profile = db.execute("""SELECT * FROM user_profiles
            WHERE auth_type = 'local' AND lower(email) = ?""", (email_address,)).fetchone()
    candidate_hash = (profile["password_hash"] if profile and profile["password_hash"]
                      else DUMMY_PASSWORD_HASH)
    candidate_password = password if len(password) <= 128 else "invalid-overlength-password"
    try:
        hash_matches = password_hasher.verify(candidate_hash, candidate_password)
    except (VerificationError, InvalidHashError):
        hash_matches = False
    valid = bool(profile and profile["status"] == "active" and hash_matches)
    if not valid:
        if getattr(g, 'jellyfin_setup', False):
            return jellyfin_login_page('The email address or password is incorrect.'), 401
        return render_auth_page(
            local_login=True,
            error="The email address or password is incorrect.",
        ), 401
    if password_hasher.check_needs_rehash(profile["password_hash"]):
        with closing(attribution_db()) as db, db:
            db.execute("UPDATE user_profiles SET password_hash = ? WHERE plex_id = ?",
                       (password_hasher.hash(password), profile["plex_id"]))
            profile = db.execute("SELECT * FROM user_profiles WHERE plex_id = ?",
                                 (profile["plex_id"],)).fetchone()
    session.clear()
    session.permanent = True
    session["plex_user"] = local_session_user(profile)
    with closing(attribution_db()) as db, db:
        db.execute("UPDATE user_profiles SET last_seen_at = CURRENT_TIMESTAMP WHERE plex_id = ?",
                   (profile["plex_id"],))
    log_activity("login", "Signed in with a household account", actor=dict(profile))
    return redirect(url_for("home"))


def render_auth_page(
    title="Keep",
    message="Review what’s leaving Plex and save the things you want to keep.",
    button_label="Sign in with Plex",
    button_url="/auth/plex",
    footnote=None,
    local_login=False,
    error=None,
    forgot_password=False,
    reset_requested=False,
    jellyfin_recovery=False,
):
    if footnote is None:
        provider = 'Jellyfin' if getattr(g, 'jellyfin_setup', False) else 'Plex'
        footnote = f'Access is limited to users authorized on this {provider} server.'
    return render_template_string("""
    <!doctype html>
    <html lang="en" data-theme="{{ theme_mode }}">
      <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
        <script src="/static/keep-theme.js?v={{ app_version }}"></script>
        <meta name="theme-color" content="#f5a623">
        <meta name="apple-mobile-web-app-capable" content="yes">
        <meta name="apple-mobile-web-app-title" content="Keep">
        {% include 'shared_brand_head.html' %}
        <title>{{ 'Sign in' if title == 'Keep' else title }} · Keep</title>
        <style>
          :root {
            --background: #090a0d;
            --surface: rgba(27, 29, 35, 0.78);
            --border: rgba(255, 255, 255, 0.08);
            --text: #f5f6f7;
            --muted: #969ba6;
            --accent: #f5a623;
            --accent-hover: #ffb638;
          }

          * {
            box-sizing: border-box;
          }

          html {
            background: var(--background);
          }

          body {
            margin: 0;
            min-height: 100vh;
            display: grid;
            place-items: center;
            padding: 24px;
            font-family:
              -apple-system,
              BlinkMacSystemFont,
              "Segoe UI",
              Helvetica,
              Arial,
              sans-serif;
            color: var(--text);
            background:
              radial-gradient(circle at 15% -10%, rgba(245, 166, 35, 0.14), transparent 32rem),
              radial-gradient(circle at 85% 0%, rgba(92, 82, 255, 0.08), transparent 30rem),
              var(--background);
          }

          .login-card {
            width: min(430px, 100%);
            padding: 38px 34px 34px;
            border: 1px solid var(--border);
            border-radius: 24px;
            background: var(--surface);
            backdrop-filter: blur(20px);
            box-shadow:
              0 24px 70px rgba(0, 0, 0, 0.34),
              inset 0 1px 0 rgba(255, 255, 255, 0.04);
            text-align: center;
          }

          .brand-mark {
            width: 80px;
            height: 80px;
            margin: 0 auto 20px;
            display: grid;
            place-items: center;
            border-radius: 18px;
            background:
              linear-gradient(145deg, rgba(255, 190, 82, 1), rgba(231, 135, 18, 1));
            color: #111;
            font-size: 32px;
            font-weight: 900;
            box-shadow:
              0 12px 34px rgba(245, 166, 35, 0.24),
              inset 0 1px 0 rgba(255, 255, 255, 0.4);
          }

          h1 {
            margin: 0;
            font-size: 38px;
            line-height: 1;
            letter-spacing: -0.045em;
          }

          .subtitle {
            margin: 12px auto 28px;
            max-width: 320px;
            color: var(--muted);
            font-size: 15px;
            line-height: 1.55;
          }

          .plex-button {
            width: 100%;
            min-height: 48px;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            border-radius: 12px;
            background: linear-gradient(180deg, var(--accent-hover), var(--accent));
            color: #17120a;
            font-size: 14px;
            font-weight: 800;
            letter-spacing: 0.03em;
            text-decoration: none;
            box-shadow:
              0 8px 22px rgba(245, 166, 35, 0.2),
              inset 0 1px 0 rgba(255,255,255,0.42);
            transition:
              transform 120ms ease,
              filter 120ms ease;
          }

          .plex-button:hover {
            filter: brightness(1.04);
          }

          .plex-button:active {
            transform: scale(0.985);
          }

          .footnote {
            margin-top: 20px;
            color: var(--muted);
            font-size: 12px;
            line-height: 1.45;
          }

          .divider { display:flex; align-items:center; gap:12px; margin:22px 0;
            color:var(--muted); font-size:11px; font-weight:800; letter-spacing:.08em; }
          .divider::before,.divider::after { content:""; flex:1; height:1px; background:var(--border); }
          .local-form { display:grid; gap:11px; text-align:left; }
          .local-form label { color:var(--muted); font-size:12px; font-weight:700; }
          .local-form input { width:100%; margin-top:6px; padding:12px 13px; border:1px solid var(--border);
            border-radius:10px; background:#121318; color:var(--text); font:inherit; }
          .local-form input:focus { outline:2px solid rgba(245,166,35,.3); border-color:var(--accent); }
          .local-button { width:100%; min-height:46px; margin-top:3px; border:1px solid var(--border);
            border-radius:11px; background:rgba(255,255,255,.055); color:var(--text);
            font-family:inherit; font-weight:650; font-size:14px; cursor:pointer; }
          .forgot-link { margin-top:1px; text-align:right; }
          .forgot-link a,.back-link { color:var(--accent); font-size:12px; font-weight:700;
            text-decoration:none; }
          .forgot-link a:hover,.back-link:hover { text-decoration:underline; }
          .success { margin:0 0 18px; padding:12px 13px; border:1px solid rgba(108,213,148,.28);
            border-radius:10px; background:rgba(108,213,148,.08); color:#b8f2ce;
            font-size:13px; line-height:1.5; text-align:left; }
          .error { margin:0 0 15px; padding:11px 12px; border:1px solid rgba(255,118,118,.3);
            border-radius:10px; background:rgba(255,118,118,.08); color:#ffb0b0;
            font-size:12px; line-height:1.4; text-align:left; }
        </style>
<link rel="stylesheet" href="/static/keep-ui.css?v={{ app_version }}">
<link rel="stylesheet" href="/static/keep-theme.css?v={{ app_version }}">
<script defer src="/static/keep-toast.js?v={{ app_version }}"></script>
<script defer src="/static/keep-validation.js?v={{ app_version }}"></script>
<script defer src="/static/keep-interactions.js?v={{ app_version }}"></script>
      </head>
      <body class="auth-ui">
        <main class="login-card">
          <img class="brand-mark" src="/static/keep-icon.svg?v={{ app_version }}" alt="Keep" width="80" height="80">
          <h1>{{ title }}</h1>
          <p class="subtitle">
            {{ message }}
          </p>
          {% if error %}<div class="error" role="alert" data-toast-error>{{ error }}</div>{% endif %}
          {% if forgot_password %}
            {% if reset_requested %}
              <div class="success" role="status">If an active household account exists for that email address, a password-reset link is on its way.</div>
              <a class="plex-button" href="/login">Back to sign in</a>
            {% else %}
              <form class="local-form" method="post" action="/auth/local/forgot">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                <label>Email address<input type="email" name="email" autocomplete="email" required autofocus></label>
                <button class="local-button" type="submit">Send reset link</button>
              </form>
              <p class="footnote"><a class="back-link" href="/login">Back to sign in</a></p>
            {% endif %}
          {% else %}
          {% if button_url in ('/auth/plex', '/login/jellyfin') %}
          <form method="post" action="{{ button_url }}"><input type="hidden" name="csrf_token" value="{{ csrf_token }}"><button class="plex-button" type="submit">{{ button_label }}</button></form>
          {% if jellyfin_recovery %}
          <a class="button server-recovery" href="/login/jellyfin/recover">Server moved? Update address</a>
          {% endif %}
          {% else %}<a class="plex-button" href="{{ button_url }}">{{ button_label }}</a>{% endif %}
          {% if local_login %}
          <div class="divider">Household sign-in</div>
          <form class="local-form" method="post" action="/auth/local">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
            <label>Email address<input type="email" name="email" autocomplete="username" required></label>
            <label>Password<input type="password" name="password" autocomplete="current-password" required></label>
            <div class="forgot-link"><a href="/auth/local/forgot">Forgot your password?</a></div>
            <button class="local-button" type="submit">Sign in to Keep</button>
          </form>
          {% endif %}
          <p class="footnote">
            {{ footnote }}
          </p>
          {% endif %}
          <footer class="footnote">Keep v{{ release_version }}</footer>
        </main>
      </body>
    </html>
    """, title=title, message=message, button_label=button_label,
        button_url=button_url, footnote=footnote, local_login=local_login,
        error=error, forgot_password=forgot_password, reset_requested=reset_requested, jellyfin_recovery=jellyfin_recovery,
        csrf_token=get_csrf_token())


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


def get_email_recipients():
    with closing(attribution_db()) as db:
        return [
            row["email"] for row in db.execute(
                "SELECT email FROM email_recipients WHERE enabled = 1 ORDER BY email COLLATE NOCASE"
            )
        ]


def ensure_recipient_subscriptions(db, email_address):
    db.executemany("""INSERT OR IGNORE INTO recipient_subscriptions
        (email, collection_id, enabled) VALUES (?, ?, 1)""",
        ((email_address, collection_id) for collection_id in recipient_collection_ids()))


def email_account(db, address):
    if not address:
        return None
    rows = db.execute('SELECT * FROM user_profiles WHERE email=? COLLATE NOCASE', (address,)).fetchall()
    if len(rows) != 1 or rows[0]['status'] != 'active' or not plex_account_access_active(rows[0]):
        return None
    return rows[0]


def verified_collections(address, verified):
    return paired_collections(address, 'jellyfin', verified['server']['id'], verified['admin']['libraries'])


def email_scope(db, profile):
    """None means unverifiable. Empty means verified but no available topics."""
    if profile is None:
        return set()
    ids = recipient_collection_ids()
    if profile['plex_id'] == owner_id():
        return set(ids)
    if owner_id().startswith('jellyfin:'):
        # Recheck the same directory revision during the write transaction.
        # Never infer collection membership from a library title.
        if not has_request_context() or not getattr(g, 'jellyfin_account', None):
            return None
        if profile['plex_id'] != g.jellyfin_account['uid']:
            return None
        rows = getattr(g, 'verified_email_collections', None)
        if rows is None or not jellyfin_users.connection_current(db, g.jellyfin_connection):
            return None
        directory = jellyfin_users.read(db, g.jellyfin_connection['server']['id'])
        viewer = jellyfin_users.view(profile, directory, owner_id())
        if not directory['fresh'] or viewer != g.jellyfin_account:
            return None
        return {cid for cid in ids if rows.get(str(cid), {}).get('library') in viewer['effective']}
    scope = plex_defaults_scope()
    catalog = plex_user_defaults.catalog(db, scope)
    if not catalog:
        return None
    if profile['auth_type'] == 'local':
        keys = set(json.loads(profile['local_sections'] or '[]'))
        sections = {k for k in catalog if section_key(k) in keys}
    else:
        return plex_defaults_email.eligible_collection_ids(db, profile['plex_id'], scope=scope, collection_ids=ids)
    matches = plex_defaults_email.collection_mappings(db, scope, ids)
    return {cid for cid, values in matches.items() if sections.intersection(values)}


def refresh_email_choices(db, profile):
    address = profile['email']
    if not address or not email_account(db,address):
        return
    eligible = email_scope(db,profile)
    if eligible is None:
        return
    prior = json.loads(profile['email_scope'] or 'null')
    db.execute('UPDATE user_profiles SET email_scope=? WHERE plex_id=?',
               (json.dumps(sorted(eligible)),profile['plex_id']))
    if prior is None or not eligible.difference(prior):
        return
    # Saved choices survive a loss of access. A dormant choice alone must
    # never opt the account into an unrelated library on a later sync.
    continuing = eligible.intersection(prior)
    subscribed = db.execute("""SELECT s.collection_id FROM email_recipients r JOIN recipient_subscriptions s
        ON r.email=s.email WHERE r.email=? AND r.enabled=1 AND s.enabled=1""",(address,))
    if any(row[0] in continuing for row in subscribed):
        db.executemany('INSERT OR IGNORE INTO recipient_subscriptions VALUES (?,?,1)',
                       ((address,cid) for cid in eligible.difference(prior)))


def retire_email(db, address, replacement=''):
    if not address or address.lower() == replacement.lower():
        return
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'notification_dispatches' in tables:
        db.execute("""UPDATE notification_dispatches SET state='cancelled',error_code='preferences_changed'
            WHERE provider='email' AND destination_id=? COLLATE NOCASE AND state IN ('pending','retry','review','rejected')""",(address,))
    if replacement:
        retire_email(db,replacement)
    for table in ('email_recipients','recipient_subscriptions','notification_email_events','personal_email_choices','plex_defaults_email_links'):
        if table in tables:
            if replacement:
                db.execute(f'UPDATE {table} SET email=? WHERE email=? COLLATE NOCASE',(replacement,address))
            else:
                db.execute(f'DELETE FROM {table} WHERE email=? COLLATE NOCASE',(address,))


def reconcile_accounts(db):
    policy = library_policy(db)
    record_mapping_reviews(db, policy)
    if not policy['sections']:
        return
    for profile in db.execute('SELECT * FROM user_profiles').fetchall():
        uid = profile['plex_id']
        if profile['auth_type']=='local':
            legacy = profile['local_sections'] is None
            manage = bool(profile['can_delete_media'])
            reason = profile['account_review']
            if legacy:
                grants = {r[0] for r in db.execute('SELECT library_key FROM user_library_permissions WHERE user_id=?',(uid,))}
                keys = {section_key(ids[0]) for key,ids in policy['matches'].items() if key in grants and len(ids)==1} if manage else set(policy['sections'])
                if not manage:
                    reason = 'Review the Plex libraries assigned during the upgrade.'
                elif mapped_roots(policy,keys) != grants:
                    reason = 'Review library mappings before restoring Manage Library.'
                    manage = False
            else:
                keys = set(json.loads(profile['local_sections']))
            keys.intersection_update(policy['sections'])
            if not keys:
                reason = LIBRARY_REQUIRED
                manage = False
            if manage:
                linked = db.execute('SELECT 1 FROM seerr_links WHERE scope=? AND keep_id=?',
                                    (seerr.namespace(connection_value),uid)).fetchone() if policy['seerr'] else False
                # A missing match suspends the effective grant in granted_library_keys.
                # Don't rewrite existing account choices while the owner repairs it.
                issue = local_problem(policy, keys, manage, profile['can_delete_any'], linked,
                                      require_mapping=legacy or not policy['services'])
                if issue:
                    manage = False
                    reason = issue
            db.execute("""UPDATE user_profiles SET local_sections=?,account_review=?,can_delete_media=?,
                can_delete_any=CASE WHEN ? THEN can_delete_any ELSE 0 END WHERE plex_id=?""",
                (json.dumps(sorted(keys)),reason,manage,manage,uid))
            profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=?',(uid,)).fetchone()
        refresh_email_choices(db,profile)


def delivery_scope(db, profile):
    """Candidate topics only. Recheck the actual Jellyfin item before each send."""
    if not profile or not owner_id().startswith('jellyfin:') or profile['plex_id'] == owner_id():
        return email_scope(db, profile)
    connection = onboarding.active_jellyfin(db)
    if not connection or profile['auth_type'] not in ('jellyfin', 'local'):
        return None
    directory = jellyfin_users.read(db, connection['server']['id'])
    viewer = jellyfin_users.view(profile, directory, owner_id())
    if not directory['fresh'] or not viewer['effective']:
        return None
    return set(recipient_collection_ids()).intersection(json.loads(profile['email_scope'] or '[]'))


def jellyfin_mail_catalog(uid):
    """Rebuild the authenticated viewer without relying on an open browser."""
    with closing(attribution_db()) as db:
        connection = onboarding.active_jellyfin(db)
        profile = db.execute("SELECT * FROM user_profiles WHERE plex_id=? AND status='active'", (uid,)).fetchone()
        if not connection or not profile or profile['auth_type'] not in ('jellyfin', 'local'):
            raise JellyfinVerificationError('Account unavailable')
        directory = jellyfin_users.read(db, connection['server']['id'])
    verified = dict(connection)
    refresh_jellyfin(verified)
    viewer = (jellyfin_owner_view(profile, verified) if uid == owner_id()
              else jellyfin_users.view(profile, directory, owner_id()))
    if not viewer['effective'] or not jellyfin_viewer_current(connection, viewer):
        raise JellyfinVerificationError('Account access changed')
    catalog = jellyfin_titles.Catalog(verified, APP_VERSION, connection_value('MAINTAINERR_URL'),
                                      get_collections(), viewer)
    return connection, viewer, catalog


def filter_jellyfin_email_items(profile, items):
    if not items:
        return []
    try:
        connection, viewer, catalog = jellyfin_mail_catalog(profile['plex_id'])
        visible = catalog.visible_email_items(items)
        if viewer['version'] == profile['session_version'] and jellyfin_viewer_current(connection, viewer):
            return visible
    except (JellyfinUnreachable, requests.ConnectionError, requests.Timeout):
        # Nothing reached SMTP. Let the worker retry with fresh access checks.
        raise
    except (JellyfinVerificationError, ValueError, requests.RequestException, OSError):
        pass
    return []


def get_recipient_delivery_preferences():
    with closing(attribution_db()) as db:
        result = {}
        for address, in db.execute('SELECT email FROM email_recipients WHERE enabled=1'):
            profile = email_account(db,address)
            allowed = delivery_scope(db, profile)
            if profile and (allowed or profile['plex_id']==owner_id()):
                selected = {r[0] for r in db.execute('SELECT collection_id FROM recipient_subscriptions WHERE email=? AND enabled=1',(address,))}
                result[address] = selected.intersection(allowed)
        return result


def plex_email_section_for_item(item, *, deadline=None, identity_cache=None):
    """Resolve the actual Plex item immediately before an automatic email."""
    from service_discovery import read_service
    media_id = item.get('media_id')
    if not isinstance(media_id, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', media_id):
        return None
    connection = _plex_sync_connection(fresh=True)
    deadline = time.monotonic() + 15 if deadline is None else deadline
    identity_cache = {} if identity_cache is None else identity_cache
    headers = {**plex_headers(), 'Accept': 'application/xml',
               'X-Plex-Token': connection['PLEX_ADMIN_TOKEN']}
    try:
        if identity_cache.get('connection') != connection:
            identity = ET.fromstring(read_service(connection['PLEX_SERVER_URL'] + '/identity', headers, deadline=deadline))
            if identity.tag != 'MediaContainer' or identity.get('machineIdentifier') != connection['PLEX_MACHINE_IDENTIFIER']:
                return None
            identity_cache['connection'] = dict(connection)
        root = ET.fromstring(read_service(connection['PLEX_SERVER_URL'] + '/library/metadata/' + media_id,
                                          headers, deadline=deadline))
        if root.tag != 'MediaContainer' or len(root) != 1:
            return None
        media = root[0]
        key = media.get('librarySectionID') or root.get('librarySectionID')
        title = item.get('title')
        if (media.tag not in ('Video', 'Directory') or media.get('ratingKey') != media_id
                or media.get('type') not in ('movie', 'show', 'season', 'episode')
                or not isinstance(title, str) or media.get('title') != title
                or (item.get('year') is not None and str(item['year']) != media.get('year'))
                or not isinstance(key, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', key)
                or time.monotonic() >= deadline
                or connection != _plex_sync_connection(fresh=True)):
            return None
        return key
    except (requests.RequestException, ET.ParseError, ValueError, TypeError):
        return None


def filter_plex_email_items(target, items):
    with closing(attribution_db()) as db:
        profile = email_account(db,target.id)
        allowed = delivery_scope(db, profile)
        if not profile or not allowed:
            return []
        topics = {r[0] for r in db.execute("""SELECT collection_id FROM recipient_subscriptions
            JOIN email_recipients USING(email) WHERE email=? AND recipient_subscriptions.enabled=1
            AND email_recipients.enabled=1""",(target.id,))}
        filtered = [item for item in items if item.get('collection_id') in allowed & topics]
        if owner_id().startswith('jellyfin:'):
            return filter_jellyfin_email_items(profile, filtered)
        if profile['plex_id'] == owner_id():
            return filtered
        scope = plex_defaults_scope()
        if profile['auth_type']=='plex' and plex_defaults_email.is_auto_email(db,target.id,profile['plex_id']):
            deadline, cache = time.monotonic()+45, {}
            result = plex_defaults_email.filter_items(db,target.id,filtered,scope=scope,
                section_for_item=lambda item: plex_email_section_for_item(item,deadline=deadline,identity_cache=cache))
            return result if scope == plex_defaults_scope() else []
    access = title_access(profile['plex_id'],fresh=True)
    return [item for item in filtered if access.allows(item.get('media_id'))]


def plex_email_generation(address):
    with closing(attribution_db()) as db:
        profile = email_account(db,address)
        if not profile:
            return 'unavailable'
        if profile['plex_id'] == owner_id():
            return ''
        return 'account:' + hashlib.sha256(json.dumps([profile['plex_id'], profile['session_version'],
            profile['local_sections'], sorted(delivery_scope(db, profile) or [])]).encode()).hexdigest()


def email_watermark(address):
    with closing(attribution_db()) as db:
        profile = email_account(db,address)
        return profile['email_watermark'] if profile else 2**63-1


def send_email(to_addresses, subject, html_body, text_body):
    if not email_enabled():
        raise RuntimeError('Email is disabled')
    if not connection_value('SMTP_HOST') or not connection_value('SMTP_FROM'):
        raise RuntimeError('SMTP host and sender must be configured')

    if isinstance(to_addresses, str):
        to_addresses = [to_addresses]

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{connection_value('SMTP_SENDER_NAME')} <{connection_value('SMTP_FROM')}>"
    msg["Bcc"] = ", ".join(to_addresses)

    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    if f'cid:{email_templates.LOGO_CID}' in html_body:
        # Embed the canonical raster mark so email clients need no remote request.
        logo = Path(__file__).with_name('static').joinpath('keep-icon-192.png').read_bytes()
        msg.get_body(preferencelist=('html',)).add_related(
            logo, maintype='image', subtype='png', cid=f'<{email_templates.LOGO_CID}>',
            disposition='inline', filename='keep-icon.png')

    import ssl
    transport = smtplib.SMTP_SSL if connection_value('SMTP_SECURITY') == 'ssl' else smtplib.SMTP
    tls_options = {'context': ssl.create_default_context()} if connection_value('SMTP_SECURITY') == 'ssl' else {}
    with transport(connection_value('SMTP_HOST'), int(connection_value('SMTP_PORT')), timeout=20, **tls_options) as smtp:
        if connection_value('SMTP_SECURITY') == 'starttls':
            smtp.starttls(context=ssl.create_default_context())
        if connection_value('SMTP_USER'):
            smtp.login(connection_value('SMTP_USER'), connection_value('SMTP_PASSWORD') or '')
        refused = smtp.send_message(msg)
        if refused:
            raise RuntimeError("SMTP rejected one or more digest recipients")


def send_notification_email(to_addresses, subject, html_body, text_body):
    """Recheck effective SMTP settings immediately before delivery."""
    token = _settings_snapshot.set(connection_settings.snapshot())
    try:
        return send_email(to_addresses, subject, html_body, text_body)
    finally:
        _settings_snapshot.reset(token)


def send_notification_email_test(address):
    subject, body, plain = email_templates.notification_email(
        'Keep test notification', 'Your Keep email notifications are working.',
        connection_value('KEEP_URL'))
    send_notification_email([address], subject, body, plain)
    return notifications.Outcome('accepted')


def send_notification_push_test(credentials):
    return pushover.send(credentials.app_token, credentials.user_key,
        'Your Keep Pushover notifications are working.', title='Keep test notification',
        device=credentials.device)


def send_local_setup_email(profile, token, reset=False):
    setup_url = f"{connection_value('KEEP_URL').rstrip('/')}/auth/local/setup/{token}"
    name = profile["display_name"] or profile["full_name"] or "there"
    subject, body, plain = email_templates.account_email(name, setup_url, reset)
    send_email([profile["email"]], subject, body, plain)


def private_setup_link(token):
    response = app.make_response(render_template("private_setup_link.html",
    link=connection_value('KEEP_URL').rstrip('/') + '/auth/local/setup/' + token))
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


def issue_local_setup(plex_id, reset=False):
    token = secrets.token_urlsafe(32)
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        profile = db.execute("""SELECT * FROM user_profiles
            WHERE plex_id = ? AND auth_type = 'local' AND status <> 'disabled'""", (str(plex_id),)).fetchone()
        if not profile:
            raise LookupError("Local user unavailable")
        db.execute("""UPDATE user_profiles
            SET invite_token_hash = ?, invite_expires_at = ? WHERE plex_id = ?""",
            (token_digest(token), time.time() + LOCAL_SETUP_SECONDS, str(plex_id)))
    if email_enabled():
        send_local_setup_email(profile, token, reset=reset)
    return token


def render_local_setup_page(profile=None, token="", error=None, complete=False):
    response = app.make_response(render_template_string("""
    <!doctype html><html lang="en" data-theme="{{ theme_mode }}"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1, viewport-fit=cover">
    <script src="/static/keep-theme.js?v={{ app_version }}"></script>
    <meta name="referrer" content="no-referrer"><meta name="theme-color" content="#f5a623">
    <meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Keep">
    {% include 'shared_brand_head.html' %}<title>{{ 'Password saved' if complete else 'Set password' if profile else 'Link unavailable' }} · Keep</title>
    <style>
      :root{--bg:#090a0d;--surface:rgba(27,29,35,.84);--border:rgba(255,255,255,.09);
        --text:#f5f6f7;--muted:#969ba6;--accent:#f5a623}
      *{box-sizing:border-box} body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
        color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;
        background:radial-gradient(circle at 15% -10%,rgba(245,166,35,.14),transparent 32rem),var(--bg)}
      main{width:min(440px,100%);padding:36px 34px;border:1px solid var(--border);border-radius:24px;
        background:var(--surface);box-shadow:0 24px 70px rgba(0,0,0,.34)}
      .mark{width:64px;height:64px;display:grid;place-items:center;border-radius:17px;background:var(--accent);
        color:#111;font-size:30px;font-weight:900} h1{margin:22px 0 8px;font-size:30px;letter-spacing:-.04em}
      p{margin:0 0 22px;color:var(--muted);font-size:14px;line-height:1.55}
      form{display:grid;gap:13px} label{color:var(--muted);font-size:12px;font-weight:750}
      input{width:100%;margin-top:6px;padding:13px;border:1px solid var(--border);border-radius:10px;
        background:#121318;color:var(--text);font:inherit} input:focus{outline:2px solid rgba(245,166,35,.3);border-color:var(--accent)}
      button,.button{min-height:47px;display:flex;align-items:center;justify-content:center;border:0;border-radius:11px;
        background:var(--accent);color:#17120a;font-family:inherit; font-weight:650; font-size:14px;text-decoration:none;cursor:pointer}
      .error{margin-bottom:16px;padding:11px;border:1px solid rgba(255,118,118,.3);border-radius:10px;
        color:#ffb0b0;background:rgba(255,118,118,.08);font-size:12px}
    </style>
<link rel="stylesheet" href="/static/keep-ui.css?v={{ app_version }}">
<script defer src="/static/keep-toast.js?v={{ app_version }}"></script>
<script defer src="/static/keep-validation.js?v={{ app_version }}"></script>
<link rel="stylesheet" href="/static/keep-theme.css?v={{ app_version }}">
<script defer src="/static/keep-interactions.js?v={{ app_version }}"></script></head><body class="setup-ui"><main><img class="mark" src="/static/keep-icon.svg?v={{ app_version }}" alt="Keep" width="64" height="64">
      {% if complete %}<h1>Password saved</h1><p>Your Keep account is ready.</p>
        <a class="button" href="/">Open Keep</a>
      {% elif profile %}<h1>Choose your password</h1>
        <p>Set a password for {{ profile.display_name or profile.full_name or profile.email }}.
        Use at least {{ minimum }} characters.</p>
        {% if error %}<div class="error" role="alert" data-toast-error>{{ error }}</div>{% endif %}
        <form method="post">
          <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
          <label>New password<input type="password" name="password" autocomplete="new-password" required minlength="{{ minimum }}" maxlength="128"></label>
          <label>Confirm password<input type="password" name="confirm_password" autocomplete="new-password" required minlength="{{ minimum }}" maxlength="128"></label>
          <button type="submit">Save password</button>
        </form>
      {% else %}<h1>Link unavailable</h1><p>This setup link is invalid or has expired. Ask the Keep owner to send a new one.</p>
        <a class="button" href="/login">Back to sign in</a>{% endif %}
      <footer style="margin-top:22px;color:var(--muted);font-size:12px;text-align:center">Keep v{{ release_version }}</footer>
    </main></body></html>""", profile=profile, token=token, error=error, complete=complete,
        minimum=PASSWORD_MIN_LENGTH, csrf_token=get_csrf_token()))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.route("/auth/local/setup/<token>", methods=["GET", "POST"])
def local_setup(token):
    limited = persistent_rate_limit("password-setup", 10, 60)
    if limited:
        return limited
    profile = get_local_user_by_token(token)
    if not profile:
        return render_local_setup_page(), 400
    if request.method == "GET":
        return render_local_setup_page(profile, token)
    csrf_error = require_form_csrf()
    if csrf_error:
        return csrf_error
    password = request.form.get("password", "")
    confirmation = request.form.get("confirm_password", "")
    if password != confirmation:
        return render_local_setup_page(profile, token, "The passwords do not match."), 400
    if not PASSWORD_MIN_LENGTH <= len(password) <= 128:
        return render_local_setup_page(
            profile, token, f"Use between {PASSWORD_MIN_LENGTH} and 128 characters."
        ), 400
    new_hash = password_hasher.hash(password)
    with closing(attribution_db()) as db, db:
        changed = db.execute("""UPDATE user_profiles SET password_hash = ?, status = 'active',
            invite_token_hash = NULL, invite_expires_at = NULL,
            session_version = session_version + 1, last_seen_at = CURRENT_TIMESTAMP
            WHERE plex_id = ? AND invite_token_hash = ? AND invite_expires_at > ?""",
            (new_hash, profile["plex_id"], token_digest(token), time.time())).rowcount
        if not changed:
            return render_local_setup_page(), 400
        profile = db.execute("SELECT * FROM user_profiles WHERE plex_id = ?",
                             (profile["plex_id"],)).fetchone()
    session.clear()
    session.permanent = True
    session["plex_user"] = local_session_user(profile)
    log_activity("password-changed", "Set or changed the household account password",
                 actor=dict(profile))
    return render_local_setup_page(complete=True)

def build_media_added_email(item, collection_name, days_left, keep_url):
    return build_digest_email([_single_email_item(item, collection_name, days_left)], keep_url)


def build_media_warning_email(item, collection_name, days_left, keep_url):
    return build_digest_email([_single_email_item(item, collection_name, days_left, urgent=True)], keep_url)


def _single_email_item(item, collection_name, days_left, urgent=False):
    media = item.get("mediaData") or {}
    return {"collection": collection_name, "title": media.get("title") or "Untitled",
            "year": media.get("year"), "poster_url": item.get("image_path") or "",
            "days": days_left, "urgent": urgent}


def get_collection_media(collection_id):
    cache_key = (connection_value('MAINTAINERR_URL'), str(collection_id))
    cache = g.setdefault('collection_media', {}) if has_request_context() and request.method == 'GET' else {}
    if cache_key in cache:
        return cache[cache_key]
    media_url = f"{connection_value('MAINTAINERR_URL')}/api/collections/media/{collection_id}/content/1"

    def read_media():
        response = requests.get(media_url, params={"size": 100}, timeout=10)
        response.raise_for_status()
        return response.json()

    if has_request_context() and request.endpoint == 'get_title_details':
        # A title needs a fresh answer from both endpoints. Only the URL
        # crosses threads, and neither result alone establishes membership.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='detail') as pool:
            pending = pool.submit(read_media)
            exclusions_data = get_collection_exclusions(collection_id)
            media_data = pending.result()
    else:
        media_data = read_media()
        exclusions_data = get_collection_exclusions(collection_id)

    excluded_ids = {
        str(item.get("mediaServerId"))
        for item in exclusions_data.get("items", [])
    }

    media_data["items"] = [
        item
        for item in media_data.get("items", [])
        if str(item.get("mediaServerId")) not in excluded_ids
    ]

    media_data["totalSize"] = len(media_data["items"])
    cache[cache_key] = media_data
    return media_data

def find_collection_item(collection_name, media_server_id):
    collection_id = next(
        (cid for cid, name in get_collections().items() if name == collection_name),
        None,
    )

    if collection_id is None:
        return None, None

    media_items = get_collection_media(collection_id)

    for item in media_items.get("items", []):
        if str(item.get("mediaServerId")) == str(media_server_id):
            return collection_id, item

    return collection_id, None

def get_kept_item_poster(media_server_id, *, timeout=10):
    try:
        metadata = requests.get(
            f"{connection_value('MAINTAINERR_URL')}/api/media-server/meta/{media_server_id}",
            timeout=timeout,
        )
        metadata.raise_for_status()
        metadata = metadata.json()

        provider_ids = metadata.get("providerIds", {})
        media_type = metadata.get("type", "movie")
        image_type = "show" if media_type in ("show", "season", "episode") else "movie"

        params = {}
        for provider in ("tmdb", "tvdb", "imdb"):
            values = provider_ids.get(provider) or []
            if values:
                params[f"{provider}Id"] = values[0]
                break

        if not params:
            return None

        image = requests.get(
            f"{connection_value('MAINTAINERR_URL')}/api/metadata/image/{image_type}",
            params=params,
            timeout=timeout,
        )
        image.raise_for_status()

        return image.json().get("url")
    except requests.RequestException:
        return None


_browse_exclusions = ContextVar('browse_exclusions', default=None)


def get_collection_exclusions(collection_id):
    cache_key = (connection_value('MAINTAINERR_URL'), str(collection_id))
    cache = _browse_exclusions.get()
    if cache is None:
        cache = g.setdefault('collection_exclusions', {}) if has_request_context() and request.method == 'GET' else {}
    if cache_key in cache:
        return cache[cache_key]
    url = f"{connection_value('MAINTAINERR_URL')}/api/collections/exclusions/{collection_id}/content/1"
    response = requests.get(url, params={"size": 100}, timeout=10)
    response.raise_for_status()
    cache[cache_key] = response.json()
    return cache[cache_key]


def change_maintainerr_exclusion(media_id, collection_id, action):
    response = requests.post(
        f"{connection_value('MAINTAINERR_URL')}/api/rules/exclusion",
        json={
            "mediaId": str(media_id),
            "collectionId": collection_id,
            "action": action,
        },
        timeout=10,
    )
    response.raise_for_status()
    try:
        result = response.json()
    except (TypeError, ValueError):
        result = None
    if isinstance(result, dict) and result.get("code") == 0:
        raise requests.RequestException(result.get("message") or "Maintainerr exclusion action failed")
    return response


def get_collection_details(collection_id):
    response = requests.get(
        f"{connection_value('MAINTAINERR_URL')}/api/collections/collection/{collection_id}",
        timeout=10,
    )
    response.raise_for_status()
    return response.json()


def get_collection_delete_after_days(collection_id):
    return get_collection_details(collection_id).get("deleteAfterDays")


def calculate_days_left(add_date, delete_after_days):
    if not add_date or delete_after_days is None:
        return None

    try:
        from datetime import datetime, timezone, timedelta
        import math

        added = datetime.fromisoformat(add_date.replace("Z", "+00:00"))
        deletion_date = added + timedelta(days=delete_after_days)
        remaining = (deletion_date - datetime.now(timezone.utc)).total_seconds() / 86400

        return max(0, math.ceil(remaining))
    except (TypeError, ValueError):
        return None


def calculate_removal_date(add_date, delete_after_days):
    if not add_date or delete_after_days is None:
        return None
    try:
        from datetime import timedelta
        added = datetime.fromisoformat(add_date.replace("Z", "+00:00"))
        return (added + timedelta(days=delete_after_days)).date()
    except (TypeError, ValueError):
        return None


def visibility_settings(uid):
    with closing(attribution_db()) as db:
        profile = db.execute("SELECT * FROM user_profiles WHERE plex_id=?", (uid,)).fetchone()
        if not profile or profile['status'] != 'active' or not plex_account_access_active(profile):
            return None
        if profile['auth_type'] == 'plex':
            return None if not uid.isdigit() else (None, profile['session_version'])
        if profile['auth_type'] == 'local':
            if profile['local_sections'] is not None:
                return frozenset(json.loads(profile['local_sections'])), profile['session_version']
            keys = frozenset(row[0] for row in db.execute(
                "SELECT library_key FROM user_library_permissions WHERE user_id=?", (uid,)))
            if keys:
                return keys, profile['session_version']
    return None


def title_access(user_id=None, *, fresh=False, only_id=None, candidates=None):
    """Scope browser and API reads independently. Never cache a credential."""
    from service_discovery import read_service
    if user_id is None:
        user_id = (session.get('plex_user') or {}).get('id')
    uid = str(user_id or '')
    if only_id is not None:
        candidates = (str(only_id),)
    cache = g.setdefault('title_access', {}) if has_request_context() else {}
    if not fresh and uid in cache:
        return cache[uid]
    # A partial result can only answer the identical question in this request.
    cache_key = uid if candidates is None else (uid, candidates)
    if not fresh and cache_key in cache:
        return cache[cache_key]
    denied = plex_library_access.TitleAccess()
    cache[cache_key] = denied
    if not uid:
        return denied
    if uid == owner_id():
        cache[cache_key] = plex_library_access.TitleAccess(owner=True)
        return cache[cache_key]
    try:
        settings = visibility_settings(uid)
        conn = _plex_sync_connection(fresh=True)
        if not settings or not all(conn.values()) or conn != _plex_sync_connection():
            return denied
        scope = plex_defaults_scope()
        libraries = media_libraries()
        with closing(attribution_db()) as db:
            catalog = plex_user_defaults.catalog(db, scope)
            mappings = plex_user_defaults.mappings(db, libraries, scope)
            overrides = {row[0] for row in db.execute('SELECT library_key FROM plex_user_default_mappings')}
        machine = conn['PLEX_MACHINE_IDENTIFIER']
        deadline = time.monotonic() + 12
        admin = conn['PLEX_ADMIN_TOKEN']

        def read(url, token):
            headers = {**plex_headers(), 'Accept': 'application/xml', 'X-Plex-Token': token}
            return ET.fromstring(read_service(url, headers, deadline=deadline))

        selected, _ = settings
        token = admin
        if selected is None:
            token = plex_library_access.viewer_credential(machine, uid, lambda url: read(url, admin))
            if token == admin:
                return denied
        result = plex_library_access.visible_titles(
            machine, conn['PLEX_SERVER_URL'].rstrip('/'), lambda url: read(url, token),
            libraries, selected, catalog, mappings, overrides, candidates=candidates)
        if (time.monotonic() < deadline and settings == visibility_settings(uid)
                and scope == plex_defaults_scope() and libraries == media_libraries()):
            cache[cache_key] = result
    except (ValueError, TypeError, ET.ParseError, requests.RequestException, sqlite3.Error):
        return denied
    return cache[cache_key]


def visible_collections(*groups):
    """Check one set of distinct titles for the page and both header counts."""
    ids = {str(row.get('mediaServerId')) for group in groups for rows in group.values() for row in rows}
    if not ids:
        return groups
    # Large collections share a paginated inventory. Small ones only need
    # metadata for the titles on screen, even if the same title appears twice.
    access = title_access(candidates=tuple(sorted(ids)) if len(ids) <= 12 else None)
    return tuple({cid: [row for row in rows if access.allows(row.get('mediaServerId'))]
                  for cid, rows in group.items()} for group in groups)


def collection_items(loader):
    return {cid: loader(cid).get("items", []) for cid in get_collections()}


def browse_lists(*, migrate=False, kept_only=False):
    ids = tuple(get_collections())
    if len(ids) > 1 and has_request_context() and request.method == 'GET':
        # Independent collections can load together. Within each collection use
        # the same exclusions for filtering Leaving and building Kept. Workers
        # never receive the Flask request, the session or an access decision.
        settings = _settings_snapshot.get()

        def read_pair(cid):
            token = _settings_snapshot.set(settings)
            cache_token = _browse_exclusions.set({})
            try:
                media = {} if kept_only else get_collection_media(cid)
                return media, get_collection_exclusions(cid)
            finally:
                _browse_exclusions.reset(cache_token)
                _settings_snapshot.reset(token)

        leaving, kept = {}, {}
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix='browse') as pool:
            for cid, (media, exclusions) in zip(ids, pool.map(read_pair, ids)):
                leaving[cid] = media.get('items', [])
                kept[cid] = exclusions.get('items', [])
    else:
        leaving = {} if kept_only else collection_items(get_collection_media)
        kept = collection_items(get_collection_exclusions)
    if migrate:
        # Migrate every Keep, including titles the current viewer cannot see.
        migrate_existing_keep_schedules(kept)
    return visible_collections(leaving, kept)


def build_review_collections(leaving=None, *, schedules=None):
    collections = []
    if leaving is None:
        leaving, = visible_collections(collection_items(get_collection_media))
    for collection_id, collection_name in get_collections().items():
        delete_after_days = (schedules.get(collection_id) if schedules is not None else
                             get_collection_delete_after_days(collection_id) if leaving[collection_id] else None)

        items = sorted(leaving[collection_id],
                       key=lambda item: (((item.get("mediaData") or {}).get("title") or "Untitled").casefold(),
                                         str((item.get("mediaData") or {}).get("year") or "")))
        for item in items:
            if not item.get("image_path"):
                item["image_path"] = url_for(
                    'leaving_artwork', media_server_id=item["mediaServerId"])
            item["days_left"] = calculate_days_left(
                item.get("addDate"),
                delete_after_days,
            )

        collections.append({
            "id": collection_id,
            "name": collection_name,
            "items": items,
        })

    return collections


def build_kept_collections(kept=None, *, viewer=None):
    collections = []
    keep_days = temporary_keep_days()
    if kept is None:
        exclusions = collection_items(get_collection_exclusions)
        migrate_existing_keep_schedules(exclusions)
        kept, = visible_collections(exclusions)

    with closing(attribution_db()) as db:
        keepers = {(row["collection_id"], row["media_id"]): dict(row)
                   for row in db.execute("SELECT * FROM keep_attribution")}
        schedules = {(row["collection_id"], row["media_id"]): dict(row)
                     for row in db.execute("SELECT * FROM keep_schedules")}
        if viewer:
            bindings = {(row[0], row[1]): tuple(row) for row in db.execute(
                """SELECT collection_id, media_id, server, maintainerr, library, rule_group, exclusion
                   FROM jellyfin_keep_bindings""")}

    names = get_keeper_names() if keepers else {}
    viewer_id = viewer['uid'] if viewer else str((session.get("plex_user") or {}).get("id") or "")
    manage_any = (viewer['owner'] or viewer['remove']) if viewer else can_remove_any_keep()
    indefinite_allowed = (viewer['owner'] or viewer['indefinite']) if viewer else can_keep_indefinitely()
    for keeper in keepers.values():
        keeper["display_name"] = names.get(keeper["user_id"], keeper["username"])

    now = datetime.now(timezone.utc)
    for collection_id, collection_name in get_collections().items():
        kept_items = sorted(kept[collection_id],
                            key=lambda item: (((item.get("mediaData") or {}).get("title") or "Untitled").casefold(),
                                              str((item.get("mediaData") or {}).get("year") or "")))

        for item in kept_items:
            key = (str(collection_id), str(item.get("mediaServerId")))
            if not viewer:
                item["image_path"] = url_for('kept_artwork', media_server_id=str(item.get("mediaServerId")))
            replaced = viewer and key in bindings and bindings[key] != item.get('binding')
            item["keeper"] = None if replaced else keepers.get(key)
            item["kept_by_viewer"] = bool(
                item["keeper"] and item["keeper"]["user_id"] == viewer_id
            )
            item["can_remove"] = manage_any or bool(
                item["kept_by_viewer"]
            )
            if viewer and (replaced or type(item.get('ruleGroupId')) is not int or item['ruleGroupId'] <= 0
                           or item.get('parent') not in (None, item['mediaServerId'])
                           or item.get('exclusionType') != item['mediaData']['type']):
                item["can_remove"] = False
            schedule = None if replaced else schedules.get(key)
            expires_at = schedule["expires_at"] if schedule else None
            item["keep_is_temporary"] = bool(expires_at)
            item["can_manage"] = bool(item["can_remove"] and
                                      (expires_at or indefinite_allowed or manage_any))
            if expires_at:
                expiry = datetime.strptime(expires_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                seconds = max(0, int((expiry - now).total_seconds()))
                item["keep_days_left"] = (seconds + 86399) // 86400
                item["keep_expiry"] = expiry
                next_expiry = max(now, expiry) + timedelta(days=keep_days)
                available_at = schedule.get("extension_available_at") if schedule else None
                available = (datetime.strptime(available_at, "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc) if available_at else None)
                item["keep_can_extend"] = not available or now >= available
                item["keep_extension_available"] = available if available and now < available else None
            else:
                item["keep_days_left"] = None
                item["keep_expiry"] = None
                next_expiry = now + timedelta(days=keep_days)
                item["keep_can_extend"] = False
                item["keep_extension_available"] = None
            item["keep_next_temporary"] = next_expiry

        collections.append({
            "id": collection_id,
            "name": collection_name,
            "items": kept_items,
        })

    return collections


@app.get('/leaving/artwork/<int:media_server_id>', endpoint='leaving_artwork')
@app.get('/kept/artwork/<int:media_server_id>')
def kept_artwork(media_server_id):
    import title_details
    if not session.get('plex_user'):
        return '', 401
    if not title_access(only_id=media_server_id).allows(media_server_id):
        return "", 404
    def load_poster():
        url = get_kept_item_poster(media_server_id)
        return url if isinstance(url, str) and url.startswith(('https://', 'http://')) else None

    key = ('poster', str(KEEP_DB_PATH), artwork_cache.namespace('maintainerr', connection_value),
           session['plex_user']['id'], media_server_id)
    poster = title_details.cached_display(key, load_poster)
    if not poster:
        return '', 404
    response = redirect(poster)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


class BrowseUnavailable(Exception):
    pass


@app.errorhandler(BrowseUnavailable)
def browse_failure(error):
    return jellyfin_unavailable(str(error)) if str(error) else jellyfin_unavailable()


def current_lists(*, migrate=False, storage=None):
    if not getattr(g, 'jellyfin_setup', False):
        options = {'kept_only': storage == 'kept'} if storage else {'migrate': True} if migrate else {}
        leaving, kept = browse_lists(**options)
        return leaving, kept, None
    try:
        return jellyfin_lists(storage=storage)
    except PairingError as exc:
        raise BrowseUnavailable(str(exc) if is_owner() else '') from exc
    except (JellyfinVerificationError, ValueError, requests.RequestException, OSError, RecursionError) as exc:
        raise BrowseUnavailable() from exc


@app.get("/kept", endpoint="kept")
@app.get("/")
def home():
    if not current_user():
        return redirect(url_for("login"))
    is_kept_view = request.path == "/kept"
    leaving, kept, schedules = current_lists(migrate=is_kept_view)
    viewer = getattr(g, 'jellyfin_account', None)
    if viewer:
        source = 'kept' if is_kept_view else 'leaving'
        for cid, rows in (kept if is_kept_view else leaving).items():
            for row in rows:
                params = dict(source=source, item_id=row['mediaServerId'], collection=cid)
                row['image_path'] = url_for('jellyfin_artwork', **params)
                row['details_path'] = url_for('jellyfin_details', **params)
    collections = (build_kept_collections(kept, viewer=viewer) if is_kept_view
                   else build_review_collections(leaving, schedules=schedules))
    return render_browse([group for group in collections if group["items"]],
                         sum(map(len, leaving.values())), sum(map(len, kept.values())))


def render_browse(collections, total_items, total_kept, *, unavailable=''):
    return render_template(browse_template(), collections=collections, total_items=total_items,
                           total_kept=total_kept, is_kept_view=request.path == '/kept',
                           browse_unavailable=unavailable)


@lru_cache(maxsize=1)
def browse_template():
    # Compile once, like a file template. All viewer data is rendered per request.
    return app.jinja_env.from_string(
        """
<!doctype html>
<html lang="en" data-theme="{{ theme_mode }}">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <script src="/static/keep-theme.js?v={{ app_version }}"></script>
    <meta name="color-scheme" content="dark">
    <meta name="theme-color" content="#f5a623">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-title" content="Keep">
    <title>Keep</title>
    {% include 'shared_brand_head.html' %}

    <style>
        * {
            box-sizing: border-box;
        }

        :root {
            --background: #090a0d;
            --surface: rgba(27, 29, 35, 0.78);
            --surface-hover: rgba(35, 38, 45, 0.94);
            --border: rgba(255, 255, 255, 0.08);
            --border-hover: rgba(255, 255, 255, 0.16);
            --text: #f5f6f7;
            --muted: #969ba6;
            --accent: #f5a623;
            --accent-hover: #ffb638;
            --success: #37d67a;
        }

        html {
            background: var(--background);
        }

        body {
            margin: 0;
            min-height: 100vh;
            font-family:
                -apple-system,
                BlinkMacSystemFont,
                "Segoe UI",
                Helvetica,
                Arial,
                sans-serif;
            color: var(--text);
            background:
                radial-gradient(circle at 15% -10%, rgba(245, 166, 35, 0.12), transparent 32rem),
                radial-gradient(circle at 85% 0%, rgba(92, 82, 255, 0.08), transparent 30rem),
                var(--background);
        }

        .page {
            width: min(1500px, 100%);
            margin: 0 auto;
            padding: 54px 34px 80px;
        }

        .hero {
            display: flex;
            align-items: flex-end;
            justify-content: space-between;
            gap: 28px;
            margin-bottom: 52px;
        }

        .brand {
            display: flex;
            align-items: center;
            gap: 16px;
        }

        .brand-mark {
            width: 52px;
            height: 52px;
            display: grid;
            place-items: center;
            border-radius: 15px;
            background:
                linear-gradient(145deg, rgba(255, 190, 82, 1), rgba(231, 135, 18, 1));
            color: #111;
            font-size: 28px;
            font-weight: 900;
            box-shadow:
                0 10px 30px rgba(245, 166, 35, 0.22),
                inset 0 1px 0 rgba(255, 255, 255, 0.4);
        }

        h1 {
            margin: 0;
            font-size: clamp(34px, 4vw, 48px);
            line-height: 1;
            letter-spacing: -0.045em;
        }

        .subtitle {
            margin: 8px 0 0;
            color: var(--muted);
            font-size: 16px;
            line-height: 1.5;
        }

        .header-actions {
            display: flex;
            align-items: center;
            gap: 14px;
        }

        .user-menu {
            display: flex;
            align-items: center;
            gap: 10px;
            padding: 7px 10px;
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 14px;
            background: rgba(255,255,255,0.035);
        }

        .user-meta {
            min-width: 0;
            line-height: 1.15;
        }

        .user-name {
            max-width: 220px;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            font-size: 13px;
            font-weight: 700;
            color: var(--text);
        }

        .user-links {
            display: flex;
            align-items: center;
            gap: 10px;
        }

        .logout-link {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            min-height: 34px;
            padding: 0 12px;
            margin-left: 0;
            border: 1px solid rgba(255,255,255,0.10);
            border-radius: 10px;
            background: rgba(255,255,255,0.05);
            color: var(--muted);
            font-size: 11px;
            font-weight: 700;
            text-decoration: none;
            white-space: nowrap;
        }

        .logout-link:hover {
            color: var(--text);
            background: rgba(255,255,255,0.08);
        }

        .view-switcher {
            flex-shrink: 0;
            display: inline-flex;
            padding: 4px;
            border: 1px solid var(--border);
            border-radius: 999px;
            background: rgba(255,255,255,0.035);
            backdrop-filter: blur(16px);
        }

        .view-tab {
            appearance: none;
            border: 0;
            border-radius: 999px;
            padding: 8px 12px;
            background: transparent;
            color: var(--muted);
            font: inherit;
            font-size: 14px;
            font-weight: 700;
            text-decoration: none;
            cursor: pointer;
            transition:
                color 140ms ease,
                background 140ms ease;
        }

        .view-tab span {
            margin-left: 4px;
            opacity: 0.8;
        }

        .view-tab.active {
            background: var(--accent);
            color: #111;
        }

        .section-nav {
            position: sticky;
            top: 0;
            z-index: 20;
            display: flex;
            gap: 8px;
            margin: 0 0 16px;
            padding: 12px 40px 12px 0;
            overflow-x: auto;
            scroll-padding-right: 40px;
            background: linear-gradient(
                to bottom,
                rgba(9, 10, 13, 0.98) 70%,
                rgba(9, 10, 13, 0)
            );
            backdrop-filter: blur(14px);
            scrollbar-width: none;
        }

        .section-nav::-webkit-scrollbar {
            display: none;
        }

        .section-nav a {
            flex: 0 0 auto;
            padding: 9px 13px;
            border: 1px solid var(--border);
            border-radius: 999px;
            background: rgba(255,255,255,0.035);
            color: var(--muted);
            font-size: 13px;
            font-weight: 700;
            text-decoration: none;
            transition:
                color 140ms ease,
                border-color 140ms ease,
                background 140ms ease;
        }

        .section-nav a:hover {
            color: var(--text);
            border-color: var(--border-hover);
            background: rgba(255,255,255,0.07);
        }

        .media-search {
            display: flex;
            align-items: center;
            flex-wrap: wrap;
            gap: 12px;
            margin: 0 0 34px;
        }

        .keep-scope-filter {
            display: inline-flex;
            flex: 0 0 auto;
            gap: 3px;
            padding: 4px;
            border: 1px solid var(--border);
            border-radius: 12px;
            background: rgba(255,255,255,0.035);
        }

        .keep-scope-option {
            min-height: 38px;
            padding: 0 14px;
            border: 0;
            border-radius: 8px;
            background: transparent;
            color: var(--muted);
            font: 700 12px/1 inherit;
            cursor: pointer;
            transition: color 140ms ease, background 140ms ease, box-shadow 140ms ease;
        }

        .keep-scope-option:hover { color: var(--text); }
        .keep-scope-option[aria-pressed="true"] {
            background: #2a2d35;
            color: var(--text);
            box-shadow: 0 1px 5px rgba(0,0,0,.28);
        }

        .search-field {
            width: min(520px, 100%);
        }

        .search-status { color: var(--muted); font-size: 12px; font-weight: 700; white-space: nowrap; }
        .card[hidden], section[hidden] { display: none; }

        .media-view > section {
            scroll-margin-top: 84px;
            margin-bottom: 58px;
        }

        .section-header {
            display: flex;
            align-items: center;
            gap: 12px;
            margin-bottom: 18px;
        }

        h2 {
            margin: 0;
            font-size: 21px;
            letter-spacing: -0.02em;
        }

        .count {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            min-width: 28px;
            height: 25px;
            padding: 0 8px;
            border-radius: 999px;
            background: rgba(255,255,255,0.07);
            color: var(--muted);
            font-size: 12px;
            font-weight: 700;
        }

        .grid {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
            gap: 22px;
        }

        .card {
            position: relative;
            overflow: hidden;
            min-width: 0;
            border: 1px solid var(--border);
            border-radius: 16px;
            background: var(--surface);
            box-shadow:
                0 14px 35px rgba(0, 0, 0, 0.24),
                inset 0 1px 0 rgba(255,255,255,0.025);
            backdrop-filter: blur(18px);
            transition:
                transform 180ms ease,
                border-color 180ms ease,
                background 180ms ease,
                box-shadow 180ms ease,
                opacity 220ms ease;
        }

        @media (hover: hover) {
            .card:hover {
                transform: translateY(-5px);
                border-color: var(--border-hover);
                background: var(--surface-hover);
                box-shadow:
                    0 20px 45px rgba(0, 0, 0, 0.34),
                    inset 0 1px 0 rgba(255,255,255,0.04);
            }

            .card:hover .poster {
                transform: scale(1.025);
            }
        }

        .poster-wrap {
            position: relative;
            overflow: hidden;
            aspect-ratio: 2 / 3;
            background: #18191d;
        }

        .keeper-badge {
            position: absolute;
            bottom: 10px;
            left: 10px;
            right: 10px;
            padding: 8px 10px;
            border-radius: 12px;
            background: rgba(18, 18, 22, 0.92);
            border: 1px solid rgba(255, 179, 43, 0.45);
            color: #ffd58a;
            font-size: 12px;
            font-weight: 650;
            line-height: 1.4;
            overflow-wrap: anywhere;
            box-shadow: 0 4px 14px rgba(0,0,0,0.35);
        }

        .days-left-badge {
            position: absolute;
            top: 10px;
            right: 10px;
            min-width: 34px;
            height: 34px;
            padding: 0 8px;
            display: flex;
            align-items: center;
            justify-content: center;
            border-radius: 999px;
            background: rgba(18, 18, 22, 0.88);
            border: 1px solid rgba(255,255,255,0.14);
            box-shadow: 0 4px 14px rgba(0,0,0,0.35);
            backdrop-filter: blur(10px);
            -webkit-backdrop-filter: blur(10px);
            color: #fff;
            font-size: 14px;
            font-weight: 800;
            line-height: 1;
            z-index: 2;
        }

        .poster {
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
            transition: transform 260ms ease;
        }

        .card-body {
            padding: 14px;
        }

        .title {
            min-height: 2.5em;
            margin-bottom: 5px;
            overflow: hidden;
            color: var(--text);
            font-size: 15px;
            font-weight: 700;
            line-height: 1.25;
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
        }

        .year {
            margin-bottom: 13px;
            color: var(--muted);
            font-size: 13px;
        }

        .keep-button {
            width: 100%;
            min-height: 42px;
            border: 0;
            border-radius: 10px;
            background: linear-gradient(180deg, var(--accent-hover), var(--accent));
            color: #17120a;
            font-size: 13px;
            font-weight: 800;
            letter-spacing: 0.055em;
            cursor: pointer;
            box-shadow:
                0 6px 18px rgba(245, 166, 35, 0.18),
                inset 0 1px 0 rgba(255,255,255,0.42);
            transition:
                transform 120ms ease,
                filter 120ms ease,
                opacity 120ms ease;
        }

        .keep-button:hover {
            filter: brightness(1.06);
        }

        .keep-button:active {
            transform: scale(0.975);
        }

        .keep-button:disabled {
            opacity: 0.58;
            cursor: default;
            filter: none;
        }

        .empty {
            padding: 28px;
            border: 1px dashed rgba(255,255,255,0.09);
            border-radius: 14px;
            color: var(--muted);
            background: rgba(255,255,255,0.025);
            font-size: 14px;
        }

        .toast {
            position: fixed;
            left: 50%;
            bottom: 28px;
            z-index: 100;
            transform: translate(-50%, 20px);
            display: flex;
            align-items: center;
            gap: 10px;
            max-width: calc(100vw - 32px);
            padding: 12px 17px;
            border: 1px solid rgba(55, 214, 122, 0.25);
            border-radius: 999px;
            background: rgba(20, 31, 25, 0.94);
            color: #dff9e9;
            box-shadow: 0 18px 50px rgba(0,0,0,0.45);
            backdrop-filter: blur(18px);
            font-size: 14px;
            font-weight: 600;
            opacity: 0;
            pointer-events: none;
            transition: opacity 180ms ease, transform 180ms ease;
        }

        .toast.visible {
            opacity: 1;
            transform: translate(-50%, 0);
        }

        .toast-check {
            color: var(--success);
            font-weight: 900;
        }

        .card.removing {
            opacity: 0;
            transform: scale(0.94);
        }

        @media (max-width: 700px) {
            .section-nav {
                gap: 6px;
                padding-right: 0;
                justify-content: center;
            }

            .section-nav a {
                padding: 8px 10px;
                font-size: 12px;
            }

            .media-search { display: block; margin-bottom: 28px; }
            .search-field { width: 100%; }
            .search-status { min-height: 16px; margin: 8px 2px 0; }

            .page {
                padding: 28px 16px 120px;
            }

            .header-actions {
                display: block;
                width: 100%;
            }

            .user-menu {
                width: 100%;
                max-width: 100%;
                margin-top: 18px;
                padding: 6px 9px;
                display: grid;
                grid-template-columns: auto minmax(0, 1fr);
                gap: 8px 10px;
            }

            .user-links {
                grid-column: 1 / -1;
                width: 100%;
                gap: 8px;
            }

            .user-name {
                max-width: 100%;
                font-size: 12px;
            }

            .logout-link {
                flex: 1 1 0;
                min-width: 0;
                min-height: 36px;
                padding: 0 8px;
                font-size: 11px;
            }

            .view-switcher {
                position: fixed;
                right: 16px;
                bottom: calc(30px + env(safe-area-inset-bottom));
                z-index: 180;
                margin: 0;
                background: rgba(24,24,28,0.88);
                backdrop-filter: blur(18px);
                -webkit-backdrop-filter: blur(18px);
                box-shadow: 0 10px 30px rgba(0,0,0,0.4);
            }

            .hero {
                display: block;
                margin-bottom: 38px;
            }

            .brand {
                align-items: flex-start;
            }

            .brand-mark {
                width: 46px;
                height: 46px;
                border-radius: 13px;
                font-size: 24px;
            }

            .subtitle {
                max-width: 280px;
                font-size: 14px;
            }

            .summary {
                display: inline-flex;
                margin-top: 20px;
            }

            .media-view > section {
                margin-bottom: 42px;
            }

            h2 {
                font-size: 19px;
            }

            .grid {
                grid-template-columns: repeat(2, minmax(0, 1fr));
                gap: 12px;
            }

            .card {
                border-radius: 13px;
            }

            .card-body {
                padding: 10px;
            }

            .title {
                min-height: 2.4em;
                font-size: 14px;
            }

            .year {
                margin-bottom: 10px;
                font-size: 12px;
            }

            .keep-button {
                min-height: 44px;
                font-size: 13px;
            }
        }

        @media (max-width: 370px) {
            .grid {
                grid-template-columns: repeat(2, minmax(0, 1fr));
                gap: 9px;
            }

            .page {
                padding-left: 12px;
                padding-right: 12px;
            }
        }
    </style>
<link rel="stylesheet" href="/static/keep-ui.css?v={{ app_version }}">
<script defer src="/static/keep-toast.js?v={{ app_version }}"></script>
<script defer src="/static/keep-storage.js?v={{ app_version }}"></script>
<script defer src="/static/keep-interactions.js?v={{ app_version }}"></script>
<script defer src="/static/keep-duration.js?v={{ app_version }}"></script>
{% include 'shared_assets.html' %}
</head>

<body class="library-ui" data-csrf="{{ csrf_token }}" data-keep-duration-days="{{ keep_duration_days }}">
<script defer src="/static/keep-whats-new.js?v={{ app_version }}"></script>
    <a class="skip-link" href="#main-content">Skip to content</a>
    {% include 'shared_header.html' %}
    <main class="page" id="main-content" tabindex="-1">
        <div class="browse-controls"{% if is_kept_view %} data-kept{% endif %}{% if not collections %} hidden{% endif %}>
        {% from 'shared_category_nav.html' import category_nav %}
        {% set leaving_suffix = " Leaving Jellyfin Soon" if jellyfin else " Leaving Plex Soon" %}
        {{ category_nav(collections, 'collection', leaving_suffix) }}
        <div class="media-search" role="search">
            <div class="search-field keep-search-control">
                {% include 'shared_search_icon.html' %}
                <input id="media-search" class="keep-search-input" type="search"
                    placeholder="Search by title or year"
                    aria-label="Search {{ 'kept' if is_kept_view else 'leaving' }} movies and shows"
                    autocomplete="off" spellcheck="false">
                <button id="search-clear" class="search-clear keep-search-clear" type="button" aria-label="Clear search" hidden>{% include 'shared_search_clear_icon.html' %}</button>
            </div>
            <div id="search-status" class="search-status" aria-live="polite"></div>
            {% if is_kept_view %}
            <div class="keep-scope-filter" role="group" aria-label="Filter kept titles">
                <button type="button" class="keep-scope-option" data-keep-scope="all" aria-pressed="true">All Keeps</button>
                <button type="button" class="keep-scope-option" data-keep-scope="mine" aria-pressed="false">My Keeps</button>
            </div>
            {% endif %}
        </div>
        </div>
        {% with empty_id='search-empty', empty_hidden=true, empty_title='Nothing made the cut',
                empty_description='Try a different title or year.' %}
            {% include 'shared_browse_empty.html' %}
        {% endwith %}
        {% set empty_title = 'Nothing kept just yet' if is_kept_view else 'The coast is clear' %}
        {% set empty_description = 'Found a favorite in Leaving? Give it a Keep and it will have a home here.' if is_kept_view else 'No movies or shows are leaving right now. Enjoy what’s on the shelves.' %}
        {% if browse_unavailable %}
          {% set empty_title = 'Kept' if is_kept_view else 'Leaving' %}
          {% set empty_description = browse_unavailable %}
        {% endif %}
        {% set empty_hidden = collections|length > 0 %}
        {% include 'shared_browse_empty.html' %}

        <div class="media-view active">
            {% for collection in collections %}
            {% set first_collection = loop.first %}
            <section id="collection-{{ collection.id }}" data-alphabet-section>
                <div class="section-header">
                    <h2>
                        {% if is_kept_view %}
                            {{ collection.name | replace(leaving_suffix, " Kept") }}
                        {% else %}
                            {{ collection.name }}
                        {% endif %}
                    </h2>
                    <span class="storage browse-storage"><span><span class="count">{{ collection["items"]|length }}</span>
                        <span class="unit">{{ 'title' if collection["items"]|length == 1 else 'titles' }}</span></span>
                        <i aria-hidden="true"></i><span class="storage-size"></span></span>
                </div>

                {% if collection["items"] %}
                <div class="grid">
                    {% for item in collection["items"] %}
                    <article class="card" data-plex-id="{{ item.mediaServerId }}" data-title="{{ item.mediaData.title or 'Untitled' }}"
                             data-kind="{{ 'Series' if item.mediaData.type in ('show', 'series', 'tv') else 'Movie' if item.mediaData.type == 'movie' else '' }}"
                             data-year="{{ item.mediaData.year or '' }}"{% if is_kept_view %} data-kept-by-viewer="{{ 'true' if item.kept_by_viewer else 'false' }}"{% endif %}>
                        <div class="poster-wrap{% if not item.image_path %} poster-unavailable{% endif %}">
                            <button class="title-details-trigger" type="button" data-details-url="{{ item.details_path or url_for('get_title_details', source='kept' if is_kept_view else 'leaving', item_id=item.mediaServerId, collection=collection.id) }}" aria-label="Details for {{ item.mediaData.title }}" aria-haspopup="dialog"></button>
                            <span class="poster-placeholder" aria-hidden="true"><span>Artwork unavailable</span></span>
                            {% if item.image_path %}
                            <img
                                class="poster"
                                src="{{ item.image_path }}"
                                alt="{{ item.mediaData.title }}"
                                loading="lazy"{% if first_collection and loop.index <= 2 %} fetchpriority="high"{% endif %}
                                decoding="async"
                            >
                            {% endif %}

                            {% if is_kept_view %}
                            {% if item.keep_is_temporary %}
                            <div class="days-left-badge keep-policy-badge" role="img"
                                 data-keep-expiry="{{ item.keep_expiry.isoformat() }}"
                                 aria-label="{{ item.keep_days_left }} {{ 'day' if item.keep_days_left == 1 else 'days' }} remaining. Expires {{ item.keep_expiry.strftime('%Y-%m-%d %H:%M UTC') }}."
                                 title="Expires {{ item.keep_expiry.strftime('%Y-%m-%d %H:%M UTC') }}">
                                {{ item.keep_days_left }} {{ 'day' if item.keep_days_left == 1 else 'days' }}
                            </div>
                            {% else %}
                            <div class="days-left-badge keep-policy-badge indefinite"
                                 role="img" aria-label="Kept indefinitely" title="Kept indefinitely">
                                <span aria-hidden="true">∞</span>
                            </div>
                            {% endif %}
                            {% endif %}
                            {% if not is_kept_view and item.days_left is not none %}
                            <div class="days-left-badge"{% if item.days_left <= 3 %} data-urgent{% endif %}
                                 aria-label="{{ item.days_left }} {{ 'day' if item.days_left == 1 else 'days' }} remaining">
                                {{ item.days_left }} {{ 'day' if item.days_left == 1 else 'days' }}
                            </div>
                            {% endif %}
                        </div>

                        <div class="card-body">
                            <div class="title"><button class="title-details-name" type="button" data-details-url="{{ item.details_path or url_for('get_title_details', source='kept' if is_kept_view else 'leaving', item_id=item.mediaServerId, collection=collection.id) }}" aria-haspopup="dialog">{{ item.mediaData.title }}</button></div>
                            <div class="year">{{ item.mediaData.year or "" }}</div>

                            {% if is_kept_view %}
                            <div class="keeper-credit">
                                {% if item.keeper %}Kept by {{ item.keeper.display_name }}{% else %}Keeper not recorded{% endif %}
                            </div>
                            {% if item.can_manage %}
                            <div class="keep-policy-actions">
                                <button type="button" class="keep-manage-button"
                                        {% if jellyfin %}data-membership-id="{{ item.id }}"{% endif %}
                                        data-media-id="{{ item.mediaServerId }}"
                                        data-collection-id="{{ collection.id }}"
                                        data-is-temporary="{{ 'true' if item.keep_is_temporary else 'false' }}"
                                        data-days-left="{{ item.keep_days_left if item.keep_is_temporary else '' }}"
                                        data-expiry="{{ item.keep_expiry.isoformat() if item.keep_expiry else '' }}"
                                        data-next-temporary="{{ item.keep_next_temporary.isoformat() }}"
                                        data-can-extend="{{ 'true' if item.keep_can_extend else 'false' }}"
                                        data-extension-available="{{ item.keep_extension_available.isoformat() if item.keep_extension_available else '' }}"
                                        aria-haspopup="dialog" aria-controls="manage-keep-dialog">
                                    Manage Keep
                                </button>
                            </div>
                            {% endif %}
                            {% if item.can_remove %}
                            <button
                                class="keep-button remove-kept-button"
                                data-exclusion-id="{{ item.id }}"
                                data-media-id="{{ item.mediaServerId }}"
                                data-collection-id="{{ collection.id }}"
                            >
                                Remove from Kept
                            </button>
                            {% endif %}
                            {% else %}
                            <button
                                class="keep-button new-keep-button"
                                {% if jellyfin %}data-membership-id="{{ item.id }}"{% endif %}
                                data-media-id="{{ item.mediaServerId }}"
                                data-collection-id="{{ collection.id }}"
                                {% if not capabilities.keep_indefinitely %}data-direct-temporary="true"{% endif %}
                                {% if capabilities.keep_indefinitely %}
                                aria-haspopup="dialog"
                                aria-controls="keep-duration-dialog"
                                {% endif %}
                            >
                                Keep
                            </button>
                            {% endif %}
                        </div>
                    </article>
                    {% endfor %}
                </div>
                {% endif %}
            </section>
            {% endfor %}
        </div>
    </main>

    {% if capabilities.keep_indefinitely %}
    <dialog id="keep-duration-dialog" class="welcome-dialog keep-duration-dialog"
            aria-labelledby="keep-duration-title" aria-describedby="keep-duration-description"
            data-csrf="{{ csrf_token }}">
        <button type="button" class="welcome-close" aria-label="Cancel keep">×</button>
        <div class="dialog-eyebrow">Choose protection</div>
        <h2 id="keep-duration-title" tabindex="-1">How long should Keep protect this?</h2>
        <p id="keep-duration-description" class="welcome-intro">
            A {{ keep_duration_days }}-day Keep protects this title. When it expires, the title may return to Leaving if it still meets the library’s rules.
        </p>
        <div class="keep-duration-options">
            <button type="button" class="keep-duration-option recommended" data-duration="temporary">
                <span><strong>Keep for {{ keep_duration_days }} {{ 'day' if keep_duration_days == 1 else 'days' }}</strong><small>Recommended · expires automatically</small></span>
                <span aria-hidden="true">→</span>
            </button>
            {% if capabilities.keep_indefinitely %}
            <button type="button" class="keep-duration-option" data-duration="indefinite">
                <span><strong>Keep indefinitely</strong><small>Protected until someone removes the keep</small></span>
                <span aria-hidden="true">→</span>
            </button>
            {% endif %}
        </div>
        <p class="welcome-error" role="alert" hidden>Couldn’t protect this title. Please try again.</p>
        <button type="button" class="keep-duration-cancel">Cancel</button>
    </dialog>
    {% endif %}

    <dialog id="manage-keep-dialog" class="welcome-dialog keep-duration-dialog"
            aria-labelledby="manage-keep-title" aria-describedby="manage-keep-description"
            data-csrf="{{ csrf_token }}">
        <button type="button" class="welcome-close" aria-label="Cancel keep changes">×</button>
        <div class="dialog-eyebrow">Manage keep</div>
        <h2 id="manage-keep-title" tabindex="-1">Manage this keep</h2>
        <p id="manage-keep-description" class="welcome-intro"></p>
        <div class="keep-duration-options">
            <button type="button" class="keep-duration-option" data-duration="temporary">
                <span><strong data-option-title>Extend by {{ keep_duration_days }} {{ 'day' if keep_duration_days == 1 else 'days' }}</strong><small data-option-detail></small></span>
                <span aria-hidden="true">→</span>
            </button>
            {% if capabilities.keep_indefinitely %}
            <button type="button" class="keep-duration-option" data-duration="indefinite">
                <span><strong>Keep indefinitely</strong><small data-option-detail>Protected until someone removes the keep</small></span>
                <span aria-hidden="true">→</span>
            </button>
            {% endif %}
        </div>
        <p class="welcome-error" role="alert" hidden>Couldn’t update this keep. Please try again.</p>
        <button type="button" class="keep-duration-cancel">Cancel</button>
    </dialog>

    {% include 'shared_whats_new.html' %}

    <button id="back-to-top" class="back-to-top" type="button" aria-label="Back to top" title="Back to top" disabled>
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m6 11 6-6 6 6M12 5v14" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
    </button>
    <div id="toast" class="toast" role="status" aria-live="polite" aria-atomic="true">
        <span class="toast-check">✓</span>
        <span id="toast-message">Protected</span>
    </div>

    <script>
        let countsRequest = null;
        let countsGeneration = 0;

        const mediaSearch = document.getElementById("media-search");
        let browseSizes = null;
        const searchClear = document.getElementById("search-clear");
        const searchStatus = document.getElementById("search-status");
        const searchEmpty = document.getElementById("search-empty");
        const searchEmptyDescription = searchEmpty.querySelector("[data-browse-empty-description]");
        const browseEmpty = document.getElementById("browse-empty");
        const browseEmptyTitle = browseEmpty.querySelector("[data-browse-empty-title]");
        const browseEmptyDescription = browseEmpty.querySelector("[data-browse-empty-description]");
        const sectionNav = document.querySelector(".section-nav");
        const sectionLinks = [...document.querySelectorAll(".section-nav a")];
        const keepScopeButtons = [...document.querySelectorAll("[data-keep-scope]")];
        let keepScope = "all";

        function applyMediaSearch() {
            searchClear.hidden = mediaSearch.value.length === 0;
            const query = mediaSearch.value.trim().toLocaleLowerCase();
            const myKeeps = keepScope === "mine";
            const filtering = Boolean(query) || myKeeps;
            let totalMatches = 0;
            document.querySelectorAll(".media-view section").forEach((section) => {
                const cards = [...section.querySelectorAll(".card")];
                let sectionMatches = 0, bytes = 0;
                cards.forEach((card) => {
                    const {title, year} = card.dataset;
                    const matchesSearch = !query || `${title} ${year}`.toLocaleLowerCase().includes(query);
                    const matchesScope = !myKeeps || card.dataset.keptByViewer === "true";
                    const matches = matchesSearch && matchesScope;
                    if (card.hidden === matches) card.hidden = !matches;
                    if (matches) {
                        sectionMatches += 1;
                        if (browseSizes) bytes += browseSizes[card.dataset.plexId] ?? NaN;
                    }
                });
                section.hidden = sectionMatches === 0;
                sectionLinks.forEach((link) => {
                    if (link.getAttribute("href") === `#${section.id}`) link.hidden = section.hidden;
                });
                const count = section.querySelector(".count");
                if (count) count.textContent = filtering ? sectionMatches : cards.length;
                window.KeepStorage?.heading(section, sectionMatches, browseSizes ? bytes : undefined);
                totalMatches += sectionMatches;
            });
            if (sectionNav) sectionNav.hidden = sectionLinks.filter((link) => !link.hidden).length < 2;
            const noMatches = query && totalMatches === 0;
            if (noMatches) {
                searchEmptyDescription.textContent = myKeeps
                    ? "Try a different search or switch to All Keeps."
                    : searchEmpty.dataset.description;
            }
            searchEmpty.hidden = !noMatches;
            browseEmpty.hidden = Boolean(query) || totalMatches > 0;
            browseEmptyTitle.textContent = myKeeps ? "Your favorites are waiting" : browseEmpty.dataset.title;
            browseEmptyDescription.textContent = myKeeps
                ? "You haven’t kept any titles yet. Find a favorite in Leaving and give it a Keep."
                : browseEmpty.dataset.description;
            searchStatus.textContent = filtering
                ? `${totalMatches} ${totalMatches === 1 ? "title" : "titles"}${myKeeps ? " in My Keeps" : " found"}`
                : "";
            window.KeepAlphabet?.refresh();
        }

        mediaSearch.addEventListener("input", applyMediaSearch);
        searchClear.addEventListener("click", () => {
            mediaSearch.value = "";
            applyMediaSearch();
            mediaSearch.focus({ preventScroll: true });
        });
        function selectKeepScope(scope) {
            keepScope = scope;
            keepScopeButtons.forEach((option) => {
                option.setAttribute("aria-pressed", String(option.dataset.keepScope === scope));
            });
        }
        window.addEventListener("pageshow", (event) => {
            // Back/forward cache restores the old DOM and the in-memory filter.
            if (event.persisted && keepScope === "mine") selectKeepScope("all");
            applyMediaSearch();
        });
        keepScopeButtons.forEach((button) => {
            button.addEventListener("click", () => {
                selectKeepScope(button.dataset.keepScope);
                applyMediaSearch();
            });
        });

        async function refreshCounts(force = false) {
            if (document.hidden && !force) return;
            if (countsRequest && !force) return;
            if (countsRequest) countsRequest.abort();
            const controller = new AbortController();
            countsRequest = controller;
            const generation = ++countsGeneration;
            const timeout = setTimeout(() => controller.abort(), 20000);
            try {
                const response = await fetch("/api/counts", {
                    cache: "no-store",
                    signal: controller.signal
                });
                if (!response.ok || response.redirected) return;
                const counts = await response.json();
                if (generation !== countsGeneration) return;
                if (Number.isInteger(counts.leaving) && Number.isInteger(counts.kept)) {
                    for (const key of ["leaving", "kept"]) {
                        const total = document.getElementById(key + "-total");
                        const value = String(counts[key]);
                        if (!total || total.textContent === value) continue;
                        total.textContent = value;
                        if (window.matchMedia?.("(prefers-reduced-motion: no-preference)").matches) {
                            total.animate?.([{opacity: .55}, {opacity: 1}], {duration: 180});
                        }
                    }
                }
            } catch (error) {
                // Keep the last known totals during a temporary network failure.
            } finally {
                clearTimeout(timeout);
                if (countsRequest === controller) countsRequest = null;
            }
        }

        window.addEventListener("pageshow", async () => {
            if (!document.querySelector(".media-view .card")) return;
            try {
                const response = await fetch("/api/browse/storage/{{ 'kept' if is_kept_view else 'leaving' }}",
                    {cache:"no-store"});
                if (!response.ok || response.redirected) throw new Error();
                browseSizes = (await response.json()).sizes || {};
            } catch {
                browseSizes = {};
            }
            applyMediaSearch();
        });

        setInterval(refreshCounts, 30000);
        document.addEventListener("visibilitychange", () => {
            if (!document.hidden) refreshCounts(true);
        });
        window.addEventListener("focus", () => refreshCounts());
        window.addEventListener("pageshow", (event) => {
            if (event.persisted) refreshCounts();
        });

        document.querySelectorAll(".remove-kept-button").forEach((button) => {
            let confirmTimer;

            button.addEventListener("click", async () => {
                const card = button.closest(".card");
                const section = button.closest("section");
                const title = card.querySelector(".title").textContent.trim();

                if (button.dataset.confirming !== "true") {
                    button.dataset.confirming = "true";
                    button.textContent = "Remove for sure?";

                    clearTimeout(confirmTimer);
                    confirmTimer = setTimeout(() => {
                        button.dataset.confirming = "false";
                        button.textContent = "Remove from Kept";
                    }, 4000);

                    return;
                }

                clearTimeout(confirmTimer);

                const restoreFocus = document.activeElement === button;
                button.disabled = true;
                button.textContent = "Removing…";
                window.KeepLoading?.busy(button, true);

                try {
                    const response = await fetch("/api/remove-kept", {
                        method: "POST",
                        headers: {
                            "Content-Type": "application/json",
                            "X-CSRF-Token": "{{ csrf_token }}"
                        },
                        body: JSON.stringify({
                            exclusionId: Number(button.dataset.exclusionId),
                            {% if jellyfin %}mediaId: button.dataset.mediaId,{% endif %}
                            collectionId: Number(button.dataset.collectionId)
                        })
                    });

                    if (!response.ok) {
                        throw new Error("Remove request failed");
                    }

                    refreshCounts(true);
                    window.KeepLoading?.busy(button, false);
                    showToast(`${title} removed from Kept`);

                    await (window.KeepUI?.finishMediaAction || ((card, button, updateLayout) => {
                        card.remove(); updateLayout();
                    }))(card, button, () => {

                        const count = section.querySelector(".count");
                        const remaining = section.querySelectorAll(".card").length;

                        count.textContent = remaining;

                        applyMediaSearch();
                    }, "Removed ✓", restoreFocus);

                } catch (error) {
                    button.dataset.confirming = "false";
                    button.disabled = false;
                    button.textContent = "Remove from Kept";
                    window.KeepLoading?.busy(button, false);
                    showToast("Could not remove this item from Kept. Please try again.", true);
                }
            });
        });

    </script>
</body>
</html>
        """
    )


def owner_denied():
    return render_auth_page(
        title="Owner access only",
        message="This page is available only to the Keep owner.",
        button_label="Back to Keep",
        button_url=url_for("home"),
        footnote="Your account is signed in, but it cannot manage Keep settings."
        if getattr(g, 'jellyfin_setup', False) else "Your Plex account is signed in, but it cannot manage Keep settings.",
    ), 403


def require_owner():
    return None if is_owner() else owner_denied()


def redirect_to_settings_with_notice(notice_key):
    session["settings_notice"] = notice_key
    if notice_key in ("recipient", "subscriptions"):
        return redirect('/settings/notifications')
    section = "users"
    return redirect(url_for(f"settings_{section}"))


def redirect_to_settings_with_error(message, email_address=""):
    session["settings_error"] = message
    session["settings_error_email"] = email_address
    return redirect('/settings/notifications')


def require_form_csrf():
    expected = session.get("csrf_token")
    supplied = request.form.get("csrf_token", "")
    if not expected or not supplied or not secrets.compare_digest(expected, supplied):
        return "Invalid request token", 403
    return None


def current_profile():
    user = current_user()
    with closing(attribution_db()) as db:
        return db.execute("SELECT * FROM user_profiles WHERE plex_id = ?",
                          (str(user.get("id") or ""),)).fetchone()


def current_account_session():
    if getattr(g, 'jellyfin_setup', False):
        return bool(current_user() and jellyfin_viewer_current(g.jellyfin_connection, g.jellyfin_account))
    profile = current_profile()
    user = current_user()
    return bool(profile and profile['status'] == 'active'
                and profile['session_version'] == user.get('session_version')
                and plex_account_access_active(profile))


# Change this only for a meaningful user-facing announcement, not every app version.
ANNOUNCEMENT_VERSION = "jellyfin-and-keep-address"


def announcement_seen(user_id):
    with closing(attribution_db()) as db:
        row = db.execute("""SELECT version FROM user_feature_acknowledgements
            WHERE user_id = ? AND feature_key = 'whats-new'""", (str(user_id),)).fetchone()
    return bool(row and row['version'] == ANNOUNCEMENT_VERSION)


@app.get('/help')
def help_faq():
    response = app.make_response(render_template('help_faq.html',
        email_configured=email_delivery_configured(), library_available=management_configured(),
        seerr_configured=connection_settings.configured('seerr', connection_value)))
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@app.get('/api/leaving-criteria')
def leaving_criteria():
    jellyfin = getattr(g, 'jellyfin_setup', False)
    try:
        groups = leaving_forecast.read_rules(connection_value, get_collections(), jellyfin=jellyfin)
        if jellyfin:
            rows = verified_collections(connection_value('MAINTAINERR_URL'), g.jellyfin_verified)
    except (ValueError, requests.RequestException):
        return jsonify(error='Current Leaving criteria are temporarily unavailable.'), 503
    if jellyfin:
        # Only describe rules for the exact collection and library the viewer can see.
        groups = {cid: group for cid, group in groups.items()
                  if group['sections'] and (row := rows.get(str(cid)))
                  and row['library'] == group['library_id'] and row['library'] in g.jellyfin_account['effective']
                  and row['type'] == ('movie' if group['kind'] == 'movie' else 'show')}
    else:
        access = title_access()
        groups = {cid: group for cid, group in groups.items() if group['sections']
                  and (access.owner or group.get('library_id') in access.sections)}
    if not groups:
        return jsonify(error='Current Leaving criteria are temporarily unavailable.'), 503
    thresholds = {} if jellyfin else leaving_forecast.thresholds_for(groups, connection_value)
    result = [{'name': (rows[str(cid)]['title'].removesuffix(' Leaving Jellyfin Soon') if jellyfin
                        else group['name'].removesuffix(' Leaving Plex Soon')),
               'kind': group['kind'],
               'paths': leaving_forecast.criteria(group),
               'watched_percent': thresholds.get(group['kind']) if leaving_forecast.needs_tautulli(group) else None}
              for cid, group in sorted(groups.items())]
    response = jsonify(result)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def leaving_membership():
    """Positive, display-only collection matches keyed by stable provider ID."""
    if not connection_value('MAINTAINERR_URL'):
        return {}
    matches = {}
    schedules = {}
    if has_request_context() and getattr(g, 'jellyfin_setup', False):
        try:
            leaving, kept, schedules = jellyfin_lists(providers=True)
        except JellyfinVerificationError as exc:
            raise ValueError('Could not verify Jellyfin membership.') from exc
    else:
        leaving, kept = browse_lists()
    if has_request_context() and request.endpoint == 'library_management':
        # These lists have already been filtered for this viewer.
        request.environ['keep.browse_counts'] = dict(total_items=sum(map(len, leaving.values())),
                                                    total_kept=sum(map(len, kept.values())))
    for cid in get_collections():
        for state, group in (('leaving', leaving), ('kept', kept)):
            for row in group[cid]:
                if not isinstance(row, dict):
                    continue
                data = row.get('mediaData') or {}
                providers = (data.get('providerIds') or {}) if isinstance(data, dict) else {}
                media_type = data.get('type') if isinstance(data, dict) else None
                fields = (('movie', 'tmdbId'),) if media_type == 'movie' else (('tv', 'tvdbId'),) if media_type == 'show' else ()
                for kind, field in fields:
                    provider = 'tmdb' if kind == 'movie' else 'tvdb'
                    provider_ids = (providers.get(provider) or []) if isinstance(providers, dict) else []
                    identifier = row.get(field) or (data.get(field) if isinstance(data, dict) else None) or (provider_ids[0] if isinstance(provider_ids, list) and provider_ids else None)
                    if identifier:
                        key = (kind, str(identifier))
                        if key in matches and (matches[key] is None or matches[key]['collection_id'] != cid):
                            matches[key] = None  # Ambiguous across selected libraries.
                        elif key not in matches:
                            matches[key] = {'state': state, 'collection_id': cid, 'row': row}
                            if cid in schedules:
                                matches[key]['days'] = schedules[cid]
    return matches


def apply_leaving_estimate(result, settings, rule, plex_id, kind, threshold, arr_data, snapshot=None):
    fields = leaving_forecast.fields(rule)
    values = {'arr_added': arr_data.get('added') if arr_data else None}
    if leaving_forecast.needs_tautulli(rule):
        override = rule['watch_override']
        if threshold is None or (override is not None and
                                 (isinstance(override, bool) or float(override) != threshold)):
            raise leaving_forecast.ForecastUnavailable('Tautulli threshold unavailable or different')
        last_viewed = 'last_viewed' in fields
        history = leaving_forecast.watched_history(settings, plex_id, kind, threshold,
                                                   last_viewed=last_viewed, override=override)
        played, viewer, percent = leaving_forecast.latest_watch(history, require_stop=last_viewed)
        result.update(played=played, viewer=viewer)
        # A credits marker can count a play below the configured percentage.
        if played and (percent is None or not threshold <= percent <= 100):
            result['threshold'] = None
        values['views'] = len({str(row.get('rating_key')) for row in history}) if kind == 'tv' else len(history)
        values['last_viewed'] = played
    if any(field.startswith('plex_') for field in fields):
        values.update(plex_watch_history.inputs(settings, plex_id, kind, fields, snapshot))
        result['plex_played'] = leaving_forecast.parse_date(values.get('plex_last'))
    if 'last_episode_added' in fields:
        response = requests.get(f"{settings('PLEX_SERVER_URL')}/library/metadata/{plex_id}/allLeaves",
                                headers={**plex_headers(), 'Accept': 'application/xml',
                                         'X-Plex-Token': settings('PLEX_ADMIN_TOKEN')},
                                timeout=8, allow_redirects=False)
        response.raise_for_status()
        if len(response.content) > 4 * 1024 * 1024:
            raise leaving_forecast.ForecastUnavailable('TV episode list is too large')
        values['last_episode_added'] = plex_watch_history.last_episode_added(ET.fromstring(response.content))
    result['forecast'] = leaving_forecast.estimate(rule, values)


def kept_title_status(collection_id, row, result):
    with closing(attribution_db()) as db:
        if 'binding' in row:
            saved = jellyfin_titles.saved_binding(db, collection_id, row['mediaServerId'])
            if saved and saved != row['binding']:
                result['days'] = '∞'
                return
        schedule = db.execute('''SELECT s.expires_at,
            (SELECT watch_release_since FROM general_settings WHERE id=1) AS release_since,
            u.auth_type FROM keep_schedules s
            LEFT JOIN keep_attribution a USING(collection_id, media_id)
            LEFT JOIN user_profiles u ON u.plex_id=a.user_id
            WHERE s.collection_id=? AND s.media_id=?''',
            (str(collection_id), str(row.get('mediaServerId')))).fetchone()
    if schedule and schedule['expires_at']:
        expiry = leaving_forecast.parse_date(schedule['expires_at'])
        if expiry:
            result['expires_at'] = expiry
            result['watch_release'] = bool(schedule['release_since']) and schedule['auth_type'] in ('plex', 'jellyfin')
            result['days'] = max(0, math.ceil((expiry - datetime.now(timezone.utc)).total_seconds() / 86400))
    else:
        result['days'] = '∞'


def title_forecast(details, source, item_id, collection_id=None, arr_data=None, membership_row=None):
    """All optional display data is recomputed for the authorized title request."""
    import leaving_forecast as forecast
    result = {'state': None, 'days': None, 'played': None, 'viewer': None,
              'forecast': None, 'reason': '', 'threshold': None, 'rule': None,
              'connected': bool(connection_value('TAUTULLI_URL') and connection_value('TAUTULLI_API_KEY'))}
    kind, external_id = details['kind'], details['external_id']
    if kind not in ('movie', 'tv'):
        return result
    try:
        matched = ({'state': source, 'collection_id': collection_id, 'row': membership_row}
                   if membership_row is not None and source in ('leaving', 'kept') else
                   leaving_membership().get((kind, str(external_id))) if external_id else None)
        if source in ('leaving', 'kept') and matched and (matched['state'] != source or matched['collection_id'] != collection_id):
            matched = None
        if matched:
            result['state'] = matched['state']
            if collection_id is None:
                collection_id = matched['collection_id']
            row = matched['row']
            if matched['state'] == 'leaving':
                if row.get('addDate'):
                    result['days'] = calculate_days_left(row['addDate'], get_collection_delete_after_days(collection_id))
            else:
                kept_title_status(collection_id, row, result)
        elif source in ('leaving', 'kept'):
            result['state'] = source
    except (ValueError, requests.RequestException):
        if source in ('leaving', 'kept'):
            result['state'] = source

    try:
        rules = forecast.read_rules(connection_value, get_collections())
        plex_match = None
        if collection_id is None and arr_data is not None:
            plex_match = forecast.find_plex_media(connection_value, rules, kind, external_id,
                                                  tmdb_id=arr_data.get('tmdbId') if kind == 'tv' else None)
            if plex_match:
                collection_id = plex_match[0]
        if collection_id is None:
            result['reason'] = "We couldn't match this title to a selected Plex library, so a Leaving estimate isn't available."
            return result
        rule = rules[collection_id]
        if not rule['sections'] or rule['kind'] != kind:
            result['reason'] = "This collection’s Maintainerr rules don’t support a Leaving estimate."
            return result
        threshold = None
        if forecast.needs_tautulli(rule):
            if not result['connected']:
                result['reason'] = "This collection uses Tautulli watch history. Tautulli isn’t connected."
                return result
            threshold = forecast.tautulli_thresholds(connection_value)[kind]
        result['threshold'] = threshold
        result['rule'] = rule['name']
        plex_id = (item_id if source in ('leaving', 'kept') else
                   (matched or {}).get('row', {}).get('mediaServerId') or
                   (plex_match[1] if plex_match else None))
        if not plex_id:
            result['reason'] = "We couldn't match this title in Plex, so a Leaving estimate isn't available."
            return result
        service = 'radarr' if kind == 'movie' else 'sonarr'
        if arr_data is None and 'arr_added' in forecast.fields(rule):
            candidates = [row for row in media_services.list_media(service, connection_value)
                          if str(row.get('tmdbId' if kind == 'movie' else 'tvdbId') or '') == str(external_id)]
            arr_data = candidates[0] if len(candidates) == 1 else None
        apply_leaving_estimate(result, connection_value, rule, plex_id, kind, threshold, arr_data)
        if result['forecast']:
            result['forecast']['time_label'] = forecast.countdown_label(result['forecast']['days'])
        if result['forecast'] is None and result['state'] not in ('leaving', 'kept'):
            result['reason'] = "The current Leaving rules don't give an estimate for this title."
    except (ValueError, TypeError, OverflowError, OSError, ET.ParseError):
        result['reason'] = "A Leaving estimate isn't available right now because we couldn't confirm the rules or watch history."
    return result


def title_request_history():
    """Reuse the requester's visibility snapshot for attribution within this GET only."""
    if 'title_history' not in g:
        store = seerr_store()
        snapshot = store.read(connection_value)
        identities = store.identities(connection_value, snapshot, seerr_profiles()) if snapshot['requests'] else {}
        g.title_history = snapshot, identities
    return g.title_history


@app.get('/api/title-details/<source>/<int:item_id>')
def get_title_details(source, item_id):
    import title_details
    view = request.args.get('view', '')
    if item_id < 1:
        return 'Not found', 404
    collection_id = None
    arr_data = None
    membership_row = None
    try:
        if source in media_services.SERVICES:
            if not user_capabilities()['delete_media']:
                return 'Not found', 404
            granted = granted_library_keys()
            libraries = [library for library in media_libraries()
                         if library['library_key'] in granted and library['service'] == source]
            if not libraries:
                return 'Not found', 404
            data = media_services.get_media(source, item_id, connection_value)
            if not media_item_library(data, libraries) or not media_has_files(source, data):
                return 'Not found', 404
            if not library_item_visible(source, data):
                return 'Not found', 404
            arr_data = data
            data = {**data, 'type': 'movie' if source == 'radarr' else 'show'}
        elif source in ('leaving', 'kept'):
            collection_id = request.args.get('collection', '')
            collection_id = next((cid for cid in get_collections() if str(cid) == collection_id), None)
            if collection_id is None or not title_access(only_id=item_id).allows(item_id):
                return 'Not found', 404
            loader = get_collection_exclusions if source == 'kept' else get_collection_media
            item = next((row for row in loader(collection_id).get('items', [])
                         if str(row.get('mediaServerId')) == str(item_id)), None)
            if not item:
                return 'Not found', 404
            membership_row = item
            data = item.get('mediaData') or {}
            def load_metadata():
                metadata = requests.get(f"{connection_value('MAINTAINERR_URL')}/api/media-server/meta/{item_id}", timeout=10, allow_redirects=False)
                metadata.raise_for_status()
                payload = metadata.json()
                if not isinstance(payload, dict):
                    raise ValueError('Invalid metadata')
                return {**data, **payload}
            # The membership check above is deliberately outside this display-only cache.
            details = title_details.cached_metadata(
                (str(KEEP_DB_PATH), artwork_cache.namespace('maintainerr', connection_value),
                 session['plex_user']['id'], item_id), load_metadata)
        else:
            return 'Not found', 404
        if source in media_services.SERVICES:
            # Fresh library inventory is required for access checks; reuse that response.
            details = title_details.normalize(data)
    except (ValueError, requests.RequestException):
        return 'Title details are temporarily unavailable. Please try again.', 503
    if view == 'status':
        # This follow-up repeats the live access checks above, but never reloads
        # requester identities or history just to display optional watch data.
        keep_status, status = title_details_status(details, source, item_id, collection_id,
                                                  arr_data, membership_row)
        response = app.make_response(render_template('title_details_status.html', details=details,
                                                     keep_status=keep_status, title_status=status))
        response.headers['Cache-Control'] = 'private, no-store'
        return response
    if view == 'core':
        # Basic details do not wait for cross-library Keep checks, rule queries,
        # playback history, Arr inventory, or Plex episode lookups.
        keep_status = 'Keep status unavailable'
        status = {'state': source if source in ('leaving', 'kept') else None, 'days': None}
    else:
        keep_status, status = title_details_status(details, source, item_id, collection_id,
                                                  arr_data, membership_row)
    return render_title_details(details, source, item_id, collection_id, view, status, keep_status)


def render_title_details(details, source, item_id, collection_id, view, status, keep_status='', *,
                         endpoint='get_title_details'):
    import title_details
    show_requests = connection_settings.configured('seerr', connection_value)
    snapshot, identities = title_request_history() if show_requests else (None, {})
    history = seerr.attribution(snapshot, identities, details['kind'], details['external_id']) if show_requests else None
    if details['kind'] == 'tv':
        details['seasons'] = title_details.season_rows(details, snapshot, identities, seerr.attribution)
    response = app.make_response(render_template('title_details.html', show_requests=show_requests, details=details, history=history,
                                                keep_status=keep_status, title_status=status,
                                                status_pending=view == 'core',
                                                status_url=url_for(endpoint, source=source,
                                                                   item_id=item_id, collection=collection_id,
                                                                   view='status')))
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def jellyfin_manager_status():
    result = dict(state=None, days=None)
    label = 'Keep status unavailable'
    try:
        catalog = jellyfin_catalog()
        folder, key = g.jellyfin_target
        with closing(attribution_db()) as db:
            protected = catalog.protected(db, key)
        label = 'Kept' if protected else 'Not kept'
        candidates = catalog.matching_collections(folder)
        if len(candidates) == 1:
            cid = candidates[0]
            leaving, kept = catalog.rows(cid, target=key)
            if kept:
                result['state'] = 'kept'
                kept_title_status(cid, kept[0], result)
            elif protected:
                return label, result
            elif leaving:
                result.update(state='leaving', days=calculate_days_left(
                    leaving[0].get('addDate'), catalog.collections[cid]['days']))
            catalog.status(cid, key, result)
    except (JellyfinVerificationError, ValueError, TypeError, KeyError, requests.RequestException, OSError):
        pass
    return label, result


def title_details_status(details, source, item_id, collection_id=None, arr_data=None, membership_row=None):
    """Optional live context, separate from the dialog's opening response."""
    if has_request_context() and getattr(g, 'jellyfin_setup', False) and source in media_services.SERVICES:
        return jellyfin_manager_status()
    keep_status = 'Kept' if source == 'kept' else 'Keep status unavailable'
    if source not in media_services.SERVICES:
        # Leaving and Kept already have an authorized membership row.
        return keep_status, title_forecast(details, source, item_id, collection_id, arr_data, membership_row)

    # The Library's protection scan is independent of the watch history and
    # forecast. Only pass the settings snapshot to its worker, never Flask g.
    settings = _settings_snapshot.get()

    def protection():
        token = _settings_snapshot.set(settings)
        try:
            target = {'title': details['title'], 'year': details['year'],
                      ('tvdbId' if source == 'sonarr' else 'tmdbId'): details['external_id']}
            return 'Kept' if media_matches_active_keep(source, target, budget=3) else 'Not kept'
        except (ValueError, requests.RequestException):
            return 'Keep status unavailable'
        finally:
            _settings_snapshot.reset(token)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='title-protection') as pool:
        check = pool.submit(protection)
        status = title_forecast(details, source, item_id, collection_id, arr_data, membership_row)
        return check.result(), status


def media_item_library(item, libraries):
    root = str(item.get("rootFolderPath") or "").rstrip("/\\")
    path = str(item.get("path") or "").rstrip("/\\")
    matches = []
    for library in libraries:
        library_path = str(library["path"]).rstrip("/\\")
        if root == library_path or path == library_path or path.startswith(library_path + "/") \
                or path.startswith(library_path + "\\"):
            matches.append((len(library_path), library))
    return max(matches, default=(0, None), key=lambda match: match[0])[1]


def human_size(value):
    try:
        size = max(0, int(value or 0))
    except (TypeError, ValueError):
        size = 0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            decimals = 0 if unit in ("B", "KB") else 2 if unit == "TB" else 1
            return f"{size:.{decimals}f} {unit}"
        size /= 1024


def media_has_files(service, item):
    stats = item.get("statistics") or {}
    if service == "radarr":
        return bool(item.get("hasFile") or stats.get("movieFileCount"))
    return bool(stats.get("episodeFileCount") or stats.get("sizeOnDisk"))


def maintainerr_provider_id(service, row):
    data = row.get('mediaData') or {}
    field = 'tmdbId' if service == 'radarr' else 'tvdbId'
    value = row.get(field) or data.get(field)
    if value:
        return str(value)
    providers = data.get('providerIds') or {}
    values = providers.get('tmdb' if service == 'radarr' else 'tvdb') if isinstance(providers, dict) else None
    return str(values[0]) if isinstance(values, list) and values else ''


def remove_deleted_from_leaving(service, item):
    if has_request_context() and getattr(g, 'jellyfin_setup', False):
        if not g.get('jellyfin_target'):
            raise ValueError('Unverified Jellyfin title')
        return jellyfin_catalog().remove_deleted(*g.jellyfin_target)
    identifier = str(item.get('tmdbId' if service == 'radarr' else 'tvdbId') or '')
    if not identifier:
        raise ValueError('Missing title identity for Leaving cleanup')
    deadline = time.monotonic() + 20
    # Check every page and each matching collection membership.
    for collection_id in get_collections():
        rows = list(deletion_keep_inventory(collection_id, deadline, kind='media'))
        removed = set()
        for row in rows:
            media_type = (row.get('mediaData') or {}).get('type')
            if media_type != ('movie' if service == 'radarr' else 'show'):
                continue
            if maintainerr_provider_id(service, row) != identifier:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError('Leaving cleanup timed out')
            response = requests.delete(
                f"{connection_value('MAINTAINERR_URL')}/api/collections/media",
                params={'mediaId': str(row['mediaServerId']), 'collectionId': collection_id},
                timeout=min(10, remaining), allow_redirects=False)
            response.raise_for_status()
            if not 200 <= response.status_code < 300:
                raise ValueError('Leaving cleanup was not confirmed')
            try:
                result = response.json()
            except ValueError:
                result = None
            if isinstance(result, dict) and result.get('code') == 0:
                raise ValueError('Leaving cleanup was rejected')
            removed.add(str(row['mediaServerId']))
        if removed and any(str(row['mediaServerId']) in removed for row in
                deletion_keep_inventory(collection_id, deadline, kind='media')):
            raise ValueError('Deleted title remains in Leaving')


def media_matches_active_keep(service, item, *, budget=20):
    if has_request_context() and getattr(g, 'jellyfin_setup', False):
        if not g.get('jellyfin_target'):
            raise ValueError('Unverified Jellyfin title')
        catalog = jellyfin_catalog()
        with closing(attribution_db()) as db:
            return catalog.protected(db, g.jellyfin_target[1])
    title = str(item.get("title") or "").casefold()
    year = item.get("year")
    external_field = "tmdbId" if service == "radarr" else "tvdbId"
    external_id = str(item.get(external_field) or "")

    deadline = time.monotonic() + budget
    # Selection controls browsing, not the protection promised by saved Keeps.
    # Include legacy attribution-only rows as well as current schedules.
    collection_ids = set(get_collections())
    with closing(attribution_db()) as db:
        for row in db.execute("""SELECT collection_id FROM keep_schedules
                UNION SELECT collection_id FROM keep_attribution"""):
            collection_id = str(row["collection_id"])
            if not collection_id.isdecimal():
                raise ValueError('Invalid saved Keep collection')
            collection_ids.add(int(collection_id))
    for collection_id in sorted(collection_ids):
        for kept in deletion_keep_inventory(collection_id, deadline):
            data = kept.get("mediaData") or {}
            if external_id and maintainerr_provider_id(service, kept) == external_id:
                return True
            if title and str(data.get("title") or "").casefold() == title:
                kept_year = data.get("year")
                if not year or not kept_year or str(year) == str(kept_year):
                    return True
    return False


def deletion_keep_inventory(collection_id, deadline, *, kind='exclusions'):
    """Read all Keep or Leaving rows, rejecting incomplete inventories."""
    seen = set()
    for page in range(1, 101):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('Keep verification timed out')
        response = requests.get(
            f"{connection_value('MAINTAINERR_URL')}/api/collections/{kind}/{collection_id}/content/{page}",
            params={'size': 100}, timeout=min(5, remaining), allow_redirects=False)
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError('Keep verification failed')
        payload = response.json()
        rows = payload.get('items') if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ValueError('Incomplete Keep verification')
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('mediaData'), dict):
                raise ValueError('Incomplete Keep metadata')
            key = row.get('mediaServerId')
            if not isinstance(key, (str, int)) or not str(key) or str(key) in seen:
                raise ValueError('Unstable Keep inventory')
            seen.add(str(key))
            yield row
        if len(rows) < 100:
            return
    raise ValueError('Keep verification exceeds pagination limit')


def library_deletion_access(service, item, snapshot=None, identities=None, *, capabilities=None):
    """UI hint only; deletion separately revalidates live history and access."""
    capabilities = capabilities if capabilities is not None else user_capabilities()
    if not capabilities['delete_media']:
        return False, 'Library permission required.'
    if capabilities['delete_any']:
        return True, 'You can delete titles in this library. Kept titles must be unprotected first.'
    if service == 'sonarr':
        allowed = any(seerr.season_deletion_access(snapshot or {}, identities or {}, item.get('tvdbId'), n,
                       current_user().get('id'))[0]
                      for n in media_services.downloaded_seasons(item))
        return allowed, ''
    return seerr.movie_deletion_access(snapshot or {}, identities or {}, item.get('tmdbId'),
                                       current_user().get('id'))


def within_library_visibility(service, library, item, *, fresh=False, only_id=None):
    if getattr(g, 'jellyfin_setup', False):
        access = jellyfin_manager_access(fresh=fresh)
        try:
            key = access.confirm(service, library['library_key'], item) if access else None
            if not key or not current_account_session():
                return False
            if fresh and not jellyfin_management_current():
                return False
            target = (access.roots[library['library_key']][1], key)
            if 'jellyfin_target' in g and g.jellyfin_target != target:
                return False
            g.jellyfin_target = target
            return True
        except JellyfinVerificationError:
            return False
    # Local management is already bounded by explicit Keep library grants.
    if getattr(g, 'keep_account_type', None) == 'local':
        return True
    return title_access(fresh=fresh, only_id=only_id).allows_item(service, library['library_key'], item)


def library_item_visible(service, item, *, only_id=None, capabilities=None):
    """Enforce the same requester filter on direct details/artwork requests."""
    resolved = media_item_library(item, [row for row in media_libraries() if row['service'] == service])
    capabilities = capabilities if capabilities is not None else user_capabilities()
    if not resolved or resolved['library_key'] not in granted_library_keys(capabilities=capabilities):
        return False
    if not within_library_visibility(service, resolved, item, only_id=only_id):
        return False
    if capabilities['delete_any']:
        return True
    snapshot, identities = title_request_history()
    return library_deletion_access(service, item, snapshot, identities, capabilities=capabilities)[0]


def library_bytes(service, item):
    stats = item.get('statistics') or {}
    sizes = [stats.get('sizeOnDisk')]
    if service == 'radarr':
        movie_file = item.get('movieFile')
        if isinstance(movie_file, dict):
            sizes.insert(0, movie_file.get('size'))
        sizes.append(item.get('sizeOnDisk'))
    return next((n for n in sizes if type(n) is int and n >= 0), None)


_owner_inventory = artwork_cache.OwnerInventory()


@app.get('/api/library/prepare')
def prepare_library():
    # Only the signed-in owner can request preparation. Never return a library
    # list to the landing page, or initiate a scan from a cross-site link.
    if request.headers.get('X-Keep-Prepare') != 'library' or not is_owner():
        return '', 404
    build_library_sections(prepare=True)
    return '', 204, {'Cache-Control': 'private, no-store'}


def build_library_sections(*, forecast_inputs=None, filter_items=None, prepare=False):
    render_cards = forecast_inputs is None and filter_items is None
    # Jellyfin always checks current manager metadata before serving artwork.
    # Its poster cache needs the image only, never a saved inventory.
    cache = library_artwork_cache() if render_cards and not getattr(g, 'jellyfin_setup', False) else None
    capabilities = user_capabilities()
    if prepare and not capabilities.get('owner'):
        return []
    allowed = granted_library_keys(capabilities=capabilities)
    all_libraries = media_libraries()
    libraries = [library for library in all_libraries if library["library_key"] in allowed]
    by_service = {}
    for library in libraries:
        by_service.setdefault(library["service"], []).append(library)

    # Fetch only granted services. Workers share the connection snapshot,
    # never the Flask session, request cache or database connections.
    settings = _settings_snapshot.get()
    # Only owner card rendering may reuse display fields. Re-evaluate grants,
    # Keep membership and request history on each visit. Explicit reloads,
    # filters, forecasts and restricted accounts still read the source.
    scopes = {}
    refresh = False
    if render_cards and capabilities.get('owner') and has_request_context():
        refresh = not prepare and (request.cache_control.no_cache or request.cache_control.max_age == 0)
        for service, roots in by_service.items():
            if connection_settings.configured(service, connection_value):
                scopes[service] = (str(KEEP_DB_PATH), current_user()['id'],
                                   artwork_cache.namespace(service, connection_value),
                                   tuple((row['library_key'], row['path']) for row in roots))

    def read_service(service):
        if prepare:
            with media_services.request_budget(3):
                rows = media_services.list_media(service, connection_value)
        else:
            rows = media_services.list_media(service, connection_value)
        if cache is not None:
            cache.remember_inventory(artwork_cache.namespace(service, connection_value), rows)
        return rows

    def load_inventory(service):
        token = _settings_snapshot.set(settings)
        try:
            if service in scopes:
                return _owner_inventory.read(service, scopes[service], lambda: read_service(service),
                                             refresh=refresh)
            return read_service(service)
        finally:
            _settings_snapshot.reset(token)

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix='library-inventory') as pool:
        inventories = {service: pool.submit(load_inventory, service)
                       for service in (scopes if prepare else by_service)}
        if prepare:
            for future in inventories.values():
                try:
                    future.result()
                except (ValueError, requests.RequestException, sqlite3.Error):
                    # Optional preparation failures are never cached.
                    continue
            return []
        # Verify Plex access once per inventory while the services load.
        # Local accounts are scoped by their mapped roots in granted_library_keys.
        access = None
        if by_service and getattr(g, 'jellyfin_setup', False):
            access = jellyfin_manager_access()
            if not access:
                return []
        elif by_service and not capabilities.get('owner') and getattr(g, 'keep_account_type', None) != 'local':
            access = title_access()
        status_unavailable = False
        try:
            membership = leaving_membership() if filter_items is None else {}
        except (ValueError, requests.RequestException):
            membership = {}
            status_unavailable = True
            if forecast_inputs is not None:
                raise
        if render_cards and by_service and getattr(g, 'jellyfin_setup', False):
            # Reuse the two inventory workers. A slow manager need not delay
            # checking another manager's folders. Hints never grant access.
            sources = {future: service for service, future in inventories.items()}
            for future in as_completed(sources):
                if future.exception() is not None:
                    continue  # Report the service failure below.
                roots = {item.get('rootFolderPath') for item in future.result()
                         if isinstance(item, dict) and isinstance(item.get('rootFolderPath'), str)}
                access.prepare_folders(pool, (row['library_key'] for row in by_service[sources[future]]
                                              if row['path'] in roots))

    retention = {}
    if render_cards:
        with closing(attribution_db()) as db:
            schedules = {(row['collection_id'], row['media_id']): row['expires_at']
                         for row in db.execute('SELECT collection_id, media_id, expires_at FROM keep_schedules')}
    unrestricted = capabilities['delete_any']
    sections = []
    snapshot, identities = None, None
    requested = None
    if not unrestricted or (render_cards and
                            current_user().get('id') is not None and
                            connection_value('SEERR_URL') and connection_value('SEERR_API_KEY')):
        store = seerr_store()
        snapshot = store.read(connection_value)
        identities = store.identities(connection_value, snapshot, seerr_profiles())
        if unrestricted:
            requested = seerr.requested_titles(snapshot, identities, current_user().get('id'))
    for service, service_libraries in by_service.items():
        try:
            inventory = inventories[service].result()
            error = ""
        except (ValueError, requests.RequestException):
            inventory, error = [], f"Could not load {service.title()} right now."
        grouped = {library["library_key"]: [] for library in service_libraries}
        roots = [row for row in all_libraries if row['service'] == service]
        for item in inventory:
            if not isinstance(item, dict) or not isinstance(item.get("id"), int):
                continue
            library = media_item_library(item, roots)
            if not library or library['library_key'] not in grouped or not media_has_files(service, item):
                continue
            try:
                if access is not None and not access.allows_item(service, library['library_key'], item):
                    continue
            except JellyfinVerificationError:
                error = 'Could not verify Jellyfin library access.'
                break
            can_delete = library_deletion_access(service, item, snapshot, identities, capabilities=capabilities)[0]
            if not unrestricted and not can_delete:
                continue
            if filter_items is not None:
                media_key = f'{service}:{item["id"]}'
                if getattr(g, 'jellyfin_setup', False) and request.view_args.get('field') in ('personal', 'unseen'):
                    folder = access.roots[library['library_key']][1]
                    native = access.item_key(service, library['library_key'], item)
                    filter_items.setdefault(folder, {})[native] = media_key
                else:
                    filter_items[media_key] = item
                continue
            kind = 'movie' if service == 'radarr' else 'tv'
            external_id = item.get('tmdbId' if service == 'radarr' else 'tvdbId')
            if forecast_inputs is not None:
                # Visibility and membership must be current on every poll. The
                # page already has the dates for Leaving and Kept titles.
                if external_id and (kind, str(external_id)) not in membership:
                    if getattr(g, 'jellyfin_setup', False):
                        folder = access.roots[library['library_key']][1]
                        key = access.item_key(service, library['library_key'], item)
                        forecast_inputs.append((service, item['id'], folder, key))
                        continue
                    tmdb_id = item.get('tmdbId') if kind == 'tv' else None
                    forecast_inputs.append((service, item['id'], kind, str(external_id), item.get('added'),
                                            tmdb_id if type(tmdb_id) in (str, int) else None))
                continue
            stats = item.get("statistics") or {}
            match = membership.get((kind, str(external_id))) if external_id else None
            ambiguous = match is None and (kind, str(external_id)) in membership
            if match and getattr(g, 'jellyfin_setup', False) and (
                    match['row']['mediaServerId'] != access.item_key(service, library['library_key'], item)):
                match, ambiguous = None, True
            badge = None
            sort_time = None
            if match:
                cid, row = match['collection_id'], match['row']
                if match['state'] == 'leaving':
                    if cid not in retention:
                        try:
                            retention[cid] = match['days'] if 'days' in match else get_collection_delete_after_days(cid)
                        except (ValueError, requests.RequestException):
                            retention[cid] = None
                    days = calculate_days_left(row.get('addDate'), retention[cid])
                    badge = {'state': 'leaving', 'days': days}
                    if days is not None:
                        sort_time = leaving_forecast.parse_date(row['addDate']).timestamp() + retention[cid] * 86400
                else:
                    expiry = schedules.get((str(cid), str(row.get('mediaServerId'))))
                    date = leaving_forecast.parse_date(expiry) if expiry else None
                    days = max(0, math.ceil((date - datetime.now(timezone.utc)).total_seconds() / 86400)) if date else '∞'
                    badge = {'state': 'kept', 'days': days}
                    sort_time = date.timestamp() if date else None
            # A poster URL carries only a lookup hint. Recheck its section
            # and provider identity with the viewer credential on every read.
            hint = access.item_key(service, library['library_key'], item) if access is not None else None
            size = library_bytes(service, item)
            added = item.get('added')
            if not is_calendar_date(added):
                instant = ui_instant(added)
                added = instant.isoformat() if instant else ''
            grouped[library["library_key"]].append({
                "plex_id": hint,
                "id": item["id"], "title": item.get("title") or "Untitled",
                "year": item.get("year") or "", "service": service,
                "library_key": library["library_key"],
                "size": human_size(size) if size is not None else 'Size unavailable',
                "bytes": size, "added": added,
                "requested": bool(requested and external_id and (kind, external_id) in requested),
                "status_unavailable": status_unavailable or ambiguous,
                "episode_count": stats.get("episodeFileCount") if service == "sonarr" else None,
                "can_delete": can_delete,
                "badge": badge, "sort_time": sort_time,
            })
        if forecast_inputs is not None:
            continue
        for library in service_libraries:
            items = sorted(grouped[library["library_key"]],
                           key=lambda item: (item["title"].casefold(), str(item["year"])))
            access_unavailable = not unrestricted and snapshot['state'] != 'current'
            storage = (human_size(sum(row['bytes'] for row in items))
                       if all(row['bytes'] is not None for row in items) else 'Size unavailable')
            sections.append({**library, "items": items, "error": error,
                             "storage": storage, "can_filter_requests": requested is not None,
                             "access_unavailable": access_unavailable})
    if forecast_inputs is not None:
        return []

    def label(name):
        return name.replace(" Leaving Plex Soon", "").replace(" Leaving Jellyfin Soon", "").replace("TV Shows", "Shows").casefold()
    order = {label(name): index for index, name in enumerate(get_collections().values())}
    return sorted(sections, key=lambda section: (order.get(label(section["name"]), len(order)), label(section["name"])))


# Only derived dates leave the worker. Never cache viewer names or playback rows.
_forecast_lock = threading.Lock()
_forecast_jobs = {}
_forecast_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='library-sort')


def library_estimates(inputs, settings, rules, thresholds):
    forecast = leaving_forecast
    dates = {}
    deadline = time.monotonic() + 120
    for kind in sorted({row[2] for row in inputs}):
        try:
            index = forecast.plex_media_index(settings, rules, kind)
        except (ValueError, requests.RequestException):
            continue

        snapshots = {}
        for cid in {match[0] for lookup in index for match in lookup.values() if match}:
            rule = rules[cid]
            fields = forecast.fields(rule)
            if fields & {'plex_views', 'plex_watched', 'plex_episodes', 'plex_plays'} or (
                    kind == 'movie' and 'plex_last' in fields):
                try:
                    snapshots[cid] = plex_watch_history.history(
                        settings, library=rule['library_id'], deadline=min(deadline, time.monotonic() + 10))
                except (ValueError, OSError):
                    # A partial sweep is never a snapshot. Fall back to individual reads.
                    pass

        def estimate(row):
            service, item_id, _, external_id, added, tmdb_id = row
            match = forecast.match_plex_media(index, external_id, tmdb_id)
            if not match or time.monotonic() >= deadline:
                return None
            cid, plex_id = match
            rule, threshold = rules[cid], thresholds.get(kind)
            if not rule['sections']:
                return None
            try:
                result = {'played': None}
                apply_leaving_estimate(result, settings, rule, plex_id, kind, threshold, {'added': added}, snapshots.get(cid))
                if result['forecast']:
                    return row, result['forecast']['eligible_at'].timestamp()
            except (ValueError, TypeError, OverflowError, OSError, ET.ParseError):
                return None

        with ThreadPoolExecutor(max_workers=4) as workers:
            rows = (row for row in inputs if row[2] == kind)
            while batch := list(islice(rows, 16)):
                for pair in workers.map(estimate, batch):
                    if pair:
                        dates[pair[0]] = pair[1]
                if time.monotonic() >= deadline:
                    return dates
    return dates


@app.get('/api/library/forecasts')
def library_forecasts():
    capabilities = user_capabilities()
    libraries = granted_library_keys()
    if not capabilities['delete_media'] or not libraries:
        return '', 403
    jellyfin = getattr(g, 'jellyfin_setup', False)
    if jellyfin:
        config = dict(MAINTAINERR_URL=connection_value('MAINTAINERR_URL'), server=g.jellyfin_verified['server']['id'])
    else:
        config = {key: connection_value(key) for key in (
            'TAUTULLI_URL', 'TAUTULLI_API_KEY', 'MAINTAINERR_URL', 'PLEX_SERVER_URL', 'PLEX_ADMIN_TOKEN')}
    collections = get_collections()
    scope = (str(current_user()['id']), tuple(sorted(libraries)), capabilities['delete_any'],
             hashlib.sha256(repr((config, collections)).encode()).digest())

    def reply(state, dates=None):
        response = jsonify(state=state, dates=dates or {})
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    if not config['MAINTAINERR_URL'] or (not jellyfin and not (config['PLEX_SERVER_URL'] and config['PLEX_ADMIN_TOKEN'])):
        return reply('unavailable')
    with _forecast_lock:
        for key, (started, job, _) in list(_forecast_jobs.items()):
            if job.done() and time.monotonic() - started > 300:
                del _forecast_jobs[key]
        cached = _forecast_jobs.get(scope)
        if cached and not cached[1].done():
            return reply('pending')

    # Recheck current visibility before returning any cached dates, including Seerr restrictions.
    inputs = []
    try:
        build_library_sections(forecast_inputs=inputs)
        if not inputs:
            return reply('ready')
        if jellyfin:
            rules = jellyfin_catalog().forecast_groups()
            thresholds = {}
            if not rules or not current_account_session():
                return reply('unavailable')
        else:
            rules = leaving_forecast.read_rules(config.get, collections)
            thresholds = leaving_forecast.thresholds_for(rules, config.get)
    except (ValueError, JellyfinVerificationError, requests.RequestException):
        return reply('unavailable')
    # Reuse the expensive per-title history only for the same visible inventory
    # and policy. Playback changes still expire at the five-minute limit.
    fingerprint = hashlib.sha256(json.dumps(
        [sorted(inputs, key=lambda row: row[:2]), rules, thresholds], sort_keys=True).encode()).digest()
    with _forecast_lock:
        cached = _forecast_jobs.get(scope)
        if cached and not cached[1].done():
            return reply('pending')
        if not cached or cached[2] != fingerprint:
            if not cached and len(_forecast_jobs) >= 32:
                oldest = next((key for key, (_, job, _) in _forecast_jobs.items() if job.done()), None)
                if oldest is not None:
                    del _forecast_jobs[oldest]
            if sum(not job.done() for _, job, _ in _forecast_jobs.values()) >= 3:
                return reply('busy')
            if jellyfin:
                job = _forecast_pool.submit(jellyfin_titles.manager_estimates, inputs, config.get, rules)
            else:
                job = _forecast_pool.submit(library_estimates, inputs, config.get, rules, thresholds)
            _forecast_jobs[scope] = (time.monotonic(), job, fingerprint)
            return reply('pending')
        job = cached[1]
    if job.exception():
        with _forecast_lock:
            if _forecast_jobs.get(scope) == cached:
                del _forecast_jobs[scope]
        return reply('unavailable')
    dates = job.result()
    visible = {f'{row[0]}:{row[1]}': dates[row] for row in inputs if row in dates}
    return reply('ready' if len(visible) == len(inputs) else 'partial', visible)


# Cache only derived values. Rebuild the visible inventory before every response
# carrying title data, even on a warm cache or after a background lookup.
_filter_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='library-filter')
_filter_lock = threading.Lock()
_filter_jobs = {}


def personal_viewer():
    """Normal browsing checks only the authenticated profile and local configuration."""
    user = current_user()
    uid = str(user.get('id', ''))
    if getattr(g, 'jellyfin_setup', False):
        return uid if user.get('auth_type') == 'jellyfin' else None
    if (getattr(g, 'keep_account_type', None) == 'plex' and not g.get('keep_identity_review', True)
            and user.get('auth_type') != 'local'
            and re.fullmatch('[1-9][0-9]*', uid) and all(connection_value(k) for k in PLEX_FIELDS)):
        return uid


def _verified_plex_reader(config, deadline):
    from service_discovery import read_service
    base = config['PLEX_SERVER_URL'].rstrip('/')
    machine = config['PLEX_MACHINE_IDENTIFIER']
    admin = config['PLEX_ADMIN_TOKEN']
    if not base or not machine or not admin:
        raise ValueError('Missing Plex identity')

    def read(url):
        headers = {**plex_headers(), 'Accept': 'application/xml', 'X-Plex-Token': admin}
        return ET.fromstring(read_service(url, headers, deadline=deadline))

    identity = read(base + '/identity')
    if identity.tag != 'MediaContainer' or identity.get('machineIdentifier') != machine:
        raise ValueError('Plex identity changed')
    return read


def personal_filter(rows, config):
    """Never apply an administrator's view state to a shared viewer."""
    deadline = time.monotonic() + 25
    read = _verified_plex_reader(config, deadline)
    uid, admin = config['viewer'], config['PLEX_ADMIN_TOKEN']
    if uid == config['owner']:
        if (get_plex_user(admin) or {}).get('id') != uid:
            raise ValueError('Unverified Plex owner')
        token = admin
    else:
        token = plex_library_access.viewer_credential(config['PLEX_MACHINE_IDENTIFIER'], uid, read)
        if token == admin:
            raise ValueError('Unverified Plex viewer')
    viewer = {**config, 'PLEX_ADMIN_TOKEN': token}
    return plex_watch_history.personal_unwatched(viewer.get, rows, deadline)


def library_filter_values(field, rows, settings):
    deadline = time.monotonic() + 120
    if field == 'unseen':
        targets, show_ids = {}, {}
        for kind, external, tmdb in rows.values():
            if external:
                targets.setdefault(kind, set()).add(external)
                if kind == 'show' and tmdb:
                    show_ids.setdefault(tmdb, set()).add(external)
        flags = plex_watch_history.never_watched(settings, targets, deadline, show_ids=show_ids)
        return {key: flags[row[:2]] for key, row in rows.items() if row[:2] in flags}

    values, missing = {}, []
    for key, (service, item_id, label) in rows.items():
        if label is not None:
            values[key] = [label]
        else:
            missing.append((key, service, item_id))

    def resolve(task):
        key, service, item_id = task
        if time.monotonic() < deadline:
            try:
                return key, media_services.file_resolutions(service, item_id, settings)
            except (ValueError, requests.RequestException):
                pass
        return key, None

    with ThreadPoolExecutor(max_workers=3, thread_name_prefix='library-files') as pool:
        for key, bins in pool.map(resolve, missing, buffersize=6):
            if bins:
                values[key] = bins
    return values


@app.get('/api/library/filters/<field>')
def library_filter(field):
    if field not in ('unseen', 'resolution', 'personal'):
        return '', 404
    capabilities = user_capabilities()
    libraries = granted_library_keys(capabilities=capabilities)
    if not capabilities['delete_media'] or not libraries:
        return '', 403

    def reply(state, values=None):
        response = jsonify(state=state, values=values or {})
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    config = {key: connection_value(key) for key in (
        'RADARR_URL', 'RADARR_API_KEY', 'SONARR_URL', 'SONARR_API_KEY', 'PLEX_SERVER_URL', 'PLEX_ADMIN_TOKEN')}
    if getattr(g, 'jellyfin_setup', False) and field != 'resolution':
        if field == 'personal' and not personal_viewer():
            return '', 403
        targets = {}
        sections = build_library_sections(filter_items=targets)
        access = jellyfin_manager_access()
        if not access:
            return reply('unavailable')
        try:
            values = access.unwatched(targets, personal=field == 'personal')
        except JellyfinVerificationError:
            return reply('unavailable')
        if not current_account_session():
            return '', 403
        incomplete = any(s['error'] or s['access_unavailable'] for s in sections)
        incomplete |= len(values) != sum(len(items) for items in targets.values())
        return reply('partial' if incomplete else 'ready', values)
    if field == 'unseen':
        config.update({key: connection_value(key) for key in (
            'PLEX_MACHINE_IDENTIFIER', 'TAUTULLI_URL', 'TAUTULLI_API_KEY')})
    if field == 'personal':
        uid = personal_viewer()
        if not uid:
            return '', 403
        config.update(_plex_sync_connection(), viewer=uid)
    scope = (field, str(current_user()['id']), tuple(sorted(libraries)), capabilities['delete_any'],
             hashlib.sha256(repr(config).encode()).digest())
    with _filter_lock:
        for key, (started, job, _) in list(_filter_jobs.items()):
            if job.done() and time.monotonic() - started > 300:
                del _filter_jobs[key]
        current = _filter_jobs.get(scope)
        if current and not current[1].done():
            return reply('pending')
        # A failed watch lookup returns no titles. Avoid a second inventory
        # read just to report that the history service is unavailable.
        if field != 'resolution' and current and current[1].exception():
            del _filter_jobs[scope]
            return reply('unavailable')

    inventory = {}
    sections = build_library_sections(filter_items=inventory)
    incomplete = any(s.get('error') or s.get('access_unavailable') for s in sections)
    rows, identity = {}, []
    if field == 'personal' and not capabilities.get('owner'):
        access = title_access()
        roots = media_libraries()
    for key, item in inventory.items():
        service = key.split(':')[0]
        movie = service == 'radarr'
        external = str(item.get('tmdbId' if movie else 'tvdbId') or '')
        if field == 'personal':
            allowed = None
            if not capabilities.get('owner'):
                library = media_item_library(item, [r for r in roots if r['service'] == service])
                if not library:
                    incomplete = True
                    continue
                allowed = sorted(access.sections.intersection(
                    access.library_sections.get(library['library_key'], ())))
            tmdb = str(item.get('tmdbId') or '') if not movie else ''
            rows[key] = ('movie' if movie else 'show', external, tmdb, allowed)
        elif field == 'unseen':
            rows[key] = ('movie' if movie else 'show', external, str(item.get('tmdbId') or ''))
        else:
            file = item.get('movieFile') if movie else None
            label = media_services.resolution_label(file) if file else None
            rows[key] = (service, item['id'], label)
        identity.append((key, external, item.get('movieFileId'), library_bytes(service, item),
                         (item.get('statistics') or {}).get('episodeFileCount'), rows[key]))
    if not rows:
        return reply('partial' if incomplete else 'ready')
    fingerprint = hashlib.sha256(json.dumps(sorted(identity)).encode()).digest()
    with _filter_lock:
        current = _filter_jobs.get(scope)
        if current and not current[1].done():
            return reply('pending')
        if not current or current[2] != fingerprint:
            if len(_filter_jobs) >= 24:
                oldest = next((key for key, (_, job, _) in _filter_jobs.items() if job.done()), None)
                if oldest is not None:
                    del _filter_jobs[oldest]
            if sum(not job.done() for _, job, _ in _filter_jobs.values()) >= 4:
                return reply('pending')
            if field == 'personal':
                job = _filter_pool.submit(personal_filter, rows, config)
            else:
                job = _filter_pool.submit(library_filter_values, field, rows, config.get)
            _filter_jobs[scope] = time.monotonic(), job, fingerprint
            return reply('pending')
        job = current[1]
        if job.exception():
            del _filter_jobs[scope]
            return reply('unavailable')
        cached = job.result()
        if field == 'personal':
            # Rechecking the filter should pick up new plays immediately.
            _filter_jobs.pop(scope, None)
        values = {key: cached[key] for key in rows if key in cached}
        if incomplete or len(values) != len(rows):
            _filter_jobs.pop(scope, None)
            return reply('partial', values)
    return reply('ready', values)


@app.get('/api/browse/storage/<view>')
def browse_storage(view):
    if view not in ('leaving', 'kept'):
        return '', 404
    leaving, kept, _ = current_lists(storage=view)
    visible = kept if view == 'kept' else leaving
    if getattr(g, 'jellyfin_setup', False):
        sizes = {item['mediaServerId']: item['bytes'] for group in visible.values()
                 for item in group if item['bytes'] is not None}
    else:
        keys = {str(item.get('mediaServerId')) for group in visible.values() for item in group}
        sizes = plex_watch_history.browse_sizes(connection_value, keys, time.monotonic() + 15)
    response = jsonify(sizes=sizes)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@app.get("/library")
def library_management():
    capabilities = user_capabilities()
    if not capabilities["delete_media"] or not granted_library_keys(capabilities=capabilities):
        return render_auth_page(
            title="Library access unavailable",
            message="Your Keep account does not have permission to manage a media library.",
            button_label="Back to Keep", button_url=url_for("home"),
        ), 403
    all_sections = build_library_sections()
    if getattr(g, 'jellyfin_setup', False):
        if not current_account_session():
            return jellyfin_unavailable()
    sections = [section for section in all_sections if section["items"]]
    library_errors = [section["name"] for section in all_sections if section.get("error")]
    access_unavailable = any(section.get("access_unavailable") for section in all_sections)
    response = app.make_response(render_template(
        "library.html", sections=sections, library_errors=library_errors,
        can_filter_requests=any(section.get('can_filter_requests') for section in sections),
        access_unavailable=access_unavailable, plex_user=current_user(),
        owner=is_owner(), csrf_token=get_csrf_token(), capabilities=capabilities,
        **request.environ.get('keep.browse_counts', {}),
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


def library_artwork_cache():
    return artwork_cache.ArtworkCache(Path(KEEP_DB_PATH).with_name('artwork-cache.sqlite3'))


@app.get("/library/artwork/<service>/<int:item_id>")
def library_artwork(service, item_id):
    capabilities = user_capabilities()
    if service not in media_services.SERVICES or not capabilities["delete_media"] \
            or not granted_library_keys(capabilities=capabilities):
        return "Not found", 404
    try:
        cache = library_artwork_cache()
        key = artwork_cache.namespace(service, connection_value) + ':' + str(item_id)
        use_metadata = not getattr(g, 'jellyfin_setup', False)
        metadata = cache.get(key + ':metadata') if use_metadata else None
        item = json.loads(metadata[0]) if metadata else media_services.get_media(service, item_id, connection_value)
        if metadata and (('tmdbId' if service == 'radarr' else 'seasons') not in item) and not capabilities['delete_any']:
            # Old cache entries predate requester-based artwork authorization.
            item = media_services.get_media(service, item_id, connection_value)
            cache.remember_item(key, item)
        if use_metadata and not metadata:
            cache.remember_item(key, item)
        # Resolve against all roots once so a more specific ungranted folder wins.
        if not library_item_visible(service, item, only_id=request.args.get("plex_id"), capabilities=capabilities):
            return "Not found", 404
        poster_key = key + ':poster:' + hashlib.sha256(json.dumps(item.get('images'), sort_keys=True).encode()).hexdigest()
        artwork, content_type = cache.load(poster_key, lambda: media_services.artwork(
            service, item_id, connection_value, item=item, thumbnail=True), 86400)
    except (ValueError, requests.RequestException):
        return "Not found", 404
    response = app.response_class(artwork, mimetype=content_type)
    response.headers["Cache-Control"] = "private, no-cache"
    response.set_etag(hashlib.sha256(artwork).hexdigest())
    response.make_conditional(request)
    return response


def season_plan_identity(item, library_key):
    user = current_user()
    return {'user': str(user['id']), 'session': user.get('session_version'), 'library': library_key,
            **({'jellyfin': list(g.jellyfin_target)} if getattr(g, 'jellyfin_setup', False) else {}),
            'scope': artwork_cache.namespace('sonarr', connection_value),
            'request_scope': seerr.namespace(connection_value),
            'target': {key: item.get(key) for key in ('id', 'tvdbId', 'path', 'rootFolderPath')}}


def season_plan_signer():
    return URLSafeTimedSerializer(app.secret_key, salt='keep-season-delete-v1')


def selected_seasons_allowed(item, seasons, snapshot, identities):
    return all(seerr.season_deletion_access(snapshot, identities, item.get('tvdbId'), n,
               current_user()['id'])[0] for n in seasons)


def season_context_current(item, library_key, seasons, live_snapshot):
    """Recheck mutable access after network work, immediately before writes."""
    current = connection_settings.snapshot()
    if any(current.get(key, globals().get(key, '')) != connection_value(key) for key in
           ('SEERR_URL', 'SEERR_API_KEY', 'SONARR_URL', 'SONARR_API_KEY', 'MAINTAINERR_URL', 'KEEP_COLLECTIONS')):
        return False
    if not current_account_session():
        return False
    cap = user_capabilities()
    library = media_item_library(item, [r for r in media_libraries() if r['service'] == 'sonarr'])
    if not cap['delete_media'] or library_key not in granted_library_keys() or not library or library['library_key'] != library_key:
        return False
    if not within_library_visibility('sonarr', library, item, fresh=True):
        return False
    if getattr(g, 'jellyfin_setup', False) and cap != user_capabilities():
        return False
    if cap['delete_any']:
        return True
    if live_snapshot is None:
        return False
    identities = seerr_store().identities(connection_value, live_snapshot, seerr_profiles())
    return selected_seasons_allowed(item, seasons, live_snapshot, identities)


@app.get('/api/library/sonarr/<int:item_id>/seasons')
def library_seasons(item_id):
    """A fresh file preview; saved attribution controls visibility, never deletion."""
    if not user_capabilities()['delete_media']:
        return jsonify(error='Library permission required'), 403
    try:
        item = media_services.get_media('sonarr', item_id, connection_value)
        if not library_item_visible('sonarr', item):
            return jsonify(error='Title not available'), 404
        library = media_item_library(item, [r for r in media_libraries() if r['service'] == 'sonarr'])
        inventory = media_services.season_inventory(item_id, connection_value)
        full = user_capabilities()['delete_any']
        snapshot, identities = {}, {}
        if not full:
            store = seerr_store()
            snapshot = store.read(connection_value)
            identities = store.identities(connection_value, snapshot, seerr_profiles())
        eligible = {n: row for n, row in inventory.items() if full or
                    selected_seasons_allowed(item, [n], snapshot, identities)}
        token = season_plan_signer().dumps({**season_plan_identity(item, library['library_key']),
                                           'seasons': {str(n): row['fingerprint'] for n, row in eligible.items()}})
        response = jsonify(title=item.get('title', 'Series'), libraryKey=library['library_key'], token=token,
                           seasons=[{'number': n, 'episodes': row['episodes'], 'bytes': row['bytes'],
                                     'size': human_size(row['bytes'])}
                                    for n, row in sorted(eligible.items())])
        response.headers['Cache-Control'] = 'private, no-store'
        return response
    except (ValueError, JellyfinVerificationError, requests.RequestException):
        return jsonify(error='Could not load seasons. Please try again.'), 502


class KeepMutationBusy(Exception):
    pass


@contextmanager
def keep_mutation_lock():
    """Coordinate protection changes and deletion across web and worker processes."""
    with open(Path(KEEP_DB_PATH).with_suffix('.deletion.lock'), 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise KeepMutationBusy from error
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def serialized_keep_change(handler):
    @wraps(handler)
    def protected(*args, **kwargs):
        csrf_error = require_csrf()
        if csrf_error:
            return csrf_error
        try:
            with keep_mutation_lock():
                if getattr(g, 'jellyfin_setup', False) and request.endpoint in ('keep', 'update_keep', 'remove_kept'):
                    return jellyfin_keep_change()
                return handler(*args, **kwargs)
        except KeepMutationBusy:
            return jsonify(error='Another Keep or deletion change is in progress. Please wait and try again.'), 409
    return protected


@app.post("/api/library/delete")
@serialized_keep_change
def delete_library_media():
    try:
        with media_services.request_budget():
            return perform_library_deletion()
    finally:
        # A timeout may mean the service already removed files.
        _owner_inventory.clear()


def deletion_timeout_message(error):
    if isinstance(error, media_services.DeletionTimeout):
        if error.stage == 'budget':
            return 'The deletion budget expired before the next request.'
        if error.stage == 'movie file removal':
            return 'Timed out waiting for movie file removal.'
        if error.stage == 'episode file removal':
            return 'Timed out waiting for episode file removal.'
        if error.stage == 'title record removal':
            return 'Timed out waiting for title record removal.'
    return 'Could not confirm complete deletion.'


def perform_library_deletion():
    csrf_error = require_csrf()
    if csrf_error:
        return csrf_error
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(error="invalid request"), 400
    service = payload.get("service")
    item_id = payload.get("itemId")
    library_key = payload.get("libraryKey")
    seasons = payload.get('seasons')
    season_mode = 'seasons' in payload
    if season_mode and (service != 'sonarr' or not isinstance(seasons, list) or not 1 <= len(seasons) <= 100
                        or any(type(n) is not int or n < 0 for n in seasons) or len(set(seasons)) != len(seasons)):
        return jsonify(error='Select valid seasons'), 400
    if not isinstance(service, str) or service not in media_services.SERVICES or type(item_id) is not int or item_id < 1 \
            or not isinstance(library_key, str):
        return jsonify(error="invalid request"), 400
    if not user_capabilities()["delete_media"] or library_key not in granted_library_keys():
        return jsonify(error="Library permission required"), 403
    with closing(attribution_db()) as db:
        library = db.execute("""SELECT * FROM media_libraries
            WHERE library_key = ? AND service = ?""", (library_key, service)).fetchone()
    if not library:
        return jsonify(error="Library not found"), 404
    try:
        item = media_services.get_media(service, item_id, connection_value)
        resolved = media_item_library(item, [row for row in media_libraries() if row['service'] == service])
        if not resolved or resolved['library_key'] != library_key or not media_has_files(service, item):
            return jsonify(error="Media is not present in this library"), 409
        if not within_library_visibility(service, resolved, item):
            return jsonify(error="Title not available"), 404
        # Cached attribution and all client-supplied ownership claims are ignored.
        capabilities = user_capabilities()
        live_snapshot = None
        season_files = None
        if season_mode:
            try:
                token = payload.get('previewToken')
                if not isinstance(token, str) or len(token) > 50000:
                    raise ValueError('Invalid preview')
                plan = season_plan_signer().loads(token, max_age=600)
                identity = season_plan_identity(item, library_key)
                if not isinstance(plan, dict) or any(plan.get(k) != v for k, v in identity.items()):
                    raise ValueError('Changed preview')
                season_files = media_services.season_inventory(item_id, connection_value)
                if any(n not in season_files or plan.get('seasons', {}).get(str(n)) != season_files[n]['fingerprint'] for n in seasons):
                    raise ValueError('Changed files')
            except (BadSignature, ValueError):
                return jsonify(error='Seasons changed or this preview expired. Reopen season selection.', refreshRequired=True), 409
        if not capabilities['delete_any']:
            if service != 'radarr' and not season_mode:
                return jsonify(error="Whole-series deletion requires Delete any title permission"), 403
            try:
                live_snapshot = {**seerr.Client(connection_value, timeout=20).snapshot(), 'state': 'current'}
            except (ValueError, JellyfinVerificationError, requests.RequestException):
                log_activity('media-delete-blocked', 'Request verification unavailable; no media deleted')
                return jsonify(error="Cannot verify your request right now. Nothing was deleted. Try again shortly."), 503
            identities = seerr_store().identities(connection_value, live_snapshot, seerr_profiles())
            allowed, reason = ((selected_seasons_allowed(item, seasons, live_snapshot, identities),
                                'One or more selected seasons are no longer requested exclusively by you.') if season_mode else
                               seerr.movie_deletion_access(live_snapshot, identities, item.get('tmdbId'), current_user()['id']))
            if not allowed:
                log_activity('media-delete-blocked', f'Request permission denied for movie {item_id}')
                return jsonify(error=reason), 403
        if media_matches_active_keep(service, item):
            log_activity("media-delete-blocked",
                         f"Blocked deletion of kept title {item.get('title') or item_id} from {library['name']}")
            return jsonify(error="Remove this title from Kept before deleting it"), 409
        # Network verification can take time: reject changes to the target,
        # connection, account, library grant or manual account link during it.
        fresh_item = media_services.get_media(service, item_id, connection_value)
        if any(fresh_item.get(key) != item.get(key) for key in ('id', 'tmdbId', 'tvdbId', 'path', 'rootFolderPath')) \
                or not media_has_files(service, fresh_item):
            return jsonify(error="This title changed. Reload before deleting."), 409
        if not season_mode and media_matches_active_keep(service, fresh_item):
            return jsonify(error='Remove this title from Kept before deleting it'), 409
        # Keep lookup is also network work; mutable authorization follows it.
        fresh_settings = connection_settings.snapshot()
        for name in ('SEERR_URL', 'SEERR_API_KEY', 'RADARR_URL', 'RADARR_API_KEY',
                     'SONARR_URL', 'SONARR_API_KEY', 'MAINTAINERR_URL', 'KEEP_COLLECTIONS'):
            if fresh_settings.get(name, globals().get(name, '')) != connection_value(name):
                return jsonify(error="Connection settings changed. Reload before deleting."), 409
        user = current_user()
        if not current_account_session():
            return jsonify(error="Account access changed. Sign in again."), 403
        if not user_capabilities()['delete_media'] or library_key not in granted_library_keys():
            return jsonify(error="Library permission changed. Reload before deleting."), 403
        resolved = media_item_library(fresh_item, [row for row in media_libraries() if row['service'] == service])
        if not resolved or resolved['library_key'] != library_key:
            return jsonify(error="Library configuration changed. Reload before deleting."), 409
        if not within_library_visibility(service, resolved, fresh_item, fresh=True):
            return jsonify(error="Title not available"), 404
        if getattr(g, 'jellyfin_setup', False) and not season_mode:
            if media_matches_active_keep(service, fresh_item):
                return jsonify(error='Remove this title from Kept before deleting it'), 409
            if not current_account_session() or not within_library_visibility(service, resolved, fresh_item, fresh=True):
                return jsonify(error='Library access changed. Reload and try again.'), 403
        if not user_capabilities()['delete_any']:
            if live_snapshot is None:
                return jsonify(error="Deletion permission changed. Reload before deleting."), 403
            identities = seerr_store().identities(connection_value, live_snapshot, seerr_profiles())
            allowed, reason = ((selected_seasons_allowed(fresh_item, seasons, live_snapshot, identities),
                                'Season request permissions changed. Reopen season selection.') if season_mode else
                               seerr.movie_deletion_access(live_snapshot, identities, fresh_item.get('tmdbId'), user['id']))
            if not allowed:
                return jsonify(error=reason), 403
        title = item.get("title") or f"{service.title()} item {item_id}"
        if season_mode:
            fresh_files = media_services.season_inventory(item_id, connection_value)
            if any(n not in fresh_files or fresh_files[n]['fingerprint'] != season_files[n]['fingerprint'] for n in seasons):
                return jsonify(error='Season files changed. Reopen season selection.', refreshRequired=True), 409
            known = set(media_services.season_monitoring(fresh_item))
            if not set(seasons).issubset(known):
                return jsonify(error='Series seasons changed. Reopen season selection.', refreshRequired=True), 409
            # Final Keep check after file inventory work, before the first write.
            if media_matches_active_keep(service, fresh_item):
                return jsonify(error='Remove this title from Kept before deleting it'), 409
            if not season_context_current(fresh_item, library_key, seasons, live_snapshot):
                return jsonify(error='Season access changed. Reopen season selection.', refreshRequired=True), 403
            file_ids = sorted({fid for n in seasons for fid in fresh_files[n]['fileIds']})
            try:
                media_services.unmonitor_seasons(item_id, seasons, connection_value)
                media_services.unmonitor_episodes(sorted({eid for n in seasons for eid in fresh_files[n]['episodeIds']}), connection_value)
                monitored = media_services.get_media('sonarr', item_id, connection_value)
                flags = media_services.season_monitoring(monitored)
                if any(flags.get(n) is not False for n in seasons) or any(monitored.get(k) != fresh_item.get(k)
                        for k in ('id', 'tvdbId', 'path', 'rootFolderPath')):
                    raise ValueError('Could not verify unmonitoring')
                final_files = media_services.season_inventory(item_id, connection_value)
                if any(n not in final_files or final_files[n]['fingerprint'] != fresh_files[n]['fingerprint']
                       or final_files[n]['monitoredEpisodeIds'] for n in seasons) \
                        or media_matches_active_keep(service, monitored) \
                        or not season_context_current(monitored, library_key, seasons, live_snapshot):
                    raise ValueError('Files or access changed')
                media_services.delete_episode_files(file_ids, connection_value)
                remaining = media_services.season_inventory(item_id, connection_value)
                if any(n in remaining for n in seasons):
                    raise ValueError('Season deletion incomplete')
                media_services.wait_for_file_removal('sonarr', fresh_item['path'], connection_value,
                    paths={path for n in seasons for path in fresh_files[n]['paths']})
                if not remaining:
                    remove_deleted_from_leaving('sonarr', fresh_item)
            except (ValueError, requests.RequestException) as exc:
                library_artwork_cache().forget(artwork_cache.namespace(service, connection_value) + ':' + str(item_id) + ':')
                log_activity('season-delete-unconfirmed', f'Season deletion needs review for series {item_id}; seasons {sorted(seasons)}')
                reason = deletion_timeout_message(exc)
                return jsonify(error=f'{reason} Selected seasons may now be unmonitored and some files may have been deleted. Reload the library before trying again.', refreshRequired=True), 502
            library_artwork_cache().forget(artwork_cache.namespace(service, connection_value) + ':' + str(item_id) + ':')
            log_activity('seasons-deleted', f'Deleted seasons {sorted(seasons)} of {title} from {library["name"]}; series retained')
            queue_seerr_availability()
            return jsonify(status='seasons-deleted', title=title, seasons=sorted(seasons))
        try:
            media_services.delete_media(service, item_id, connection_value)
        except media_services.DeletionTimeout as exc:
            library_artwork_cache().forget(artwork_cache.namespace(service, connection_value) + ':' + str(item_id) + ':')
            reason = deletion_timeout_message(exc)
            log_activity('media-delete-unconfirmed', f'{reason} {service} item {item_id}')
            return jsonify(error=f'{reason} Some files may have been removed. Check {service.title()} and reload the library before retrying.', refreshRequired=True), 502
        # Arr removes its database record before asynchronous folder deletion.
        # Keep partial completion distinct from a rejected deletion request.
        try:
            media_services.wait_for_file_removal(service, fresh_item.get('path'), connection_value)
            remove_deleted_from_leaving(service, fresh_item)
        except (ValueError, JellyfinVerificationError, requests.RequestException):
            library_artwork_cache().forget(artwork_cache.namespace(service, connection_value) + ':' + str(item_id) + ':')
            queue_seerr_availability()
            log_activity('media-delete-unconfirmed', f'Deletion needs review for {title} from {library["name"]}')
            return jsonify(error='The deletion request was accepted, but Keep could not confirm file removal and Leaving cleanup. Files or a Leaving entry may remain. Check the media service before retrying.', refreshRequired=True), 502
        library_artwork_cache().forget(artwork_cache.namespace(service, connection_value) + ':' + str(item_id) + ':')
        log_activity("media-deleted", f"Deleted {title} from {library['name']} via {service.title()}; no video files remain in its folder")
        queue_seerr_availability()
        return jsonify(status="deleted", title=title)
    except requests.HTTPError as error:
        status = getattr(error.response, "status_code", 502)
        if status == 404:
            return jsonify(error="Media no longer exists"), 404
        app.logger.error("%s deletion failed for item %s", service, item_id)
        log_activity("media-delete-failed",
                     f"Failed to delete {service.title()} item {item_id} from {library['name']}")
        return jsonify(error="The media service could not complete this deletion. Some files may have been removed. Reload the library before trying again.", refreshRequired=True), 502
    except (ValueError, JellyfinVerificationError, requests.RequestException):
        log_activity("media-delete-failed",
                     f"Failed to delete {service.title()} item {item_id} from {library['name']}")
        return jsonify(error="The media service could not complete this deletion. Some files may have been removed. Reload the library before trying again.", refreshRequired=True), 502


def check_notification_address(db, address):
    # Only accept a single mailbox. Never attach another account's subscriptions.
    if (not valid_email_address(address) or not address.isascii() or not address.isprintable()
            or not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9.-]+", address)
            or any(not part or part.startswith('-') or part.endswith('-') for part in address.split('@')[1].split('.'))
            or any(not part for part in address.split('@')[0].split('.'))):
        raise ValueError('Enter a valid email address.')
    for table in ('user_profiles', 'email_recipients', 'recipient_subscriptions', 'notification_email_events',
                  'personal_email_choices', 'plex_defaults_email_links'):
        if db.execute(f'SELECT 1 FROM {table} WHERE email=? COLLATE NOCASE', (address,)).fetchone():
            raise ValueError('That address is unavailable. Choose a different email address.')


def notification_address_action(action, flow, previous, eligible):
    actor = notification_actor()
    settings = notification_settings_store()

    def check_current(db):
        db.execute('BEGIN IMMEDIATE')
        current, _ = settings.validate_actor(actor, db)
        if (current['auth_type'] != 'jellyfin' or (current['email'] or '').strip().lower() != previous
                or not jellyfin_users.connection_current(db, g.jellyfin_connection)
                or email_scope(db, current) != eligible
                or (previous and not email_account(db, previous))
                or connection_settings.connection_fingerprint('email', connection_settings.snapshot().get) != flow.generation):
            raise PermissionError

    with closing(attribution_db()) as db, db:
        check_current(db)
        if action == 'cancel-address':
            flow.cancel(db)
            return ''
        if action == 'verify-address':
            address, error = flow.verify(db, request.form.get('verification_code', '').strip())
            if error:
                return error
            check_notification_address(db, address)
            if previous:
                retire_email(db, previous, replacement=address)
            # Enable a deliberate "Send me a test" without opting in to any events.
            db.execute('INSERT OR IGNORE INTO email_recipients(email, enabled) VALUES (?,0)', (address,))
            db.execute('UPDATE user_profiles SET email=?,email_scope=?,email_watermark=? WHERE plex_id=?',
                       (address, json.dumps(sorted(eligible)), plex_user_defaults.queue_watermark(db), actor.user_id))
            plex_user_defaults.email_override(db, '', user_id=actor.user_id)
            return ''
        address = (flow.pending(db) if action == 'resend-address'
                   else request.form.get('notification_address', '').strip().lower())
        check_notification_address(db, address)
        nonce = flow.reserve(db, address)

    code = f'{secrets.randbelow(100000000):08d}'
    try:
        sent = send_verification_mail(flow.generation, address, 'Verify your email for Keep notifications',
            f'Enter {code} in Keep Preferences within 10 minutes to verify this email address. '
            'If you didn’t request this code, you can ignore this email.')
    except (OSError, ValueError, RuntimeError):
        sent = False
    if not sent:
        return 'Keep couldn’t send the code. Check the address and try again in a minute.'
    with closing(attribution_db()) as db, db:
        check_current(db)
        check_notification_address(db, address)
        flow.issue(db, address, nonce, code)
    return ''


@app.route("/preferences", methods=["GET", "POST"])
def email_preferences_page():
    profile = current_profile()
    user = current_user()
    email_address = (profile['email'] or '').strip().lower() if profile else ''
    available_collections = get_collections()
    mail_ready = email_delivery_configured()
    jellyfin = getattr(g, 'jellyfin_setup', False)
    native = jellyfin and profile and profile['auth_type'] == 'jellyfin'
    if jellyfin and mail_ready and (native or email_address) and not is_owner():
        try:
            g.verified_email_collections = verified_collections(connection_value('MAINTAINERR_URL'),
                                                                g.jellyfin_verified)
        except (ValueError, requests.RequestException, OSError):
            g.verified_email_collections = None
    with closing(attribution_db()) as db:
        account = email_account(db,email_address)
        eligible = email_scope(db, profile if native and not email_address else account)
    choices = {cid:name for cid,name in available_collections.items() if cid in (eligible or set())}
    show_email = bool(mail_ready and choices and account and account['plex_id']==str(user.get('id')))
    flow = None
    if native and choices and mail_ready and (not email_address or show_email):
        flow = NotificationEmailVerification(app.secret_key, get_csrf_token(), profile['plex_id'],
            profile['session_version'], g.jellyfin_connection['server']['id'], email_address,
            connection_settings.connection_fingerprint('email', _settings_snapshot.get().get))
    address_error = ''
    address_updated = session.pop('notification_address_updated', False)
    theme = profile['theme_mode'] if profile else 'system'
    error = None
    test_feedback = None
    saved = request.args.get("saved") == "1"

    if request.method == "POST":
        csrf_error = require_form_csrf()
        if csrf_error:
            return csrf_error
        action = request.form.get('action', 'email')
        if action in ('send-address', 'resend-address', 'verify-address', 'cancel-address'):
            if not flow or not current_account_session():
                return 'Email verification is unavailable. Refresh Preferences and try again.', 403
            if action in ('send-address', 'resend-address'):
                limited = persistent_rate_limit('notification-address', 12, 3600)
                if limited:
                    return limited
            saved = False
            try:
                address_error = notification_address_action(action, flow, email_address, eligible)
            except ValueError as exc:
                address_error = str(exc)
            except (PermissionError, sqlite3.Error, OSError):
                address_error = 'Your account or settings changed. Refresh Preferences and try again.'
            if not address_error:
                if action == 'verify-address':
                    session['notification_address_updated'] = True
                return redirect(url_for('email_preferences_page', fragment='1' if request.args.get('fragment') == '1' else None))
        elif (personal := notification_routes.handle_personal(action))['response'] is not None:
            return personal['response']
        elif personal['handled']:
            error, test_feedback, saved = personal['error'], personal['test_feedback'], False
            if personal['saved']:
                return redirect(url_for('email_preferences_page', saved='1', **({'fragment': '1'} if request.args.get('fragment') == '1' else {})))
        elif action != 'email':
            return 'Unknown preferences action', 400
        else:
            if not current_account_session():
                return 'Your account is unavailable. Sign in again.', 403
            actor = notification_actor()
            settings = notification_settings_store()
            previous_events = settings.email_event_preferences(email_address)['events'] if email_address else notifications.MEDIA_EVENTS
            chosen_events = (set(request.form.getlist('email_event'))
                             if 'email_event_present' in request.form or 'email_event' in request.form else set(previous_events))
            if not show_email:
                if any(key in request.form for key in ('receive_email','email_event','collection_id')):
                    if native:
                        error = 'Verify your notification address in Preferences first.' if flow else 'Email preferences are unavailable.'
                    else:
                        error = ('Email preferences are unavailable. Refresh Preferences and try again.' if email_address
                                 else 'Your Keep account does not have an email address. Ask the owner to add one.')
                else:
                    mode = request.form.get('theme_mode',theme)
                    if mode in ('system','light','dark'):
                        with closing(attribution_db()) as db, db:
                            db.execute('BEGIN IMMEDIATE')
                            try:
                                settings.validate_actor(actor,db=db)
                            except PermissionError:
                                return 'Your account changed. Sign in again.', 403
                            db.execute('UPDATE user_profiles SET theme_mode=? WHERE plex_id=?',(mode,actor.user_id))
                        return redirect(url_for('email_preferences_page',saved=1,**({'fragment':1} if request.args.get('fragment') else {})))
                    error = 'Choose System, Light, or Dark appearance.'
            receive_email = request.form.get('receive_email') == '1'
            if not receive_email and 'email_event' not in request.form:
                chosen_events = set(previous_events)
            requested_theme = request.form.get('theme_mode', theme)
            if requested_theme in ('system', 'light', 'dark'):
                theme = requested_theme
            with closing(attribution_db()) as db:
                previous_collections = {row[0] for row in db.execute(
                    'SELECT collection_id FROM recipient_subscriptions WHERE email=? AND enabled=1', (email_address,))}
            try:
                selected = ({int(value) for value in request.form.getlist('collection_id')}
                            if receive_email or 'collection_id' in request.form else previous_collections.intersection(choices))
            except ValueError:
                selected = set()
                error = error or 'Invalid collection preference.'
            allowed_events = notifications.EVENTS if actor.owner else notifications.PERSONAL_EVENTS
            if requested_theme not in ('system', 'light', 'dark'):
                error = 'Choose System, Light, or Dark appearance.'
            elif not chosen_events.issubset(allowed_events):
                error = 'Choose events available to your account.'
            elif receive_email and not valid_email_address(email_address):
                error = error or 'Your Keep account does not have an email address. Ask the owner to add one.'
            elif receive_email and not chosen_events:
                error = 'Select at least one event or turn off email notifications.'
            elif receive_email and chosen_events & notifications.PERSONAL_EVENTS and not selected:
                error = 'Select at least one collection or turn off email delivery.'
            elif not selected.issubset(choices):
                error = 'Invalid collection preference.'
            if not error:
                try:
                    with closing(attribution_db()) as db, db:
                        db.execute('BEGIN IMMEDIATE')
                        settings.validate_actor(actor, db=db)
                        current = email_account(db,email_address)
                        if not current or current['plex_id'] != actor.user_id or email_scope(db,current) != eligible:
                            raise PermissionError
                        db.execute('UPDATE user_profiles SET email_scope=? WHERE plex_id=?',(json.dumps(sorted(eligible)),actor.user_id))
                        if valid_email_address(email_address):
                            plex_defaults_email.manual_override(db, email_address,
                                user_id=str(user.get('id') or ''))
                        else:
                            plex_user_defaults.email_override(db, '',
                                user_id=str(user.get('id') or ''))
                        db.execute('UPDATE user_profiles SET theme_mode=? WHERE plex_id=?',
                                   (requested_theme, str(user['id'])))
                        if receive_email:
                            db.execute('''INSERT INTO email_recipients(email, enabled) VALUES (?,1)
                                ON CONFLICT(email) DO UPDATE SET enabled=1''', (email_address,))
                            db.executemany('INSERT OR IGNORE INTO recipient_subscriptions VALUES (?,?,0)',
                                           ((email_address,cid) for cid in choices))
                        elif email_address:
                            db.execute('UPDATE email_recipients SET enabled=0 WHERE email=?', (email_address,))
                        if email_address:
                            db.executemany('UPDATE recipient_subscriptions SET enabled=0 WHERE email=? AND collection_id=?',
                                           ((email_address,cid) for cid in choices))
                            db.executemany('UPDATE recipient_subscriptions SET enabled=1 WHERE email=? AND collection_id=?',
                                           ((email_address, cid) for cid in selected))
                            if db.execute('SELECT 1 FROM email_recipients WHERE email=?', (email_address,)).fetchone():
                                if not actor.owner and 'email_event_present' in request.form:
                                    db.execute('INSERT OR IGNORE INTO personal_email_choices VALUES (?)',(email_address,))
                                settings.save_email_events(actor, email_address, chosen_events, db=db)
                except (PermissionError, ValueError):
                    error = 'Your account changed. Refresh Preferences and try again.'
                except (sqlite3.Error, OSError):
                    error = 'Keep could not save your preferences. Try again shortly.'
                else:
                    log_activity('personal-preferences-updated', 'Updated personal preferences')
                    return redirect(url_for('email_preferences_page', saved='1', **({'fragment': '1'} if request.args.get('fragment') == '1' else {})))

    enabled = False
    selected = set(recipient_collection_ids())
    if email_address:
        with closing(attribution_db()) as db:
            recipient = db.execute("SELECT enabled FROM email_recipients WHERE email = ?",
                                   (email_address,)).fetchone()
            rows = db.execute("""SELECT collection_id FROM recipient_subscriptions
                WHERE email = ? AND enabled = 1""", (email_address,)).fetchall()
        enabled = bool(recipient and recipient["enabled"])
        if rows:
            selected = {row["collection_id"] for row in rows}

    try:
        notification_context = notification_routes.preferences_context(email_address)
        with closing(attribution_db()) as db:
            pending_address = flow.pending(db) if flow else ''
        notification_context.update(show_email=show_email, email_unavailable=mail_ready and eligible is None,
            address_available=bool(flow), pending_address=pending_address,
            address_error=address_error, address_updated=address_updated)
    except PermissionError:
        return render_auth_page(title='Sign in again',
            message='Your account changed. Sign in again to continue.',
            button_label='Sign in', button_url=url_for('login')), 403
    except (sqlite3.Error, OSError, ValueError):
        return 'Keep could not read your notification preferences. Try again shortly.', 503
    if request.args.get("fragment") == "1":
        return render_template("preferences_form.html", preference_id_prefix="dialog-", email=email_address, enabled=enabled,
            selected=selected, collections=choices, error=error, saved=saved, theme=theme,
            test_feedback=test_feedback, csrf_token=get_csrf_token(), **notification_context)

    return render_template_string("""
<!doctype html><html lang="en" data-theme="{{ theme_mode }}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1, viewport-fit=cover"><meta name="color-scheme" content="dark">
<script src="/static/keep-theme.js?v={{ app_version }}"></script>
<meta name="theme-color" content="#f5a623"><meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Keep">
{% include 'shared_brand_head.html' %}
<title>Preferences · Keep</title><style>
  :root{--bg:#090a0d;--surface:rgba(27,29,35,.84);--border:rgba(255,255,255,.09);
    --text:#f5f6f7;--muted:#969ba6;--accent:#f5a623;--surface2:#121318}
  *{box-sizing:border-box} body{margin:0;min-height:100vh;
    color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;
    background:radial-gradient(circle at 15% -10%,rgba(245,166,35,.14),transparent 32rem),
      radial-gradient(circle at 85% 0%,rgba(92,82,255,.08),transparent 30rem),var(--bg)}
  main{width:min(560px,100%);padding:34px;border:1px solid var(--border);border-radius:24px;
    background:var(--surface);box-shadow:0 24px 70px rgba(0,0,0,.34)}
  .brand{display:flex;align-items:center;gap:15px;margin-bottom:28px}.mark{width:54px;height:54px;
    display:grid;place-items:center;border-radius:16px;background:linear-gradient(145deg,#ffbe52,#e78712);
    color:#111;font-size:29px;font-weight:900}h1{margin:0;font-size:30px;letter-spacing:-.04em}
  .subtitle,.email{color:var(--muted);font-size:13px;line-height:1.5}.subtitle{margin:6px 0 0}
  .email{padding:12px 14px;border:1px solid var(--border);border-radius:11px;background:var(--surface2);
    overflow-wrap:anywhere}.notice,.error{margin:0 0 18px;padding:12px 14px;border-radius:10px;font-size:13px}
  .notice{border:1px solid rgba(108,213,148,.28);background:rgba(108,213,148,.08);color:#b8f2ce}
  .error{border:1px solid rgba(255,118,118,.3);background:rgba(255,118,118,.08);color:#ffb0b0}
  form{display:grid;gap:12px;margin-top:18px}.choice{display:flex;align-items:center;gap:10px;padding:12px 13px;
    border:1px solid var(--border);border-radius:11px;background:var(--surface2);font-size:13px;font-weight:700}
  .choice input{width:auto;margin:0;accent-color:var(--accent)}.topics{display:grid;grid-template-columns:1fr 1fr;gap:10px;
    margin:0;padding:0;border:0;transition:opacity .18s ease}.topics:disabled{opacity:.42}.topics:disabled .choice{cursor:not-allowed}
  main button,.back{min-height:46px;display:flex;align-items:center;justify-content:center;border:0;border-radius:11px;
    font-family:inherit; font-weight:650; font-size:14px;text-decoration:none;cursor:pointer}main button{margin-top:5px;background:var(--accent);color:#17120a}
  button:disabled{opacity:.45;cursor:not-allowed}
  .back{margin-top:10px;border:1px solid var(--border);background:rgba(255,255,255,.04);color:var(--text)}
  @media(max-width:520px){main{padding:26px 20px}.topics{grid-template-columns:1fr}}
</style>
<link rel="stylesheet" href="/static/keep-ui.css?v={{ app_version }}">
<script defer src="/static/keep-toast.js?v={{ app_version }}"></script>
<script defer src="/static/keep-interactions.js?v={{ app_version }}"></script>{% include 'shared_assets.html' %}
</head><body class="preferences-ui">
  <a class="skip-link" href="#main-content">Skip to content</a>
  {% include 'shared_header.html' %}
  {% include 'shared_whats_new.html' %}
  <main id="main-content" tabindex="-1">
  <div class="page-heading"><h1>Preferences</h1><p class="subtitle">Choose Keep’s appearance and your notifications.</p></div>
  {% include 'preferences_form.html' %}
  <a class="back" href="/">Back to Keep</a>
</main></body></html>""", email=email_address, enabled=enabled, selected=selected, theme=theme,
        collections=choices, error=error, saved=saved, test_feedback=test_feedback,
        csrf_token=get_csrf_token(), **notification_context)


@app.get("/settings")
def settings_page():
    denied = require_owner()
    if denied:
        return denied
    return redirect(url_for("settings_general"))


def save_user_defaults(db, form, provider):
    choices = {name: form.getlist(name) for name in ('email_enabled', 'library_enabled')}
    if any(values not in ([], ['1']) for values in choices.values()):
        raise ValueError(f'Choose whether each {provider} default is enabled.')
    # A missing checkbox only means off when the control is available.
    current = plex_user_defaults.settings(db)
    if provider == 'Plex' and email_delivery_configured():
        current['email_enabled'] = bool(choices['email_enabled'])
    if management_configured():
        current['library_enabled'] = bool(choices['library_enabled'])
    plex_user_defaults.save_settings(db, **current)


def save_keep_duration(db, form):
    """Use the same opt-in boundary for either media server."""
    value = form.get('keep_duration_days', '').strip()
    choice = form.getlist('watch_release')
    if not re.fullmatch(r'[0-9]{1,3}', value) or not 1 <= int(value) <= 365:
        raise ValueError('Enter a whole number between 1 and 365 days.')
    if choice not in ([], ['1']):
        raise ValueError('Choose whether to release temporary Keeps after watching.')
    days = int(value)
    db.execute("""UPDATE general_settings SET keep_duration_days=?,
        watch_release_since=CASE WHEN ? THEN COALESCE(watch_release_since, ?) END
        WHERE id=1""", (days, bool(choice), datetime.now(timezone.utc).isoformat()))
    return (f"Set temporary Keep duration to {days} {'day' if days == 1 else 'days'}"
            f" (release after watching {'on' if choice else 'off'})")


@app.route('/settings/general', methods=['GET', 'POST'])
def settings_general():
    denied = require_owner()
    if denied:
        return denied
    jellyfin = getattr(g, 'jellyfin_setup', False)
    provider = 'Jellyfin' if jellyfin else 'Plex'
    defaults_action = 'defaults' if jellyfin else 'plex-defaults'
    library_available = management_configured()
    email_default_available = not jellyfin and email_delivery_configured()
    revision = None
    error, defaults_error = '', ''
    value = temporary_keep_days()
    if request.method == 'POST':
        denied = require_form_csrf()
        if denied:
            return denied
        action = request.form.get('action', 'duration')
        if action == defaults_action and (library_available or email_default_available):
            try:
                with closing(attribution_db()) as db, db:
                    if jellyfin:
                        directory = refresh_directory(db)
                        db.execute('BEGIN IMMEDIATE')
                        directory = checked_directory(db)
                        if request.form.get('revision') != jellyfin_users.revision(directory):
                            raise ValueError('Settings changed. Review the latest selections and try again.')
                        if request.form.getlist('action') != ['defaults'] or 'follow' in request.form or 'indefinite' in request.form:
                            raise ValueError('Choose a valid action.')
                    save_user_defaults(db, request.form, provider)
                log_activity('configuration-updated', f'Updated defaults for new {provider} users')
                session['general_notice'] = f'{provider} user defaults saved.'
                return redirect(url_for('settings_general'))
            except (ValueError, JellyfinVerificationError) as failure:
                defaults_error = str(failure)
        elif action == 'duration':
            value = request.form.get('keep_duration_days', '').strip()
            try:
                with closing(attribution_db()) as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    if jellyfin and not jellyfin_users.connection_current(db, g.jellyfin_connection):
                        raise ValueError('Library access changed. Refresh and try again.')
                    description = save_keep_duration(db, request.form)
            except (ValueError, JellyfinVerificationError) as failure:
                error = str(failure)
            else:
                log_activity('configuration-updated', description)
                session['general_notice'] = 'Keep duration saved.'
                return redirect(url_for('settings_general'))
        else:
            defaults_error = 'Choose a valid General settings action.'
    with closing(attribution_db()) as db:
        defaults = plex_user_defaults.settings(db)
        if jellyfin and library_available:
            try:
                revision = jellyfin_users.revision(refresh_directory(db))
            except JellyfinVerificationError as exc:
                defaults_error = str(exc)
    response = app.make_response((render_template('general.html', duration_value=value,
        release_checked=bool(request.form.getlist('watch_release')) if error else bool(g.get('watch_release_since')),
        error=error, defaults_error=defaults_error, notice=session.pop('general_notice', None),
        library_available=library_available, email_default_available=email_default_available,
        address=keep_address.view(request.environ['keep.address']), address_provider=provider,
        user_defaults=defaults, revision=revision), 400 if error or defaults_error else 200))
    response.headers['Cache-Control'] = 'no-store'
    return response


def test_smtp_connection(getter=None):
    """Verify encrypted transport and optional authentication without sending mail."""
    import ssl
    getter = getter or connection_value
    host = getter('SMTP_HOST')
    if not host:
        raise ValueError('SMTP host is required')
    implicit = getter('SMTP_SECURITY') == 'ssl'
    transport = smtplib.SMTP_SSL if implicit else smtplib.SMTP
    options = {'context': ssl.create_default_context()} if implicit else {}
    with transport(host, int(getter('SMTP_PORT')), timeout=20, **options) as smtp:
        smtp.ehlo()
        if not implicit:
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
        if getter('SMTP_USER'):
            smtp.login(getter('SMTP_USER'), getter('SMTP_PASSWORD') or '')


def owned_plex_servers(token):
    # The resource credential may still be broad. Never retain the account token
    # as a fallback or infer ownership merely from successful server access.
    from service_discovery import read_service
    from connection_settings import validate
    rows = json.loads(read_service(PLEX_API_BASE + '/resources?includeHttps=1',
                                  {**plex_headers(), 'X-Plex-Token': token}))
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError('Unexpected Plex resources')
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Unexpected Plex resource')
        if row.get('owned') is not True or 'server' not in str(row.get('provides', '')).split(','):
            continue
        if row.get('product') != 'Plex Media Server':
            continue
        identifier, credential = row.get('clientIdentifier'), row.get('accessToken')
        if not isinstance(identifier, str) or not identifier or not isinstance(credential, str) or not credential:
            continue
        urls, local = [], []
        connections = row.get('connections', [])
        if not isinstance(connections, list):
            continue
        for connection in connections[:8]:
            if not isinstance(connection, dict):
                continue
            try:
                url = validate('PLEX_SERVER_URL', connection.get('uri'))
                if url.startswith('https://') and url not in urls:
                    urls.append(url)
                elif (url.startswith('http://') and connection.get('local') is True
                      and connection.get('relay', False) is False):
                    address = plex_lan_url(url)
                    if address not in local:
                        local.append(address)
            except (ValueError, AttributeError, TypeError):
                continue
        server = {'name': str(row.get('name') or 'Plex server')[:200], 'urls': urls[:3]}
        if urls or local:
            server.update(id=identifier, token=credential)
        if local:
            server['local'] = local
        result.append(server)
    return result


def setup_missing_configuration():
    """List saved settings needed before live setup verification can run."""
    missing = []
    if not all(connection_value(name) for name in PLEX_FIELDS):
        missing.append('Plex: connect your owned server and save its address, server identity, and credential.')
    if not connection_value('MAINTAINERR_URL'):
        missing.append('Maintainerr: save its address.')
    if not get_collections():
        missing.append('Collections: select and save at least one Maintainerr collection.')
    if email_enabled() and not all(connection_value(name) for name in ('SMTP_HOST', 'SMTP_FROM')):
        missing.append('Email: save an SMTP host and sender email address, or disable email.')
    return missing


def setup_start(message='', provider='plex', url=''):
    return render_template('setup.html', mode='bootstrap', message=message,
                           provider=provider, jellyfin_url=url, csrf_token=get_csrf_token())


def jellyfin_login_page(message='', *, recovery=False):
    return render_auth_page(message='Review what’s leaving Jellyfin and save the things you want to keep.',
                            button_label='Sign in with Jellyfin', button_url='/login/jellyfin',
                            local_login=True, error=message, jellyfin_recovery=recovery)


@app.post('/login/jellyfin')
def jellyfin_login():
    if not getattr(g, 'jellyfin_setup', False):
        return redirect('/login')
    denied = require_form_csrf() or persistent_rate_limit('jellyfin-login', 10, 60)
    if denied:
        return denied
    return start_jellyfin_setup(None)


def recovery_settings(*, enrolling=False):
    return JellyfinRecovery(onboarding, notification_settings_store(), app.secret_key,
                            get_csrf_token(), enrolling=enrolling)


def send_verification_mail(generation, address, title, body):
    # Use the same SMTP configuration that the challenge was bound to.
    snapshot = connection_settings.snapshot()
    if connection_settings.connection_fingerprint('email', snapshot.get) != generation:
        return False
    token = _settings_snapshot.set(snapshot)
    try:
        send_email([address], *email_templates.notification_email(title, body))
        return True
    finally:
        _settings_snapshot.reset(token)


def recovery_context():
    if not getattr(g, 'jellyfin_setup', False) or not is_owner():
        return None
    recovery = recovery_settings(enrolling=True)
    pending = recovery.pending()
    return dict(choices=list(recovery.options.values()), current=recovery.current,
                configured=bool(recovery.config), current_email=recovery.config.get('email', ''),
                pending=recovery.resolve(pending) if pending else None,
                pending_email=pending.get('email') if pending else '')


@app.post('/settings/notifications/recovery')
def settings_account_recovery():
    if not getattr(g, 'jellyfin_setup', False):
        return 'Page not found', 404
    if not current_owner_session():
        return owner_denied()
    denied = require_form_csrf() or persistent_rate_limit('recovery-settings', 12, 60)
    if denied:
        return denied
    recovery = recovery_settings(enrolling=True)
    try:
        action = request.form.get('action')
        if action == 'cancel':
            with onboarding.db() as db:
                recovery.cancel(db)
        elif action == 'disable':
            recovery.remove()
            session['notifications_notice'] = 'Recovery delivery turned off.'
        elif action == 'select':
            config = recovery.candidate(request.form.get('method'), request.form.get('email', '').strip())
            recovery.send(config, send_verification_mail)
        elif action == 'verify':
            if not recovery.verify(request.form.get('code', '').strip()):
                raise RecoveryError('Invalid or expired verification code. Check the code or request another.')
            session['notifications_notice'] = 'Recovery method verified and saved.'
        else:
            return 'Invalid recovery action.', 400
    except RecoveryError as exc:
        return notification_routes.render_page(error=str(exc), status=400)
    return redirect('/settings/notifications#account-recovery')


def jellyfin_recovery_page(connection=None, message='', *, docker=False):
    # The public form receives only a service label. Addresses and contact
    # details stay private, even when the recipient is a named channel.
    delivery, sent = None, False
    if connection is None and not docker:
        recovery = recovery_settings()
        if recovery.current:
            delivery = dict(provider=recovery.current.provider, label=recovery.current.label)
            sent = bool(recovery.pending())
    return render_template('setup.html', mode='recovery', csrf_token=get_csrf_token(),
                           jellyfin_url=connection['url'] if connection else '', code_sent=sent,
                           delivery=delivery, needs_code=not connection, message=message)


@app.route('/login/jellyfin/recover', methods=['GET', 'POST'])
def recover_jellyfin():
    if not getattr(g, 'jellyfin_setup', False):
        return redirect('/login')
    if session.get('jellyfin_owner') or session.get('jellyfin_member') or session.get('plex_user'):
        return redirect('/settings/connections') if session.get('jellyfin_owner') else owner_denied()
    if request.method == 'GET':
        return jellyfin_recovery_page(docker=request.args.get('method') == 'docker')
    sending = request.form.get('action') == 'send'
    denied = require_form_csrf() or persistent_rate_limit(
        'recovery-send' if sending else 'jellyfin-recovery', 6, 3600 if sending else 60)
    if denied:
        return denied
    try:
        if sending:
            recovery = recovery_settings()
            recovery.send(recovery.config, send_verification_mail)
            return redirect(url_for('recover_jellyfin'))
        # Neither code path contacts the proposed address before authorization.
        code = request.form.get('recovery_code', '').strip()
        if re.fullmatch(r'[0-9]{8}', code):
            recovery = recovery_settings()
            saved = recovery.saved if recovery.current and recovery.verify(code) else None
        else:
            saved = onboarding.take_jellyfin_recovery(code)
    except DeliveryError as exc:
        return jellyfin_recovery_page(message=str(exc) + ' Use the Docker host instead.', docker=True), 503
    except RecoveryError as exc:
        return jellyfin_recovery_page(message=str(exc)), 400
    if not saved:
        return jellyfin_recovery_page(message='Invalid or expired recovery code. Check the code or request another.'), 403
    return begin_jellyfin_reconnect(saved, recovery=True)


def jellyfin_member_login(client, flow, result):
    member = result['member']
    owner = flow['owner']
    connection = onboarding.jellyfin_connection()
    try:
        # Member sessions are proof of identity only. Never persist a member token.
        client.logout(result['token'])
    except JellyfinVerificationError as exc:
        return jellyfin_login_page(str(exc)), 403
    try:
        if connection['url'] != flow['url'] or connection['server']['id'] != flow['server']['id']:
            raise JellyfinVerificationError('Server changed.')
        with closing(attribution_db()) as db, db:
            directory = jellyfin_users.sync(db, connection, APP_VERSION)
            profile = db.execute("SELECT * FROM user_profiles WHERE plex_id=? AND auth_type='jellyfin'",
                                 (member['id'],)).fetchone()
            if (not profile or member['id'] == owner or directory['users'].get(member['id']) != member
                    or not jellyfin_users.view(profile, directory, owner)['active']):
                raise JellyfinVerificationError('Member unavailable.')
            db.execute("UPDATE user_profiles SET last_seen_at=CURRENT_TIMESTAMP WHERE plex_id=?", (member['id'],))
    except JellyfinVerificationError:
        return jellyfin_login_page('Keep couldn’t verify your access. Check with the Keep owner.'), 403
    session.clear()
    session.permanent = True
    session['jellyfin_member'] = dict(id=member['id'], session_version=profile['session_version'])
    return redirect('/')


def jellyfin_owner_view(profile, verified):
    return dict(uid=profile['plex_id'], owner=True, local=False, name=verified['admin']['name'],
                effective=list(verified['admin']['libraries']), version=profile['session_version'])


def verify_api_owner(profile):
    # A bearer key has no browser session. Verify the installation independently.
    connection = onboarding.jellyfin_connection()
    if not connection or profile['auth_type'] != 'jellyfin':
        raise api_v1.ApiProblem(403, 'permission_denied', 'This account cannot access this installation.')
    verified = dict(connection)
    try:
        refresh_jellyfin(verified)
    except JellyfinVerificationError:
        raise api_v1.ApiProblem(503, 'service_unavailable', 'Server access could not be verified.') from None
    account = jellyfin_owner_view(profile, verified)
    if not jellyfin_viewer_current(connection, account):
        raise api_v1.ApiProblem(403, 'permission_denied', 'Server access changed.')
    g.jellyfin_connection = connection
    g.jellyfin_verified = verified
    g.jellyfin_account = account


def authenticate_jellyfin(owner):
    """Verify the provider identity and bind a request-scoped Keep account.

    The same Flask views handle every signed-in request. A Jellyfin session
    never creates Plex credentials or supplies a client-selected server.
    """
    connection = onboarding.jellyfin_connection()
    if not connection:
        session.clear()
        return redirect('/login')
    admin = session.get('jellyfin_owner') == owner
    member = session.get('jellyfin_member')
    login = member or session.get('plex_user') or {}
    if not session.get('jellyfin_owner') and not login:
        # A second tab opening a protected page must not clear a pending sign-in.
        return redirect('/login')
    uid = owner if admin else login.get('id')
    kind = 'jellyfin' if admin or member else 'local'
    with closing(attribution_db()) as db:
        profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=? AND auth_type=?',
                             (uid, kind)).fetchone()
        if (not profile or profile['status'] != 'active' or admin != (uid == owner)
                or (not admin and login.get('session_version') != profile['session_version'])
                or not jellyfin_users.connection_current(db, connection)):
            session.clear()
            return redirect('/login')
        if not admin:
            directory = jellyfin_users.read(db, connection['server']['id'])
            account = jellyfin_users.view(profile, directory, owner)
            g.jellyfin_account = account
            g.keep_theme_mode = profile['theme_mode']
    if not admin:
        if directory['fresh'] and not account['active']:
            session.clear()
            return jellyfin_login_page('Your access has changed. Check with the Keep owner.'), 403
        if not directory['fresh']:
            return jellyfin_unavailable('Keep couldn’t verify library access. Try again after the next sync.')
        if not account['effective']:
            return jellyfin_unavailable('No libraries are shared with you. Ask the Keep owner to check your access.')
    verified = dict(connection)
    started = time.time()
    try:
        refresh_jellyfin(verified)
    except JellyfinVerificationError as exc:
        if not admin:
            return jellyfin_unavailable()
        with closing(attribution_db()) as db:
            jellyfin_users.pause(db, connection, started)
        if isinstance(exc, JellyfinUnreachable):
            # The local owner session may start a fresh sign-in. Never run the
            # requested view or grant access to any other settings during an outage.
            if (request.endpoint == 'settings_connections' and request.method == 'POST'
                    and request.form.get('action') == 'save-jellyfin'):
                return begin_jellyfin_reconnect(connection)
            if request.method == 'GET' and (request.endpoint in ('home', 'kept', 'settings_connections')
                                            or request.accept_mimetypes.best == 'text/html'):
                notice, _ = session.pop('jellyfin_reconnect', ('', False))
                return jellyfin_recovery_page(connection, notice), 503
            return jsonify(error='Jellyfin is unreachable.'), 503
        session.clear()
        return jellyfin_login_page(str(exc)), 403
    if admin:
        account = jellyfin_owner_view(profile, verified)
    if not jellyfin_viewer_current(connection, account):
        return jellyfin_unavailable()
    g.jellyfin_connection = connection
    g.jellyfin_verified = verified
    g.jellyfin_account = account
    g.header_user = dict(id=uid, username=account['name'], thumb='', auth_type=kind,
                         session_version=profile['session_version'])
    g.keep_theme_mode = profile['theme_mode']
    g.keep_account_type = kind
    g.keep_identity_review = False


def jellyfin_unavailable(message='Keep couldn’t verify which titles are available. Please try again.'):
    if request.endpoint in ('home', 'kept'):
        return render_browse([], '', '', unavailable=message)
    return jsonify(error='Titles temporarily unavailable.'), 503


def jellyfin_viewer_current(connection, viewer):
    with closing(attribution_db()) as db:
        if not jellyfin_users.connection_current(db, connection):
            return False
        profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=?', (viewer['uid'],)).fetchone()
        if not profile or profile['status'] != 'active' or viewer['version'] != profile['session_version']:
            return False
        if viewer['owner']:
            return viewer['uid'] == 'jellyfin:' + connection['admin']['id']
        directory = jellyfin_users.read(db, connection['server']['id'])
        return viewer == jellyfin_users.view(profile, directory, 'jellyfin:' + connection['admin']['id'])


def jellyfin_catalog():
    return jellyfin_titles.Catalog(g.jellyfin_verified, APP_VERSION, connection_value('MAINTAINERR_URL'),
                                   get_collections(), g.jellyfin_account)


def jellyfin_lists(*, storage=None, providers=False):
    catalog = jellyfin_catalog()
    rows = catalog.browse(storage=storage, providers=providers)
    leaving, kept, schedules = {}, {}, {}
    for cid in get_collections():
        if cid not in catalog.collections:
            leaving[cid], kept[cid] = [], []
            continue
        schedules[cid] = catalog.collections[cid]['days']
        leaving[cid], kept[cid] = rows[cid]
    if not jellyfin_viewer_current(g.jellyfin_connection, g.jellyfin_account):
        raise JellyfinVerificationError('Library access changed.')
    return leaving, kept, schedules


@app.get('/api/title-details/<source>/jellyfin/<item_id>', endpoint='jellyfin_details')
@app.get('/<source>/artwork/jellyfin/<item_id>', endpoint='jellyfin_artwork')
def jellyfin_title(source, item_id):
    import title_details
    if not getattr(g, 'jellyfin_setup', False):
        return '', 404
    cid = request.args.get('collection', type=int)
    if not cid or not re.fullmatch('[a-f0-9]{32}', item_id):
        return '', 404
    artwork = request.endpoint == 'jellyfin_artwork'
    try:
        catalog = jellyfin_catalog()
        item = catalog.item(cid, source, item_id, details=not artwork)
        if not item:
            return '', 404
        if artwork:
            response = app.response_class(catalog.poster(item_id), mimetype='image/jpeg')
            response.headers['X-Content-Type-Options'] = 'nosniff'
        else:
            view = request.args.get('view')
            details = title_details.normalize(item['mediaData'])
            status = dict(state=source, days=None)
            if view != 'core':
                if source == 'leaving':
                    status['days'] = calculate_days_left(item['addDate'], catalog.collections[cid]['days'])
                else:
                    kept_title_status(cid, item, status)
                try:
                    catalog.status(cid, item_id, status)
                except (ValueError, TypeError, AttributeError, KeyError, OverflowError, requests.RequestException, OSError):
                    # Optional playback and forecast data cannot hide a verified Keep or its expiry.
                    pass
            if view == 'status':
                response = app.make_response(render_template('title_details_status.html',
                                                             details=details, title_status=status))
            else:
                if details['kind'] == 'tv':
                    try:
                        details['seasons'] = catalog.seasons(item_id)
                    except JellyfinVerificationError:
                        details['seasons'] = []
                response = render_title_details(details, source, item_id, cid, view, status,
                                                endpoint='jellyfin_details')
        if not jellyfin_viewer_current(g.jellyfin_connection, g.jellyfin_account):
            return '', 404
        response.headers['Cache-Control'] = 'private, no-store'
        return response
    except (JellyfinVerificationError, ValueError, requests.RequestException, OSError, RecursionError):
        return jellyfin_unavailable()


def jellyfin_change_current(connection, viewer, catalog):
    return (jellyfin_viewer_current(connection, viewer)
            and connection_settings.get('MAINTAINERR_URL', '').rstrip('/') == catalog.base
            and connection_settings.get('KEEP_COLLECTIONS') == connection_value('KEEP_COLLECTIONS')
            and time.monotonic() < catalog.deadline)


def jellyfin_keep_change():
    """Handle only the three authenticated browser actions, under keep_mutation_lock."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error='Invalid request'), 400
    cid, key = data.get('collectionId'), data.get('mediaId')
    add = request.endpoint == 'keep'
    remove = request.endpoint == 'remove_kept'
    duration = data.get('duration', 'temporary' if add else None)
    expected = data.get('exclusionId' if remove else 'membershipId')
    if (type(cid) is not int or cid not in get_collections() or not isinstance(key, str)
            or not re.fullmatch('[a-f0-9]{32}', key) or type(expected) is not int or expected <= 0
            or (not remove and duration not in ('temporary', 'indefinite'))):
        return jsonify(error='Invalid request'), 400
    viewer = g.jellyfin_account
    if not remove and duration == 'indefinite' and not (viewer['owner'] or viewer['indefinite']):
        return jsonify(error='Indefinite keeps require permission'), 403
    try:
        catalog = jellyfin_catalog()
        item = catalog.item(cid, 'leaving' if add else 'kept', key)
        if not item or item['id'] != expected:
            return jsonify(error='Title or library access changed. Refresh and try again.'), 404
        with closing(attribution_db()) as db:
            saved = jellyfin_titles.saved_binding(db, cid, key)
            keeper = db.execute('SELECT user_id FROM keep_attribution WHERE collection_id=? AND media_id=?',
                                (str(cid), key)).fetchone()
        if not add and not (viewer['owner'] or viewer['remove'] or (keeper and keeper[0] == viewer['uid'])):
            return jsonify(error='Only the keeper or a Keep manager can change this Keep.'), 403

        group = catalog.group(cid)
        if add:
            if saved or keeper or catalog.exclusion(group, key) is not None:
                return jsonify(error='Keep protection changed. Refresh and try again.'), 409
        else:
            binding = catalog.confirm_scope(group, item)
            if saved and saved != binding:
                return jsonify(error='Keep protection changed. Refresh and try again.'), 409
        if not jellyfin_change_current(g.jellyfin_connection, viewer, catalog):
            return jsonify(error='Account or library access changed. Refresh and try again.'), 403

        title = item['mediaData']['title']
        label = catalog.collections[cid]['title']
        if add:
            days = temporary_keep_days() if duration == 'temporary' else None
            binding = catalog.protect(group, key)
            if not jellyfin_change_current(g.jellyfin_connection, viewer, catalog):
                return jsonify(error='Account or library access changed. Refresh and try again.'), 403
            actor = dict(id=viewer['uid'], username=viewer['name'])
            record_keeper(cid, key, actor, duration, days=days, binding=binding)
            cancel_queued_notifications(cid, key)
            catalog.remove_membership(group, key, binding[-1])
            term = f"for {days} {'day' if days == 1 else 'days'}" if days else 'indefinitely'
            activity = log_activity('keep-added', f'Kept {title} {term} from {label}')
            queue_keep_action(activity, 'KEEP_ADDED' if days else 'KEEP_INDEFINITE', cid, item, title, days)
            return jsonify(status='protected', duration=duration, durationDays=days)
        if remove:
            catalog.release(group, key, expected)
            with closing(attribution_db()) as db, db:
                jellyfin_titles.forget(db, cid, key)
            activity = log_activity('keep-removed', f'Removed {title} from Kept in {label}')
            queue_keep_action(activity, 'KEEP_REMOVED', cid, item, title)
            return jsonify(status='removed')
        return set_keep_duration(cid, key, duration, item, binding=binding)
    except jellyfin_titles.LibraryAccessChanged:
        return jsonify(error='Your Jellyfin library access changed. Refresh to see available titles.'), 403
    except (ValueError, JellyfinVerificationError, requests.RequestException, RecursionError, OSError):
        return jsonify(error='Keep could not confirm the change. Refresh and try again.'), 502


def jellyfin_management_services():
    return {name: connection_settings.connection_fingerprint(name, connection_value)
            for name in ('radarr', 'sonarr') if connection_settings.configured(name, connection_value)}


def jellyfin_management_current():
    """Reject local permission or root changes during remote title checks."""
    current = connection_settings.snapshot()
    if any(current.get(key, globals().get(key, '')) != connection_value(key) for key in
           ('SEERR_URL', 'SEERR_API_KEY', 'RADARR_URL', 'RADARR_API_KEY', 'SONARR_URL',
            'SONARR_API_KEY', 'MAINTAINERR_URL', 'KEEP_COLLECTIONS')):
        return False
    viewer = g.jellyfin_account
    folders, original = g.manager_policy
    with closing(attribution_db()) as db:
        profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=?', (viewer['uid'],)).fetchone()
        policy = jellyfin_users.management_policy(db, jellyfin_management_services(), folders)
        return bool(profile and original == jellyfin_users.management_state(db, profile, viewer, policy))


def jellyfin_manager_access(*, fresh=False):
    """Resolve manager roots independently of Plex and only for this signed-in viewer."""
    if not fresh and 'manager_access' in g:
        return g.manager_access
    g.manager_access = None
    viewer = g.jellyfin_account
    services = jellyfin_management_services()
    if not services:
        return None
    connection = g.jellyfin_connection
    verified = dict(g.jellyfin_verified)
    try:
        if fresh:
            refresh_jellyfin(verified)
            if verified['admin']['libraries'] != g.jellyfin_verified['admin']['libraries']:
                return None
        if not jellyfin_viewer_current(connection, viewer):
            return None
        with closing(attribution_db()) as db:
            if not any(row[0] in services for row in db.execute('SELECT DISTINCT service FROM media_libraries')):
                return None
            client = JellyfinClient(connection['url'], APP_VERSION, connection['device'])
            folders = client.management_sections(verified['admin'])
            policy = jellyfin_users.management_policy(db, services, folders)
            profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=?', (viewer['uid'],)).fetchone()
            if not profile or profile['auth_type'] != ('local' if viewer['local'] else 'jellyfin'):
                return None
            state = jellyfin_users.management_state(db, profile, viewer, policy)
        access = jellyfin_titles.ManagerAccess(verified, APP_VERSION, viewer, state)
        if jellyfin_viewer_current(connection, viewer):
            g.manager_policy = folders, state
            g.manager_access = access
    except (JellyfinVerificationError, ValueError, sqlite3.Error):
        # An optional manager or unverified folder must not block browsing.
        return None
    return g.manager_access


def refresh_directory(db):
    server = g.jellyfin_connection['server']['id']
    verified = g.jellyfin_verified['admin']
    directory = jellyfin_users.read(db, server)
    if request.method == 'POST' or not directory['fresh'] or directory['libraries'] != verified['libraries']:
        directory = jellyfin_users.sync(db, g.jellyfin_connection, APP_VERSION, verified=verified)
    return directory


def checked_directory(db):
    directory = jellyfin_users.read(db, g.jellyfin_connection['server']['id'])
    if (not directory['fresh'] or directory['libraries'] != g.jellyfin_verified['admin']['libraries']
            or not jellyfin_users.connection_current(db, g.jellyfin_connection)):
        raise ValueError('Library access changed. Refresh and try again.')
    return directory


def jellyfin_user_settings():
    denied = require_owner() or (require_form_csrf() if request.method == 'POST' else None)
    if denied:
        return denied
    connection = g.jellyfin_connection
    verified = g.jellyfin_verified['admin']
    owner = owner_id()
    status, message = 200, session.pop('jellyfin_notice', '')
    with closing(attribution_db()) as db:
        try:
            directory = refresh_directory(db)
        except JellyfinVerificationError as exc:
            return str(exc), 409
        services = jellyfin_management_services()
        folders = {}
        if services and directory['fresh'] and any(
                row[0] in services for row in db.execute('SELECT DISTINCT service FROM media_libraries')):
            try:
                client = JellyfinClient(connection['url'], APP_VERSION, connection['device'])
                folders = client.management_sections(verified)
            except JellyfinVerificationError:
                # Optional management cannot prevent other user edits or directory sync.
                folders = {}
        if not directory['fresh']:
            message = 'Keep couldn’t verify Jellyfin users. Library access is paused until the next successful sync.'
            status = 503
        elif request.method == 'POST':
            try:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    directory = checked_directory(db)
                    policy = jellyfin_users.management_policy(db, services, folders)
                    link, message = edit_jellyfin_users(db, owner, directory, policy)
            except sqlite3.IntegrityError:
                message, status = 'That email address is already in use.', 400
            except ValueError as exc:
                message, status = str(exc), 400
            else:
                if link:
                    try:
                        token = issue_local_setup(link, reset=request.endpoint == 'update_user_access')
                        if not email_enabled():
                            return private_setup_link(token)
                        message = 'Email sent with a private password link.'
                    except (LookupError, ValueError, OSError, smtplib.SMTPException):
                        message = 'The account was saved. Check email settings and request a new password link.'
                session['jellyfin_notice'] = message
                return redirect('/settings/users')
        profiles = db.execute("""SELECT plex_id, auth_type, status, plex_username, full_name, display_name,
            email, last_seen_at, invite_expires_at, password_hash != '' AS password_hash,
            session_version, can_remove_any, can_keep_indefinitely, can_delete_media, can_delete_any, local_sections
            FROM user_profiles WHERE auth_type IN ('jellyfin','local')
            ORDER BY plex_id=? DESC, lower(coalesce(nullif(full_name,''),nullif(display_name,''),plex_username))""",
                              (owner,))
        policy = jellyfin_users.management_policy(db, services, folders)
        accounts = [jellyfin_editor(db, profile, directory, owner, policy) for profile in profiles]
    sections = {k: dict(library_key=k, name=v['name'], service='Jellyfin')
                for k, v in directory['libraries'].items()} if directory['fresh'] else {}
    seerr_enabled = connection_settings.configured('seerr', connection_value)
    return render_admin_list(section='users', section_title='Users', owner_plex_id=owner,
        admin_active_path='/settings/users', users=accounts,
        policy=dict(sections=sections, services=services, matches=policy['matches'], seerr=seerr_enabled),
        requester=local_requester_options() if seerr_enabled else None,
        checked_label=relative_timestamp(datetime.fromtimestamp(directory['verified'], timezone.utc).isoformat())
                      if directory['fresh'] else '',
        directory=directory, revision=jellyfin_users.revision(directory, management=policy if services else None),
        notice=message if status == 200 else '', settings_error=message if status != 200 else '',
        email_delivery_enabled=email_enabled(), csrf_token=get_csrf_token()), status


def library_count_label(count):
    if count is None:
        return '—'
    return '1 library' if count == 1 else f'{count} libraries'


def jellyfin_editor(db, profile, directory, owner, policy):
    account = jellyfin_users.view(profile, directory, owner)
    management = jellyfin_users.management_state(db, profile, account, policy)
    user = dict(profile)
    invite = invite_expiry_label(profile['invite_expires_at'])
    count = len(account['effective']) if directory['fresh'] else None
    user.update(is_owner=account['owner'], version=jellyfin_users.revision(directory, account, management),
                library_label=library_count_label(count),
                filter_status='disabled' if account['state'] == 'disabled' else profile['status'],
                library_grants=account['selected'], management_libraries=[],
                last_seen_label=relative_timestamp(profile['last_seen_at']) if profile['last_seen_at'] else 'Never signed in',
                invite_label=invite, expired=profile['status']=='pending' and invite=='Setup link expired',
                access_label=profile['status'].title(), access_tone='on' if profile['status']=='active' else 'off',
                editable=account['state']=='active' and directory['fresh'])
    if management and not account['local']:
        user['management_libraries'] = management['libraries']
        user['library_grants'] = set(jellyfin_users.management_grants(management))
        user['library_auto'] = management['mode'] == 'auto' and bool(user['library_grants'])
        if user['library_auto']:
            user['can_delete_media'] = True
    if account['state'] != 'active' and not account['owner'] and profile['status'] != 'disabled':
        user['access_tone'] = 'warn'
        user['access_label'] = {'missing':'No Jellyfin access', 'disabled':'Disabled in Jellyfin',
                                'restricted':'Restricted in Jellyfin'}.get(account['state'], 'Unverified')
    if profile['status']=='pending':
        user['access_tone'] = 'warn'
    return user


def edit_jellyfin_users(db, owner, directory, policy):
    form = request.form
    action = form.get('action')
    if request.endpoint == 'sync_jellyfin_users':
        if action != 'sync':
            raise ValueError('Choose a valid action.')
        return None, 'Jellyfin users synced.'
    if request.endpoint == 'create_local_user':
        action = 'invite'
    elif request.endpoint == 'save_user_settings':
        action = 'save'
    elif request.endpoint == 'update_user_access':
        if action not in ('invite', 'disable', 'enable'):
            raise ValueError('Choose a valid action.')
        if action == 'invite':
            action = 'reset'
    if action == 'invite':
        if form.get('revision') != jellyfin_users.revision(directory, management=policy if policy['services'] else None):
            raise ValueError('Settings changed. Review the latest selections and try again.')
        name = ' '.join(form.get('full_name', '').split())
        address = form.get('email', '').strip().lower()
        if not name or len(name) > 120 or not valid_email_address(address):
            raise ValueError('Enter a name and a valid email address.')
        uid = 'local:' + uuid.uuid4().hex
        db.execute("""INSERT INTO user_profiles(plex_id,email,full_name,auth_type,status,local_sections)
                      VALUES (?,?,?,'local','pending','[]')""", (uid, address, name))
    else:
        uid = request.view_args.get('plex_id') or request.view_args.get('user_id')
    profile = db.execute("SELECT * FROM user_profiles WHERE plex_id=? AND auth_type IN ('jellyfin','local')",
                         (uid,)).fetchone()
    if not profile or (uid == owner and action != 'save'):
        raise ValueError('Choose a member account.')
    account = jellyfin_users.view(profile, directory, owner)
    management = jellyfin_users.management_state(db, profile, account, policy)
    if action != 'invite' and form.get('editor_version') != jellyfin_users.revision(directory, account, management):
        raise ValueError('Access changed. Review the latest selections and try again.')
    if action in ('save', 'invite'):
        full = ' '.join(form.get('full_name', profile['full_name']).split())
        display = ' '.join(form.get('display_name', profile['display_name']).split())
        if len(full) > 120 or len(display) > 60 or (action == 'invite' and not display):
            raise ValueError('Enter a valid name and display name.')
        if not account['owner']:
            linked = False
            if account['local'] and connection_settings.configured('seerr', connection_value):
                save_local_requester(db, seerr_store(), uid)
                linked = bool(db.execute('SELECT 1 FROM seerr_links WHERE keep_id=? AND scope=?',
                                         (uid, seerr.namespace(connection_value))).fetchone())
            jellyfin_users.save(db, directory, account, form, management, linked=linked)
        db.execute('UPDATE user_profiles SET full_name=?, display_name=? WHERE plex_id=?', (full, display, uid))
        return uid if action == 'invite' else None, 'Permissions saved.'
    if action in ('enable', 'disable'):
        status = 'disabled' if action == 'disable' else (
            'pending' if account['local'] and not profile['password_hash'] else 'active')
        db.execute("""UPDATE user_profiles SET status=?, session_version=session_version+1,
                      invite_token_hash=NULL, invite_expires_at=NULL WHERE plex_id=?""", (status, uid))
        return None, 'Keep sign-in updated.'
    if action == 'reset' and account['local'] and profile['status'] != 'disabled':
        return uid, ''
    raise ValueError('Choose a valid action.')


def pairing_revision(connection, getter):
    # This stays in the server-side challenge. A later sign-in, edit or change
    # in collection selection invalidates an outstanding approval.
    return bootstrap_digest(json.dumps([connection, getter('MAINTAINERR_URL'),
                                        getter('KEEP_COLLECTIONS')], sort_keys=True))


def verify_selected_collections(address, verified, selection):
    available = verified_collections(address, verified)
    selected = json.loads(selection or '{}')
    if not isinstance(selected, dict) or not selected or any(
            cid not in available or available[cid]['title'] != name for cid, name in selected.items()):
        raise PairingError('A selected collection is missing or changed. Check Maintainerr and try again.')


def reconnect_notice(message, *, error=True):
    if error and not session.get('jellyfin_owner'):
        return jellyfin_recovery_page(message=message), 400
    session['jellyfin_reconnect'] = (message, error)
    return redirect('/settings/connections?open=jellyfin#jellyfin')


def begin_jellyfin_reconnect(connection, *, recovery=False):
    denied = require_form_csrf() or persistent_rate_limit('jellyfin-reconnect', 6, 60)
    if denied:
        return denied
    try:
        url = service_url_from_form('JELLYFIN_SERVER_URL', request.form, connection['url'])
        if url is None:
            if recovery:
                raise PairingError('Enter the new Jellyfin address.')
            url = connection['url']
        return start_jellyfin_setup(None, reconnect=connection, address=url, recovery=recovery)
    except ValueError as exc:
        if getattr(g, 'jellyfin_connection', None):
            raise  # An authenticated editor can show errors in the full Connections page.
        message = str(exc) if isinstance(exc, PairingError) else 'Enter a valid Jellyfin address.'
        return jellyfin_recovery_page(None if recovery else connection, message), 400


def start_jellyfin_setup(code, *, reconnect=None, address=None, recovery=False, setup=None, change=None):
    if setup:
        saved = None
        url = setup['jellyfin_url']
    elif reconnect:
        saved = reconnect
        url = address
    elif code is None:
        saved = onboarding.jellyfin_connection()
        url = saved['url']
    else:
        saved = None
        url = request.form.get('jellyfin_url', '').strip()
    binding = session.setdefault('jellyfin_binding', secrets.token_urlsafe(32))
    try:
        client = JellyfinClient(url, APP_VERSION)
        server = client.identify()
        if saved and server['id'] != saved['server']['id']:
            raise JellyfinVerificationError('Jellyfin server identity changed. Check the connection.')
    except JellyfinVerificationError as error:
        if reconnect:
            raise PairingError(str(error)) from None
        if saved:
            message = ('Keep couldn’t reach Jellyfin. Try again shortly or contact the Keep owner.'
                       if isinstance(error, JellyfinUnreachable) else str(error))
            return jellyfin_login_page(message, recovery=True), 400
        return setup_start(str(error), 'jellyfin'), 400

    data = dict(url=client.url, device=client.device, server=server)
    if saved:
        data['owner'] = owner_id()
        if reconnect:
            data['reconnect'] = pairing_revision(saved, connection_value)
            data['recovery'] = recovery
    else:
        data['bootstrap'] = setup['bootstrap'] if setup else bootstrap_digest(code)
    if change:
        data['change'] = change
    message = ''
    try:
        data.update(client.initiate())
    except JellyfinVerificationError:
        message = 'Quick Connect is unavailable. Sign in with your Jellyfin username and password.'
    key = onboarding.put_flow(binding, 'jellyfin-setup', data)
    return jellyfin_challenge(key, data, message)


def jellyfin_challenge(key, data, message=''):
    return render_template('setup.html', mode='jellyfin', csrf_token=get_csrf_token(),
                           key=key, server=data['server'], jellyfin_url=data['url'],
                           code=data.get('code'), message=message, returning='owner' in data,
                           reconnect='reconnect' in data, recovery=data.get('recovery', False))


def finish_jellyfin_reconnect(client, data, result):
    def guard(saved):
        if pairing_revision(saved, connection_settings.get) != data['reconnect']:
            raise PairingError('The connection changed during sign-in. Start again from Connections.')

    try:
        if 'member' in result:
            raise PairingError('Sign in with the Jellyfin owner account that set up Keep.')
        verify_selected_collections(connection_value('MAINTAINERR_URL'), dict(data, admin=result),
                                    connection_value('KEEP_COLLECTIONS'))
        previous = onboarding.renew_jellyfin(data, result, guard=guard)
        if not previous:
            raise PairingError('Keep could not verify the original owner and server. Start again.')
    except (sqlite3.Error, ValueError) as exc:
        saved = onboarding.jellyfin_connection()
        if not saved or result['token'] != saved['admin']['token']:
            try:
                client.logout(result['token'])
            except JellyfinVerificationError as error:
                return reconnect_notice(str(error))
        return reconnect_notice(str(exc) if isinstance(exc, PairingError) else
                                'Jellyfin settings could not be saved. Try again.')
    notice = 'Jellyfin reconnected. Keep verified your selected collections.'
    if previous['admin']['token'] != result['token']:
        try:
            client.retire_previous_device(data['server']['id'], result, previous.get('device'))
        except JellyfinVerificationError:
            app.logger.warning('Could not confirm sign-out of the previous Keep device. Review Jellyfin Devices.')
            notice = 'Jellyfin reconnected. Keep couldn’t confirm the old device signed out. Review Devices in Jellyfin.'
    if data.get('recovery'):
        session.clear()
        session['jellyfin_owner'] = data['owner']
    log_activity('configuration-updated', 'Reconnected Jellyfin',
                 actor=dict(id=data['owner'], username=result['name']))
    return reconnect_notice(notice, error=False)


@app.post('/setup/jellyfin')
def verify_jellyfin_setup():
    error = require_form_csrf()
    if error:
        return error
    returning = getattr(g, 'jellyfin_setup', False)
    if owner_id() and not returning:
        return redirect('/login')
    action = request.form.get('action')
    if action not in ('poll', 'check', 'password'):
        return 'Invalid setup action.', 400
    polling = action == 'poll'
    limited = persistent_rate_limit('jellyfin-poll' if polling else 'jellyfin-verify', 30 if polling else 6, 60)
    if limited:
        return limited

    key = request.form.get('flow', '')
    binding = session.get('jellyfin_binding', '')
    flow = onboarding.take_flow(key, binding, consume=False)
    if returning:
        if not flow or flow[0] != 'jellyfin-setup' or flow[1].get('owner') != owner_id():
            return jellyfin_login_page('This sign-in expired. Please try again.'), 400
    elif not flow or flow[0] != 'jellyfin-setup' or not onboarding.valid_digest(flow[1].get('bootstrap', '')):
        return setup_start('This setup session expired. Enter a current setup code.', 'jellyfin'), 400
    data = flow[1]
    change = data.get('change')
    if change and not valid_address_login(change):
        return 'This address change expired. Open your current Keep address.', 409
    reconnect = 'reconnect' in data
    if reconnect:
        # Only a server-side challenge issued with a one-time recovery code can
        # finish without an existing owner session. Login switches cancel it.
        if data.get('recovery'):
            authorized = not (session.get('jellyfin_owner') or session.get('jellyfin_member') or session.get('plex_user'))
        else:
            authorized = session.get('jellyfin_owner') == data.get('owner')
        if not returning or not authorized:
            return 'Only the Keep owner can reconnect Jellyfin.', 403
    if reconnect and pairing_revision(onboarding.jellyfin_connection(), connection_value) != data['reconnect']:
        return ('', 409) if polling else reconnect_notice('The connection changed. Start again from Connections.')
    client = JellyfinClient(data['url'], APP_VERSION, data['device'])
    try:
        if reconnect and not polling and client.identify()['id'] != data['server']['id']:
            raise JellyfinVerificationError('Jellyfin server identity changed. Check the connection.')
        if action in ('poll', 'check'):
            if not data.get('secret'):
                raise QuickConnectUnavailable()
            approved = client.approved(data['secret'])
            if polling:
                return ('', 200 if approved else 204)
            if not approved:
                return jellyfin_challenge(key, data, 'Approval is still pending. Check the code in Jellyfin and try again.')
            credentials = {'secret': data['secret']}
        else:
            credentials = {name: request.form.get(name, '') for name in ('username', 'password')}
        # Only the first submission may exchange this challenge. Ignore posted server details.
        if not onboarding.take_flow(key, binding) or (not returning and not onboarding.valid_digest(data['bootstrap'])):
            if returning:
                return jellyfin_login_page('Please sign in again.'), 400
            return setup_start('This setup session ended. Start again.', 'jellyfin'), 400
        result = client.authenticate(data['server']['id'], owner=data.get('owner'), **credentials)
    except JellyfinVerificationError as exc:
        if polling:
            return '', 409
        if isinstance(exc, QuickConnectUnavailable) and (returning or onboarding.valid_digest(data['bootstrap'])):
            # Let the operator use a password without repeating the installer code.
            data.pop('code', None)
            data.pop('secret', None)
            retry = onboarding.put_flow(binding, 'jellyfin-setup', data)
            return jellyfin_challenge(retry, data, str(exc)), 400
        if reconnect:
            return reconnect_notice(str(exc))
        if returning:
            return jellyfin_login_page(str(exc)), 400
        return setup_start(str(exc), 'jellyfin', data['url']), 400
    if reconnect:
        return finish_jellyfin_reconnect(client, data, result)
    if returning and change:
        saved = onboarding.jellyfin_connection()
        # Keep this verification separate from the server's paired device.
        if result['token'] != saved['admin']['token']:
            try:
                client.logout(result['token'])
            except JellyfinVerificationError:
                return 'Jellyfin could not close the verification session. Your address is unchanged.', 400
        if ('member' in result or 'jellyfin:' + result['id'] != change['owner']
                or saved['server']['id'] != data['server']['id'] or saved['url'] != data['url']):
            return 'Sign in with the Keep owner’s Jellyfin account. Your address is unchanged.', 403
        try:
            onboarding.change_address(change)
        except ValueError as error:
            return str(error), 409
        session.clear()
        session['jellyfin_owner'] = owner_id()
        return address_saved()
    if returning:
        if 'member' in result:
            return jellyfin_member_login(client, data, result)
        previous = onboarding.renew_jellyfin(data, result)
        if previous is None:
            try:
                client.logout(result['token'])
            except JellyfinVerificationError as exc:
                return jellyfin_login_page(str(exc)), 400
            return jellyfin_login_page('Sign in with the Jellyfin account that set up Keep.'), 403
        if previous['admin']['token'] != result['token']:
            end_jellyfin_session(previous)
        session.clear()
        session['jellyfin_owner'] = owner_id()
        return redirect('/')
    if not onboarding.valid_digest(data['bootstrap']):
        try:
            client.logout(result['token'])
        except JellyfinVerificationError as exc:
            return setup_start(str(exc), 'jellyfin'), 400
        return setup_start('This setup session ended. Start again.', 'jellyfin'), 400
    data.pop('secret', None)
    data.pop('code', None)
    data['admin'] = result
    return show_pairing('jellyfin', data)


def refresh_jellyfin(data):
    client = JellyfinClient(data['url'], APP_VERSION, data['device'])
    if client.identify()['id'] != data['server']['id']:
        raise JellyfinVerificationError('The Jellyfin server changed. Start again and check its address.')
    admin = data['admin']
    data['admin'] = client.admin(data['server']['id'], admin['id'], admin['token'])


def end_jellyfin_session(data):
    try:
        client = JellyfinClient(data['url'], APP_VERSION, data['device'])
        if client.identify()['id'] != data['server']['id']:
            app.logger.warning('Jellyfin server changed. Check for old Keep sessions in Jellyfin Devices.')
            return False
        client.logout(data['admin']['token'])
        return True
    except JellyfinVerificationError:
        app.logger.warning('Could not close a previous Keep session. Review Jellyfin Devices.')
        return False


def cancel_jellyfin_pairing():
    key = session.pop('pending_jellyfin', '')
    if key:
        pending = onboarding.take_flow(key, session.get('jellyfin_binding', ''))
        if pending and pending[0] == 'pair-jellyfin':
            end_jellyfin_session(pending[1])


def plex_pairing():
    return dict(owner=owner_id(), url=connection_value('PLEX_SERVER_URL'),
                server={'name': session.get('setup_plex_name') or 'Plex Media Server',
                        'id': connection_value('PLEX_MACHINE_IDENTIFIER')},
                fingerprint=connection_settings.connection_fingerprint('plex', connection_value))


def plex_setup_libraries(data):
    from service_discovery import read_service
    deadline = time.monotonic() + 4
    headers = {**plex_headers(), 'Accept': 'application/xml', 'X-Plex-Token': connection_value('PLEX_ADMIN_TOKEN')}

    def read(url):
        return ET.fromstring(read_service(url, headers, deadline=deadline))

    try:
        return plex_library_access.setup_libraries(data['server']['id'], data['url'], read)
    except ValueError:
        # The preview grants no permissions. Setup still verifies Plex and Maintainerr on submit.
        return None


def show_pairing(provider, data, *, message='', selected=()):
    binding = session.setdefault('jellyfin_binding' if provider == 'jellyfin' else 'pair_binding', secrets.token_urlsafe(32))
    key = onboarding.put_flow(binding, 'pair-' + provider, data)
    if provider == 'jellyfin':
        session['pending_jellyfin'] = key
    admin = data.get('admin', {})
    return render_template('setup.html', mode='collections' if data.get('choices') else 'pair',
        key=key, csrf_token=get_csrf_token(), provider=provider, server=data['server'],
        account=admin.get('name') or (session.get('plex_user') or {}).get('username'),
        libraries=admin.get('libraries', data.get('libraries')),
        maintainerr_url=data.get('address', connection_value('MAINTAINERR_URL')),
        address_managed='MAINTAINERR_URL' in os.environ,
        choices=data.get('choices', {}), selected=selected, message=message)


def setup_selection(choices):
    selected = request.form.getlist('collection')
    if not selected:
        raise PairingError('Select at least one collection to finish setup.')
    if len(set(selected)) != len(selected) or any(key not in choices for key in selected):
        raise PairingError('Choose collections from this list.')
    return selected


def save_pairing(provider, data, selected):
    values = {'MAINTAINERR_URL': data['address'],
              'KEEP_COLLECTIONS': validate_setting('KEEP_COLLECTIONS', json.dumps(selected))}
    for key in list(values):
        if key in os.environ and values.pop(key) != connection_value(key):
            raise PairingError('This selection differs from the server’s managed configuration. Check the installation settings.')
    if email_enabled():
        try:
            test_smtp_connection()
        except (ValueError, OSError, smtplib.SMTPException):
            raise PairingError('Check the configured email service before finishing setup.') from None

    def guard(db):
        if provider == 'plex':
            if (not current_owner_session() or
                    connection_settings.connection_fingerprint('plex', connection_settings.get) != data['fingerprint']):
                raise PairingError('The Plex connection changed. Return to setup to verify it again.')
        onboarding.finish_pairing(db, provider, data)

    connection_settings.save(values, guard=guard)


@app.post('/setup/maintainerr')
def pair_maintainerr():
    denied = require_form_csrf() or persistent_rate_limit('pair-maintainerr', 15, 60)
    if denied:
        return denied
    provider = 'plex' if owner_id() else 'jellyfin'
    if provider == 'plex' and (not current_owner_session() or not onboarding.pending()):
        return redirect('/setup')
    key = request.form.get('flow', '')
    flow = onboarding.take_flow(key, session.get('jellyfin_binding' if provider == 'jellyfin' else 'pair_binding', ''))
    if not flow or flow[0] != 'pair-' + provider:
        return redirect('/setup')
    data = flow[1]
    if provider == 'jellyfin':
        if data.get('change') and not valid_address_login(data['change']):
            end_jellyfin_session(data)
            return 'This address change expired. Open your current Keep address.', 409
        if not onboarding.valid_digest(data['bootstrap']):
            end_jellyfin_session(data)
            return setup_start('This setup code expired. Enter a current code.', provider), 400
    elif data['owner'] != owner_id() or data['fingerprint'] != plex_pairing()['fingerprint']:
        return redirect('/setup')
    action = request.form.get('action')
    selected = []
    try:
        if action == 'edit':
            data.pop('choices', None)
            return show_pairing(provider, data)
        if action == 'discover':
            address = (connection_value('MAINTAINERR_URL') if 'MAINTAINERR_URL' in os.environ
                       else request.form.get('maintainerr_url', ''))
            try:
                address = validate_setting('MAINTAINERR_URL', address)
                if not address:
                    raise ValueError
            except ValueError:
                raise PairingError('Enter a valid HTTP or HTTPS address without credentials or a query.') from None
            data['address'] = address
            data.pop('choices', None)
        elif action == 'finish' and data.get('choices'):
            selected = setup_selection(data['choices'])
            if provider == 'jellyfin':
                refresh_jellyfin(data)
            else:
                test_plex(data['url'], connection_value('PLEX_ADMIN_TOKEN'), data['server']['id'])
        else:
            raise PairingError('Check the Maintainerr address before selecting collections.')

        choices = paired_collections(data['address'], provider, data['server']['id'],
                                     data.get('admin', {}).get('libraries', data.get('libraries')))
        if action == 'discover':
            data['choices'] = choices
            return show_pairing(provider, data, selected={str(cid) for cid in get_collections()}
                                if 'KEEP_COLLECTIONS' in os.environ else ())
        if any(data['choices'][cid] != choices.get(cid) for cid in selected):
            selected = [cid for cid in selected if data['choices'][cid] == choices.get(cid)]
            data['choices'] = choices
            raise PairingError('The available collections changed. Review your selections and try again.')
        titles = {cid: choices[cid]['title'] for cid in selected}
        save_pairing(provider, data, titles)
    except (PairingError, JellyfinVerificationError) as exc:
        return show_pairing(provider, data, message=str(exc), selected=selected), 400
    except (ValueError, requests.RequestException, ET.ParseError, OSError, sqlite3.Error):
        return show_pairing(provider, data, message='Setup could not be saved. Check your connections and try again.',
                            selected=selected), 400
    if provider == 'jellyfin':
        session.clear()
        session['jellyfin_owner'] = 'jellyfin:' + data['admin']['id']
    else:
        session.pop('setup_plex_name', None)
        _settings_snapshot.set(connection_settings.snapshot())
        queue_mapping_checks(('radarr', 'sonarr'))
    return render_template('setup.html', mode='complete', provider=provider, server=data['server'],
                           account=data.get('admin', {}).get('name'), collections=titles,
                           plex_url=data['url'], plex_configured=True,
                           maintainerr_url=data['address'], email=email_enabled())


@app.get('/keep-address/check/<key>')
def address_probe(key):
    return keep_address.probe(onboarding, key)


def address_login(setup, change=None):
    if setup:
        if not onboarding.valid_digest(setup['bootstrap']):
            return setup_start('Enter a current setup code to continue.'), 400
        if setup['provider'] == 'jellyfin':
            return start_jellyfin_setup(None, setup=setup, change=change)
        return begin_plex_flow('bootstrap', {'bootstrap': setup['bootstrap'], 'change': change})
    if owner_id().startswith('jellyfin:'):
        return start_jellyfin_setup(None, change=change)
    return begin_plex_flow('address', {'change': change})


@app.route('/keep-address/start', methods=['GET', 'POST'])
def address_start():
    if request.method == 'GET':
        # The one-use handoff travels in the fragment, never a request URL.
        return render_template('keep_address_start.html')
    flow = keep_address.take_handoff(onboarding, request.environ['keep.address'])
    if not flow:
        return 'This address change expired. Start again at your current Keep address.', 400
    return address_login(flow['setup'], flow['change'])


def address_error(message, status):
    if request.form.get('action') != 'continue':
        return jsonify(error=message), status
    installed = bool(owner_id())
    return render_auth_page(title='Keep address unchanged', message=message,
                            button_label='Back to General' if installed else 'Back to setup',
                            button_url='/settings/general' if installed else '/setup', footnote=''), status


@app.post('/keep-address')
def edit_address():
    denied = require_form_csrf() or persistent_rate_limit('keep-address', 30, 60)
    if denied:
        return denied
    state = request.environ['keep.address']
    if request.form.get('revision') != state['revision'] or not keep_address.matches_host(state['url']):
        return address_error('Open the current Keep address and try again.', 409)
    owner = owner_id()
    setup = None
    if owner:
        if not current_owner_session():
            return 'Only the Keep owner can change the address.', 403
    else:
        flow = onboarding.take_flow(session.get('address_setup', ''), get_csrf_token(), consume=False)
        if not flow or flow[0] != 'address-setup' or not onboarding.valid_digest(flow[1]['bootstrap']):
            return address_error('Setup expired. Go back and enter a current setup code.', 403)
        setup = flow[1]
    try:
        target = keep_address.proposed(state, request.form.get('mode'), request.form.get('public_url', ''))
    except ValueError:
        return address_error('Enter an HTTPS domain without a path, query or password.', 400)
    action = request.form.get('action')
    if action == 'test':
        return keep_address.challenge(onboarding, state, target, get_csrf_token())
    current = keep_address.view(state)['current']
    if setup and target == current and action == 'continue':
        return address_login(setup)
    if action not in ('verify', 'continue') or not keep_address.verified(
            onboarding, state, target, get_csrf_token(), consume=action == 'continue'):
        return address_error('Test this address again before continuing.', 400)
    if action == 'verify':
        return jsonify(target=target)
    if target == current:
        return redirect('/settings/general')
    return keep_address.handoff(onboarding, state, target, owner, setup)


def valid_address_login(change):
    state = request.environ['keep.address']
    return (change == session.get('address_pending') and change['owner'] == owner_id()
            and change['revision'] == state['revision'] and change['base'] == state['base']
            and change['expires'] > time.time() and keep_address.matches_host(change['target']))


def address_saved():
    log_activity('configuration-updated', 'Changed the Keep address')
    session['general_notice'] = 'Keep address updated.'
    return redirect('/settings/general')


@app.route('/setup', methods=['GET', 'POST'])
def setup():
    if owner_id():
        if not is_owner():
            return redirect('/login')
        if not onboarding.pending():
            return redirect('/settings/connections')
        message = ''
        missing_configuration = setup_missing_configuration()
        if request.method == 'POST':
            error = require_form_csrf()
            if error:
                return error
            try:
                if missing_configuration:
                    raise ValueError('Required setup settings are missing')
                test_plex(connection_value('PLEX_SERVER_URL'), connection_value('PLEX_ADMIN_TOKEN'), connection_value('PLEX_MACHINE_IDENTIFIER'))
                collections = discover_collections(connection_value('MAINTAINERR_URL'),
                                                   plex_id=connection_value('PLEX_MACHINE_IDENTIFIER'))
                if not get_collections() or any(cid not in collections for cid in get_collections()):
                    raise ValueError('Select current collections')
                if email_enabled():
                    test_smtp_connection()
                onboarding.finish()
                queue_mapping_checks(('radarr', 'sonarr'))
                return render_template('setup.html', mode='complete', csrf_token=get_csrf_token(),
                    collections=get_collections(), email=email_enabled(),
                    plex_configured=True,
                    plex_url=connection_value('PLEX_SERVER_URL'),
                    maintainerr_url=connection_value('MAINTAINERR_URL'))
            except (ValueError, requests.RequestException, ET.ParseError, smtplib.SMTPException, OSError):
                message = ('Review the setup checklist and save the missing settings before finishing.' if missing_configuration else
                           'Verification failed. Check your services and selected Maintainerr collections before finishing.')
        if request.method == 'GET' and all(connection_value(name) for name in PLEX_FIELDS) and (
                not connection_value('MAINTAINERR_URL') or not get_collections()):
            data = plex_pairing()
            data['libraries'] = plex_setup_libraries(data)
            return show_pairing('plex', data)
        return render_template('setup.html', mode='summary', csrf_token=get_csrf_token(),
                               message=message, missing_configuration=missing_configuration,
                               collections=get_collections(), email=email_enabled(),
                               plex_configured=all(connection_value(name) for name in PLEX_FIELDS),
                               plex_url=connection_value('PLEX_SERVER_URL'),
                               maintainerr_url=connection_value('MAINTAINERR_URL'))
    if request.method == 'GET':
        cancel_jellyfin_pairing()
        session.pop('jellyfin_binding', None)
        return setup_start()
    error = require_form_csrf() or persistent_rate_limit('bootstrap', 5, 60)
    if error:
        return error
    provider = request.form.get('provider', 'plex')
    if provider not in ('plex', 'jellyfin'):
        return setup_start('Choose Plex or Jellyfin.'), 400
    code = request.form.get('bootstrap_code', '')
    if not onboarding.valid_code(code):
        return setup_start('That setup code is invalid or expired. Generate a new code locally.', provider)
    cancel_jellyfin_pairing()
    if app.config['KEEP_TRANSPORT_MODE'] == 'lan-http':
        data = dict(bootstrap=bootstrap_digest(code), provider=provider,
                    jellyfin_url=request.form.get('jellyfin_url', '').strip())
        session['address_setup'] = onboarding.put_flow(get_csrf_token(), 'address-setup', data)
        return render_template('setup.html', mode='address', csrf_token=get_csrf_token(),
                               address=keep_address.view(request.environ['keep.address']),
                               address_provider='Jellyfin' if provider == 'jellyfin' else 'Plex')
    if provider == 'jellyfin':
        return start_jellyfin_setup(code)
    session.pop('jellyfin_binding', None)
    return begin_plex_flow('bootstrap', {'bootstrap': bootstrap_digest(code)})


@app.post('/settings/connections/plex/connect')
def connect_plex():
    denied = require_owner() or require_form_csrf()
    if denied:
        return denied
    return begin_plex_flow('connect', {'owner': owner_id()})


@app.route('/settings/connections/plex/select', methods=['GET', 'POST'])
def select_plex():
    denied = require_owner()
    if denied:
        return denied
    if request.method == 'POST':
        denied = require_form_csrf()
        if denied:
            return denied
    key, binding = session.get('plex_selection', ''), session.get('plex_selection_binding', '')
    flow = onboarding.take_flow(key, binding, consume=request.method == 'POST')
    if not flow or flow[0] != 'selection' or flow[1].get('owner') != owner_id():
        return 'Plex selection expired or already used. Connect Plex again.', 400
    servers = flow[1]['servers']
    choices = [i for i, server in enumerate(servers) if server['urls'] or server.get('local')]
    # Selection and consent are distinct steps. A stale form must never approve
    # a different address after retrying discovery or opening another tab.
    confirm = flow[1].get('confirm')
    if 'confirm' not in flow[1] and len(choices) == 1 and not servers[choices[0]]['urls']:
        confirm = choices[0]
    attempted = False
    if request.method == 'POST':
        if confirm is not None:
            if (request.form.getlist('confirm_http') != [key] or 'server' in request.form
                    or len(request.form.getlist('address')) != 1):
                return 'Confirm the local address before connecting. Try Plex again.', 400
            selected = confirm
            server = servers[selected]
            local = server['local']
            address = request.form['address']
            if address not in map(str, range(len(local))):
                return 'Choose a discovered local address.', 400
            addresses = [local.pop(int(address))]
        else:
            if ('confirm_http' in request.form or 'address' in request.form
                    or len(request.form.getlist('server')) != 1 or request.form['server'] not in map(str, choices)):
                return 'Choose an eligible owned server. Connect Plex again to retry.', 400
            selected = int(request.form['server'])
            server = servers[selected]
            addresses, server['urls'] = server['urls'], []
        deadline = time.monotonic() + 20
        for url in addresses:
            if time.monotonic() >= deadline:
                break
            attempted = True
            try:
                if confirm is not None:
                    verify_local_plex(url, server['token'], server['id'])
                elif url.startswith('https://'):
                    test_plex(url, server['token'], server['id'])
                else:
                    continue
            except (ValueError, requests.RequestException, ET.ParseError):
                continue
            connection_settings.save({'PLEX_SERVER_URL': url, 'PLEX_MACHINE_IDENTIFIER': server['id'],
                                      'PLEX_ADMIN_TOKEN': server['token']}, plex_override=True)
            _settings_snapshot.set(connection_settings.snapshot())
            connection_settings.record_check('plex', connection_settings.connection_fingerprint('plex', connection_value), True)
            if onboarding.pending():
                session['setup_plex_name'] = server['name'][:128]
            session.pop('plex_selection', None)
            session.pop('plex_selection_binding', None)
            log_activity('configuration-updated', 'Owner connected a verified Plex server')
            return redirect('/setup' if onboarding.pending() else '/settings/connections')
        choices = [i for i in choices if servers[i]['urls'] or servers[i].get('local')]
        confirm = selected if server.get('local') else None
        if choices:
            key = onboarding.put_flow(binding, 'selection', dict(owner=owner_id(), servers=servers, confirm=confirm))
            session['plex_selection'] = key
    candidate = servers[confirm] if confirm is not None else None
    return render_template('setup.html', mode='selection', csrf_token=get_csrf_token(),
                           pending=onboarding.pending(), failed=attempted,
                           local_name=candidate['name'] if candidate else '',
                           addresses=candidate['local'] if candidate else [],
                           confirmation=key if candidate else '',
                           unavailable=[s['name'] for s in servers] if not choices else [],
                           servers=[dict(id=str(i), name=servers[i]['name'], local=not servers[i]['urls'])
                                    for i in choices]), 400 if attempted and not choices else 200


def connection_failure_message(service, error):
    """Return useful diagnostics without echoing URLs, credentials, or response bodies."""
    labels = {'plex': 'Plex', 'maintainerr': 'Maintainerr', 'radarr': 'Radarr',
              'sonarr': 'Sonarr', 'seerr': 'Seerr', 'tautulli': 'Tautulli',
              'email': 'mail server'}
    label = labels.get(service, 'service')

    chain = []
    pending = [error]
    seen = set()
    while pending and len(chain) < 12:
        current = pending.pop(0)
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        chain.append(current)
        for nested in (getattr(current, '__cause__', None),
                       getattr(current, '__context__', None),
                       getattr(current, 'reason', None)):
            if isinstance(nested, BaseException):
                pending.append(nested)
        pending.extend(value for value in getattr(current, 'args', ())
                       if isinstance(value, BaseException))

    if any(isinstance(item, smtplib.SMTPAuthenticationError) for item in chain):
        return f'{label} rejected authentication. Check the saved username and password; Keep does not display credentials here.'
    smtp_response = next((item for item in chain
                          if isinstance(item, smtplib.SMTPResponseException)), None)
    if smtp_response is not None:
        smtp_code = smtp_response.smtp_code
        if isinstance(smtp_code, int) and 400 <= smtp_code < 500:
            return f'{label} temporarily rejected the request (SMTP {smtp_code}). Check mail service availability, then test again.'
        if isinstance(smtp_code, int) and 500 <= smtp_code < 600:
            return f'{label} rejected the request (SMTP {smtp_code}). Check the saved mail settings and the mail service policy.'
        return f'{label} returned an unexpected SMTP response. Check the saved mail settings and supported mail service configuration.'

    status = None
    response = getattr(error, 'response', None)
    if response is not None:
        status = getattr(response, 'status_code', None)
    if status is None and isinstance(error, seerr.ResponseError):
        match = re.search(r'HTTP\s+(\d{3})', str(error))
        status = int(match.group(1)) if match else None
    if status in (401, 403):
        return f'{label} rejected authentication. Check the saved credential and the account access; Keep does not display credentials here.'
    if status == 404:
        return f'Keep reached {label}, but its expected API path was not found. Check the saved service address and supported service version.'
    if status == 429:
        return f'{label} rate-limited the request. Wait briefly, then test again.'
    if isinstance(status, int) and status >= 500:
        return f'{label} returned a server error (HTTP {status}). Check that service health, then test again.'
    if isinstance(status, int) and 400 <= status < 500:
        return f'{label} rejected the request (HTTP {status}). Check its saved connection settings and API access.'

    names = {type(item).__name__.lower() for item in chain}
    messages = ' '.join(str(item).lower() for item in chain)
    errors = {getattr(item, 'errno', None) for item in chain}
    if any(isinstance(item, (socket.gaierror,)) for item in chain) or any(
            name in names for name in ('nameresolutionerror', 'gaierror')) or any(
            phrase in messages for phrase in ('getaddrinfo failed', 'failed to resolve',
                                               'name resolution', 'nodename nor servname')):
        return f'Keep could not resolve the {label} host. Check its saved hostname and container DNS/network access.'
    if any(isinstance(item, (requests.Timeout, TimeoutError, socket.timeout)) for item in chain) or any(
            number in errors for number in (errno.ETIMEDOUT,)) or 'timed out' in messages:
        return f'Keep timed out while reaching {label}. Check the saved address, service availability, firewall, and network route.'
    if any(isinstance(item, ConnectionRefusedError) for item in chain) or errno.ECONNREFUSED in errors or 'connection refused' in messages:
        return f'{label} refused the connection. Check that the service is running and that its saved port is reachable from Keep.'
    if any(isinstance(item, (ssl.SSLError, requests.exceptions.SSLError)) for item in chain) or any(
            'certificate' in name or 'sslerror' in name for name in names):
        return f'TLS verification failed while connecting to {label}. Check the service certificate and use a trusted HTTPS address.'
    if any(isinstance(item, ET.ParseError) for item in chain):
        return f'{label} returned invalid XML. Check the service response and supported version.'
    if any(isinstance(item, ValueError) for item in chain):
        if 'not configured' in messages:
            return f'{label} is missing required saved settings. Save its address and required credentials, then test again.'
        return f'{label} returned an unexpected response. Check its saved address, API access, and supported version.'
    if any(isinstance(item, requests.RequestException) for item in chain):
        return f'Keep could not complete the connection to {label}. Check the saved address, container network route, and TLS settings.'
    return f'Keep could not verify {label}. Check the saved connection settings, service status, and network access.'


def discover_settings_collections():
    address = connection_value('MAINTAINERR_URL')
    if getattr(g, 'jellyfin_setup', False):
        return {int(cid): row['title'] for cid, row in verified_collections(address, g.jellyfin_verified).items()}
    return discover_collections(address)


@app.route("/settings/connections", methods=["GET", "POST"])
def settings_connections():
    jellyfin = getattr(g, 'jellyfin_setup', False)
    denied = require_owner()
    if denied:
        return denied
    notice, error = session.pop('jellyfin_reconnect', ('', False)) if jellyfin else ('', False)
    mapping_error = False
    discovered = None
    collection_error = False
    collection_diagnostic = ''
    if request.method == "POST":
        csrf_error = require_form_csrf()
        if csrf_error:
            return csrf_error
        action = request.form.get("action")
        if jellyfin and action in ('save', 'plex', 'save-plex', 'remove-PLEX_ADMIN_TOKEN',
                                    'tautulli', 'save-tautulli', 'map-radarr', 'map-sonarr'):
            return 'That action is unavailable for this installation.', 400
        checked_service = {'plex': 'plex', 'jellyfin': 'jellyfin', 'maintainerr': 'maintainerr', 'discover-collections': 'maintainerr',
                           'collections': 'maintainerr',
                           'radarr': 'radarr', 'sonarr': 'sonarr', 'seerr': 'seerr', 'refresh-seerr': 'seerr',
                           'tautulli': 'tautulli', 'smtp': 'email'}.get(action)
        check_fingerprint = connection_settings.connection_fingerprint(checked_service, connection_value) if checked_service else None
        def guard_pairing(db):
            if (not jellyfin_users.connection_current(db, g.jellyfin_connection)
                    or any(connection_settings.get(name) != connection_value(name)
                           for name in ('MAINTAINERR_URL', 'KEEP_COLLECTIONS'))):
                raise PairingError('The connection changed. Reload Connections and try again.')

        try:
            if jellyfin and action == 'save-jellyfin':
                return begin_jellyfin_reconnect(g.jellyfin_connection)
            if action in ("save", "save-plex", "save-maintainerr", "save-radarr",
                          "save-sonarr", "save-seerr", "save-tautulli", "save-email"):
                allowed = {"save": CONNECTION_FIELDS + EMAIL_FIELDS,
                           "save-plex": ('PLEX_SERVER_URL', 'PLEX_MACHINE_IDENTIFIER', 'PLEX_ADMIN_TOKEN'),
                           "save-maintainerr": ('MAINTAINERR_URL',),
                           "save-radarr": ('RADARR_URL', 'RADARR_API_KEY'),
                           "save-sonarr": ('SONARR_URL', 'SONARR_API_KEY'),
                           "save-seerr": ('SEERR_URL', 'SEERR_API_KEY'),
                           "save-tautulli": ('TAUTULLI_URL', 'TAUTULLI_API_KEY'),
                           "save-email": EMAIL_FIELDS}[action]
                values, clear = {}, []
                for name in allowed:
                    if name in os.environ and name not in PLEX_FIELDS:
                        continue
                    if name in SECRETS:
                        mode = request.form.get(name + "_mode", "replace")
                        if mode not in ("keep", "replace", "clear"):
                            raise ValueError('Invalid credential action')
                        if mode == "clear":
                            clear.append(name)
                        elif mode == "replace" and request.form.get(name):
                            values[name] = request.form[name]
                    elif name == "EMAIL_ENABLED" and action == "save-email":
                        values[name] = "true" if request.form.get(name) == "true" else "false"
                    elif name in SERVICE_URL_PORTS:
                        address = service_url_from_form(name, request.form, connection_value(name))
                        if address is not None:
                            values[name] = address
                    elif name in request.form and (request.form[name].strip() or name in ("SMTP_USER", "SMTP_FROM", "SMTP_HOST", "SMTP_SENDER_NAME")):
                        values[name] = request.form[name]
                check_pairing = jellyfin and action == 'save-maintainerr'
                if check_pairing:
                    address = values.get('MAINTAINERR_URL', connection_value('MAINTAINERR_URL'))
                    if not address:
                        raise PairingError('Enter the Maintainerr address.')
                    verify_selected_collections(address, g.jellyfin_verified, connection_value('KEEP_COLLECTIONS'))
                connection_settings.save(values, clear=clear, plex_override=action in ('save', 'save-plex'),
                                         guard=guard_pairing if check_pairing else None)
                _settings_snapshot.set(connection_settings.snapshot())
                log_activity("configuration-updated", "Updated service and email configuration")
                notice = "Settings saved. Future operations will use this configuration."
                if action in ('save', 'save-radarr', 'save-sonarr', 'save-plex', 'save-maintainerr'):
                    services = ('radarr', 'sonarr') if action == 'save' else (action[5:],)
                    if queue_mapping_checks(services) and action in ('save-radarr', 'save-sonarr') and (
                            connection_settings.configured(action[5:], connection_value)):
                        notice = "Settings saved. Keep will check library mappings in the background."
            elif action in ("remove-PLEX_ADMIN_TOKEN", "remove-SMTP_PASSWORD"):
                connection_settings.save({}, clear=[action.removeprefix("remove-")],
                                         plex_override=action == 'remove-PLEX_ADMIN_TOKEN')
                _settings_snapshot.set(connection_settings.snapshot())
                log_activity("configuration-updated", "Removed saved service credential")
                notice = "Credential removed."
            elif action in ('map-radarr', 'map-sonarr'):
                service = action[4:]
                seerr_store()
                with closing(attribution_db()) as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    mapping_editor(db, service, save=True)
                    reconcile_accounts(db)
                log_activity('user-library-mapping', f'Updated {service.title()} library mapping')
                notice = 'Library mapping saved.'
            elif jellyfin and action == "jellyfin":
                # This request reverified both the paired server and the owner.
                notice = "Jellyfin identity and account-access checks passed."
            elif action == "seerr":
                seerr.Client(connection_value).test()
                notice = "Seerr checks passed. Request history refreshes automatically in the background."
            elif action == "tautulli":
                import leaving_forecast
                thresholds = leaving_forecast.tautulli_thresholds(connection_value)
                notice = f"Tautulli connected. Watched thresholds: movies {thresholds['movie']}%, TV {thresholds['tv']}%."
            elif action == "refresh-seerr":
                seerr_store().refresh(connection_value)
                notice = "Refreshed Seerr request history."
                log_activity('seerr-refreshed', 'Owner refreshed read-only requester attribution')
            elif action == "smtp":
                test_smtp_connection()
                notice = "SMTP connection, encryption and configured authentication checks passed. No email was sent."
            elif action in ("plex", "maintainerr", "discover-collections", "radarr", "sonarr"):
                if action == "plex":
                    test_plex(connection_value('PLEX_SERVER_URL'), connection_value('PLEX_ADMIN_TOKEN'), connection_value('PLEX_MACHINE_IDENTIFIER'))
                    notice = "Plex identity and account-access checks passed."
                elif action in ("radarr", "sonarr"):
                    status = media_services.test_connection(action, connection_value)
                    found = refresh_media_libraries(action)
                    notice = (f"{action.title()} {status['version']} connection succeeded. "
                              f"Discovered {len(found)} media {'library' if len(found) == 1 else 'libraries'}.")
                else:
                    discovered = discover_settings_collections()
                    notice = "Maintainerr connection succeeded. Select the collections to show in Keep."
            elif action == "collections":
                if 'KEEP_COLLECTIONS' in os.environ:
                    return "Collections are managed by environment", 400
                discovered = discover_settings_collections()
                selected = request.form.getlist('collection_id')
                if jellyfin and not selected:
                    return 'Choose at least one collection.', 400
                if any(not value.isdecimal() or int(value) not in discovered for value in selected):
                    return "Select collections returned by Maintainerr", 400
                connection_settings.save({'KEEP_COLLECTIONS': json.dumps({value: discovered[int(value)] for value in selected})},
                                         guard=guard_pairing if jellyfin else None)
                _settings_snapshot.set(connection_settings.snapshot())
                log_activity("configuration-updated", "Updated collection selection")
                queue_mapping_checks(())
                notice = "Collection selection saved. Existing keeps and subscriptions have been retained."
            else:
                return "Unknown action", 400
        except PairingError as exc:
            error = True
            notice = str(exc)
        except seerr.RefreshBusy:
            error = True
            notice = 'A Seerr refresh is already running. Wait for it to finish, then try again.'
        except seerr.ResponseError as exc:
            error = True
            notice = connection_failure_message('seerr', exc)
        except (ValueError, ET.ParseError) as exc:
            error = True
            mapping_error = action in ('map-radarr', 'map-sonarr')
            notice = ("Library mapping wasn’t saved. Review the current folders and Plex libraries, then try again."
                      if mapping_error else
                      "Seerr request history could not be imported. Any previous history is preserved. Try again in Jobs."
                      if action == 'refresh-seerr' else
                      connection_failure_message(checked_service, exc)
                      if checked_service else
                      "Could not complete this action. Check the settings and service response, then try again.")
        except requests.RequestException as exc:
            error = True
            notice = connection_failure_message(checked_service, exc)
        except (smtplib.SMTPException, OSError) as exc:
            error = True
            notice = connection_failure_message(checked_service or 'email', exc)
        if checked_service:
            connection_settings.record_check(checked_service, check_fingerprint, not error)
        if action == 'refresh-seerr' and request.form.get('return_jobs'):
            return jobs_action_response(notice, 400 if error else 200)
    if error and request.form.get('action') in ('maintainerr', 'discover-collections', 'collections'):
        collection_error = True
        collection_diagnostic = notice
    if request.method == 'POST' and action in ('save-email','remove-SMTP_PASSWORD','smtp'):
        if error:
            return notification_routes.render_page(error=notice,status=400,expanded_provider='email')
        session['notifications_notice'] = notice
        session['notifications_open_provider'] = 'email'
        return redirect('/settings/notifications#notification-email')
    fields = connection_editor_fields()
    mapping_editors = {}
    if not jellyfin:
        with closing(attribution_db()) as db:
            db.execute('BEGIN')
            policy = library_policy(db)
            mapping_editors = {k: mapping_editor(db, k, policy=policy) for k in ('radarr', 'sonarr')}
    request.environ['keep.mapping_reviews'] = sum(editor['reviews'] for editor in mapping_editors.values())
    if request.method == 'POST' and not error and action in mapping_editors:
        count = mapping_editors[action]['reviews']
        if count:
            notice += ' 1 mapping needs review.' if count == 1 else f' {count} mappings need review.'
    if jellyfin:
        fields['JELLYFIN_SERVER_URL'] = dict(label='Jellyfin server URL', managed=False,
                                             value=g.jellyfin_connection['url'])
    server_key = 'jellyfin' if jellyfin else 'plex'
    response = app.make_response(render_template("connections.html", mapping_editors=mapping_editors, fields=fields,
        url_parts={name: split_service_url(name, fields[name]['value']) for name in SERVICE_URL_PORTS if name in fields},
        open_services=([server_key] if request.method == 'GET' and request.args.get('open') == server_key else
                       [action[4:]] if request.method == 'POST' and action in ('map-radarr','map-sonarr') else
                       connection_open_services(request.form, request.form.get('action'))),
        seerr_warning=seerr_history_warning(),
        automatic_states=connection_settings.automatic_states(connection_value),
        notice=notice, error=error, csrf_token=get_csrf_token(), setup_pending=onboarding.pending(),
        discovered=discovered, collection_error=collection_error,
        collection_diagnostic=collection_diagnostic,
        selected=get_collections(), collections_managed='KEEP_COLLECTIONS' in os.environ))
    if mapping_error:
        response.status_code = 400
    response.headers["Cache-Control"] = "no-store"
    return response


def seerr_store():
    return seerr.Store(KEEP_DB_PATH)


def seerr_profiles():
    with closing(attribution_db()) as db:
        return [dict(row) for row in db.execute(
            "SELECT plex_id,auth_type,display_name,plex_username FROM user_profiles ORDER BY display_name")]


def seerr_history_warning():
    if not connection_settings.configured('seerr', connection_value):
        return None
    return {
        'failed': 'Keep couldn’t refresh Seerr request history.',
        'stale': 'Seerr request history is out of date.',
    }.get(seerr_store().refresh_problem(connection_value))


@app.post("/settings/connections/reveal")
def reveal_connection_secret():
    denied = require_owner()
    if denied:
        response = app.make_response(denied)
    else:
        csrf_error = require_form_csrf()
        name = request.form.get("name")
        if csrf_error:
            response = app.make_response(csrf_error)
        elif name not in MASKED_CONNECTION_FIELDS or (getattr(g, 'jellyfin_setup', False)
                                                    and name.startswith(('PLEX_', 'TAUTULLI_'))):
            response = app.make_response(("Credential cannot be revealed here", 403))
        else:
            response = jsonify(value=connection_settings.get(name))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.post("/settings/users/acknowledge-upgrade")
def acknowledge_upgrade():
    denied = require_owner() or require_form_csrf()
    if denied:
        return denied
    with closing(attribution_db()) as db,db:
        db.execute('UPDATE account_upgrade SET reviewed=1 WHERE id=1')
    log_activity('user-upgrade-reviewed','Acknowledged unmatched email subscriptions')
    return redirect('/settings/users')


@app.post('/settings/users/jellyfin')
def sync_jellyfin_users():
    if not getattr(g, 'jellyfin_setup', False):
        return 'Jellyfin is not configured.', 403
    return jellyfin_user_settings()


@app.get("/settings/users")
def settings_users():
    if getattr(g, 'jellyfin_setup', False):
        return jellyfin_user_settings()
    return render_settings_section("users")


@app.get("/settings/email")
def settings_email():
    return notification_routes.legacy_email_redirect()


@app.post("/settings/activity/deletions/<int:event_id>/review")
def review_deletion(event_id):
    denied = require_owner() or require_form_csrf()
    if denied:
        return denied
    if not 0 < event_id < 2**63:
        return 'Invalid activity.', 400
    with closing(attribution_db()) as db, db:
        changed = db.execute(f"""INSERT OR IGNORE INTO reviewed_deletions(activity_id)
            SELECT id FROM activity_log WHERE id=? AND {notifications.UNCONFIRMED}""",
            (event_id,)).rowcount
    if changed:
        log_activity('media-deletion-reviewed', f'Marked deletion record {event_id} as reviewed.')
        session['settings_notice'] = 'deletion-reviewed'
    return redirect('/settings/activity?filter=review', code=303)


@app.get("/settings/activity")
def settings_activity():
    return render_settings_section("activity")


@app.get("/settings/jobs")
def settings_jobs():
    denied = require_owner()
    if denied:
        return denied
    snapshot = admin_jobs_snapshot()
    if not snapshot['worker']['available']:
        # Web-only installations can still refresh directly without queueing a job.
        for job in snapshot['jobs']:
            if job['id'] == 'seerr-history' and not job['queued'] and job['status'] not in ('running', 'disabled'):
                job['manual_refresh'] = True
                job['action_reason'] = 'The worker is offline. You can refresh history here.'
    if request.args.get('format') == 'json':
        response = jsonify(dict(snapshot, review_jobs=owner_review_summary().jobs))
    else:
        response = app.make_response(render_template("jobs.html", jobs_snapshot=snapshot,
            notice=session.pop('jobs_notice', None), error=session.pop('jobs_error', None),
            interval_options=background_jobs.INTERVAL_OPTIONS))
    response.headers['Cache-Control'] = 'no-store'
    return response


def about_snapshot():
    """Read recorded release and worker state without starting network work."""
    snapshot = release_updates.Store(KEEP_DB_PATH, initialize=False, installed_version=APP_VERSION).snapshot(APP_VERSION)
    jobs = jobs_snapshot(read_only=True)
    row = next((row for row in jobs['jobs'] if row['id'] == 'release-check'), None)
    queued = bool(row and row['queued'])
    running = bool(row and row['status'] == 'running')
    retrying = queued and not running and row.get('retrying', False)
    available = jobs['worker']['available']
    if retrying and snapshot['status'] == 'failed':
        snapshot['message'] = 'Keep couldn’t check for updates. It will retry automatically.'
    reason = ('A check is running.' if running else
              'The background worker is unavailable.' if not available else
              'Keep will retry automatically.' if retrying else 'A check is already queued.' if queued else
              'Release information will refresh for this version.' if snapshot['version_refresh_pending'] else
              'GitHub release checks are temporarily rate limited.' if not snapshot['can_check'] and snapshot['status'] == 'rate_limited' else
              'Wait briefly before checking again.' if not snapshot['can_check'] else '')
    snapshot.update(check_state='running' if running else 'retrying' if retrying else 'queued' if queued else 'idle',
                    can_check=bool(snapshot['can_check'] and available and not queued and not running),
                    reason=reason, worker_available=available)
    for release in snapshot['releases']:
        release.update(is_current=release['version'] == APP_VERSION,
                       is_latest=release['version'] == snapshot['latest_version'])
    return snapshot


def about_diagnostics(snapshot):
    """Public support facts only; never export environment or raw connection data."""
    jobs = jobs_snapshot(read_only=True)
    safe_statuses = {'success', 'failed', 'waiting', 'running', 'queued', 'disabled', 'stale', 'review'}
    observed = {row['id']: row['status'] if row['status'] in safe_statuses else 'unknown'
                for row in jobs['jobs']}
    details = {
        'keep_version': APP_VERSION,
        'latest_stable_version': snapshot['latest_version'],
        'release_check': {key: snapshot[key] for key in
                          ('status', 'last_attempt_at', 'last_success_at', 'stale')},
        'python_version': '.'.join(map(str, sys.version_info[:3])),
        'platform': platform.system(),
        'architecture': platform.machine(),
        'worker': {'available': jobs['worker']['available'],
                   'last_heartbeat': jobs['worker']['checked_at']},
        'connections': {service: {
            'configured': bool(connection_settings.configured(service, connection_value)),
            'status': observed.get('probe-' + service,
                                   observed.get('seerr-history', 'unknown') if service == 'seerr' else 'unknown'),
        } for service in (*dict(background_jobs.PROBES), 'seerr')},
    }
    return json.dumps(details, indent=2)


@app.get('/settings/about')
def settings_about():
    denied = require_owner()
    if denied:
        return denied
    snapshot = about_snapshot()
    response = app.make_response(render_template('about.html', about_snapshot=snapshot,
        diagnostics=about_diagnostics(snapshot), notice=session.pop('about_notice', None),
        error=session.pop('about_error', None)))
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/settings/about/status')
def settings_about_status():
    denied = require_owner()
    if denied:
        return denied
    snapshot = about_snapshot()
    response = jsonify(snapshot=snapshot, diagnostics=about_diagnostics(snapshot))
    response.headers['Cache-Control'] = 'no-store'
    return response


def about_action_response(message, status=200, snapshot=None):
    if request.accept_mimetypes.best == 'application/json':
        if snapshot is None:
            try:
                snapshot = about_snapshot()
            except (sqlite3.Error, OSError):
                snapshot = None
        response = jsonify({('error' if status >= 400 else 'message'): message,
                            'snapshot': snapshot})
        response.status_code = status
    else:
        session['about_error' if status >= 400 else 'about_notice'] = message
        response = redirect(url_for('settings_about'), code=303)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.post('/settings/about/check')
def settings_about_check():
    denied = require_owner()
    if denied:
        return denied
    if require_form_csrf():
        return about_action_response('Your session changed. Refresh the page and try again.', 403)
    try:
        snapshot = about_snapshot()
        if snapshot['check_state'] == 'retrying':
            return about_action_response('Keep will retry the update check automatically.', 202, snapshot)
        if snapshot['check_state'] == 'queued':
            return about_action_response('An update check is already queued.', 202, snapshot)
        if not snapshot['can_check']:
            return about_action_response(snapshot['reason'] or 'A check cannot run right now.', 409, snapshot)
        job_store().request_run('release-check')
    except (sqlite3.Error, OSError):
        return about_action_response('Keep could not queue the check. Try again shortly.', 503)
    log_activity('job-requested', 'Queued update check')
    return about_action_response('Update check queued.', 202)


@app.get('/settings/about/notices/<document>')
def settings_about_notice(document):
    denied = require_owner()
    if denied:
        return denied
    name = {'license': 'LICENSE', 'third-party': 'THIRD_PARTY.md'}.get(document)
    if name is None:
        return branded_error_page(404)
    response = app.response_class((Path(__file__).resolve().parent / name).read_text(),
                                  mimetype='text/plain')
    response.headers['Cache-Control'] = 'no-store'
    return response


def jobs_snapshot(*, read_only=False):
    store = background_jobs.Store(KEEP_DB_PATH, logger=app.logger, initialize=False) if read_only else job_store()
    return store.snapshot(connection_value, connection_settings,
        heartbeat_path=DIGEST_WORKER_HEARTBEAT_PATH,
        plex_interval=max(30, PLEX_ACCESS_SYNC_SECONDS), reminder_interval=REMINDER_SCAN_SECONDS,
        read_only=read_only, notifications_enabled=notification_jobs_enabled(),
        jellyfin=owner_id().startswith('jellyfin:'))


def admin_jobs_snapshot():
    """Keep the full diagnostic catalog separate from the jobs an owner can use."""
    snapshot = jobs_snapshot()

    def visible(job_id):
        if job_id in background_jobs.NOTIFICATION_JOBS:
            return notification_jobs_enabled()
        if job_id.startswith('seerr-'):
            return connection_settings.configured('seerr', connection_value)
        if job_id.startswith('probe-') and job_id not in ('probe-plex', 'probe-maintainerr'):
            return connection_settings.configured(job_id.removeprefix('probe-'), connection_value)
        return True

    return dict(snapshot, jobs=[row for row in snapshot['jobs'] if visible(row['id'])])


def jobs_action_response(message, status=200, **details):
    if request.accept_mimetypes.best == 'application/json':
        response = jsonify({('error' if status >= 400 else 'message'): message, **details})
        response.status_code = status
    else:
        session['jobs_error' if status >= 400 else 'jobs_notice'] = message
        response = redirect(url_for('settings_jobs'), code=303)
    response.headers['Cache-Control'] = 'no-store'
    return response


def plex_user_sync_snapshot():
    try:
        return next(row for row in jobs_snapshot(read_only=True)['jobs']
                    if row['id'] == 'plex-access-sync')
    except (sqlite3.Error, OSError, StopIteration):
        return {'id': 'plex-access-sync', 'status': 'waiting', 'queued': False,
                'can_run': False, 'label': 'Unavailable', 'result': '', 'last_run': None,
                'action_reason': 'Sync status is unavailable. Try refreshing shortly.'}


@app.route('/settings/users/plex-sync', methods=['GET', 'POST'])
def settings_plex_user_sync():
    denied = require_owner()
    if denied:
        return denied

    def respond(message, status, job=None):
        if request.accept_mimetypes.best == 'application/json':
            response = jsonify({('error' if status >= 400 else 'message'): message,
                                'job': job or plex_user_sync_snapshot()})
            response.status_code = status
        elif status >= 400:
            response = app.make_response((render_settings_section('users', error=message), status))
        else:
            session['settings_notice'] = 'plex-sync'
            response = redirect(url_for('settings_users'), code=303)
        response.headers['Cache-Control'] = 'no-store'
        return response

    if request.method == 'GET':
        response = jsonify(job=plex_user_sync_snapshot())
        response.headers['Cache-Control'] = 'no-store'
        return response
    if require_form_csrf():
        return respond('Your session changed. Refresh the page and try again.', 403)
    row = plex_user_sync_snapshot()
    if row['queued'] or row['status'] == 'running':
        return respond('Plex user sync is already queued or running.', 202, row)
    if not row['can_run']:
        return respond(row['action_reason'] or 'Plex user sync cannot run right now.', 409, row)
    try:
        queued = job_store().request_run('plex-access-sync')
    except (sqlite3.Error, OSError):
        return respond('Keep could not queue Plex user sync. Try again shortly.', 503)
    if queued:
        log_activity('job-requested', 'Queued Plex user discovery and access sync')
    return respond('Plex user sync queued.' if queued else 'Plex user sync is already queued.', 202)


@app.post('/settings/jobs/<job_id>/run')
def settings_job_run(job_id):
    denied = require_owner()
    if denied:
        return denied
    if require_form_csrf():
        return jobs_action_response('Your session changed. Refresh the page and try again.', 403)
    try:
        row = next((row for row in admin_jobs_snapshot()['jobs'] if row['id'] == job_id), None)
        if row is None:
            return jobs_action_response('This job does not exist.', 404)
        if row['queued']:
            return jobs_action_response(f"{row['title']} is already queued.", 202, last_run=row['last_run'])
        if not row['can_run']:
            return jobs_action_response(row['action_reason'] or 'This job cannot run right now.', 409)
        scope = (seerr.namespace(connection_value) if job_id.startswith('seerr-') else
            connection_settings.connection_fingerprint(job_id.removeprefix('probe-'), connection_value)
            if job_id.startswith('probe-') else None)
        if not job_store().request_run(job_id, scope=scope):
            return jobs_action_response(f"{row['title']} is already queued.", 202, last_run=row['last_run'])
    except (sqlite3.Error, OSError):
        return jobs_action_response('Keep could not queue the job. Try again shortly.', 503)
    log_activity('job-requested', f"Queued {row['title']}")
    return jobs_action_response(f"{row['title']} is queued to run shortly.", 202, last_run=row['last_run'])


@app.post('/settings/jobs/<job_id>/schedule')
def settings_job_schedule(job_id):
    denied = require_owner()
    if denied:
        return denied
    if require_form_csrf():
        return jobs_action_response('Your session changed. Refresh the page and try again.', 403)
    try:
        row = next((row for row in admin_jobs_snapshot()['jobs'] if row['id'] == job_id), None)
        if row is None:
            return jobs_action_response('This job does not exist.', 404)
        if not row['editable']:
            return jobs_action_response('This job uses a fixed schedule.', 400)
        value = request.form.get('interval', '')
        if not re.fullmatch(r'[0-9]{1,5}', value):
            return jobs_action_response('Choose a frequency from the list.', 400)
        job_store().set_interval(job_id, int(value))
    except ValueError:
        return jobs_action_response('Choose a frequency from the list.', 400)
    except (sqlite3.Error, OSError):
        return jobs_action_response('Keep could not save the schedule. Try again shortly.', 503)
    log_activity('job-schedule-updated', f"Changed {row['title']} to {background_jobs.interval_label(int(value)).lower()}")
    return jobs_action_response('Schedule saved.')


def activity_history(db, users):
    labels = {
        'review': 'Needs review', 'users': 'Users & access', 'api': 'API keys',
        'deliveries': 'Notification deliveries', 'email': 'Email preferences',
        'keeps': 'Keeps', 'library': 'Library deletion',
    }
    requested = set(request.args.getlist('filter'))
    if 'review' not in requested and not owner_review_summary().activity:
        del labels['review']
    selected = [] if 'all' in requested else [key for key in labels if key in requested]
    query = request.args.get('q', '').strip()[:160]
    term = query.casefold()
    profiles = {user['plex_id']: user for user in users}
    verbs = {'api-key-create': 'Created', 'api-key-revoke': 'Revoked',
             'api-key-rotate': 'Replaced', 'api-key-remove': 'Removed'}

    def display(action, actor_id, actor, description):
        if action in ('media-delete-unconfirmed', 'season-delete-unconfirmed'):
            description = re.sub(r'^(Season deletion|Deletion) needs review for ',
                                 r'\1 unconfirmed for ', description)
        # Old API events stored an opaque key id. Search the same name and
        # actor we render, never the underlying id or an obsolete alias.
        if action in verbs and (match := re.fullmatch(r'API key ([0-9a-f]{32})', description)):
            key = db.execute('SELECT name FROM api_keys WHERE id=? AND user_id=?',
                             (match[1], actor_id)).fetchone()
            description = verbs[action] + ' API key' + (f' “{key[0]}”' if key else '')
            profile = profiles.get(actor_id)
            if profile:
                user = (local_session_user(profile) if profile['auth_type'] == 'local' else
                        {'username': profile['plex_username']})
                actor = activity_actor(user)[1]
        return actor or 'System', description

    def matches(action, actor_id, actor, description):
        name, text = display(action, actor_id, actor, description)
        return term in name.casefold() or term in text.casefold()

    activities, cursor = notification_routes._delivery_rows(
        users, notification_actor(), activity=True, categories=selected,
        search=term, match_activity=matches if term else None)
    for event in activities:
        if 'action' not in event:
            continue
        event['actor_name'], event['description'] = display(
            event['action'], event['actor_id'], event['actor_name'], event['description'])
        # Existing API key events store the expiry as the final field of the audit text.
        if event['action'] in ('api-key-create', 'api-key-rotate'):
            prefix, _, expiry = event['description'].rpartition('; expires ')
            if '; scopes: ' in prefix:
                try:
                    event['key_expiry'] = datetime.strptime(expiry, '%d %b %Y, %H:%M UTC').replace(tzinfo=timezone.utc)
                    event['description'] = prefix + '; expires '
                except ValueError:
                    pass  # Keep unrecognized historical descriptions intact.
        if event['action'] in ('media-delete-unconfirmed', 'season-delete-unconfirmed'):
            event['deletion_pending'] = not db.execute(
                'SELECT 1 FROM reviewed_deletions WHERE activity_id=?', (event['id'],)).fetchone()
    older = url_for('settings_activity', filter=selected or ['all'], q=query or None,
                    before=cursor) if cursor else None
    return dict(activities=activities, activity_filters=labels, selected_filters=selected,
                activity_query=query, older_activity=older,
                activity_filter='review' if selected == ['review'] else 'all')


def render_settings_section(section, *, error=None, draft=None, invalid_field='', expanded_recipient='', new_recipient_email='', converting_user=None):
    denied = require_owner()
    if denied:
        return denied
    owner = owner_id()
    # A completed job marker must never describe users read before its imports.
    plex_sync = plex_user_sync_snapshot() if section == 'users' else None
    activity_context = {}
    with closing(attribution_db()) as db:
        users = [dict(row) for row in db.execute("""
            SELECT plex_id, plex_username, email, full_name, display_name,
                   can_remove_any, can_keep_indefinitely, can_delete_media, can_delete_any,
                   auth_type, status, password_hash,
                   invite_expires_at, last_seen_at, plex_access, plex_checked_at, session_version, local_sections, account_review, former_plex, plex_conflict
            FROM user_profiles
            ORDER BY (plex_id = ?) DESC,
                     COALESCE(NULLIF(full_name, ''), NULLIF(display_name, ''), plex_username)
                     COLLATE NOCASE, plex_id
        """, (owner,))]
        policy = library_policy(db, include_share_counts=True) if section == 'users' else {}
        libraries = policy.get('roots', [])
        library_grants = {}
        for row in db.execute("SELECT user_id, library_key FROM user_library_permissions"):
            library_grants.setdefault(row["user_id"], set()).add(row["library_key"])
        library_states = {
            user['plex_id']: plex_user_library_editor_state(db, user, libraries, scope=policy['scope'])
            for user in users if section == 'users' and user['auth_type'] == 'plex'
            and user['plex_id'] != owner
        }
        if section == 'activity':
            try:
                activity_context = activity_history(db, users)
            except ValueError:
                return 'Invalid history position.', 400
    for user in users if section=='users' else ():
        user["last_seen_label"] = relative_timestamp(user["last_seen_at"]) if user["last_seen_at"] else 'Never signed in'
        user["invite_label"] = invite_expiry_label(user["invite_expires_at"])
        user["is_owner"] = str(user["plex_id"]) == owner
        if user['auth_type'] == 'plex' and not user['email']:
            count = None
            if user['is_owner'] and policy['catalog'] is not None:
                count = len(policy['catalog'])
            elif user['status'] == 'active' and user['plex_access'] == 'active':
                count = policy['share_counts'].get(user['plex_id'])
            user['library_label'] = library_count_label(count)
        if user["is_owner"]:
            user["access_label"], user["access_tone"] = "Active", "on"
        elif user["status"] == "disabled":
            user["access_label"], user["access_tone"] = "Disabled", "off"
        elif user["auth_type"] == "plex" and user["plex_access"] == "revoked":
            user["access_label"], user["access_tone"] = "No Plex access", "warn"
        else:
            user["access_label"] = user["status"].title()
            user["access_tone"] = "on" if user["status"] == "active" else "warn"
        user["plex_checked_label"] = relative_timestamp(user["plex_checked_at"])
        user["library_grants"] = ({library["library_key"] for library in libraries}
                                  if user["is_owner"] else
                                  library_grants.get(user["plex_id"], set()))
        user['version'] = editor_version(user, library_grants.get(user['plex_id'], set()))
        user['conflict'] = json.loads(user['plex_conflict'] or '{}')
        user['account_review'] = owner_review_summary().accounts.get(user['plex_id'], '')
        user['expired'] = user['status']=='pending' and user['invite_label']=='Setup link expired'
        if section == 'users' and user['auth_type']=='local':
            user['library_grants'] = set(json.loads(user['local_sections'] or '[]'))
        user['plex_library_auto'] = False
        if user['auth_type'] == 'plex' and not user['is_owner']:
            library_state = library_states[user['plex_id']]
            user['plex_library_auto'] = library_state['mode'] == 'auto'
            user['plex_library_state'] = library_state['generation']
            user['library_grants'] = user['library_grants'] | library_state['automatic']
            user['can_delete_media'] = bool(user['can_delete_media'] or library_state['automatic'])
    for activity in activity_context.get('activities', ()):
        if 'occurred_at' in activity:
            activity["when"] = relative_timestamp(activity["occurred_at"])
        else:
            # Match the creation time used to sort and paginate this timeline.
            created = ui_instant(activity['stamp'])
            activity['relative'] = relative_timestamp(created) if created else activity['when']
    if section == 'activity' and request.headers.get('X-Keep-History') == 'activity':
        return render_template('activity_history.html', csrf_token=get_csrf_token(),
                               **activity_context), 200, {'Cache-Control': 'no-store'}
    notices = {
        "user": "User settings saved.",
        "recipient": "Recipient settings saved.",
        "local": "Local user created and setup email sent.",
        "invite": "A new password setup link was emailed.",
        "access": "User access updated.",
        "deleted": "Local user and email subscriptions removed.",
        "subscriptions": "Email collection preferences saved.",
        "deletion-reviewed": "Deletion marked as reviewed.",
        "delivery-discard": "Delivery discarded.",
        "delivery-retry": "Delivery queued to resend.",
        "plex-sync": "Plex user sync queued.",
    }
    notice = notices.get(session.pop("settings_notice", None))
    settings_error = session.pop("settings_error", None)
    settings_error_email = session.pop("settings_error_email", "")
    if error:
        settings_error, settings_error_email, notice = error, '', None
    return render_admin_list(section=section, section_title={"users": "Users", "email": "Email",
                                          "activity": "Activity"}[section],
        users=users, unmatched=owner_review_summary().upgrade, **activity_context,
        notice=notice,
        settings_error=settings_error, settings_error_email=settings_error_email,
        expanded_recipient=expanded_recipient, new_recipient_email=new_recipient_email,
        admin_active_path=f'/settings/{section}',
        owner_plex_id=owner_id(), email_delivery_enabled=email_enabled(), csrf_token=get_csrf_token(),
        policy=policy, libraries=libraries, plex_sync=plex_sync, draft=draft, invalid_field=invalid_field,
        converting_user=converting_user,
        expanded_user=session.pop('expanded_user', '') if section == 'users' else '',
        requester=local_requester_options() if section == 'users' else None)


def render_admin_list(**context):
    return render_template_string("""
<!doctype html>
<html lang="en" data-theme="{{ theme_mode }}">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <script src="/static/keep-theme.js?v={{ app_version }}"></script>
    <meta name="color-scheme" content="dark">
    <meta name="theme-color" content="#f5a623">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-title" content="Keep">
    {% include 'shared_brand_head.html' %}
    <title>{{ section_title }} · Keep Admin</title>
    <style>
        * { box-sizing: border-box; }
        :root {
            --background:#090a0d; --surface:rgba(27,29,35,.82); --surface-2:#121318;
            --border:rgba(255,255,255,.09); --text:#f5f6f7; --muted:#969ba6;
            --accent:#f5a623; --accent-hover:#ffb638; --danger:#ff7676;
        }
        html { background:var(--background); }
        body {
            margin:0; min-height:100vh; color:var(--text);
            font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;
            background:radial-gradient(circle at 15% -10%,rgba(245,166,35,.13),transparent 32rem),
                       radial-gradient(circle at 85% 0%,rgba(92,82,255,.08),transparent 30rem),
                       var(--background);
        }
        .page { width:min(1180px,100%); margin:auto; padding:44px 28px 80px; }
        .topbar { display:flex; justify-content:space-between; align-items:center; gap:20px; margin-bottom:40px; }
        .brand { display:flex; align-items:center; gap:15px; }
        .mark { width:52px; height:52px; display:grid; place-items:center; border-radius:15px;
            background:linear-gradient(145deg,#ffbe52,#e78712); color:#111; font-size:28px;
            font-weight:900; box-shadow:0 12px 34px rgba(245,166,35,.2); }
        h1 { margin:0; font-size:34px; line-height:1; letter-spacing:-.04em; }
        .subtitle { margin:7px 0 0; color:var(--muted); font-size:14px; }
        .back { padding:11px 16px; border:1px solid var(--border); border-radius:11px;
            color:var(--text); background:rgba(255,255,255,.04); text-decoration:none; font-weight:700; }
        .admin-nav { display:flex; gap:8px; margin:-18px 0 30px; padding:5px;
            width:max-content; max-width:100%; border:1px solid var(--border); border-radius:13px;
            background:rgba(18,19,24,.72); overflow-x:auto; }
        .admin-nav a { padding:10px 16px; border-radius:9px; color:var(--muted);
            text-decoration:none; font-size:13px; font-weight:800; white-space:nowrap; }
        .admin-nav a:hover { color:var(--text); background:rgba(255,255,255,.04); }
        .admin-nav a.active { color:#17120a; background:linear-gradient(180deg,var(--accent-hover),var(--accent)); }
        .notice { margin:0 0 22px; padding:13px 16px; border:1px solid rgba(245,166,35,.35);
            border-radius:12px; background:rgba(245,166,35,.1); color:#ffd58a;
            transition:opacity .25s ease, transform .25s ease; }
        .notice.dismissed { opacity:0; transform:translateY(-6px); }
        .settings-error { margin:0 0 22px; padding:13px 16px; border:1px solid rgba(255,118,118,.42);
            border-radius:12px; background:rgba(255,118,118,.1); color:#ffb0b0; }
        .summary { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; margin-bottom:28px; }
        .stat,.panel { border:1px solid var(--border); border-radius:18px; background:var(--surface);
            box-shadow:0 16px 38px rgba(0,0,0,.22); }
        .stat { padding:18px 20px; }
        .stat-value { margin-top:6px; font-size:22px; font-weight:800; }
        .eyebrow { color:var(--muted); font-size:12px; font-weight:800; letter-spacing:.06em; text-transform:uppercase; }
        .panel { padding:24px; margin-top:20px; }
        .panel-head { display:flex; justify-content:space-between; align-items:flex-start; gap:15px; margin-bottom:18px; }
        h2 { margin:0; font-size:22px; letter-spacing:-.025em; }
        .help { margin:6px 0 0; color:var(--muted); font-size:13px; line-height:1.5; }
        .user-card,.recipient-row { border-top:1px solid var(--border); padding:18px 0; }
        .user-card:first-of-type,.recipient-row:first-of-type { border-top:0; }
        .identity { display:grid; grid-template-columns:1fr 1fr; gap:4px 18px; margin-bottom:13px;
            color:var(--muted); font-size:12px; }
        .identity strong { color:var(--text); font-size:14px; overflow-wrap:anywhere; }
        .account-meta { display:flex; flex-wrap:wrap; gap:8px 18px; margin:-4px 0 14px;
            color:var(--muted); font-size:11px; }
        .source { display:inline-flex; margin-left:7px; padding:3px 7px; border:1px solid var(--border);
            border-radius:999px; color:var(--muted); font-size:10px; font-weight:800; text-transform:uppercase; }
        .source-plex, .source-jellyfin { border-color:rgba(245,166,35,.45); background:rgba(245,166,35,.12); color:#ffc45f; }
        .source-local { border-color:rgba(82,168,255,.42); background:rgba(82,168,255,.12); color:#8bc7ff; }
        .source-owner { border-color:rgba(172,140,255,.48); background:rgba(172,140,255,.14); color:#c9b6ff; }
        .fields { display:grid; grid-template-columns:1fr 1fr minmax(210px,auto) auto; gap:12px; align-items:end; }
        .fields.local-fields { grid-template-columns:1fr 1fr 1fr minmax(210px,auto) auto; }
        label { display:block; color:var(--muted); font-size:12px; font-weight:750; }
        input { width:100%; margin-top:7px; padding:12px 13px; border:1px solid var(--border);
            border-radius:10px; background:var(--surface-2); color:var(--text); font:inherit; }
        input:focus { outline:2px solid rgba(245,166,35,.35); border-color:var(--accent); }
        .permission { min-height:43px; margin:0; padding:9px 12px; display:flex; align-items:center;
            gap:10px; border:1px solid var(--border); border-radius:10px; background:var(--surface-2);
            color:var(--text); font-size:12px; line-height:1.35; }
        .permission input { width:auto; margin:0; accent-color:var(--accent); }
        .permission small { display:block; color:var(--muted); font-size:10px; font-weight:600; }
        button { min-height:43px; padding:0 16px; border:0; border-radius:10px; cursor:pointer;
            background:linear-gradient(180deg,var(--accent-hover),var(--accent)); color:#17120a;
            font-family:inherit; font-weight:650; font-size:14px; }
        .secondary { border:1px solid var(--border); background:rgba(255,255,255,.05); color:var(--text); }
        .danger { border:1px solid rgba(255,118,118,.28); background:rgba(255,118,118,.08); color:#ffaaaa; }
        .recipient-row { display:grid; grid-template-columns:minmax(180px,1fr) minmax(360px,2fr) auto;
            align-items:center; gap:18px; }
        .recipient-address { font-weight:700; overflow-wrap:anywhere; }
        .recipient-name { display:block; font-weight:700; overflow-wrap:anywhere; }
        .recipient-name + .recipient-address { margin-top:4px; color:var(--muted);
            font-size:13px; font-weight:400; }
        .status { margin-top:4px; color:var(--muted); font-size:12px; }
        .status.on { color:#69db9b; }
        .status.off { color:#ff9292; }
        .status.warn { color:#ffc45f; }
        .recipient-actions { display:flex; gap:8px; flex-shrink:0; }
        .subscriptions { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
        .subscriptions.disabled { opacity:.48; }
        .subscriptions.disabled .subscription { color:var(--muted); cursor:not-allowed; }
        .subscriptions.disabled button { cursor:not-allowed; }
        .subscription { display:flex; align-items:center; gap:6px; padding:7px 9px;
            border:1px solid var(--border); border-radius:9px; background:var(--surface-2);
            color:var(--text); font-size:11px; transition:border-color .18s ease,background .18s ease; }
        .subscription input { width:auto; margin:0; accent-color:var(--accent); }
        .subscription-error { display:none; flex-basis:100%; margin:0; color:#ff9b9b;
            font-size:12px; font-weight:700; }
        .subscriptions.invalid .subscription { border-color:rgba(255,118,118,.72);
            background:rgba(255,118,118,.08); }
        .subscriptions.invalid .subscription-error { display:block; }
        .add-form { display:grid; grid-template-columns:1fr auto; gap:12px; margin-top:16px; }
        .add-form input { margin:0; }
        .account-actions { display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }
        .permissions { grid-column:1 / -1; margin:4px 0 0; padding:16px; border:1px solid var(--border);
            border-radius:12px; background:var(--surface-2); }
        .permissions legend { padding:0 7px; color:var(--text); font-size:13px; font-weight:750; }
        .permissions .permission { margin-top:10px; }
        .library-permissions { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px 16px;
            margin:12px 0 0 28px; padding-top:10px; border-top:1px solid var(--border); }
        .library-permissions[hidden] { display:none; }
        .library-permission small { display:block; color:var(--muted); }
        .account-actions form { margin:0; }
        .add-user-form { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)) minmax(190px,auto) auto;
            gap:12px; align-items:end; }
        .empty { padding:18px 0; color:var(--muted); }
        @media(max-width:700px) {
            .page { padding:26px 16px 60px; } .topbar { align-items:flex-start; margin-bottom:32px; }
            .admin-nav { width:100%; margin-top:-12px; }
            .summary { grid-template-columns:1fr; } .fields,.fields.local-fields { grid-template-columns:1fr; }
            .identity { grid-template-columns:1fr; } .recipient-row { display:flex; align-items:flex-start; flex-direction:column; }
            .recipient-actions { width:100%; } .recipient-actions form { flex:1; }
            .recipient-actions button { width:100%; } .add-form { grid-template-columns:1fr; }
            .add-user-form { grid-template-columns:1fr; }
            .library-permissions { grid-template-columns:1fr; margin-left:0; }
        }
    </style>
<link rel="stylesheet" href="/static/keep-ui.css?v={{ app_version }}">
<script defer src="/static/keep-toast.js?v={{ app_version }}"></script>
<script defer src="/static/keep-interactions.js?v={{ app_version }}"></script>
{% if section == 'users' and not jellyfin %}<script defer src="/static/keep-user-list.js?v={{ app_version }}"></script><script defer src="/static/keep-plex-users.js?v={{ app_version }}"></script>{% endif %}
{% include 'shared_assets.html' %}
</head>
<body class="admin-ui">{% include 'shared_whats_new.html' %}<a class="skip-link" href="#main-content">Skip to content</a>
    {% include 'shared_header.html' %}
    <main class="page" id="main-content" tabindex="-1">
    <div class="page-heading"><h2>{{ {'users':'Users', 'email':'Email', 'activity':'Activity'}[section] }}</h2><p class="subtitle">{{ {'users':'Manage accounts, library access, and Keep permissions.', 'email':'Manage digest recipients and the collections they follow.', 'activity':'Review account changes, library actions and notification deliveries.'}[section] }}</p></div>
    {% include 'shared_admin_tabs.html' %}
    {% if notice %}<div class="notice" id="settings-saved-notice" role="status">{{ notice }}</div>{% endif %}
    {% if section == 'users' and jellyfin and not directory.fresh %}<p class="review-note" role="status">{{ settings_error }}</p>
    {% elif settings_error %}<div class="settings-error" {% if section == "users" %}data-toast-error hidden{% endif %} role="alert">{{ settings_error }}</div>{% endif %}
    {% if section == "users" %}
    {% if unmatched %}
    <form class="review-note upgrade-summary" method="post" action="/settings/users/acknowledge-upgrade">
      <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
      {% include 'review_badge.html' %}
      <span>Paused {{ unmatched }} email {{ 'subscription' if unmatched == 1 else 'subscriptions' }} without a unique account. Users can opt in again in Preferences.</span>
      <button type="submit" class="secondary">Got it</button>
    </form>
    {% endif %}
    {% set reviews = users|selectattr('account_review')|list|length %}
    <div class="review-note review-summary" {% if not reviews %}hidden{% endif %}><strong data-review-count>{{ reviews }} {{ 'account needs' if reviews == 1 else 'accounts need' }} review</strong><button type="button" class="secondary" data-review-filter>Review accounts</button></div>
    {% include 'admin_toolbar.html' %}
    <section class="panel local-draft" id="local-draft" {% if not draft %}hidden{% endif %}>
        <h3>New local user</h3>
        <p class="help">{% if email_delivery_enabled %}Creating this user automatically emails them a single-use password setup link.{% else %}After you create this user, Keep shows a private, single-use setup link for you to copy and share.{% endif %} You never create or see the user’s password.</p>
        <form class="fields local-fields" data-protect-unsaved method="post" action="/settings/users/local">
            {% with user=draft or {'auth_type':'local', 'seerr_id':'', 'plex_id':''}, creating=true %}
                {% include 'user_fields.html' %}
            {% endwith %}
            <div class="user-save-row">
                <button type="button" class="secondary" data-cancel-draft>Cancel</button>
                <button type="submit"{% if not policy.sections %} disabled{% endif %}>{{ 'Create and invite' if email_delivery_enabled else 'Create and get link' }}</button>
            </div>
        </form>
    </section>
    <section class="panel admin-card-list">
        {% from 'shared_time.html' import local_time %}
        {% for user in users %}
        {% set user_name = user.display_name or user.plex_username or "Local user" %}
        <article class="user-card" data-filters="{{ user.auth_type }} {{ user.filter_status if jellyfin else user.status }}{% if user.account_review %} review{% endif %}{% if user.expired %} expired{% endif %}">
            <button type="button" class="admin-card-header" data-user-toggle aria-expanded="false" aria-controls="user-editor-{{ user.plex_id }}" aria-label="Edit {{ user_name }}" aria-describedby="user-address-{{ user.plex_id }} user-status-{{ user.plex_id }}">
            <span class="identity">
                <span class="user-account"><strong>{{ user_name }}</strong><span class="source source-{{ user.auth_type }}">{{ user.auth_type }}</span>{% if user.account_review %}{% include 'review_badge.html' %}{% endif %}{% if user.expired %}<span class="source review-tag">Invitation expired</span>{% endif %}{% if user.is_owner %}<span class="source source-owner"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m12 3 8 3v6c0 4-5 7-8 9-3-2-8-5-8-9V6l8-3Z" stroke="currentColor" stroke-width="1.7"/><path d="m8 12 3 3 5-6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>Owner</span>{% endif %}</span>
                <span id="user-address-{{ user.plex_id }}"><!--email_off-->{{ user.email or user.library_label or '—' }}<!--/email_off--></span>
                <span id="user-status-{{ user.plex_id }}" class="status {{ user.access_tone }}">{{ user.access_label }}</span>
            </span>
            <span class="visually-hidden" data-edit-label>Edit</span>{% include "admin_chevron.html" %}</button>
            <div class="user-editor" id="user-editor-{{ user.plex_id }}" {% if expanded_user == user.plex_id %}data-reopen{% endif %} hidden>
            {% set can_convert = not user.is_owner and user.auth_type == 'plex' and user.plex_access == 'revoked' %}
            {% set converting = can_convert and converting_user == user.plex_id %}
            {% if can_convert %}<div data-plex-editor{% if converting %} hidden{% endif %}>{% endif %}
            <div class="account-meta">
                {% if user.auth_type in ("plex", "jellyfin") and user.plex_username %}<span>{{ user.auth_type|capitalize }} username: {{ user.plex_username }}</span>{% endif %}
                <span>Last sign-in: {{ local_time(user.last_seen_at, label=user.last_seen_label) }}</span>
                {% if user.auth_type == "jellyfin" %}<span>Jellyfin access checked: {{ local_time(directory.verified, label=checked_label) if directory.fresh else 'Unavailable' }}</span>{% endif %}
                {% if user.auth_type == "plex" %}<span>Plex access checked: {{ local_time(user.plex_checked_at, label=user.plex_checked_label) }}</span>{% endif %}
                {% if user.auth_type == "local" and user.status == "pending" %}<span>{{ local_time(user.invite_expires_at, label=user.invite_label) }}</span>{% endif %}
            </div>
            {% if user.conflict and not user.conflict.ignored %}
                {% include 'account_conversion.html' %}
            {% elif user.account_review %}<p class="review-note">{{ user.account_review }}</p>{% endif %}
            <form data-save-key="user-{{ user.plex_id }}" class="fields{% if user.auth_type == 'local' %} local-fields{% endif %}" method="post" action="/settings/users/{{ user.plex_id }}">
                {% with creating=false %}{% include 'user_fields.html' %}{% endwith %}
                <div class="user-save-row">
                    {% if not user.is_owner %}
                    <div class="account-actions">
                        {% if can_convert %}
                        <button type="button" class="secondary" data-conversion-start aria-controls="local-conversion-{{ user.plex_id }}">Convert to local</button>
                        {% endif %}
                        {% if user.auth_type == "local" and user.status != "disabled" %}
                        <button form="user-{{ user.plex_id }}-invite" class="secondary" type="submit">{{ ("Send password reset" if user.password_hash else "Resend setup link") if email_delivery_enabled else ("Get password reset link" if user.password_hash else "Get setup link") }}</button>
                        {% endif %}
                        {% if user.status != "disabled" %}
                        <button form="user-{{ user.plex_id }}-disable" class="danger" type="submit">Disable access</button>
                        {% else %}
                        <button form="user-{{ user.plex_id }}-enable" class="secondary" type="submit">Enable access</button>
                        {% endif %}
                        {% if user.auth_type == "local" and not jellyfin %}
                        <button form="user-{{ user.plex_id }}-delete" class="danger" type="submit">Delete user</button>
                        {% endif %}
                    </div>
                    {% endif %}
                    {% if not jellyfin or user.editable %}<button class="save-button" type="submit"{% if user.auth_type == 'local' and not policy.sections %} disabled{% endif %}{% if user.account_review and (not user.conflict or user.conflict.ignored) %} data-review{% endif %}>{{ 'Save and confirm' if user.account_review and not user.conflict else 'Save' }}</button>{% endif %}
                </div>
            </form>
            {% if can_convert %}</div>{% include 'account_conversion.html' %}{% endif %}
            {% if not user.is_owner %}
            {% if user.auth_type == "local" and user.status != "disabled" %}
            <form id="user-{{ user.plex_id }}-invite" method="post" action="/settings/users/{{ user.plex_id }}/access">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                <input type="hidden" name="action" value="invite">
                {% if jellyfin %}<input type="hidden" name="editor_version" value="{{ user.version }}">{% endif %}
            </form>
            {% endif %}
            {% if user.status != "disabled" %}
            <form id="user-{{ user.plex_id }}-disable" method="post" action="/settings/users/{{ user.plex_id }}/access">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                <input type="hidden" name="action" value="disable">
                {% if jellyfin %}<input type="hidden" name="editor_version" value="{{ user.version }}">{% endif %}
            </form>
            {% endif %}
            {% if user.status == "disabled" %}
            <form id="user-{{ user.plex_id }}-enable" method="post" action="/settings/users/{{ user.plex_id }}/access">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                <input type="hidden" name="action" value="enable">
                {% if jellyfin %}<input type="hidden" name="editor_version" value="{{ user.version }}">{% endif %}
            </form>
            {% endif %}
            {% if user.auth_type == "local" and not jellyfin %}
            <form id="user-{{ user.plex_id }}-delete" method="post" action="/settings/users/{{ user.plex_id }}/access"
                  onsubmit="return confirm('Delete this local user? Their email subscriptions will also be removed.');">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                <input type="hidden" name="action" value="delete">
            </form>
            {% endif %}
            {% endif %}
            </div>
        </article>
        {% else %}<div class="empty">No users yet. Sync {{ 'Jellyfin' if jellyfin else 'Plex' }} users or add a local user.</div>{% endfor %}
    </section>
    {% endif %}
    {% if section == "activity" %}
    {% if owner_review.activity %}
    <div class="review-note review-summary" data-activity-summary{% if activity_filter == 'review' %} hidden{% endif %}>
        <strong>{{ owner_review.activity }} {{ 'item needs' if owner_review.activity == 1 else 'items need' }} review</strong>
        <a class="secondary" href="/settings/activity?filter=review">Review activity</a>
    </div>
    {% endif %}
    <section class="panel activity-panel">
        {% include 'activity_filters.html' %}
        {% include 'activity_history.html' %}
    </section>
    {% endif %}
    <script>
        const savedNotice = document.getElementById("settings-saved-notice");
        if (savedNotice) {
            window.setTimeout(() => {
                savedNotice.classList.add("dismissed");
                window.setTimeout(() => savedNotice.remove(), 250);
            }, 3500);
        }
        const currentUrl = new URL(window.location.href);
        {% if request.method == 'POST' %}
        currentUrl.pathname = {{ admin_active_path|tojson }};
        window.history.replaceState({}, "", currentUrl);
        {% endif %}
        if (currentUrl.searchParams.has("saved")) {
            currentUrl.searchParams.delete("saved");
            window.history.replaceState({}, "", currentUrl);
        }
    </script>
</main></body></html>
    """, **context)


LIBRARY_REQUIRED = 'Select at least one library for this user.'


def local_requester_options():
    store = seerr_store()
    scope = seerr.namespace(connection_value)
    snapshot = store.read(connection_value)
    with closing(attribution_db()) as db:
        links = dict(db.execute("SELECT keep_id,seerr_id FROM seerr_links WHERE scope=?", (scope,)))
        native = {row[0] for row in db.execute("SELECT plex_id FROM user_profiles WHERE auth_type IN ('plex','jellyfin')")}
    current = snapshot['state'] == 'current'
    options = {str(u['id']): u['label'] for u in snapshot['users'] if current
               and u['plex_id'] not in native and u.get('jellyfin_id') not in native}
    return dict(scope=scope, current=current, links=links, options=options,
                assigned={str(value) for value in links.values()})


class RequesterError(ValueError):
    pass


def save_local_requester(db, store, uid):
    """Change only this local account inside the profile write transaction."""
    if 'seerr_id' not in request.form:
        return False
    scope = seerr.namespace(connection_value)
    row = db.execute("SELECT seerr_id FROM seerr_links WHERE scope=? AND keep_id=?", (scope, uid)).fetchone()
    previous = str(row[0]) if row else ''
    selected = request.form['seerr_id']
    if request.form.get('seerr_scope') != scope or request.form.get('previous_link', '') != previous:
        raise RequesterError('Seerr settings or account links changed. Reload Users and try again.')
    if selected == previous:
        return False
    if selected:
        if not connection_settings.configured('seerr',connection_value):
            raise RequesterError('Seerr is unavailable. Refresh Users and try again.')
        snapshot = store.read(connection_value)
        match = next((u for u in snapshot['users'] if str(u['id']) == selected), None)
        if snapshot['state'] != 'current' or not match:
            raise RequesterError('Refresh Seerr request history in Jobs before linking this account.')
        if db.execute("SELECT 1 FROM user_profiles WHERE auth_type IN ('plex','jellyfin') AND plex_id IN (?,?)",
                      (match['plex_id'], match.get('jellyfin_id'))).fetchone() or db.execute(
                "SELECT 1 FROM seerr_links WHERE scope=? AND seerr_id=?", (scope, match['id'])).fetchone():
            raise RequesterError('This Seerr account is already linked to another user.')
    db.execute("DELETE FROM seerr_links WHERE scope=? AND keep_id=?", (scope, uid))
    if selected:
        db.execute("INSERT INTO seerr_links(scope,keep_id,seerr_id) VALUES (?,?,?)",
                   (scope, uid, match['id']))
    return True


@app.post("/settings/users/<plex_id>")
def save_user_settings(plex_id):
    if getattr(g, 'jellyfin_setup', False):
        return jellyfin_user_settings()
    denied = require_owner()
    if denied:
        return denied
    csrf_error = require_form_csrf()
    if csrf_error:
        return csrf_error
    full_name = " ".join(request.form.get("full_name", "").split())
    display_name = " ".join(request.form.get("display_name", "").split())
    with closing(attribution_db()) as db:
        profile = db.execute("SELECT * FROM user_profiles WHERE plex_id = ?",
                             (str(plex_id),)).fetchone()
    if not profile:
        return "Plex user not found", 404
    def editor_error(message, field, status=400):
        session['expanded_user'] = str(plex_id)
        return render_settings_section('users', error=message, invalid_field=field), status

    email_address = profile["email"]
    if profile["auth_type"] == "local":
        email_address = request.form.get("email", "").strip().lower()
        if not valid_email_address(email_address):
            return editor_error('Enter a valid email address', 'email')
    can_remove_any = int(
        str(plex_id) != owner_id() and request.form.get("can_remove_any") == "1"
    )
    can_keep_forever = int(
        str(plex_id) != owner_id() and request.form.get("can_keep_indefinitely") == "1"
    )
    can_delete = int(
        str(plex_id) != owner_id() and request.form.get("can_delete_media") == "1"
    )
    selected_libraries = set(request.form.getlist("library_key")) if can_delete or profile["auth_type"] == "local" else set()
    can_delete_any = int(can_delete and request.form.get('can_delete_any') == '1')
    available_libraries = {library["library_key"] for library in media_libraries()}
    if profile['auth_type'] == 'local' and not selected_libraries:
        return editor_error(LIBRARY_REQUIRED, 'libraries')
    if profile['auth_type'] != 'local' and not selected_libraries.issubset(available_libraries):
        return "Select configured media libraries", 400
    if len(full_name) > 120 or len(display_name) > 60:
        return "Name is too long", 400
    store = seerr_store() if profile['auth_type'] == 'local' else None
    if store is None and 'seerr_id' in request.form:
        return 'Plex accounts match automatically', 400
    try:
        with closing(attribution_db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            profile = db.execute('SELECT * FROM user_profiles WHERE plex_id=?', (str(plex_id),)).fetchone()
            if not profile:
                return 'User not found', 404
            grants = {row[0] for row in db.execute('SELECT library_key FROM user_library_permissions WHERE user_id=?',(plex_id,))}
            if 'editor_version' in request.form and request.form['editor_version'] != editor_version(profile, grants):
                raise AccountError('Account settings changed. Reload Users to review before saving.', 'full_name')
            library_state = plex_user_library_editor_state(db, profile, library_policy(db)['roots'])
            expected_state = request.form.get('plex_library_state', '')
            if ((library_state['mode'] == 'auto' or expected_state)
                    and not secrets.compare_digest(expected_state, library_state['generation'])):
                return 'Library access changed. Refresh Users and try again.', 409
            follow_plex = library_state['mode'] == 'auto' and request.form.get('follow_plex_libraries') == '1'
            if follow_plex:
                can_delete, can_delete_any = profile['can_delete_media'], profile['can_delete_any']
            changed = db.execute(
                """UPDATE user_profiles
                   SET email = ?, full_name = ?, display_name = ?, can_remove_any = ?,
                       can_keep_indefinitely = ?, can_delete_media = ?, can_delete_any = ?
                   WHERE plex_id = ?""",
                (email_address, full_name, display_name, can_remove_any,
                 can_keep_forever, can_delete, can_delete_any, str(plex_id)),
            ).rowcount
            if str(plex_id) != owner_id() and not follow_plex:
                plex_user_defaults.manual_library_override(db, str(plex_id))
                db.execute("DELETE FROM user_library_permissions WHERE user_id = ?", (str(plex_id),))
                db.executemany("""INSERT INTO user_library_permissions(user_id, library_key)
                    VALUES (?, ?)""", ((str(plex_id), key) for key in selected_libraries if store is None))
            if not store and profile['account_review'].startswith('Review Manage Library'):
                db.execute("UPDATE user_profiles SET account_review='' WHERE plex_id=?",(plex_id,))
            linked = store is not None and save_local_requester(db, store, str(plex_id))
            if store is not None:
                check_local_save(db, plex_id, selected_libraries, can_delete, can_delete_any, email_address)
                if profile['email'] != email_address:
                    retire_email(db,profile['email'],email_address)
                    conflict = json.loads(profile['plex_conflict'] or '{}')
                    if not conflict.get('ignored') and not profile['former_plex']:
                        db.execute('UPDATE user_profiles SET plex_conflict=NULL WHERE plex_id=?',(plex_id,))
                    db.execute('UPDATE user_profiles SET session_version=session_version+1,invite_token_hash=NULL,invite_expires_at=NULL WHERE plex_id=?',(plex_id,))
    except AccountError as exc:
        return editor_error(str(exc),exc.field)
    except RequesterError as exc:
        return editor_error(str(exc), 'seerr_id', 409)
    except sqlite3.IntegrityError:
        return editor_error('A local user with that email address already exists', 'email', 409)
    if not changed:
        return "Plex user not found", 404
    label = display_name or full_name or email_address or plex_id
    if linked:
        log_activity('user-seerr', f'Updated Seerr link for {label}')
    if profile['account_review']:
        log_activity('user-reviewed', f'Reviewed access for {label}')
    if (profile['can_remove_any'],profile['can_keep_indefinitely'],profile['can_delete_media'],profile['can_delete_any']) != (
            can_remove_any,can_keep_forever,can_delete,can_delete_any):
        log_activity('user-permissions', f'Changed permissions for {label}')
    previous = set(json.loads(profile['local_sections'] or '[]')) if store else grants
    if not follow_plex and selected_libraries != previous:
        log_activity('user-libraries', f'Changed library selection for {label} ({len(selected_libraries)} selected)')
    log_activity("user-updated", f"Updated user profile for {display_name or full_name or email_address}")
    session["expanded_user"] = str(plex_id)
    return redirect_to_settings_with_notice("user")


def valid_email_address(value):
    """Keep the existing address policy without backtracking over domain dots."""
    if not value or len(value) > 254 or value.count('@') != 1:
        return False
    if any(character.isspace() for character in value):
        return False
    local, _, domain = value.partition('@')
    return bool(local and '.' in domain[1:-1])


@app.post("/settings/users/local")
def create_local_user():
    if getattr(g, 'jellyfin_setup', False):
        return jellyfin_user_settings()
    denied = require_owner()
    if denied:
        return denied
    csrf_error = require_form_csrf()
    if csrf_error:
        return csrf_error
    email_address = request.form.get("email", "").strip().lower()
    full_name = " ".join(request.form.get("full_name", "").split())
    display_name = " ".join(request.form.get("display_name", "").split())
    add_recipient = email_enabled() and request.form.get("add_recipient") == "1"
    libraries = set(request.form.getlist('library_key'))
    permissions = {field: request.form.get(field) == '1' for field in
                   ('can_remove_any', 'can_keep_indefinitely', 'can_delete_media', 'can_delete_any')}
    if not permissions['can_delete_media']:
        permissions['can_delete_any'] = False

    def invalid(message, status=400, field='email'):
        draft = dict(auth_type='local', plex_id='', email=email_address, full_name=full_name,
                     display_name=display_name, library_grants=libraries, add_recipient=add_recipient,
                     seerr_id=(request.form.get('seerr_id', '') if request.form.get('seerr_scope') ==
                               seerr.namespace(connection_value) else ''), **permissions)
        return render_settings_section('users', error=message, draft=draft, invalid_field=field), status

    if not valid_email_address(email_address):
        return invalid("Enter a valid email address")
    if not full_name or not display_name:
        return invalid("Full name and display name are required", field='full_name' if not full_name else 'display_name')
    if len(full_name) > 120 or len(display_name) > 60:
        return invalid("Name is too long", field='full_name' if len(full_name) > 120 else 'display_name')
    if not libraries:
        return invalid(LIBRARY_REQUIRED, field='libraries')
    local_id = f"local:{uuid.uuid4().hex}"
    store = seerr_store()
    try:
        with closing(attribution_db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""INSERT INTO user_profiles
                (plex_id, email, full_name, display_name, auth_type, status,
                 can_remove_any, can_keep_indefinitely, can_delete_media, can_delete_any)
                VALUES (:id, :email, :full_name, :display_name, 'local', 'pending',
                        :can_remove_any, :can_keep_indefinitely, :can_delete_media, :can_delete_any)""",
                dict(id=local_id, email=email_address, full_name=full_name, display_name=display_name,
                     **permissions))
            if not db.execute('SELECT 1 FROM user_profiles WHERE lower(email)=lower(?) AND plex_id<>?',(email_address,local_id)).fetchone():
                retire_email(db,email_address)
            db.execute('UPDATE user_profiles SET email_watermark=? WHERE plex_id=?',(plex_user_defaults.queue_watermark(db),local_id))
            save_local_requester(db, store, local_id)
            allowed = check_local_save(db, local_id, libraries, permissions['can_delete_media'],
                                       permissions['can_delete_any'], email_address)
            if add_recipient:
                db.execute("""INSERT INTO email_recipients(email, enabled) VALUES (?, 1)
                    ON CONFLICT(email) DO UPDATE SET enabled = 1""", (email_address,))
                scope = plex_defaults_scope()
                topics = plex_defaults_email.collection_mappings(db, scope, recipient_collection_ids())
                db.executemany("""INSERT OR IGNORE INTO recipient_subscriptions
                    (email, collection_id, enabled) VALUES (?, ?, 1)""",
                    [(email_address, cid) for cid, sections in topics.items() if set(sections) <= allowed])
    except RequesterError as exc:
        return invalid(str(exc), 409, 'seerr_id')
    except AccountError as exc:
        return invalid(str(exc), 409 if exc.field=='email' else 400, exc.field)
    except sqlite3.IntegrityError:
        return invalid("A local user with that email address already exists", 409)
    session["expanded_user"] = local_id
    log_activity("user-created", f"Added local user {full_name}")
    if add_recipient:
        log_activity("recipient-added", f"Enabled digest email for {email_address}")
    try:
        token = issue_local_setup(local_id)
        if not email_enabled():
            return private_setup_link(token)
    except Exception:
        app.logger.error("Local account created but setup email failed for %s", local_id)
        return render_settings_section('users', error="The account was created, but the setup email could not be sent. Use Resend setup link."), 502
    return redirect_to_settings_with_notice("local")


@app.post('/settings/users/<user_id>/convert')
def convert_account(user_id):
    denied = require_owner() or require_form_csrf()
    if denied:
        return denied
    action = request.form.get('decision')
    if user_id == owner_id() or action not in ('local', 'plex', 'keep'):
        return 'Invalid conversion', 400
    snapshot = get_plex_user_access_snapshot() if action != 'keep' else None
    store = seerr_store()
    proof, proof_scope = None, None
    if action == 'plex' and _plex_snapshot_current(snapshot):
        with closing(attribution_db()) as db:
            source = db.execute("SELECT can_delete_media FROM user_profiles WHERE plex_id=?",(user_id,)).fetchone()
        if source and source[0]:
            proof,proof_scope,_ = get_plex_library_access_snapshot(snapshot)
    new_id = user_id
    try:
        with closing(attribution_db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA defer_foreign_keys=ON')
            row = db.execute('SELECT * FROM user_profiles WHERE plex_id=?',(user_id,)).fetchone()
            grants = {r[0] for r in db.execute('SELECT library_key FROM user_library_permissions WHERE user_id=?',(user_id,))}
            if not row or request.form.get('editor_version') != editor_version(row, grants):
                raise ValueError('Account changed. Reload Users and review again.')
            if action != 'keep' and not _plex_snapshot_current(snapshot):
                raise ValueError('Plex access could not be verified. Try again after a successful sync.')
            disabled = row['status'] == 'disabled'
            conflict = json.loads(row['plex_conflict'] or '{}')
            if action == 'local':
                if row['auth_type'] != 'plex' or row['plex_access'] != 'revoked' or user_id in snapshot['authorized']:
                    raise ValueError('Only accounts with confirmed loss of Plex access can convert to local.')
                new_id = 'local:' + uuid.uuid4().hex
                address = request.form.get('email','').strip().lower()
                if not valid_email_address(address):
                    raise ValueError('Enter a valid email address.')
                manage = request.form.get('can_delete_media') == '1'
                override = manage and request.form.get('can_delete_any') == '1'
                save_local_requester(db, store, new_id)
                db.execute("""UPDATE user_profiles SET plex_id=?, auth_type='local', former_plex=?,
                    email=?, plex_username='', status=?, can_delete_media=?, can_delete_any=?,
                    can_keep_indefinitely=?, can_remove_any=?, full_name=?, display_name=? WHERE plex_id=?""",
                    (new_id,user_id,address,'disabled' if disabled else 'pending',manage,override,
                     request.form.get('can_keep_indefinitely')=='1',request.form.get('can_remove_any')=='1',
                     request.form.get('full_name','').strip()[:120], request.form.get('display_name','').strip()[:60],user_id))
                check_local_save(db,new_id,set(request.form.getlist('library_key')),manage,override,address)
            else:
                if row['auth_type'] != 'local' or not conflict or conflict.get('ignored'):
                    raise ValueError('There is no pending Plex account to review.')
                if action == 'keep':
                    conflict['ignored'] = True
                    db.execute('UPDATE user_profiles SET plex_conflict=? WHERE plex_id=?',(json.dumps(conflict),user_id))
                else:
                    new_id = conflict['id']
                    identity = snapshot['profiles'].get(new_id)
                    if (new_id == owner_id() or not identity or identity['email'] != conflict['email']
                            or identity['username'] != conflict['username']
                            or db.execute('SELECT 1 FROM user_profiles WHERE plex_id=? OR (plex_id<>? AND lower(email)=lower(?) AND email<>?)',
                                          (new_id,user_id,identity['email'],'')).fetchone()):
                        raise ValueError('Plex identity changed. Sync Plex users and review again.')
                    db.execute("""UPDATE user_profiles SET plex_id=?, auth_type='plex', former_plex=NULL,
                        plex_conflict=NULL, email=?, plex_username=?, status=?, plex_access='active',
                        plex_checked_at=CURRENT_TIMESTAMP, plex_sync_visible=1, local_sections=NULL,
                        account_review='', can_delete_media=0, can_delete_any=0 WHERE plex_id=?""",
                        (new_id,identity['email'],identity['username'],'disabled' if disabled else 'active',user_id))
                    plex_user_defaults.manual_library_override(db,new_id)
                    share = proof['users'].get(new_id) if proof and proof_scope == plex_defaults_scope() else None
                    if row['can_delete_media'] and share and not share['restricted']:
                        policy = library_policy(db)
                        selected = set(json.loads(row['local_sections'] or '[]'))
                        selected.intersection_update(section_key(k) for k in share['sections'])
                        roots = mapped_roots(policy,selected)
                        verified = bool(row['can_delete_any'])
                        if not verified and policy['seerr']:
                            feed = store.read(connection_value)
                            linked = db.execute('SELECT seerr_id FROM seerr_links WHERE keep_id=? AND scope=?',
                                                (user_id,seerr.namespace(connection_value))).fetchone()
                            matches = [u['id'] for u in feed['users'] if str(u['plex_id'])==new_id]
                            verified = feed['state']=='current' and linked and matches==[linked[0]]
                        if roots and verified:
                            db.execute('UPDATE user_profiles SET can_delete_media=1,can_delete_any=? WHERE plex_id=?',
                                       (row['can_delete_any'],new_id))
                            db.executemany('INSERT INTO user_library_permissions VALUES (?,?)',
                                           ((new_id,key) for key in roots))
                        else:
                            db.execute('UPDATE user_profiles SET account_review=? WHERE plex_id=?',
                                       ('Review Manage Library after converting this account.',new_id))
            if new_id != user_id:
                converted = db.execute('SELECT email FROM user_profiles WHERE plex_id=?',(new_id,)).fetchone()
                retire_email(db,row['email'],converted['email'])
                db.execute('UPDATE plex_defaults_email_links SET user_id=? WHERE user_id=?',(new_id,user_id))
                db.execute("""UPDATE user_profiles SET password_hash='', invite_token_hash=NULL, invite_expires_at=NULL,
                    session_version=session_version+1 WHERE plex_id=?""",(new_id,))
                db.execute('UPDATE keep_attribution SET user_id=? WHERE user_id=?',(new_id,user_id))
                db.execute('UPDATE user_feature_acknowledgements SET user_id=? WHERE user_id=?',(new_id,user_id))
                db.execute('DELETE FROM user_library_permissions WHERE user_id=?',(user_id,))
                db.execute('DELETE FROM seerr_links WHERE keep_id=?',(user_id,))
                db.execute('UPDATE pushover_preferences SET user_id=? WHERE user_id=?',(new_id,user_id))
                db.execute('DELETE FROM plex_user_default_modes WHERE user_id=?',(user_id,))
    except (ValueError, RequesterError, sqlite3.IntegrityError) as exc:
        session['expanded_user'] = user_id
        message = 'Account details conflict with another user.' if isinstance(exc,sqlite3.Error) else str(exc)
        return render_settings_section('users', error=message,
            converting_user=user_id if action == 'local' else None), 409
    label = {'local':'Converted Plex account to local','plex':'Converted local account to Plex',
             'keep':'Kept local account and blocked matching Plex login'}[action]
    log_activity('user-updated', f"{label} for {row['display_name'] or row['plex_username'] or user_id}")
    session['expanded_user'] = new_id
    if action=='local' and not disabled:
        try:
            token = issue_local_setup(new_id)
            if not email_enabled():
                return private_setup_link(token)
        except Exception:
            return render_settings_section('users',error='Converted to local. Use Resend setup link to retry delivery.'),502
    return redirect_to_settings_with_notice('user')


@app.post("/settings/users/<path:user_id>/access")
def update_user_access(user_id):
    if getattr(g, 'jellyfin_setup', False):
        return jellyfin_user_settings()
    denied = require_owner()
    if denied:
        return denied
    csrf_error = require_form_csrf()
    if csrf_error:
        return csrf_error
    with closing(attribution_db()) as db:
        profile = db.execute("SELECT * FROM user_profiles WHERE plex_id = ?",
                             (user_id,)).fetchone()
    if not profile:
        return "User not found", 404
    if str(user_id) == owner_id():
        return "Owner access cannot be changed", 400
    action = request.form.get("action")
    if action == "invite":
        if profile["auth_type"] != "local":
            return "Password links are only available for local users", 400
        if profile["status"] == "disabled":
            return "Enable this account before sending a setup link", 400
        try:
            token = issue_local_setup(user_id, reset=bool(profile["password_hash"]))
            if not email_enabled():
                return private_setup_link(token)
        except Exception:
            app.logger.error("Could not send local setup email for %s", user_id)
            return "The setup email could not be sent", 502
        log_activity("password-link-sent", f"Sent a password link to {profile['email']}")
        return redirect_to_settings_with_notice("invite")
    if action == "delete":
        if profile["auth_type"] != "local":
            return "Plex users cannot be deleted manually", 400
        label = profile["full_name"] or profile["display_name"] or profile["email"]
        with closing(attribution_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM user_profiles WHERE plex_id=? AND auth_type='local'",
                                 (user_id,)).fetchone()
            if not current or current['session_version'] != profile['session_version'] or current['email'] != profile['email']:
                return 'Account changed. Refresh Users and try again.', 409
            db.execute("DELETE FROM user_library_permissions WHERE user_id = ?", (user_id,))
            retire_email(db, current['email'])
            db.execute("DELETE FROM user_feature_acknowledgements WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM pushover_preferences WHERE user_id = ?", (user_id,))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seerr_links'").fetchone():
                db.execute("DELETE FROM seerr_links WHERE keep_id=?", (user_id,))
            db.execute("DELETE FROM user_profiles WHERE plex_id = ?", (user_id,))
        log_activity("user-deleted", f"Deleted local user {label}")
        return redirect_to_settings_with_notice("deleted")
    if action == 'enable' and profile['auth_type']=='local':
        seerr_store()
    if action not in ("disable", "enable"):
        return "Invalid access action", 400
    with closing(attribution_db()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        current = db.execute("SELECT * FROM user_profiles WHERE plex_id=?",(user_id,)).fetchone()
        if not current or current['session_version'] != profile['session_version']:
            return 'Account changed. Refresh Users and try again.',409
        profile = current
        if action == "disable":
            db.execute("""UPDATE user_profiles SET status = 'disabled',
                invite_token_hash = NULL, invite_expires_at = NULL,
                session_version = session_version + 1 WHERE plex_id = ?""", (user_id,))
        else:
            if profile['auth_type']=='local':
                linked = db.execute('SELECT 1 FROM seerr_links WHERE keep_id=? AND scope=?',
                                    (user_id,seerr.namespace(connection_value))).fetchone()
                problem = local_problem(library_policy(db), set(json.loads(profile['local_sections'] or '[]')),
                                        profile['can_delete_media'], profile['can_delete_any'], linked)
                if problem:
                    session['expanded_user'] = user_id
                    db.rollback()
                    return render_settings_section('users', error=problem), 400
            next_status = ("active" if profile["auth_type"] == "plex" or profile["password_hash"]
                           else "pending")
            db.execute("UPDATE user_profiles SET status = ? WHERE plex_id = ?",
                       (next_status, user_id))
    label = (profile["full_name"] or profile["display_name"] or
             profile["plex_username"] or profile["email"])
    log_activity(f"user-{action}d", f"{action.title()}d access for {label}")
    return redirect_to_settings_with_notice("access")


@app.post("/settings/recipients")
@app.post("/settings/recipients/preferences")
def retired_recipient_editor():
    return require_owner() or require_form_csrf() or ('Manage your email subscriptions in Preferences.', 410)


def require_csrf():
    expected = session.get("csrf_token")
    supplied = request.headers.get("X-CSRF-Token")

    if not expected or not supplied or not secrets.compare_digest(expected, supplied):
        return jsonify({"error": "invalid csrf token"}), 403

    return None


@app.post("/api/announcements/seen")
def mark_announcement_seen():
    csrf_error = require_csrf()
    if csrf_error:
        return csrf_error
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("version") != ANNOUNCEMENT_VERSION:
        return jsonify(error="This announcement has changed. Refresh the page and try again."), 409
    user_id = str(current_user()['id'])
    with closing(attribution_db()) as db, db:
        db.execute("""INSERT INTO user_feature_acknowledgements
            (user_id, feature_key, version, acknowledged_at)
            VALUES (?, 'whats-new', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id, feature_key) DO UPDATE SET
                version=excluded.version, acknowledged_at=CURRENT_TIMESTAMP""",
            (user_id, ANNOUNCEMENT_VERSION))
    response = jsonify(status="seen")
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@app.post("/api/remove-kept")
@serialized_keep_change
def remove_kept():
    csrf_error = require_csrf()
    if csrf_error:
        return csrf_error
    payload = request.get_json(silent=True) or {}

    exclusion_id = payload.get("exclusionId")
    collection_id = payload.get("collectionId")

    if not exclusion_id or collection_id not in get_collections():
        return jsonify({"error": "invalid request"}), 400

    try:
        exclusion = next((item for item in get_collection_exclusions(collection_id).get("items", [])
                          if str(item.get("id")) == str(exclusion_id)), None)
        if exclusion is None or not title_access(only_id=exclusion.get("mediaServerId")).allows(exclusion.get("mediaServerId")):
            return jsonify({"error": "exclusion not found in collection"}), 404

        media_id = str(exclusion["mediaServerId"])
        if not current_account_session():
            return jsonify(error="Account access changed. Sign in again."), 403
        if not can_remove_keep(collection_id, media_id):
            return jsonify({"error": "Only the user who kept this item or a Keep manager can remove it"}), 403

        change_maintainerr_exclusion(media_id, collection_id, 1)

        with closing(attribution_db()) as db, db:
            db.execute("DELETE FROM keep_attribution WHERE collection_id = ? AND media_id = ?",
                       (str(collection_id), media_id))
            db.execute("DELETE FROM keep_schedules WHERE collection_id = ? AND media_id = ?",
                       (str(collection_id), media_id))

        title = (exclusion.get("mediaData") or {}).get("title") or f"Plex item {media_id}"
        activity_id = log_activity("keep-removed", f"Removed {title} from Kept in {get_collections()[collection_id]}")

        queue_keep_action(activity_id, 'KEEP_REMOVED', collection_id, exclusion, title)
        return jsonify({"status": "removed"})
    except requests.RequestException:
        return jsonify({"error": "Keep could not remove this title. Please try again."}), 502


@app.post("/api/update-keep")
@serialized_keep_change
def update_keep():
    csrf_error = require_csrf()
    if csrf_error:
        return csrf_error
    payload = request.get_json(silent=True) or {}
    collection_id = payload.get("collectionId")
    media_id = str(payload.get("mediaId") or "")
    duration = payload.get("duration")
    if not media_id or collection_id not in get_collections() or duration not in {"temporary", "indefinite"}:
        return jsonify({"error": "invalid request"}), 400

    try:
        exclusion = next((item for item in get_collection_exclusions(collection_id).get("items", [])
                          if str(item.get("mediaServerId")) == media_id), None)
        if exclusion is None or not title_access(only_id=exclusion.get("mediaServerId")).allows(exclusion.get("mediaServerId")):
            return jsonify({"error": "exclusion not found in collection"}), 404
        if not current_account_session():
            return jsonify(error="Account access changed. Sign in again."), 403
        if not can_manage_keep(collection_id, media_id):
            return jsonify({"error": "Only the user who kept this item or a Keep manager can change its duration"}), 403
        if duration == "indefinite" and not can_keep_indefinitely():
            return jsonify({"error": "Indefinite keeps require permission"}), 403

        return set_keep_duration(collection_id, media_id, duration, exclusion)
    except requests.RequestException:
        return jsonify({"error": "Keep could not update this title. Please try again."}), 502


def set_keep_duration(collection_id, media_id, duration, exclusion, *, binding=None):
    keep_days = temporary_keep_days() if duration == 'temporary' else None
    expires_at = None
    extension_available_at = None
    if duration == "temporary":
        now = datetime.now(timezone.utc)
        with closing(attribution_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT expires_at, extension_available_at
                FROM keep_schedules WHERE collection_id = ? AND media_id = ?""",
                (str(collection_id), media_id)).fetchone()
            if existing and existing["expires_at"]:
                available_text = existing["extension_available_at"]
                if available_text:
                    available = datetime.strptime(
                        available_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    if now < available:
                        return jsonify({"error": "Extension is not available yet",
                                        "availableAt": available_text}), 409
                current = datetime.strptime(
                    existing["expires_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                expires_at = temporary_keep_expiry(max(now, current), days=keep_days)
                extension_available_at = db_timestamp(current)
            else:
                expires_at = temporary_keep_expiry(now, days=keep_days)
            jellyfin_titles.bind(db, binding)
            db.execute("""INSERT INTO keep_schedules
                (collection_id, media_id, expires_at, extension_available_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(collection_id, media_id) DO UPDATE SET
                    created_at=CASE WHEN keep_schedules.expires_at IS NULL
                        THEN CURRENT_TIMESTAMP ELSE keep_schedules.created_at END,
                    expires_at=excluded.expires_at,
                    extension_available_at=excluded.extension_available_at""",
                (str(collection_id), media_id, expires_at, extension_available_at))
    else:
        with closing(attribution_db()) as db, db:
            jellyfin_titles.bind(db, binding)
            changed = db.execute("""INSERT INTO keep_schedules
                (collection_id, media_id, expires_at, extension_available_at)
                VALUES (?, ?, NULL, NULL)
                ON CONFLICT(collection_id, media_id) DO UPDATE SET
                    expires_at=NULL, extension_available_at=NULL
                WHERE keep_schedules.expires_at IS NOT NULL""",
                (str(collection_id), media_id)).rowcount

    title = (exclusion.get("mediaData") or {}).get("title") or f"Plex item {media_id}"
    action = "Extended" if duration == "temporary" else "Made indefinite"
    activity_id = log_activity("keep-updated", f"{action} keep for {title} in {get_collections()[collection_id]}")
    if duration == 'temporary':
        kind = 'KEEP_EXTENDED' if existing and existing['expires_at'] else 'KEEP_ADDED'
        queue_keep_action(activity_id, kind, collection_id, exclusion, title, keep_days)
    elif changed:
        queue_keep_action(activity_id, 'KEEP_INDEFINITE', collection_id, exclusion, title)
    return jsonify({"status": "updated", "duration": duration, "expiresAt": expires_at,
                    "extensionAvailableAt": extension_available_at, "durationDays": keep_days})


@app.get("/health")
def health():
    return {"status": "ok"}, 200


@app.get("/api/counts")
def media_counts():
    try:
        leaving, kept, _ = current_lists()
        counts = {"leaving": sum(map(len, leaving.values())), "kept": sum(map(len, kept.values()))}
    except requests.RequestException:
        return jsonify({"error": "Counts temporarily unavailable"}), 502
    response = jsonify(counts)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/api/media")
def media():
    result = {}
    leaving, = visible_collections(collection_items(get_collection_media))
    for collection_id, collection_name in get_collections().items():
        items = leaving[collection_id]
        if not items and not is_owner():
            continue
        result[str(collection_id)] = {
            "name": collection_name,
            "total": len(items),
            "items": items,
        }

    return jsonify(result)


@app.post("/api/keep")
@serialized_keep_change
def keep():
    csrf_error = require_csrf()
    if csrf_error:
        return csrf_error

    data = request.get_json(silent=True) or {}

    media_id = data.get("mediaId")
    collection_id = data.get("collectionId")
    duration = data.get("duration", "temporary")

    if not media_id or collection_id not in get_collections() or duration not in {"temporary", "indefinite"}:
        return {"error": "Invalid request"}, 400
    if duration == "indefinite" and not can_keep_indefinitely():
        return {"error": "Indefinite keeps require permission"}, 403

    collection_data = get_collection_media(collection_id)

    valid_media_ids = {
        str(item.get("mediaServerId"))
        for item in collection_data.get("items", [])
    }

    if str(media_id) not in valid_media_ids or not title_access(only_id=media_id).allows(media_id):
        return {"error": "Media item is not eligible for KEEP"}, 400
    media_item = next(item for item in collection_data.get("items", [])
                      if str(item.get("mediaServerId")) == str(media_id))

    if not current_account_session():
        return jsonify(error="Account access changed. Sign in again."), 403
    change_maintainerr_exclusion(media_id, collection_id, 0)

    keep_days = temporary_keep_days() if duration == 'temporary' else None
    created = record_keeper(collection_id, media_id, session["plex_user"], duration=duration, days=keep_days)
    cancel_queued_notifications(collection_id, media_id)

    # Remove only this title's collection membership. A full rule execution
    # would also re-add unrelated titles whose exclusions were just removed.
    removal = requests.delete(
        f"{connection_value('MAINTAINERR_URL')}/api/collections/media",
        params={"mediaId": str(media_id), "collectionId": collection_id},
        timeout=30,
    )
    removal.raise_for_status()

    title = (media_item.get("mediaData") or {}).get("title") or f"Plex item {media_id}"
    duration_label = f"for {keep_days} {'day' if keep_days == 1 else 'days'}" if duration == "temporary" else "indefinitely"
    activity_id = log_activity("keep-added", f"Kept {title} {duration_label} from {get_collections()[collection_id]}")

    if created:
        kind = 'KEEP_ADDED' if duration == 'temporary' else 'KEEP_INDEFINITE'
        queue_keep_action(activity_id, kind, collection_id, media_item, title, keep_days)
    return {"status": "protected", "duration": duration, "durationDays": keep_days}, 200

# Webhook events are durably queued; only the dedicated worker sends mail.
DIGEST_QUIET_SECONDS = max(60, int(os.environ.get("DIGEST_QUIET_SECONDS", "600")))
DIGEST_WORKER_HEARTBEAT_PATH = os.environ.get(
    "DIGEST_WORKER_HEARTBEAT_PATH",
    os.path.join(os.path.dirname(os.path.abspath(KEEP_DB_PATH)), "digest-worker.heartbeat"),
)
REMINDER_SCAN_SECONDS = 15 * 60
REMINDER_KIND = "MEDIA_ABOUT_TO_BE_HANDLED"
DIGEST_TYPES = {"MEDIA_ADDED_TO_COLLECTION", "MEDIA_ABOUT_TO_BE_HANDLED"}


def job_store():
    store = app.extensions.get('keep_jobs')
    if store is None or store.path != KEEP_DB_PATH:
        store = background_jobs.Store(KEEP_DB_PATH, logger=app.logger)
        app.extensions['keep_jobs'] = store
    return store


def release_store():
    store = app.extensions.get('keep_release_updates')
    if store is None or store.path != Path(KEEP_DB_PATH) or store.installed_version != APP_VERSION:
        store = release_updates.Store(KEEP_DB_PATH, installed_version=APP_VERSION)
        app.extensions['keep_release_updates'] = store
    return store


def _background_maintenance_once(state):
    """One existing worker pass, with durable, credential-free job results."""
    jobs = job_store()
    try:
        updates = release_store()
        requested = jobs.requested('release-check', first_attempt=True)
        if updates.due(force=requested):
            run_maintenance_job(jobs, 'release-check', lambda: updates.check(force=requested),
                                interval=release_updates.CHECK_INTERVAL,
                                result_fn=release_updates.job_result)
    except (sqlite3.Error, OSError):
        app.logger.warning('Release check deferred; continuing scheduled maintenance')
    run_maintenance_job(jobs, 'onboarding-cleanup', onboarding.cleanup)
    _settings_snapshot.set(connection_settings.snapshot())
    jellyfin = owner_id().startswith('jellyfin:')
    sync_job = 'jellyfin-access-sync' if jellyfin else 'plex-access-sync'
    interval = jobs.interval(sync_job, jellyfin_users.REFRESH if jellyfin else PLEX_ACCESS_SYNC_SECONDS)
    if jellyfin:
        # Access can never outlive a verified directory. A manual run bypasses
        # the refresh interval, not verification or the connection checks.
        now = time.time()
        with closing(attribution_db()) as db:
            connection = onboarding.jellyfin_connection()
            next_sync = jellyfin_users.next_sync(db, connection['server']['id'], interval, now)
        due = jobs.requested(sync_job, first_attempt=True) or next_sync is None or now >= next_sync
    else:
        due = jobs.due(sync_job, time.monotonic() - state.get('plex_sync', 0) >= interval)
    if due:
        changed = run_maintenance_job(jobs, sync_job, sync_jellyfin_access if jellyfin else sync_plex_user_access,
            interval=max(30, interval) if interval <= 604800 else None,
            result_fn=lambda count: ('failed', 'Connection unavailable') if count is None
                else ('success', f'Updated {count} accounts'))
        if changed is not None and not jellyfin:
            state['plex_sync'] = time.monotonic()
            if changed:
                app.logger.warning("Updated Plex access for %s Keep users", changed)
    expiry = run_maintenance_job(jobs, 'keep-expiry', expire_due_keeps,
        fallback={'released': 0, 'missing': 0, 'failed': 0},
        result_fn=lambda result: ('failed', 'Some Keeps will be retried') if result['failed']
            else ('success', f"Released {result['released']} Keeps"))
    if expiry['released'] or expiry['missing']:
        app.logger.warning("Processed temporary keeps: %s released, %s already absent",
                           expiry['released'], expiry['missing'])
    if expiry['failed']:
        app.logger.error("Could not process %s temporary keeps; retrying", expiry['failed'])
    reminder_interval = jobs.interval('reminder-scan', REMINDER_SCAN_SECONDS)
    if jobs.due('reminder-scan', state.get('reminder_scan') is None or
                time.monotonic() - state['reminder_scan'] >= reminder_interval):
        try:
            queued = jobs.run('reminder-scan', queue_due_reminders,
                interval=reminder_interval,
                result_fn=lambda count: ('success', f'Queued {count} reminders'))
            state['reminder_scan'] = time.monotonic()
            if queued:
                app.logger.warning("Queued %s catch-up reminders", queued)
        except Exception:
            app.logger.error("Reminder scan failed; retrying in 30 seconds")
    run_maintenance_job(jobs, 'reminder-reconcile', reconcile_reminder_queue)
    removed = run_maintenance_job(jobs, 'queue-cleanup', prune_notification_queue,
        result_fn=lambda count: ('success', f'Removed {count} titles'))
    if removed:
        app.logger.warning("Removed %s stale titles from the digest queue", removed)
    try:
        observe_notification_status()
    except (sqlite3.Error, OSError, ValueError):
        app.logger.warning('Notification observations deferred; continuing delivery')
    result = run_maintenance_job(jobs, 'email-digest', process_digest, result_fn=digest_job_result)
    if result == 'review':
        app.logger.warning('Some notification deliveries need review')


_jellyfin_expiry_cursor = ('', '')


def expire_jellyfin_keeps(now):
    """Re-check the exact exclusion and current schedule before each expiration."""
    global _jellyfin_expiry_cursor
    with closing(attribution_db()) as db:
        due = db.execute("""SELECT collection_id, media_id, expires_at FROM keep_schedules
                            WHERE expires_at<=? ORDER BY collection_id, media_id""", (db_timestamp(now),)).fetchall()
    released = failed = 0
    if not due:
        return released, failed
    targets = expiration_alert_targets()
    connection = onboarding.jellyfin_connection()
    # An unavailable title must not starve the remaining schedules on every pass.
    due.sort(key=lambda row: (row[0], row[1]) <= _jellyfin_expiry_cursor)
    deadline = time.monotonic() + 20
    for cid_text, key, expiry in due:
        if time.monotonic() >= deadline:
            failed += 1
            break
        _jellyfin_expiry_cursor = (cid_text, key)
        try:
            cid = int(cid_text)
            if (not re.fullmatch('[a-f0-9]{32}', key) or not leaving_forecast.parse_date(expiry)
                    or leaving_forecast.parse_date(expiry) > now):
                raise ValueError('Invalid schedule')
            with keep_mutation_lock(), closing(attribution_db()) as db:
                verified = dict(connection)
                refresh_jellyfin(verified)
                viewer = dict(local=False, uid='jellyfin:' + verified['admin']['id'],
                              effective=list(verified['admin']['libraries']))
                catalog = jellyfin_titles.Catalog(verified, APP_VERSION, connection_value('MAINTAINERR_URL'),
                                                  get_collections(), viewer)
                item = catalog.item(cid, 'kept', key)
                if not item:
                    raise ValueError('Unverified Keep')
                group = catalog.group(cid)
                binding = catalog.confirm_scope(group, item)
                if (jellyfin_titles.saved_binding(db, cid, key) != binding
                        or not jellyfin_users.connection_current(db, connection)
                        or catalog.base != connection_value('MAINTAINERR_URL').rstrip('/')
                        or get_collections().get(cid) != catalog.collections[cid]['title']
                        or time.monotonic() >= deadline):
                    raise ValueError('Keep scope changed')
                args = (cid_text, key, expiry)
                query = """SELECT s.media_id, s.expires_at, a.user_id, u.email FROM keep_schedules s
                           LEFT JOIN keep_attribution a USING(collection_id, media_id)
                           LEFT JOIN user_profiles u ON u.plex_id=a.user_id
                           WHERE s.collection_id=? AND s.media_id=? AND s.expires_at=?"""
                if not db.execute(query, args).fetchone():
                    continue
                catalog.release(group, key, item['id'])
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    still_due = db.execute(query, args).fetchone()
                    if not still_due or jellyfin_titles.saved_binding(db, cid, key) != binding:
                        raise ValueError('Keep changed during expiry')
                    if targets:
                        queue_expired_keep(db, targets, cid, catalog.collections[cid]['title'], still_due, item, now)
                    jellyfin_titles.forget(db, cid, key)
                log_activity('keep-expired', f"Temporary keep expired for {item['mediaData']['title']} in "
                             f"{catalog.collections[cid]['title']}", actor={'username': 'Keep maintenance worker'})
                released += 1
        except (ValueError, JellyfinVerificationError, requests.RequestException, KeepMutationBusy, OSError):
            failed += 1
    return released, failed


def sync_jellyfin_access():
    with closing(attribution_db()) as db:
        directory = jellyfin_users.sync(db, onboarding.jellyfin_connection(), APP_VERSION)
    return len(directory['users']) if directory['fresh'] else None


def background_maintenance_once(state):
    expired = onboarding.expired_jellyfin_pairing()
    if expired:
        end_jellyfin_session(expired)
    # Each pass installs its own settings. Don't leak that snapshot into a
    # later discovery or other work on the same thread, even after a failure.
    token = _settings_snapshot.set(None)
    try:
        return _background_maintenance_once(state)
    finally:
        _settings_snapshot.reset(token)


def run_maintenance_job(jobs, job_id, callback, *, fallback=None, **options):
    """A failed job retries next pass while unrelated maintenance continues."""
    try:
        return jobs.run(job_id, callback, **options)
    except Exception:
        app.logger.error('%s background work failed; retrying in 30 seconds', job_id)
        return fallback


def digest_job_result(state):
    if state == 'review':
        return 'review', 'Delivery needs review'
    if state == 'disabled':
        return 'disabled', 'Notifications are disabled'
    if state == 'sent':
        return 'success', 'Completed'
    if state == 'empty':
        return 'success', 'No changes'
    return 'waiting', 'Waiting for queued work'


def seerr_job_due(kind, getter, now=None):
    """Use Seerr's own persisted schedule; polling is not a completed job run."""
    now = time.time() if now is None else now
    scope = seerr.namespace(getter)
    with closing(attribution_db()) as db:
        if kind == 'availability':
            row = db.execute('SELECT due FROM seerr_availability_queue WHERE scope=?', (scope,)).fetchone()
            return bool(row and now >= row['due'])
        if kind != 'history':
            raise ValueError('Unknown Seerr job')
        row = db.execute('SELECT next_attempt FROM seerr_refresh WHERE scope=?', (scope,)).fetchone()
        if row:
            return now >= row['next_attempt']
        row = db.execute('SELECT updated FROM seerr_cache WHERE scope=?', (scope,)).fetchone()
        return not row or now >= row['updated'] + job_store().interval('seerr-history', seerr.REFRESH_INTERVAL)



def cancel_queued_notifications(collection_id, media_id):
    """Remove every unsent notification for one title."""
    with closing(attribution_db()) as db, db:
        return db.execute(
            "DELETE FROM notification_queue WHERE collection_id = ? AND media_id = ?",
            (collection_id, str(media_id)),
        ).rowcount


def queue_notifications(collection_id, media_ids, kind, now=None):
    now = time.time() if now is None else now
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for media_id in set(media_ids):
            existing = db.execute("""SELECT id FROM notification_queue
                WHERE collection_id = ? AND media_id = ? AND kind = ? AND batch_id IS NULL
                """, (collection_id, str(media_id), kind)).fetchone()
            if existing:
                # Retransmitted reminders must not keep extending the quiet window.
                if kind != REMINDER_KIND:
                    db.execute("UPDATE notification_queue SET received_at = ? WHERE id = ?",
                               (now, existing["id"]))
            else:
                db.execute("""INSERT INTO notification_queue
                    (collection_id, media_id, kind, received_at) VALUES (?, ?, ?, ?)""",
                           (collection_id, str(media_id), kind, now))


def prune_notification_queue():
    """Drop pending titles that are no longer active in their collection."""
    # Aggregate reminders have no collection until reconciliation succeeds.
    with closing(attribution_db()) as db:
        pending = [dict(row) for row in db.execute("""SELECT id, collection_id, media_id
            FROM notification_queue WHERE batch_id IS NULL AND collection_id != 0""")]
    if not pending:
        return 0

    active_by_collection = {
        collection_id: set(digest_collection_items(collection_id))
        for collection_id in {row["collection_id"] for row in pending}
    }
    stale_ids = [
        row["id"] for row in pending
        if row["media_id"] not in active_by_collection[row["collection_id"]]
    ]
    if not stale_ids:
        return 0
    with closing(attribution_db()) as db, db:
        db.executemany(
            "DELETE FROM notification_queue WHERE id = ? AND batch_id IS NULL",
            ((row_id,) for row_id in stale_ids),
        )
    return len(stale_ids)


@app.post("/api/webhooks/maintainerr")
def maintainerr_webhook():
    supplied = request.headers.get("Authorization", "").encode()
    if not KEEP_WEBHOOK_SECRET or not secrets.compare_digest(supplied, f"Bearer {KEEP_WEBHOOK_SECRET}".encode()):
        return {"error": "Unauthorized"}, 401
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {"error": "Invalid webhook payload"}, 400
    kind = data.get("notificationType")
    if not isinstance(kind, str):
        return {"error": "Invalid notification type"}, 400
    if kind not in DIGEST_TYPES:
        return {"status": "ignored"}, 200
    collection_id = next((cid for cid, name in get_collections().items()
                          if name == data.get("collectionName")), None)
    if collection_id is None:
        if kind == REMINDER_KIND:
            # Maintainerr's timer aggregates media across collections and omits
            # collectionName. Resolve membership in the worker, never in HTTP.
            collection_id = 0
        else:
            return {"error": "Unknown collection"}, 400
    media_items = data.get("mediaItems", [])
    if isinstance(media_items, str):
        try:
            media_items = json.loads(media_items)
        except ValueError:
            return {"error": "Invalid mediaItems"}, 400
    if isinstance(media_items, dict):
        media_items = [media_items]
    ids = [data.get("mediaServerId")]
    if isinstance(media_items, list):
        ids.extend(item.get("mediaServerId") for item in media_items if isinstance(item, dict))
    ids = {str(value) for value in ids if type(value) in (str, int) and str(value).strip()}
    if not ids:
        return {"error": "Missing media IDs"}, 400
    if g.jellyfin_setup:
        # Use the same canonical IDs as the catalog, exclusions and reminder claims.
        try:
            ids = {_jellyfin_id(value) for value in ids}
        except JellyfinVerificationError:
            return {"error": "Invalid Jellyfin media ID"}, 400
    queue_notifications(collection_id, ids, kind)
    return {"status": "queued", "items": len(ids)}, 200


def digest_collection_items(collection_id, *, kept=None):
    if owner_id().startswith('jellyfin:'):
        active, excluded = jellyfin_titles.memberships(
            connection_value('MAINTAINERR_URL').rstrip('/'), collection_id, time.monotonic() + 20)
        if kept is not None:
            kept.update(excluded)
        return active

    # Rule runs can add more than the first 100 titles returned by Maintainerr.
    def pages(category):
        result = []
        page = 1
        seen = set()
        while True:
            response = requests.get(
                f"{connection_value('MAINTAINERR_URL')}/api/collections/{category}/{collection_id}/content/{page}",
                params={"size": 100}, timeout=15)
            response.raise_for_status()
            items = response.json().get("items", [])
            if not items:
                return result
            marker = tuple(str(item.get("mediaServerId")) for item in items)
            if marker in seen:
                raise RuntimeError("Maintainerr pagination repeated a page")
            seen.add(marker)
            result.extend(items)
            if len(items) < 100:
                return result
            page += 1
    excluded = {str(item.get("mediaServerId")): item for item in pages("exclusions")}
    if kept is not None:
        kept.update(excluded)
    return {str(item.get("mediaServerId")): item for item in pages("media")
            if str(item.get("mediaServerId")) not in excluded}


def reminder_episode(item):
    """Canonical Leaving entry time; never guess an episode from missing data."""
    try:
        added = datetime.fromisoformat(item["addDate"].replace("Z", "+00:00"))
        if added.tzinfo is None:
            return None
        return added.astimezone(timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def reconcile_reminder_queue():
    """Resolve aggregate webhooks and deduplicate warnings before any batch sends.

    Claims survive completed queue cleanup. Existing in-flight batches take
    precedence over new pending events, including batches held for SMTP review.
    """
    with closing(attribution_db()) as db:
        unscoped = [dict(row) for row in db.execute(
            "SELECT * FROM notification_queue WHERE kind = ? AND collection_id = 0",
            (REMINDER_KIND,))]
    if unscoped:
        # Gather all snapshots before changing the aggregate event. An upstream
        # failure retains it intact for the next worker attempt.
        snapshots = {cid: digest_collection_items(cid) for cid in get_collections()}
        with closing(attribution_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for row in unscoped:
                for cid, items in snapshots.items():
                    if row["media_id"] not in items:
                        continue
                    if not db.execute("""SELECT 1 FROM notification_queue WHERE
                        collection_id = ? AND media_id = ? AND kind = ?""",
                        (cid, row["media_id"], REMINDER_KIND)).fetchone():
                        db.execute("""INSERT INTO notification_queue
                            (collection_id, media_id, kind, received_at) VALUES (?, ?, ?, ?)""",
                            (cid, row["media_id"], REMINDER_KIND, row["received_at"]))
                db.execute("DELETE FROM notification_queue WHERE id = ?", (row["id"],))
    with closing(attribution_db()) as db:
        warnings = [dict(row) for row in db.execute("""SELECT * FROM notification_queue
            WHERE kind = ? ORDER BY batch_id IS NULL, received_at, id""", (REMINDER_KIND,))]
    snapshots = {cid: digest_collection_items(cid) for cid in
                 {row["collection_id"] for row in warnings} if cid in get_collections()}
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for row in warnings:
            item = snapshots.get(row["collection_id"], {}).get(row["media_id"])
            if item is None:
                if row["batch_id"] is None:
                    db.execute("DELETE FROM notification_queue WHERE id = ?", (row["id"],))
                continue
            episode = reminder_episode(item)
            if episode is None:
                # A malformed date must not permit an untracked reminder send.
                raise ValueError("Reminder missing a valid Leaving entry timestamp")
            db.execute("""INSERT OR IGNORE INTO notification_reminders
                (collection_id, media_id, episode, queue_id, queued_at) VALUES (?, ?, ?, ?, ?)""",
                (row["collection_id"], row["media_id"], episode, row["id"], row["received_at"]))
            claim = db.execute("""SELECT queue_id FROM notification_reminders
                WHERE collection_id = ? AND media_id = ? AND episode = ?""",
                (row["collection_id"], row["media_id"], episode)).fetchone()
            if claim["queue_id"] != row["id"] and row["batch_id"] is None:
                db.execute("DELETE FROM notification_queue WHERE id = ?", (row["id"],))


def keep_notification_item(cid, label, row, exclusion):
    media = exclusion.get('mediaData') or {}
    year = media.get('year')
    return dict(collection_id=cid, media_id=row['media_id'], expires_at=row['expires_at'],
                poster_url=discord_webhook.poster(exclusion.get('image_path')), poster_id=exclusion.get('mediaServerId'),
                collection=' '.join(label.split())[:100],
                title=' '.join(str(media.get('title') or f"Plex item {row['media_id']}").split())[:160],
                year=year if type(year) is int and 1800 <= year <= 9999 else None)


def keep_alert_targets(kind, enabled):
    return {(t.provider, t.id): t for t in notification_runtime().destinations()
            if t.provider in enabled and kind in t.events}


def keep_alert_recipients(targets, cid, row):
    owner = str(owner_id())
    email = (row['email'] or '').strip().casefold()
    for key, account in [(('email', email), row['user_id']), (('pushover', owner), owner)]:
        target = targets.get(key)
        if target and cid in target.collections:
            yield target, account
    for target in targets.values():
        if target.provider in notifications.CHANNEL_TABLES and target.owner_id == owner and cid in target.collections:
            yield target, owner


def upcoming_keep_reminders(now, enabled):
    """Match temporary Keeps to the keeper's email and the owner's push settings."""
    start = datetime.fromtimestamp(now, timezone.utc)
    with closing(attribution_db()) as db:
        rows = db.execute("""SELECT s.*, a.user_id, u.email FROM keep_schedules s
            LEFT JOIN keep_attribution a USING(collection_id, media_id)
            LEFT JOIN user_profiles u ON u.plex_id=a.user_id
            WHERE s.expires_at > ? AND s.expires_at <= ?""",
            (db_timestamp(start), db_timestamp(start + timedelta(days=3)))).fetchall()
    if not rows:
        return {}
    targets = keep_alert_targets(notifications.KEEP_EXPIRING, enabled)
    pending = {}
    for row in rows:
        if not row['collection_id'].isdecimal():
            continue
        cid = int(row['collection_id'])
        for target, account in keep_alert_recipients(targets, cid, row):
            pending.setdefault(cid, []).append((row, target, account))
    return pending


def reminder_retention(cid):
    """Return days until removal, or None only for an explicitly unscheduled collection."""
    collection = get_collection_details(cid)
    if (not isinstance(collection, dict) or type(collection.get('id')) is not int
            or collection['id'] != cid or 'deleteAfterDays' not in collection):
        raise ValueError("Reminder scan needs a matching collection and retention setting")
    days = collection['deleteAfterDays']
    # Maintainerr's Do nothing action has no Leaving deadline.
    action = collection.get('arrAction')
    if days is None and type(action) is int and action == 4:
        return None
    if type(days) not in (int, float) or not math.isfinite(days) or days <= 0:
        raise ValueError("Reminder scan needs a valid collection retention")
    return days


def queue_due_reminders(now=None):
    """Catch up seven-day Leaving reminders and three-day temporary Keep alerts.

    Only queues notifications; recipient preferences and batching safeguards
    still apply. Dates, retention and collection membership must be known.
    """
    enabled = notification_enabled_providers()
    if not enabled:
        return 0
    now = time.time() if now is None else now
    reconcile_reminder_queue()
    upcoming = upcoming_keep_reminders(now, enabled)
    reminders = []
    candidates = []
    for cid, label in get_collections().items():
        retention = reminder_retention(cid)
        if cid in upcoming:
            if owner_id().startswith('jellyfin:'):
                connection, viewer, catalog = jellyfin_mail_catalog(owner_id())
                if cid not in catalog.collections:
                    continue
                leaving, protected = catalog.rows(cid)
                if not jellyfin_viewer_current(connection, viewer):
                    raise JellyfinVerificationError('Account access changed')
                active = {item['mediaServerId']: item for item in leaving}
                kept = {item['mediaServerId']: item for item in protected}
            else:
                kept = {}
                active = digest_collection_items(cid, kept=kept)
            for row, target, account in upcoming[cid]:
                if row['media_id'] in kept:
                    item = keep_notification_item(cid, label, row, kept[row['media_id']])
                    reminders.append((target, account, item))
        elif retention is not None:
            active = digest_collection_items(cid)
        # Temporary Keeps have their own expiry, independent of collection removal.
        if retention is None:
            continue
        for media_id, item in active.items():
            episode = reminder_episode(item)
            if episode is None:
                continue
            added = datetime.fromisoformat(episode).timestamp()
            remaining = added + retention * 86400 - now
            if 0 < remaining <= 7 * 86400:
                candidates.append((cid, media_id, episode))
    queued = 0
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for target, account, item in reminders:
            queued += notifications.Store.queue_expiry(db, notifications.KEEP_EXPIRING, target, account, item, now)
        for cid, media_id, episode in candidates:
            if db.execute("""SELECT 1 FROM notification_reminders
                WHERE collection_id = ? AND media_id = ? AND episode = ?""",
                (cid, media_id, episode)).fetchone():
                continue
            result = db.execute("""INSERT INTO notification_queue
                (collection_id, media_id, kind, received_at) VALUES (?, ?, ?, ?)""",
                (cid, media_id, REMINDER_KIND, now))
            db.execute("""INSERT INTO notification_reminders
                (collection_id, media_id, episode, queue_id, queued_at) VALUES (?, ?, ?, ?, ?)""",
                (cid, media_id, episode, result.lastrowid, now))
            queued += 1
    return queued


def resolve_digest(events):
    resolved = {}
    catalog = None
    if events and owner_id().startswith('jellyfin:'):
        connection, viewer, catalog = jellyfin_mail_catalog(owner_id())
    for cid in sorted({event["collection_id"] for event in events}):
        if cid not in get_collections():
            continue
        if catalog is None:
            current = digest_collection_items(cid)
        elif cid in catalog.collections:
            current = {item['mediaServerId']: item for item in catalog.rows(cid)[0]}
            if not jellyfin_viewer_current(connection, viewer):
                raise JellyfinVerificationError('Account access changed')
        else:
            continue
        retention = get_collection_delete_after_days(cid)
        for event in events:
            if event["collection_id"] != cid:
                continue
            item = current.get(event["media_id"])
            if item is None:  # Already kept or removed while the batch was waiting.
                continue
            key = (cid, event["media_id"])
            urgent = event["kind"] == "MEDIA_ABOUT_TO_BE_HANDLED"
            if key in resolved:
                resolved[key]["urgent"] |= urgent
                continue
            media = item.get("mediaData") or {}
            add_date = item.get("addDate")
            resolved[key] = {
                "collection_id": cid,
                "media_id": str(event['media_id']),
                "collection": notifications_app.collection_label(get_collections()[cid]),
                "title": media.get("title") or f"{'Jellyfin' if catalog else 'Plex'} item {event['media_id']}",
                "year": media.get("year"),
                "poster_url": item.get("image_path") or "",
                "poster_id": item.get("mediaServerId"),
                "days": calculate_days_left(add_date, retention),
                "removal_date": calculate_removal_date(add_date, retention),
                "urgent": urgent,
            }
    return sorted(resolved.values(), key=lambda item: (item["collection"], item["title"].casefold()))


def build_digest_email(items, keep_url):
    return email_templates.digest_email(items, keep_url, jellyfin=owner_id().startswith('jellyfin:'))


def fresh_notification_call(callback, *args):
    token = _settings_snapshot.set(connection_settings.snapshot())
    try:
        return callback(*args)
    finally:
        _settings_snapshot.reset(token)


def notification_runtime():
    return notifications_app.Runtime(notifications_app.Helpers(
        store=lambda: notification_store(), settings=lambda: notification_settings_store(),
        poster=lambda media_id: fresh_notification_call(lambda: get_kept_item_poster(media_id, timeout=2)),
        collections=lambda: fresh_notification_call(get_collections),
        email_preferences=lambda: get_recipient_delivery_preferences(),
        email_enabled=lambda: fresh_notification_call(email_enabled),
        value=lambda name: fresh_notification_call(connection_value, name),
        reconcile=lambda: reconcile_reminder_queue(), resolve=lambda events: resolve_digest(events),
        build_email=lambda items, url: build_digest_email(items, url),
        filter_email_items=lambda target, items: filter_plex_email_items(target, items),
        email_watermark=email_watermark, email_generation=lambda address: plex_email_generation(address),
        build_event_email=lambda title, message, url: email_templates.notification_email(title, message, url),
        send_email=lambda addresses, subject, body, plain: send_notification_email(addresses, subject, body, plain)))


def observe_notification_status():
    settings = connection_settings.snapshot()
    jellyfin = owner_id().startswith('jellyfin:')
    if jellyfin:
        settings['JELLYFIN_SERVER'] = server_identity(onboarding.jellyfin_connection())
    getter = lambda name: settings.get(name, globals().get(name, ''))
    inactive = {'plex', 'tautulli'} if jellyfin else {'jellyfin'}
    scopes = {service: connection_settings.connection_fingerprint(service, getter)
              for service in notifications.CONNECTIONS
              if service != 'pushover' and service not in inactive and connection_settings.configured(service, getter)
              and (service != 'email' or getter('EMAIL_ENABLED') == 'true')}
    job_scopes = dict.fromkeys(background_jobs.JELLYFIN_JOB_IDS if jellyfin else background_jobs.PLEX_JOB_IDS)
    if connection_settings.configured('seerr', getter):
        job_scopes.update({job_id: seerr.namespace(getter)
                           for job_id in ('seerr-history', 'seerr-availability')})
    else:
        for job_id in ('seerr-history', 'seerr-availability'):
            job_scopes.pop(job_id, None)
    return notification_runtime().observe_recorded(
        connections=notifications_app.recorded_connections(KEEP_DB_PATH),
        jobs=background_jobs.Store(KEEP_DB_PATH, initialize=False).records(read_only=True),
        releases=release_updates.Store(KEEP_DB_PATH, initialize=False, installed_version=APP_VERSION).snapshot(APP_VERSION),
        current_connection_scopes=scopes, current_job_scopes=job_scopes)


def process_digest(now=None):
    result = notification_runtime().process_digest(now=now, quiet_seconds=DIGEST_QUIET_SECONDS)
    if result == 'sent':
        log_activity('digest-completed', 'Delivered queued notifications',
                     actor={'username': 'Keep background worker'})
    return result


def update_digest_worker_heartbeat(now=None):
    heartbeat_dir = os.path.dirname(os.path.abspath(DIGEST_WORKER_HEARTBEAT_PATH))
    os.makedirs(heartbeat_dir, exist_ok=True)
    with open(DIGEST_WORKER_HEARTBEAT_PATH, "a", encoding="utf-8"):
        pass
    timestamp = time.time() if now is None else now
    os.utime(DIGEST_WORKER_HEARTBEAT_PATH, (timestamp, timestamp))


def expiration_alert_targets():
    try:
        enabled = notification_enabled_providers()
        if enabled:
            return keep_alert_targets(notifications.KEEP_EXPIRED, enabled)
    except Exception:
        app.logger.error('Could not load Keep expiration preferences')
    return {}


def queue_expired_keep(db, targets, cid, label, row, exclusion, now):
    try:
        item = keep_notification_item(cid, label, row, exclusion)
        for target, account in keep_alert_recipients(targets, cid, row):
            notifications.Store.queue_expiry(db, notifications.KEEP_EXPIRED, target,
                                             account, item, now.timestamp())
    except Exception:
        # An alert cannot roll back a successful release in Maintainerr.
        app.logger.error('Could not queue Keep expiration notification')


_watch_cursor = ('', '')


def _watch_candidates(db, now, *, target=None, jellyfin=False):
    query = """
        SELECT s.*, a.user_id, a.kept_at, u.email, u.plex_id, u.auth_type, u.plex_access,
               u.plex_checked_at, u.session_version, g.watch_release_since
        FROM general_settings g JOIN keep_schedules s
        JOIN keep_attribution a USING(collection_id, media_id)
        JOIN user_profiles u ON u.plex_id=a.user_id
        WHERE g.id=1 AND g.watch_release_since IS NOT NULL AND s.expires_at > ?
          AND u.auth_type=? AND u.status='active'
          AND u.account_review='' AND COALESCE(u.plex_conflict, '')=''
        """
    params = (db_timestamp(now), 'jellyfin' if jellyfin else 'plex')
    if target:
        query += " AND s.collection_id=? AND s.media_id=?"
        params += target
    return [dict(row) for row in db.execute(query + " ORDER BY s.collection_id, s.media_id", params)
            if jellyfin or (row['plex_access'] == 'active' and plex_account_access_active(row))]


def _jellyfin_collections(config, directory):
    if not directory['fresh']:
        raise JellyfinVerificationError('Unverified Jellyfin directory.')
    return paired_collections(config['MAINTAINERR_URL'], 'jellyfin', directory['server'], directory['libraries'])


def _release_after_watch(row, now, config, admin_id, groups, label, deadline, *, collections=None):
    key, uid = row['media_id'], row['user_id']
    cid = int(row['collection_id'])
    connection = config.get('jellyfin')
    library = None
    if connection:
        collection = collections.get(str(cid))
        if (not collection or collection['title'] != label
                or not re.fullmatch(r'[0-9a-f]{32}', key)
                or not re.fullmatch(r'jellyfin:[0-9a-f]{32}', uid)):
            return False
        library = collection['library']
        with closing(attribution_db()) as db:
            if not jellyfin_users.holder_access(db, connection, uid, library):
                return False
    elif not all(re.fullmatch('[1-9][0-9]*', v) for v in (key, uid, row['collection_id'])):
        return False
    dates = [leaving_forecast.parse_date(row[name]) for name in
             ('created_at', 'kept_at', 'watch_release_since', 'expires_at')]
    if not all(dates) or not max(dates[:3]) < now < dates[3]:
        return False
    rules = leaving_forecast.release_group(groups, cid, jellyfin_library=library)
    if not rules:
        return False
    raw, group = rules
    if connection:
        if raw['dataType'] != collection['type']:
            return False
        media, plays = jellyfin_users.holder_playback(
            connection, APP_VERSION, uid, library, key, raw['dataType'] == 'show', max(dates[:3]), now, deadline)
    else:
        media, plays = plex_watch_history.holder_playback(
            config.get, group, key, uid, admin_id, max(dates[:3]), now, deadline)
    if not plays or time.monotonic() >= deadline:
        return False
    exclusion_id = leaving_forecast.scoped_exclusion(config.get, raw, key)
    if not exclusion_id or (not connection and not title_access(uid, fresh=True, only_id=key).allows(key)):
        return False
    if not leaving_forecast.confirm_release(config.get, raw, group, key, plays, now):
        return False
    targets = expiration_alert_targets()

    # No lock during history lookups or rule evaluation. Recheck both the
    # remote decision inputs and the local holder, deadline and opt-in.
    if time.monotonic() >= deadline:
        return False
    if connection:
        with closing(attribution_db()) as db:
            directory = jellyfin_users.sync(db, connection, APP_VERSION)
        if _jellyfin_collections(config, directory).get(str(cid)) != collection:
            return False
    current = leaving_forecast.release_rules(config.get)
    if (leaving_forecast.release_group(current, cid, jellyfin_library=library) != rules or
            leaving_forecast.scoped_exclusion(config.get, raw, key) != exclusion_id):
        return False
    target = (str(cid), key)
    with keep_mutation_lock(), closing(attribution_db()) as db:
        # Serialize with renewals and other protection changes through confirmation.
        # Only reserve the SQLite writer for local work, never for the HTTP call.
        with db:
            db.execute('BEGIN IMMEDIATE')
            if connection:
                saved = jellyfin_titles.saved_binding(db, cid, key)
                if saved and saved != (str(cid), key, connection['server']['id'],
                                       config['MAINTAINERR_URL'].rstrip('/'), library, raw['id'], exclusion_id):
                    return False
            if (_watch_candidates(db, now, target=target, jellyfin=bool(connection)) != [row] or
                    (connection and not jellyfin_users.holder_access(db, connection, uid, library)) or
                    _watch_configuration(jellyfin=bool(connection)) != config or get_collections().get(cid) != label or
                    time.monotonic() >= deadline):
                return False
        # Delete just this verified scoped row. A media-wide removal would
        # also remove independent protection in other collections.
        url = config['MAINTAINERR_URL'].rstrip('/') + '/api/rules/exclusion/' + str(exclusion_id)
        response = requests.delete(url, timeout=(2, 4), allow_redirects=False)
        response.raise_for_status()
        code = response.json().get('code')
        if response.status_code != 200 or type(code) is not int or code != 1:
            raise ValueError('Removal not confirmed')
        with db:
            db.execute('BEGIN IMMEDIATE')
            # Never clear or notify for a replacement Keep. Changes to the
            # opt-in after dispatch cannot undo a confirmed remote removal.
            current = db.execute("""SELECT s.*, a.user_id, a.kept_at FROM keep_schedules s
                JOIN keep_attribution a USING(collection_id, media_id)
                WHERE s.collection_id=? AND s.media_id=?""", target).fetchone()
            if not current or any(current[k] != row[k] for k in current.keys()):
                raise ValueError('Keep changed during release')
            if targets:
                queue_expired_keep(db, targets, cid, label, dict(row, expires_at=db_timestamp(now)),
                                   {'mediaServerId': key, 'mediaData': media}, now)
            if connection:
                jellyfin_titles.forget(db, cid, key)
            else:
                db.execute('DELETE FROM keep_schedules WHERE collection_id=? AND media_id=?', target)
                db.execute('DELETE FROM keep_attribution WHERE collection_id=? AND media_id=?', target)
    log_activity('keep-expired', f"Temporary keep ended early for {media.get('title') or key} in {label}",
                 actor={"username": "Keep maintenance worker"})
    return True


def _watch_configuration(*, jellyfin=False):
    if jellyfin:
        return dict(jellyfin=onboarding.jellyfin_connection(),
                    MAINTAINERR_URL=connection_value('MAINTAINERR_URL'),
                    KEEP_COLLECTIONS=connection_value('KEEP_COLLECTIONS'))
    return {**_plex_sync_connection(fresh=True), **{
        name: connection_settings.get(name, globals().get(name, ''))
        for name in ('MAINTAINERR_URL', 'KEEP_COLLECTIONS', 'TAUTULLI_URL', 'TAUTULLI_API_KEY')}}


def release_watched_keeps(now):
    """Bound optional work per maintenance pass. Expiration always runs first."""
    global _watch_cursor
    jellyfin = owner_id().startswith('jellyfin:')
    with closing(attribution_db()) as db:
        rows = _watch_candidates(db, now, jellyfin=jellyfin)
    selected = {str(cid): name for cid, name in get_collections().items()}
    rows = [row for row in rows if row['collection_id'] in selected]
    if not rows:
        return 0, 0
    deadline = time.monotonic() + 20
    errors = (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError,
              ET.ParseError, requests.RequestException, KeepMutationBusy, JellyfinVerificationError)
    admin_id = collections = None
    try:
        config = _watch_configuration(jellyfin=jellyfin)
        if jellyfin:
            with closing(attribution_db()) as db:
                directory = jellyfin_users.sync(db, config['jellyfin'], APP_VERSION)
            collections = _jellyfin_collections(config, directory)
        else:
            _verified_plex_reader(config, deadline)
            admin_id = (get_plex_user(config['PLEX_ADMIN_TOKEN']) or {}).get('id')
            if not admin_id:
                return 0, 1
        groups = leaving_forecast.release_rules(config.get)
    except errors:
        return 0, 1
    released = failed = 0

    def position(row):
        return row['collection_id'], row['media_id']

    rows.sort(key=lambda row: position(row) <= _watch_cursor)
    for row in rows[:8]:
        if time.monotonic() >= deadline:
            break
        _watch_cursor = position(row)
        try:
            label = selected[row['collection_id']]
            if _release_after_watch(row, now, config, admin_id, groups, label, deadline, collections=collections):
                released += 1
        except errors:
            failed += 1
    return released, failed


def expire_due_keeps(now=None):
    """Release due exclusions, retaining local state whenever Maintainerr fails."""
    if owner_id().startswith('jellyfin:'):
        now = now or datetime.now(timezone.utc)
        with closing(attribution_db()) as db:
            connection = onboarding.jellyfin_connection()
            if not connection or not jellyfin_users.read(db, connection['server']['id'])['fresh']:
                raise JellyfinVerificationError('Cannot verify the current server.')
            enabled = db.execute('SELECT watch_release_since FROM general_settings WHERE id=1').fetchone()[0]
        released, failed = expire_jellyfin_keeps(now)
        if enabled:
            early, errors = release_watched_keeps(now)
            released += early
            failed += errors
        return dict(released=released, missing=0, failed=failed)
    migrate_existing_keep_schedules()
    now = now or datetime.now(timezone.utc)
    with closing(attribution_db()) as db:
        due = [dict(row) for row in db.execute("""SELECT collection_id, media_id, expires_at
            FROM keep_schedules WHERE expires_at IS NOT NULL AND expires_at <= ?
            ORDER BY expires_at, collection_id, media_id""", (db_timestamp(now),))]
        watch_enabled = db.execute("""SELECT 1 FROM general_settings
            WHERE id=1 AND watch_release_since IS NOT NULL""").fetchone()

    released = 0
    missing = 0
    failed = 0
    configured = get_collections()
    targets = expiration_alert_targets() if due else {}
    for collection_id in sorted({row["collection_id"] for row in due}):
        try:
            numeric_collection_id = int(collection_id)
        except ValueError:
            failed += sum(row["collection_id"] == collection_id for row in due)
            continue
        collection_rows = [row for row in due if row["collection_id"] == collection_id]
        collection_label = configured.get(numeric_collection_id, f"collection {numeric_collection_id}")
        try:
            exclusions = {
                str(item.get("mediaServerId")): item
                for item in get_collection_exclusions(numeric_collection_id).get("items", [])
            }
        except requests.RequestException:
            failed += len(collection_rows)
            continue

        for row in collection_rows:
            try:
                with keep_mutation_lock():
                    # A renewal may have completed while the due snapshot or
                    # collection response was being read. Check under the same
                    # lock held by every user protection change.
                    with closing(attribution_db()) as db:
                        still_due = db.execute("""SELECT s.media_id, s.expires_at, a.user_id, u.email
                            FROM keep_schedules s LEFT JOIN keep_attribution a USING(collection_id, media_id)
                            LEFT JOIN user_profiles u ON u.plex_id=a.user_id
                            WHERE s.collection_id = ? AND s.media_id = ?
                            AND s.expires_at IS NOT NULL AND s.expires_at <= ?""",
                            (collection_id, row["media_id"], db_timestamp(now))).fetchone()
                    if not still_due:
                        continue
                    exclusion = exclusions.get(row["media_id"])
                    title = ((exclusion or {}).get("mediaData") or {}).get("title") or f"Plex item {row['media_id']}"
                    if exclusion is not None:
                        try:
                            change_maintainerr_exclusion(row["media_id"], numeric_collection_id, 1)
                        except requests.RequestException:
                            failed += 1
                            continue
                        released += 1
                        log_activity(
                            "keep-expired",
                            f"Temporary keep expired for {title} in {collection_label}",
                            actor={"username": "Keep maintenance worker"},
                        )
                    else:
                        missing += 1

                    with closing(attribution_db()) as db, db:
                        if exclusion is not None and targets:
                            queue_expired_keep(db, targets, numeric_collection_id, collection_label,
                                               still_due, exclusion, now)
                        db.execute("DELETE FROM keep_schedules WHERE collection_id = ? AND media_id = ?",
                                   (collection_id, row["media_id"]))
                        db.execute("DELETE FROM keep_attribution WHERE collection_id = ? AND media_id = ?",
                                   (collection_id, row["media_id"]))
            except KeepMutationBusy:
                # Keep the due row intact; the next maintenance pass retries it.
                failed += 1

    if watch_enabled:
        early, retry = release_watched_keeps(now)
        released += early
        failed += retry
    return {"released": released, "missing": missing, "failed": failed}


def queue_seerr_availability():
    try:
        seerr_store().queue_availability(connection_value)
    except Exception:
        # Media deletion has already succeeded; never turn it into a false failure.
        app.logger.warning('Could not queue Seerr availability sync; scheduled Seerr sync remains available')


def seerr_worker_once():
    process_seerr_availability()
    refresh_seerr_history()


def process_seerr_availability():
    try:
        settings = connection_settings.snapshot()
        getter = lambda key: settings.get(key, '')
        store = seerr_store()
        jobs = job_store()
        force_availability = jobs.requested('seerr-availability', first_attempt=True,
                                          scope=seerr.namespace(getter))
        availability = (jobs.run('seerr-availability', lambda: store.process_availability(
                getter, **({'force': True} if force_availability else {})),
            scope=seerr.namespace(getter),
            result_fn=lambda result: ('success', 'Completed') if result
                else ('waiting', 'Seerr is already syncing availability') if result is False
                else ('waiting', 'Waiting for queued work')) if force_availability or seerr_job_due('availability', getter)
            else store.process_availability(getter))
        if availability is None and force_availability:
            jobs.retry_unstarted('seerr-availability')
        if availability:
            app.logger.info('Seerr availability sync requested after media deletion')
    except Exception:
        app.logger.warning('Seerr availability sync deferred; background retry pending')


def refresh_seerr_history():
    try:
        settings = connection_settings.snapshot()
        getter = lambda key: settings.get(key, '')
        if connection_settings.configured('seerr', getter):
            fingerprint = connection_settings.connection_fingerprint('seerr', getter)
            try:
                store = seerr_store()
                jobs = job_store()
                force_history = jobs.requested('seerr-history', first_attempt=True,
                                              scope=seerr.namespace(getter))
                refreshed = (jobs.run('seerr-history', lambda: store.refresh(getter, automatic=not force_history),
                    interval=jobs.interval('seerr-history', seerr.REFRESH_INTERVAL),
                    scope=seerr.namespace(getter),
                    result_fn=lambda result: ('success', 'Completed') if result is not None
                        else ('failed', 'Connection unavailable') if jobs.requested('seerr-history')
                        else ('waiting', 'Waiting for the next scheduled check'))
                    if force_history or seerr_job_due('history', getter) else store.refresh(getter, automatic=True))
            except (seerr.RefreshBusy, background_jobs.RetryUnstarted):
                raise
            except Exception:
                before, after = connection_settings.record_automatic_check('seerr', fingerprint, False)
                if after == 2:
                    app.logger.warning('Seerr automatic connection check failed twice')
                raise
            if refreshed is not None:
                before, _ = connection_settings.record_automatic_check('seerr', fingerprint, True)
                if before:
                    app.logger.info('Seerr automatic connection check recovered')
    except Exception:
        # No URLs, credentials, upstream response bodies, or account data.
        app.logger.warning('Seerr background refresh deferred; retaining previous history')


def seerr_refresh_worker():
    while True:
        try:
            seerr_worker_once()
        except Exception:
            app.logger.warning("Background refresh is unavailable; retrying")
        time.sleep(30)


def worker_startup_recovery():
    return _worker_startup_recovery()

def _worker_startup_recovery():
    notification_runtime().recover_after_lock()
    job_store().interrupt_running()

def digest_worker():
    import threading
    lock_path=os.path.join(os.path.dirname(KEEP_DB_PATH),"digest-worker.lock")
    with open(lock_path,"w") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        recovered=False
        state={'plex_sync':0,'reminder_scan':None}
        while True:
            update_digest_worker_heartbeat()
            if not recovered:
                try:
                    worker_startup_recovery()
                except (sqlite3.Error,OSError):
                    app.logger.warning("Background startup recovery is unavailable; retrying")
                    time.sleep(30)
                    continue
                recovered=True
                app.logger.warning("Digest worker started; quiet window %s seconds",DIGEST_QUIET_SECONDS)
                threading.Thread(target=seerr_refresh_worker,name='seerr-refresh',daemon=True).start()
                threading.Thread(target=connection_monitor_worker,name='connection-monitor',daemon=True).start()
            try:
                background_maintenance_once(state)
            except Exception:
                app.logger.error("Keep background work failed; retrying in 30 seconds")
            update_digest_worker_heartbeat()
            time.sleep(30)


def connection_monitor_once():
    try:
        settings = connection_settings.snapshot()
        options = {}
        if owner_id().startswith('jellyfin:'):
            connection = onboarding.jellyfin_connection()
            settings['JELLYFIN_SERVER'] = server_identity(connection)
            def check_collections():
                refresh_jellyfin(connection)
                verify_selected_collections(getter('MAINTAINERR_URL'), connection, getter('KEEP_COLLECTIONS'))
            options['checks'] = {'jellyfin': lambda: refresh_jellyfin(connection),
                                 'maintainerr': check_collections}
        getter = lambda key: settings.get(key, globals().get(key, ''))
        jobs = job_store()
        force = jobs.requested('connection-monitor', first_attempt=True)
        jobs.run('connection-monitor', lambda:
            connection_monitor.run_due(connection_settings, getter, test_smtp_connection, app.logger,
                                       jobs=jobs, force=force, refresh_libraries=refresh_media_libraries, **options),
                 result_fn=lambda passed: ('success', 'Completed') if passed
                     else ('failed', 'Connection unavailable'))
    except Exception:
        app.logger.warning('Automatic connection checks deferred; retrying')


def connection_monitor_worker():
    while True:
        try:
            connection_monitor_once()
        except Exception:
            app.logger.warning("Background refresh is unavailable; retrying")
        time.sleep(30)


def _initialize_application_schema():
    global connection_settings,onboarding,PLEX_CLIENT_IDENTIFIER
    os.makedirs(os.path.dirname(os.path.abspath(KEEP_DB_PATH)),exist_ok=True)
    connection_settings=ConnectionSettings(KEEP_DB_PATH)
    onboarding=Onboarding(KEEP_DB_PATH,PLEX_OWNER_ID,initialize=False)
    onboarding._initialize_schema(PLEX_OWNER_ID)
    if "PLEX_CLIENT_IDENTIFIER" not in os.environ:
        PLEX_CLIENT_IDENTIFIER=onboarding.client_id()
    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute('''CREATE TABLE IF NOT EXISTS general_settings (
            id INTEGER PRIMARY KEY CHECK(id=1),
            keep_duration_days INTEGER NOT NULL DEFAULT 30
                CHECK(typeof(keep_duration_days)='integer' AND keep_duration_days BETWEEN 1 AND 365)
        )''')
        if 'watch_release_since' not in {r[1] for r in db.execute('PRAGMA table_info(general_settings)')}:
            db.execute('ALTER TABLE general_settings ADD COLUMN watch_release_since TEXT')
        db.execute('INSERT OR IGNORE INTO general_settings(id, keep_duration_days) VALUES (1, 30)')
        db.execute("""
            CREATE TABLE IF NOT EXISTS keep_attribution (
                collection_id TEXT NOT NULL,
                media_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL,
                kept_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (collection_id, media_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS keep_schedules (
                collection_id TEXT NOT NULL,
                media_id TEXT NOT NULL,
                expires_at TEXT,
                extension_available_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (collection_id, media_id)
            )
        """)
        schedule_columns = {row["name"] for row in db.execute("PRAGMA table_info(keep_schedules)")}
        if "extension_available_at" not in schedule_columns:
            db.execute("ALTER TABLE keep_schedules ADD COLUMN extension_available_at TEXT")
        db.execute("""
            CREATE TABLE IF NOT EXISTS keep_migrations (
                name TEXT PRIMARY KEY,
                started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT
            )
        """)
        db.execute("INSERT OR IGNORE INTO keep_migrations(name) VALUES (?)",
                   (TEMPORARY_KEEP_MIGRATION,))

    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS user_profiles (
            plex_id TEXT PRIMARY KEY,
            plex_username TEXT NOT NULL DEFAULT '',
            email TEXT NOT NULL DEFAULT '',
            full_name TEXT NOT NULL DEFAULT '',
            display_name TEXT NOT NULL DEFAULT '',
            can_remove_any INTEGER NOT NULL DEFAULT 0 CHECK (can_remove_any IN (0, 1)),
            can_keep_indefinitely INTEGER NOT NULL DEFAULT 0 CHECK (can_keep_indefinitely IN (0, 1)),
            can_delete_media INTEGER NOT NULL DEFAULT 0 CHECK (can_delete_media IN (0, 1)),
            can_delete_any INTEGER NOT NULL DEFAULT 0 CHECK (can_delete_any IN (0, 1)),
            auth_type TEXT NOT NULL DEFAULT 'plex',
            status TEXT NOT NULL DEFAULT 'active',
            password_hash TEXT NOT NULL DEFAULT '',
            invite_token_hash TEXT,
            invite_expires_at REAL,
            session_version INTEGER NOT NULL DEFAULT 0,
            last_seen_at TEXT,
            plex_access TEXT NOT NULL DEFAULT 'active',
            plex_checked_at TEXT,
            plex_sync_visible INTEGER NOT NULL DEFAULT 0,
            theme_mode TEXT NOT NULL DEFAULT 'system' CHECK (theme_mode IN ('system', 'light', 'dark'))
        )""")
        profile_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(user_profiles)")
        }
        if "can_remove_any" not in profile_columns:
            db.execute("ALTER TABLE user_profiles ADD COLUMN can_remove_any INTEGER NOT NULL DEFAULT 0")
        profile_migrations = {
            "local_sections": "TEXT",
            "email_scope": "TEXT",
            "email_watermark": "INTEGER NOT NULL DEFAULT 0",
            "account_review": "TEXT NOT NULL DEFAULT ''",
            "former_plex": "TEXT",
            "plex_conflict": "TEXT",
            "can_keep_indefinitely": "INTEGER NOT NULL DEFAULT 0",
            "can_delete_media": "INTEGER NOT NULL DEFAULT 0",
            "can_delete_any": "INTEGER NOT NULL DEFAULT 0",
            "auth_type": "TEXT NOT NULL DEFAULT 'plex'",
            "status": "TEXT NOT NULL DEFAULT 'active'",
            "password_hash": "TEXT NOT NULL DEFAULT ''",
            "invite_token_hash": "TEXT",
            "invite_expires_at": "REAL",
            "session_version": "INTEGER NOT NULL DEFAULT 0",
            "welcome_version": "TEXT NOT NULL DEFAULT ''",
            "plex_access": "TEXT NOT NULL DEFAULT 'active'",
            "plex_checked_at": "TEXT",
            "plex_sync_visible": "INTEGER NOT NULL DEFAULT 0",
            "theme_mode": "TEXT NOT NULL DEFAULT 'system' CHECK (theme_mode IN ('system', 'light', 'dark'))",
        }
        for column, definition in profile_migrations.items():
            if column not in profile_columns:
                db.execute(f"ALTER TABLE user_profiles ADD COLUMN {column} {definition}")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS local_user_email_unique
                      ON user_profiles(lower(email)) WHERE auth_type = 'local'""")
        db.execute("""CREATE TABLE IF NOT EXISTS email_recipients (
            email TEXT PRIMARY KEY COLLATE NOCASE,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS recipient_subscriptions (
            email TEXT NOT NULL COLLATE NOCASE,
            collection_id INTEGER NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            PRIMARY KEY (email, collection_id)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS auth_rate_limits (
            action TEXT NOT NULL,
            client_key TEXT NOT NULL,
            window_started INTEGER NOT NULL,
            attempts INTEGER NOT NULL,
            PRIMARY KEY (action, client_key)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS activity_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            actor_id TEXT NOT NULL DEFAULT '',
            actor_name TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL,
            description TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS media_libraries (
            library_key TEXT PRIMARY KEY,
            service TEXT NOT NULL CHECK (service IN ('radarr', 'sonarr')),
            external_id TEXT NOT NULL,
            name TEXT NOT NULL,
            path TEXT NOT NULL,
            last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(service, external_id)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS user_library_permissions (
            user_id TEXT NOT NULL,
            library_key TEXT NOT NULL,
            PRIMARY KEY(user_id, library_key),
            FOREIGN KEY(user_id) REFERENCES user_profiles(plex_id) ON DELETE CASCADE,
            FOREIGN KEY(library_key) REFERENCES media_libraries(library_key) ON DELETE CASCADE
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS user_feature_acknowledgements (
            user_id TEXT NOT NULL,
            feature_key TEXT NOT NULL,
            version TEXT NOT NULL,
            acknowledged_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, feature_key)
        )""")
        plex_defaults_email.init_schema(db)
        db.execute("CREATE TABLE IF NOT EXISTS personal_email_choices(email TEXT PRIMARY KEY COLLATE NOCASE)")
        db.execute("""CREATE TABLE IF NOT EXISTS account_upgrade (
            id INTEGER PRIMARY KEY, unmatched INTEGER NOT NULL, reviewed INTEGER NOT NULL DEFAULT 0)""")
        if not db.execute('SELECT 1 FROM account_upgrade').fetchone():
            unmatched = db.execute("""UPDATE email_recipients SET enabled=0 WHERE enabled=1 AND
                (SELECT count(*) FROM user_profiles WHERE user_profiles.email=email_recipients.email COLLATE NOCASE)<>1""").rowcount
            db.execute('INSERT INTO account_upgrade VALUES (1,?,0)',(unmatched,))
        # Migrate names cached by the former Seerr integration, if present.
        old_names = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'keeper_names'"
        ).fetchone()
        if old_names:
            db.execute("""INSERT OR IGNORE INTO user_profiles(plex_id, display_name)
                          SELECT plex_id, display_name FROM keeper_names""")

    with closing(attribution_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS notification_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id INTEGER NOT NULL,
            media_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            received_at REAL NOT NULL,
            batch_id TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS notification_batches (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            created_at REAL NOT NULL,
            detail TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS notification_deliveries (
            batch_id TEXT NOT NULL,
            email TEXT NOT NULL COLLATE NOCASE,
            sent_at REAL NOT NULL,
            PRIMARY KEY (batch_id, email)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS notification_reminders (
            collection_id INTEGER NOT NULL,
            media_id TEXT NOT NULL,
            episode TEXT NOT NULL,
            queue_id INTEGER NOT NULL,
            queued_at REAL NOT NULL,
            PRIMARY KEY (collection_id, media_id, episode)
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS notification_pending
                      ON notification_queue(batch_id, received_at)""")
        db.execute("""CREATE TABLE IF NOT EXISTS reviewed_deletions (
            activity_id INTEGER PRIMARY KEY REFERENCES activity_log(id) ON DELETE CASCADE,
            reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""CREATE INDEX IF NOT EXISTS activity_timeline ON activity_log(unixepoch(occurred_at))""")
        db.execute(f"""CREATE INDEX IF NOT EXISTS unconfirmed_deletions ON activity_log(action)
                       WHERE {notifications.UNCONFIRMED}""")
        plex_user_defaults.init_schema(db)
        jellyfin_users.init_schema(db)
        jellyfin_titles.init_schema(db)
        plex_defaults_email.init_schema(db)
    notification_settings_store(initialize=True)
    with closing(attribution_db()) as db, db:
        db.execute("CREATE INDEX IF NOT EXISTS delivery_timeline ON notification_dispatches(created_at)")
        db.execute("CREATE INDEX IF NOT EXISTS test_timeline ON notification_test_attempts(user_id,reserved_at)")
        db.execute("""CREATE INDEX IF NOT EXISTS pending_delivery_review ON notification_dispatches(state)
                      WHERE state IN ('review','rejected')""")
        db.execute("""CREATE INDEX IF NOT EXISTS pending_test_review ON notification_test_attempts(user_id,state,reserved_at)
                      WHERE state IN ('review','reserved')""")
    job_store()
    api_v1.ApiV1(sys.modules[__name__])

def initialize_application_schema():
    helper_retirement.check_retired_helper_state(root=helper_retirement.FIXED_ROOT)
    _initialize_application_schema()

initialize_application_schema()

notification_routes = notifications_routes.register_routes(app, SimpleNamespace(
    recovery_context=recovery_context,
    setup_pending=lambda: onboarding.pending(),
    require_owner=lambda: require_owner(), require_csrf=lambda: require_form_csrf(),
    current_account_session=lambda: current_account_session(), actor=lambda: notification_actor(),
    settings_store=lambda **kwargs: notification_settings_store(**kwargs),
    core_store=lambda **kwargs: notification_store(**kwargs), db=lambda: attribution_db(),
    collections=lambda: get_collections(), csrf_token=lambda: get_csrf_token(),
    log_activity=lambda action, description: log_activity(action, description),
    email_fields=connection_editor_fields, connections=connection_settings, quiet_seconds=DIGEST_QUIET_SECONDS,
    send_email_test=lambda address: send_notification_email_test(address),
    send_push_test=lambda credentials: send_notification_push_test(credentials)))
# Keep browser recovery branded after the API installs its HTTP error handlers.
app.register_error_handler(404, missing_page)

if __name__ == "__main__":
    if "--digest-worker" in sys.argv:
        digest_worker()
    else:
        app.run(host="0.0.0.0", port=5000)
