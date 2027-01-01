"""Durable provider-independent digest delivery over Keep's existing queue.

The caller holds the existing digest worker lock. Web handlers only read status
or queue work; they never invoke delivery or recover an active worker's sends.
"""
from contextlib import closing
from collections.abc import Mapping
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import uuid
from urllib.parse import urlsplit

import requests

import pushover


# The navigation count and the filtered, paged timeline must describe the
# same pending decisions, including events older than the first page.
UNCONFIRMED = "action IN ('media-delete-unconfirmed','season-delete-unconfirmed')"
DELETION_REVIEW = UNCONFIRMED + """ AND NOT EXISTS
    (SELECT 1 FROM reviewed_deletions r WHERE r.activity_id=activity_log.id)"""
DELIVERY_REVIEW = "d.state IN ('review','rejected')"
CHANNEL_TABLES = {'discord': 'discord_channels', 'ntfy': 'ntfy_topics',
                  'telegram': 'telegram_chats',
                  'gotify': 'gotify_apps',
                  'webhook': 'outgoing_webhooks'}
CHANNEL_SQL = ','.join(f"'{key}'" for key in CHANNEL_TABLES)
TEST_OWNER = f"user_id=:actor AND kind IN ('notification','email',{CHANNEL_SQL})"
TEST_REVIEW = "(state='review' OR (state='reserved' AND reserved_at<:expired))"
ACTIVITY_CATEGORIES = {
    'users': "action LIKE 'user-%' OR action LIKE 'password-%' OR action IN ('login','plex-access-changed','plex-user-discovered')",
    'api': "action LIKE 'api-key-%'",
    'email': "action LIKE 'recipient-%' OR action LIKE 'digest-%' OR action IN ('subscriptions-updated','personal-preferences-updated')",
    'keeps': "action LIKE 'keep-%' OR action LIKE 'api-keep-%'",
    'library': "action LIKE 'media-%' OR action LIKE 'season%-%'",
}


def server_origin(value):
    """Normalize the server origin separately from paths and credentials."""
    error = 'Enter the server URL without a path, credentials or query string.'
    if (not isinstance(value, str) or len(value) > 300 or
            not re.fullmatch(r'https?://(?:[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*|\[[a-fA-F0-9:.]+\])(?::[0-9]{1,5})?/?', value)):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if port == 0:
        raise ValueError(error)
    host = parsed.hostname
    if ':' in host:
        host = f'[{host}]'
    if port and port != (443 if parsed.scheme == 'https' else 80):
        host += f':{port}'
    return f'{parsed.scheme}://{host}'


def safe_link(url):
    if url and len(url) <= 2048 and not re.search(r'[\s\\?#]', url):
        try:
            parsed = urlsplit(url)
            if parsed.scheme in ('http', 'https') and parsed.hostname and parsed.username is None:
                return url
        except ValueError:
            pass
    return ''


def post_json(url, payload, accepted, *, headers=None, quota_delay=None):
    """A single POST. Unconfirmed submissions require review before resending."""
    deadline = time.monotonic() + 15
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.post(url, json=payload, headers={'Accept-Encoding': 'identity', **(headers or {})},
                              timeout=(3, 5),
                              stream=True, allow_redirects=False) as response:
                status = response.status_code
                # Generic webhooks acknowledge with a status alone. Never read their response body.
                code = status if accepted is None else None
                if code is not None and 200 <= code < 300:
                    return Outcome('accepted', http_status=code)
                if status == 429:
                    delay = response.headers.get('Retry-After', '')
                    seconds = int(delay) if re.fullmatch(r'[0-9]{1,8}', delay) else 60
                    if quota_delay:
                        wait = quota_delay(provider_json(response, deadline))
                        if type(wait) is int and 0 < wait <= 32 * 86400:
                            seconds = max(seconds, wait)
                    return Outcome('retry', 'quota', retry_at=time.time() + max(60, seconds), http_status=code)
                if 400 <= status < 500:
                    return Outcome('rejected', 'rejected', http_status=code)
                if code is not None:
                    return Outcome('review', 'response_uncertain', http_status=code)
                if status == 200 and accepted(provider_json(response, deadline)):
                    return Outcome('accepted')
    except requests.ConnectTimeout:
        return Outcome('retry', 'connect_failed')
    except requests.RequestException:
        pass
    return Outcome('review', 'response_uncertain')


def provider_json(response, deadline):
    if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
        return {}
    data = bytearray()
    try:
        for chunk in response.iter_content(1):
            if len(data) + len(chunk) > 65536 or time.monotonic() > deadline:
                return {}
            data.extend(chunk)
        result = json.loads(data)
        return result if isinstance(result, dict) else {}
    except (ValueError, RecursionError, requests.RequestException):
        return {}


def review_params(user_id, now=None):
    return dict(actor=user_id, expired=(time.time() if now is None else now) - pushover.REQUEST_BUDGET - 30)


def activity_review_count(db, user_id):
    return db.execute(f"""SELECT
        (SELECT COUNT(*) FROM activity_log WHERE {DELETION_REVIEW}) +
        (SELECT COUNT(*) FROM notification_dispatches d WHERE {DELIVERY_REVIEW}) +
        (SELECT COUNT(*) FROM notification_test_attempts WHERE {TEST_OWNER} AND {TEST_REVIEW})""",
        review_params(user_id)).fetchone()[0]


ADDED = 'MEDIA_ADDED_TO_COLLECTION'
REMINDER = 'MEDIA_ABOUT_TO_BE_HANDLED'
MEDIA_EVENTS = frozenset((ADDED, REMINDER))
OPERATIONAL_EVENTS = frozenset(('CONNECTION_FAILED', 'CONNECTION_RESTORED',
                                'JOB_FAILED', 'JOB_RESTORED', 'UPDATE_AVAILABLE'))
KEEP_EXPIRING = 'KEEP_EXPIRING'
KEEP_EXPIRED = 'KEEP_EXPIRED'
EXPIRY_LABELS = {KEEP_EXPIRING: 'Keep expiring soon', KEEP_EXPIRED: 'Keep expired'}
EXPIRY_EVENTS = frozenset(EXPIRY_LABELS)
PERSONAL_EVENTS = MEDIA_EVENTS | EXPIRY_EVENTS
EVENTS = PERSONAL_EVENTS | OPERATIONAL_EVENTS
KEEP_LABELS = {
    'KEEP_ADDED': 'Item kept',
    'KEEP_REMOVED': 'Item removed from Kept',
    'KEEP_EXTENDED': 'Keep extended',
    'KEEP_INDEFINITE': 'Item kept indefinitely',
}
KEEP_EVENTS = frozenset(KEEP_LABELS)
INCLUDE_OWN = 'INCLUDE_OWN_KEEPS'
PUSH_EVENTS = EVENTS | KEEP_EVENTS
PUSH_OPTIONS = PUSH_EVENTS | {INCLUDE_OWN}
KEEP_COLLECTION_EVENTS = KEEP_EVENTS | EXPIRY_EVENTS
COLLECTION_EVENTS = MEDIA_EVENTS | KEEP_COLLECTION_EVENTS
CONNECTIONS = frozenset(('plex', 'jellyfin', 'maintainerr', 'radarr', 'sonarr', 'seerr', 'tautulli', 'email', 'pushover'))
STABLE_VERSION = re.compile(r'(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\Z')
PROVIDERS = frozenset(('email', 'pushover', *CHANNEL_TABLES))
STATES = frozenset(('pending', 'sending', 'accepted', 'retry', 'review', 'rejected', 'cancelled'))
SAFE_CODES = frozenset(('configuration', 'connect_failed', 'rejected', 'quota', 'response_uncertain',
                        'email_uncertain', 'worker_interrupted', 'preparation_failed', 'preferences_changed'))
REQUEST_ID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z')
JOB_FAILURE_GRACE_SECONDS = 300


@dataclass(frozen=True)
class Destination:
    provider: str
    id: str
    generation: str
    collections: frozenset
    events: frozenset = MEDIA_EVENTS
    after_queue_id: int = 0
    provider_generation: str = ''
    owner_verified: bool = False
    owner_id: str = ''
    include_names: bool = False


@dataclass(frozen=True)
class Outcome:
    state: str
    code: str | None = None
    request_id: str | None = None
    retry_at: float | None = None
    http_status: int | None = None


@dataclass(frozen=True)
class Callbacks:
    enabled_providers: object
    destinations: object
    resolve: object
    render: object
    send: object
    render_event: object = None


def _targets(values, enabled):
    result = {}
    for target in values:
        if (not isinstance(target, Destination) or target.provider not in PROVIDERS
                or not isinstance(target.id, str) or not 1 <= len(target.id) <= 256
                or not isinstance(target.generation, str) or not 1 <= len(target.generation) <= 128
                or not isinstance(target.provider_generation, str) or len(target.provider_generation) > 128
                or type(target.after_queue_id) is not int or target.after_queue_id < 0
                or not isinstance(target.collections, frozenset)
                or any(type(cid) is not int or cid <= 0 for cid in target.collections)
                or not isinstance(target.events, frozenset) or not target.events <= (EVENTS if target.provider == 'email' else PUSH_OPTIONS)
                or type(target.include_names) is not bool or not isinstance(target.owner_id, str)
                or type(target.owner_verified) is not bool):
            raise ValueError('Invalid notification destination')
        key = (target.provider, target.id)
        if key in result:
            raise ValueError('Duplicate notification destination')
        if target.provider in enabled:
            result[key] = target
    return result


def _eligible(events, target):
    return [event for event in events if event['id'] > target.after_queue_id
            and event['collection_id'] in target.collections and event['kind'] in target.events]


def _recipient_items(items, events):
    keys = {(event['collection_id'], event['media_id']) for event in events}
    urgent = {(event['collection_id'], event['media_id']) for event in events if event['kind'] == REMINDER}
    result = []
    for item in items:
        # The existing resolver needs one additive media_id field to make this
        # exact after cancellations and per-event preferences. Titles are not IDs.
        key = (item['collection_id'], str(item['media_id']))
        if key in keys:
            result.append({**item, 'urgent': key in urgent})
    return result


class Store:
    def __init__(self, path, *, initialize=True):
        self.path = Path(path)
        if initialize:
            self.initialize()

    def _connect(self, *, read_only=False):
        connection = sqlite3.connect(self.path.absolute().as_uri() + '?mode=ro', uri=True, timeout=0.25) if read_only else sqlite3.connect(self.path, timeout=0.25)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self):
        with closing(self._connect()) as db, db:
            # Web and worker may migrate together. Only schema setup gets the longer wait.
            db.execute('PRAGMA busy_timeout=10000')
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_runs (
                batch_id TEXT PRIMARY KEY, legacy INTEGER NOT NULL DEFAULT 0,
                finished_at REAL
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_dispatches (
                batch_id TEXT NOT NULL, provider TEXT NOT NULL,
                destination_id TEXT NOT NULL, generation TEXT NOT NULL,
                provider_generation TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL, created_at REAL NOT NULL,
                last_attempt REAL, next_attempt REAL NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0, accepted_at REAL,
                error_code TEXT, request_id TEXT,
                PRIMARY KEY(batch_id, provider, destination_id)
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_destination_epochs (
                provider TEXT NOT NULL, destination_id TEXT NOT NULL,
                generation TEXT NOT NULL, after_queue_id INTEGER NOT NULL,
                after_event_id INTEGER NOT NULL DEFAULT 0,
                activated_at REAL NOT NULL,
                PRIMARY KEY(provider, destination_id, generation)
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_cooldowns (
                provider TEXT NOT NULL, generation TEXT NOT NULL,
                until_at REAL NOT NULL, PRIMARY KEY(provider, generation)
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_operational_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL, payload_json TEXT NOT NULL,
                created_at REAL NOT NULL, batch_id TEXT UNIQUE, invalidated_at REAL
            )''')
            columns = {row[1] for row in db.execute('PRAGMA table_info(notification_operational_events)')}
            if 'invalidated_at' not in columns:
                db.execute('ALTER TABLE notification_operational_events ADD COLUMN invalidated_at REAL')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_transitions (
                kind TEXT NOT NULL, entity TEXT NOT NULL, scope TEXT NOT NULL,
                state TEXT NOT NULL, episode INTEGER NOT NULL,
                PRIMARY KEY(kind,entity,scope)
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_job_observations (
                job_id TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL,
                run_token TEXT NOT NULL, finished_at REAL NOT NULL,
                first_failed_at REAL, failed_runs INTEGER NOT NULL,
                qualified_episode INTEGER,
                PRIMARY KEY(job_id,scope)
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS notification_job_scopes (
                job_id TEXT PRIMARY KEY, scope TEXT NOT NULL
            )''')
            db.execute('''CREATE INDEX IF NOT EXISTS notification_dispatch_ready
                          ON notification_dispatches(state,next_attempt)''')
            db.execute('''CREATE INDEX IF NOT EXISTS notification_dispatch_latest
                          ON notification_dispatches(provider,COALESCE(accepted_at,last_attempt))
                          WHERE state != 'cancelled' ''')

    def activate_destination(self, provider, destination_id, generation, *, now=None):
        """Call only on activation/rekey; newly activated push has no backlog."""
        now = time.time() if now is None else now
        _targets([Destination(provider, destination_id, generation, frozenset())], PROVIDERS)
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT after_queue_id FROM notification_destination_epochs
                WHERE provider=? AND destination_id=? AND generation=?''', (provider, destination_id, generation)).fetchone()
            if row:
                return row[0]
            sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name='notification_queue'").fetchone()
            watermark = int(sequence[0]) if sequence and provider != 'email' else 0
            event_sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name='notification_operational_events'").fetchone()
            event_watermark = int(event_sequence[0]) if event_sequence else 0
            db.execute('INSERT INTO notification_destination_epochs VALUES (?,?,?,?,?,?)',
                       (provider, destination_id, generation, watermark, event_watermark, now))
            return watermark

    @staticmethod
    def _queue_event(db, event_key, kind, payload, now):
        return bool(db.execute('''INSERT OR IGNORE INTO notification_operational_events
            (event_key,kind,payload_json,created_at) VALUES (?,?,?,?)''',
            (event_key, kind, json.dumps(payload, sort_keys=True), now)).rowcount)

    def observe_connection(self, service, state, *, scope='', now=None):
        if service not in CONNECTIONS:
            raise ValueError('Unknown notification connection')
        return self._observe_transition('connection', service, state, scope, now)

    def synchronize_job_scopes(self, scopes, *, allowed_job_ids, now=None):
        """Apply the worker's latest configured scope map, including disabled jobs."""
        if not isinstance(scopes, Mapping):
            raise ValueError('Invalid current job scopes')
        current = {}
        for job_id, scope in scopes.items():
            if (not isinstance(job_id, str) or job_id not in allowed_job_ids
                    or not re.fullmatch(r'[a-z0-9-]{1,80}', job_id)
                    or scope is not None and (not isinstance(scope, str) or len(scope) > 128)):
                raise ValueError('Invalid current job scope')
            current[job_id] = scope or ''
        now = time.time() if now is None else now
        if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
            raise ValueError('Invalid job scope observation time')
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            previous = {row['job_id']: row['scope'] for row in db.execute('SELECT * FROM notification_job_scopes')}
            transitions = db.execute("SELECT entity,scope FROM notification_transitions WHERE kind='job'").fetchall()
            for row in transitions:
                job_id, scope = row['entity'], row['scope']
                inactive = job_id not in current or current[job_id] != scope
                reactivated = '' in previous and not inactive and previous.get(job_id) != scope
                if inactive or reactivated:
                    db.execute('''UPDATE notification_transitions SET state='healthy'
                        WHERE kind='job' AND entity=? AND scope=?''', (job_id, scope))
                    # A scope boundary is also an evidence watermark: an old
                    # completed row cannot restart grace after re-enabling it.
                    db.execute('''INSERT INTO notification_job_observations VALUES (?,?,'healthy','',?,NULL,0,NULL)
                        ON CONFLICT(job_id,scope) DO UPDATE SET state='healthy',
                            finished_at=MAX(finished_at,excluded.finished_at),
                            first_failed_at=NULL,failed_runs=0,qualified_episode=NULL''',
                        (job_id, scope, now))
            db.execute('DELETE FROM notification_job_scopes')
            # The empty catalog ID marks an explicitly supplied authoritative map.
            # Standalone callers otherwise have no authoritative scope map.
            db.executemany('INSERT INTO notification_job_scopes VALUES (?,?)', [('', ''), *current.items()])
            events = db.execute('''SELECT * FROM notification_operational_events
                WHERE kind IN ('JOB_FAILED','JOB_RESTORED') AND invalidated_at IS NULL''').fetchall()
            for event in events:
                coordinates = self._job_coordinates(event)
                if (coordinates is None or coordinates[0] not in current
                        or coordinates[1] != current[coordinates[0]]):
                    self._invalidate_job_event(db, event['event_key'], now)

    def observe_job(self, job_id, state, *, allowed_job_ids, run_token, finished_at,
                    scope='', now=None):
        # The app passes its fixed background_jobs.JOB_IDS catalog, not request data.
        if job_id not in allowed_job_ids or not isinstance(job_id, str) or not re.fullmatch(r'[a-z0-9-]{1,80}', job_id):
            raise ValueError('Unknown notification job')
        now = time.time() if now is None else now
        if (state not in ('healthy', 'failed') or not isinstance(scope, str) or len(scope) > 128
                or not isinstance(run_token, str) or not 1 <= len(run_token) <= 128
                or any(ord(char) < 33 or ord(char) == 127 for char in run_token)
                or type(now) not in (int, float) or not math.isfinite(now) or now < 0
                or type(finished_at) not in (int, float) or not math.isfinite(finished_at)
                or not 0 <= finished_at <= now + 30):
            raise ValueError('Invalid completed job observation')
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            observed = db.execute('''SELECT * FROM notification_job_observations
                WHERE job_id=? AND scope=?''', (job_id, scope)).fetchone()
            if observed and (observed['run_token'] == run_token or finished_at <= observed['finished_at']):
                return False
            previous = db.execute('''SELECT state,episode FROM notification_transitions
                WHERE kind='job' AND entity=? AND scope=?''', (job_id, scope)).fetchone()
            episode = previous['episode'] if previous else 0
            qualified = observed['qualified_episode'] if observed else None
            # A pre-upgrade transition alone does not establish notification.
            # Keep confirmed legacy incidents; retire only their unsent work.
            if previous and previous['state'] == 'failed' and qualified != episode:
                if self._accepted_job_failure(db, job_id, scope, episode):
                    qualified = episode
                else:
                    self._invalidate_job_event(db, self._job_key(job_id, scope, episode, 'failed'), now)
                    db.execute('''UPDATE notification_transitions SET state='healthy'
                        WHERE kind='job' AND entity=? AND scope=?''', (job_id, scope))
                    previous = {'state': 'healthy', 'episode': episode}
            continuing = state == 'failed' and observed and observed['state'] == 'failed'
            first_failed = observed['first_failed_at'] if continuing else finished_at if state == 'failed' else None
            failed_runs = min(observed['failed_runs'] + 1, 1000000000) if continuing else int(state == 'failed')
            announced = bool(previous and previous['state'] == 'failed')
            if state == 'failed' and not announced and episode:
                # A recovery waiting in the queue is no longer current, even
                # while the next failure is still inside its alert grace period.
                self._invalidate_job_event(db, self._job_key(job_id, scope, episode, 'healthy'), now)
            ready = (state == 'failed' and failed_runs >= 2
                     and finished_at - first_failed >= JOB_FAILURE_GRACE_SECONDS)
            changed = False
            if ready and not announced:
                # An older recovery must not arrive after a new incident began.
                if episode:
                    self._invalidate_job_event(db, self._job_key(job_id, scope, episode, 'healthy'), now)
                episode += 1
                qualified = episode
                changed = self._queue_event(db, self._job_key(job_id, scope, episode, 'failed'),
                    'JOB_FAILED', {'entity': job_id, 'episode': episode}, now)
                transition = 'failed'
            elif state == 'healthy':
                if episode:
                    self._invalidate_job_event(db, self._job_key(job_id, scope, episode, 'failed'), now)
                    if announced and self._accepted_job_failure(db, job_id, scope, episode):
                        changed = self._queue_event(db, self._job_key(job_id, scope, episode, 'healthy'),
                            'JOB_RESTORED', {'entity': job_id, 'episode': episode}, now)
                transition = 'healthy'
            else:
                transition = 'failed' if announced else 'healthy'
            db.execute('''INSERT INTO notification_transitions VALUES ('job',?,?,?,?)
                ON CONFLICT(kind,entity,scope) DO UPDATE SET state=excluded.state,episode=excluded.episode''',
                (job_id, scope, transition, episode))
            db.execute('''INSERT INTO notification_job_observations VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id,scope) DO UPDATE SET state=excluded.state,
                    run_token=excluded.run_token,finished_at=excluded.finished_at,
                    first_failed_at=excluded.first_failed_at,failed_runs=excluded.failed_runs,
                    qualified_episode=excluded.qualified_episode''',
                (job_id, scope, state, run_token, finished_at, first_failed, failed_runs, qualified))
            return changed

    @staticmethod
    def _job_key(job_id, scope, episode, state):
        return json.dumps(('job', job_id, scope, episode, state), separators=(',', ':'))

    @staticmethod
    def _job_coordinates(event):
        try:
            key = json.loads(event['event_key'])
            payload = json.loads(event['payload_json'])
            if (not isinstance(key, list) or len(key) != 5 or key[0] != 'job'
                    or not isinstance(key[1], str) or not re.fullmatch(r'[a-z0-9-]{1,80}', key[1])
                    or not isinstance(key[2], str) or len(key[2]) > 128
                    or type(key[3]) is not int or not 1 <= key[3] <= 1000000000
                    or key[4] != ('failed' if event['kind'] == 'JOB_FAILED' else 'healthy')
                    or not isinstance(payload, dict) or payload.get('entity') != key[1]
                    or payload.get('episode') != key[3]):
                return None
            return key[1], key[2], key[3], key[4]
        except (ValueError, TypeError, KeyError):
            return None

    @classmethod
    def _accepted_job_failure(cls, db, job_id, scope, episode, target=None):
        sql = '''SELECT 1 FROM notification_dispatches d
            JOIN notification_operational_events e ON e.batch_id=d.batch_id
            WHERE e.kind='JOB_FAILED' AND e.event_key=? AND d.state='accepted'
                AND d.accepted_at IS NOT NULL'''
        args = [cls._job_key(job_id, scope, episode, 'failed')]
        if target is not None:
            sql += ''' AND d.provider=? AND d.destination_id=? AND d.generation=?
                AND d.provider_generation=?'''
            args.extend((target.provider, target.id, target.generation, target.provider_generation))
        return bool(db.execute(sql + ' LIMIT 1', args).fetchone())

    @staticmethod
    def _invalidate_job_event(db, key, now):
        event = db.execute('SELECT id,batch_id FROM notification_operational_events WHERE event_key=?', (key,)).fetchone()
        if not event:
            return
        db.execute('UPDATE notification_operational_events SET invalidated_at=COALESCE(invalidated_at,?) WHERE id=?',
                   (now, event['id']))
        db.execute('''UPDATE notification_dispatches SET state='cancelled',error_code=NULL,next_attempt=0
            WHERE batch_id=? AND state IN ('pending','retry')''', (event['batch_id'],))
        if event['batch_id'] is not None:
            states = {row[0] for row in db.execute('SELECT state FROM notification_dispatches WHERE batch_id=?', (event['batch_id'],))}
            if states <= {'accepted', 'cancelled'}:
                db.execute("UPDATE notification_batches SET status='sent',detail='Notification delivery completed' WHERE id=?", (event['batch_id'],))
                db.execute('UPDATE notification_runs SET finished_at=? WHERE batch_id=?', (now, event['batch_id']))

    @classmethod
    def _job_event_active(cls, db, event, target):
        coordinates = cls._job_coordinates(event)
        if coordinates is None or event['invalidated_at'] is not None:
            return False
        job_id, scope, episode, state = coordinates
        if db.execute("SELECT 1 FROM notification_job_scopes WHERE job_id=''").fetchone():
            active = db.execute('SELECT scope FROM notification_job_scopes WHERE job_id=?', (job_id,)).fetchone()
            if active is None or active['scope'] != scope:
                return False
        current = db.execute('''SELECT state,episode FROM notification_transitions
            WHERE kind='job' AND entity=? AND scope=?''', (job_id, scope)).fetchone()
        if not current or current['state'] != state or current['episode'] != episode:
            return False
        if state == 'healthy':
            return cls._accepted_job_failure(db, job_id, scope, episode, target)
        observation = db.execute('''SELECT qualified_episode FROM notification_job_observations
            WHERE job_id=? AND scope=?''', (job_id, scope)).fetchone()
        return bool(observation and observation['qualified_episode'] == episode
                    or cls._accepted_job_failure(db, job_id, scope, episode))

    def _observe_transition(self, kind, entity, state, scope, now):
        if state not in ('healthy', 'failed') or not isinstance(scope, str) or len(scope) > 128:
            raise ValueError('Invalid notification transition')
        now = time.time() if now is None else now
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT state,episode FROM notification_transitions WHERE kind=? AND entity=? AND scope=?', (kind, entity, scope)).fetchone()
            if previous and previous['state'] == state:
                return False
            episode = (previous['episode'] if previous else 0) + int(state == 'failed')
            db.execute('''INSERT INTO notification_transitions VALUES (?,?,?,?,?)
                ON CONFLICT(kind,entity,scope) DO UPDATE SET state=excluded.state,episode=excluded.episode''',
                (kind, entity, scope, state, episode))
            if state == 'healthy' and not previous:
                return False
            event_kind = kind.upper() + ('_FAILED' if state == 'failed' else '_RESTORED')
            # Scope is a trusted configuration fingerprint, never a token/URL.
            key = json.dumps((kind, entity, scope, episode, state), separators=(',', ':'))
            return self._queue_event(db, key, event_kind, {'entity': entity, 'episode': episode}, now)

    def queue_keep(self, activity_id, kind, payload):
        if kind not in KEEP_EVENTS or type(activity_id) is not int or activity_id <= 0:
            raise ValueError('Invalid Keep activity')
        with closing(self._connect()) as db, db:
            return self._queue_event(db, f'keep:{activity_id}', kind, payload, time.time())

    @classmethod
    def queue_expiry(cls, db, kind, target, account_id, item, now):
        """Claim a schedule once per channel, in the worker's transaction."""
        if (kind not in EXPIRY_EVENTS or kind not in target.events
                or item['collection_id'] not in target.collections
                or not cls._expiry_eligible(db, kind, target, account_id, item, now)):
            return False
        scope = (target.provider, target.id) if target.provider in CHANNEL_TABLES else target.provider
        key = json.dumps((kind, scope, item['collection_id'], item['media_id'], item['expires_at']))
        # Avoid advancing the event sequence on every repeat scan.
        if db.execute('SELECT 1 FROM notification_operational_events WHERE event_key=?', (key,)).fetchone():
            return False
        payload = dict(item, provider=target.provider, generation=target.generation, account_id=account_id)
        return cls._queue_event(db, key, kind, payload, now)

    @staticmethod
    def _expiry_eligible(db, kind, target, account_id, item, now):
        if target.provider in ('pushover', *CHANNEL_TABLES):
            if not target.owner_verified or (target.owner_id or target.id) != account_id:
                return False
        elif target.provider == 'email':
            # Attribution is removed on automatic release. The account captured
            # under the mutation lock must still own the delivery address.
            if not account_id or not db.execute("""SELECT 1 FROM user_profiles
                    WHERE plex_id=? AND email=? COLLATE NOCASE AND status='active'""",
                    (account_id, target.id)).fetchone():
                return False
        else:
            return False
        if kind == KEEP_EXPIRED:
            return True
        # A renewal, manual removal or change of account invalidates pending
        # reminders, including retries. Check again under the reservation lock.
        return bool(db.execute("""SELECT 1 FROM keep_schedules s
            WHERE s.collection_id=? AND s.media_id=? AND s.expires_at=?
            AND unixepoch(s.expires_at) > ? AND unixepoch(s.expires_at) <= ?
            AND (? != 'email' OR EXISTS (
                SELECT 1 FROM keep_attribution a
                WHERE a.collection_id=s.collection_id AND a.media_id=s.media_id AND a.user_id=?))""",
            (str(item['collection_id']), item['media_id'], item['expires_at'],
             now, now + 3 * 86400, target.provider, account_id)).fetchone())

    def observe_update(self, version, *, now=None):
        if not isinstance(version, str) or not STABLE_VERSION.fullmatch(version):
            raise ValueError('Invalid notification release version')
        now = time.time() if now is None else now
        with closing(self._connect()) as db, db:
            return self._queue_event(db, 'update:' + version, 'UPDATE_AVAILABLE', {'version': version}, now)

    @staticmethod
    def allows_keep(target, kind, payload):
        owner = target.owner_id or target.id
        return (target.provider in ('pushover', *CHANNEL_TABLES) and target.owner_verified and kind in target.events
                and payload.get('owner_id') == owner
                and payload.get('collection_id') in target.collections
                and bool(payload.get('actor_id'))
                and (payload['actor_id'] != owner or INCLUDE_OWN in target.events))

    @classmethod
    def _event_eligible(cls, db, event, target, now):
        if event['kind'] not in target.events:
            return False
        if event['kind'] in EXPIRY_EVENTS:
            try:
                item = json.loads(event['payload_json'])
                return (target.provider == item['provider'] and target.generation == item['generation']
                        and item['collection_id'] in target.collections
                        and cls._expiry_eligible(db, event['kind'], target, item['account_id'], item, now))
            except (KeyError, ValueError, TypeError):
                return False
        if not target.owner_verified:
            return False
        if event['kind'] in KEEP_EVENTS:
            try:
                if not cls.allows_keep(target, event['kind'], json.loads(event['payload_json'])):
                    return False
            except (ValueError, TypeError, AttributeError):
                return False
        if event['kind'] in ('JOB_FAILED', 'JOB_RESTORED') and not cls._job_event_active(db, event, target):
            return False
        epoch = db.execute('''SELECT after_event_id FROM notification_destination_epochs
            WHERE provider=? AND destination_id=? AND generation=?''',
            (target.provider, target.id, target.generation)).fetchone()
        return bool(epoch and event['id'] > epoch[0])

    def _claim_events(self, targets, now, limit):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            events = db.execute('''SELECT * FROM notification_operational_events
                WHERE batch_id IS NULL AND invalidated_at IS NULL ORDER BY id LIMIT ?''', (limit,)).fetchall()
            claimed = []
            for event in events:
                batch_id = uuid.uuid4().hex
                db.execute("INSERT INTO notification_batches(id,status,created_at) VALUES (?,'building',?)", (batch_id, now))
                db.execute('INSERT INTO notification_runs(batch_id) VALUES (?)', (batch_id,))
                db.execute('UPDATE notification_operational_events SET batch_id=? WHERE id=?', (batch_id, event['id']))
                for target in targets.values():
                    if self._event_eligible(db, event, target, now):
                        self._seed(db, batch_id, target, 'pending', now)
                claimed.append(batch_id)
        return claimed

    @staticmethod
    def _seed(db, batch_id, target, state, now, *, accepted_at=None):
        db.execute('''INSERT OR IGNORE INTO notification_dispatches
            (batch_id,provider,destination_id,generation,provider_generation,state,created_at,accepted_at)
            VALUES (?,?,?,?,?,?,?,?)''',
            (batch_id, target.provider, target.id, target.generation,
             target.provider_generation, state, now, accepted_at))

    def migrate_legacy(self, destinations, *, now=None):
        """Idempotent, no-send import; preserve uncertain email batch boundaries."""
        now = time.time() if now is None else now
        targets = _targets(destinations, PROVIDERS)
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            batches = db.execute('''SELECT b.* FROM notification_batches b LEFT JOIN notification_runs r
                ON r.batch_id=b.id WHERE r.batch_id IS NULL ORDER BY b.created_at''').fetchall()
            for batch in batches:
                batch_id = batch['id']
                sent = batch['status'] == 'sent'
                db.execute('INSERT INTO notification_runs VALUES (?,?,?)', (batch_id, 1, now if sent else None))
                receipts = db.execute('SELECT email,sent_at FROM notification_deliveries WHERE batch_id=?', (batch_id,)).fetchall()
                delivered = {row['email'].casefold() for row in receipts}
                for receipt in receipts:
                    email = receipt['email'].casefold()
                    target = targets.get(('email', email)) or Destination('email', email, 'legacy', frozenset())
                    self._seed(db, batch_id, target, 'accepted', now, accepted_at=receipt['sent_at'])
                if sent:
                    # Sent batches can have no remaining work, even after an old
                    # crash left a queue row behind. Reminder claims survive.
                    db.execute('DELETE FROM notification_queue WHERE batch_id=?', (batch_id,))
                elif batch['status'] == 'building':
                    events = [dict(row) for row in db.execute('SELECT * FROM notification_queue WHERE batch_id=?', (batch_id,))]
                    for target in targets.values():
                        if target.provider == 'email' and target.id.casefold() not in delivered and _eligible(events, target):
                            self._seed(db, batch_id, target, 'pending', now)
                else:
                    # Old code did not persist which recipient was in flight.
                    # Hold the unknown remainder as one explicit email review;
                    # never infer safe retries from today's recipient list.
                    sentinel = Destination('email', 'legacy-held', 'legacy', frozenset())
                    self._seed(db, batch_id, sentinel, 'review', now)
                    db.execute("UPDATE notification_dispatches SET error_code='worker_interrupted' WHERE batch_id=? AND destination_id='legacy-held'", (batch_id,))
                    if batch['status'] != 'review':
                        db.execute("UPDATE notification_batches SET status='review',detail='Email delivery needs review' WHERE id=?", (batch_id,))
        for batch in batches:
            # An existing held legacy batch is already a durable review record.
            # Import its dispatch proof without rewriting its original detail.
            if batch['status'] != 'review':
                self._settle(batch['id'], now)
        return len(batches)

    def recover_interrupted(self):
        """Invoke once after the worker lock is acquired, never from an HTTP read."""
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE notification_batches SET status='review',detail='Notification delivery needs review' WHERE id IN (SELECT batch_id FROM notification_dispatches WHERE state='sending')")
            changed = db.execute("UPDATE notification_dispatches SET state='review',error_code='worker_interrupted',next_attempt=0 WHERE state='sending'").rowcount
        return changed

    def _claim_batch(self, targets, now, quiet_seconds):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            newest = db.execute('SELECT MAX(received_at) FROM notification_queue WHERE batch_id IS NULL').fetchone()[0]
            if newest is None or now - newest < quiet_seconds:
                return None
            batch_id = uuid.uuid4().hex
            db.execute("INSERT INTO notification_batches(id,status,created_at) VALUES (?,'building',?)", (batch_id, now))
            db.execute('INSERT INTO notification_runs(batch_id) VALUES (?)', (batch_id,))
            db.execute('UPDATE notification_queue SET batch_id=? WHERE batch_id IS NULL', (batch_id,))
            events = [dict(row) for row in db.execute('SELECT * FROM notification_queue WHERE batch_id=?', (batch_id,))]
            for target in targets.values():
                if _eligible(events, target):
                    self._seed(db, batch_id, target, 'pending', now)
        return batch_id

    def _cancel_paused_email(self, targets, now):
        """Honor recipient removal while the installation-wide Email switch is off."""
        batches, cancelled = set(), 0
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute("""SELECT d.* FROM notification_dispatches d
                JOIN notification_runs r ON r.batch_id=d.batch_id
                WHERE d.provider='email' AND d.state IN ('pending','retry')
                AND r.finished_at IS NULL AND NOT EXISTS
                (SELECT 1 FROM notification_operational_events e WHERE e.batch_id=d.batch_id)""").fetchall()
            for row in rows:
                target = targets.get(('email', row['destination_id']))
                events = [dict(event) for event in db.execute('SELECT * FROM notification_queue WHERE batch_id=?', (row['batch_id'],))]
                if (target is not None and target.generation == row['generation']
                        and target.provider_generation == row['provider_generation'] and _eligible(events, target)):
                    continue
                cancelled += db.execute("""UPDATE notification_dispatches SET state='cancelled',error_code='preferences_changed'
                    WHERE batch_id=? AND provider='email' AND destination_id=? AND state IN ('pending','retry')""",
                    (row['batch_id'], row['destination_id'])).rowcount
                batches.add(row['batch_id'])
        for batch_id in batches:
            self._settle(batch_id, now)
        return cancelled

    def _events(self, batch_id):
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute('SELECT * FROM notification_queue WHERE batch_id=? ORDER BY id', (batch_id,))]

    def _cancel(self, row):
        with closing(self._connect()) as db, db:
            db.execute("UPDATE notification_dispatches SET state='cancelled',error_code='preferences_changed' WHERE batch_id=? AND provider=? AND destination_id=? AND state IN ('pending','retry')", (row['batch_id'], row['provider'], row['destination_id']))

    def _defer_preparation(self, row, now):
        with closing(self._connect()) as db, db:
            db.execute("UPDATE notification_dispatches SET error_code='preparation_failed',next_attempt=? WHERE batch_id=? AND provider=? AND destination_id=? AND state IN ('pending','retry')", (now + 60, row['batch_id'], row['provider'], row['destination_id']))

    def _reserve(self, row, target, expected_ids, now, *, operational_id=None):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if operational_id is None:
                current = _eligible([dict(event) for event in db.execute('SELECT * FROM notification_queue WHERE batch_id=?', (row['batch_id'],))], target)
                if {event['id'] for event in current} != expected_ids:
                    return False
            else:
                event = db.execute('SELECT * FROM notification_operational_events WHERE id=? AND batch_id=?', (operational_id, row['batch_id'])).fetchone()
                if not event or not self._event_eligible(db, event, target, now):
                    if event and (event['kind'] in ('JOB_FAILED', 'JOB_RESTORED') or event['kind'] in EXPIRY_EVENTS):
                        db.execute('''UPDATE notification_dispatches SET state='cancelled',error_code=NULL,next_attempt=0
                            WHERE batch_id=? AND provider=? AND destination_id=? AND state IN ('pending','retry')''',
                            (row['batch_id'], row['provider'], row['destination_id']))
                    return False
            cooldown = db.execute('SELECT until_at FROM notification_cooldowns WHERE provider=? AND generation=?', (target.provider, target.provider_generation)).fetchone()
            if cooldown and cooldown[0] > now:
                db.execute("UPDATE notification_dispatches SET state='retry',error_code='quota',next_attempt=? WHERE batch_id=? AND provider=? AND destination_id=? AND state IN ('pending','retry')", (cooldown[0], row['batch_id'], row['provider'], row['destination_id']))
                return False
            return bool(db.execute("UPDATE notification_dispatches SET state='sending',last_attempt=?,attempts=attempts+1,error_code=NULL WHERE batch_id=? AND provider=? AND destination_id=? AND state IN ('pending','retry') AND next_attempt<=?", (now, row['batch_id'], row['provider'], row['destination_id'], now)).rowcount)

    def _finish(self, row, result, now):
        state = getattr(result, 'state', None)
        if state not in ('accepted', 'retry', 'review', 'rejected', 'cancelled'):
            state, result = 'review', Outcome('review', 'response_uncertain')
        code = getattr(result, 'code', None)
        code = code if code in SAFE_CODES else None
        if state == 'retry' and code not in ('connect_failed', 'quota'):
            state, code = 'review', 'response_uncertain'
        if state == 'retry' and code == 'connect_failed' and row['attempts'] >= 4:
            state = 'rejected'
        request_id = getattr(result, 'request_id', None)
        request_id = request_id if isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id) else None
        retry_at = getattr(result, 'retry_at', None)
        retry_at = retry_at if type(retry_at) in (int, float) and math.isfinite(retry_at) else now + 60
        minimum_retry = now + min(3600, 60 * 2 ** min(row['attempts'], 5)) if code == 'connect_failed' else now + 60
        retry_at = min(now + 32 * 86400, max(minimum_retry, retry_at)) if state == 'retry' else 0
        with closing(self._connect()) as db, db:
            db.execute('''UPDATE notification_dispatches SET state=?,error_code=?,request_id=?,
                          accepted_at=?,next_attempt=? WHERE batch_id=? AND provider=? AND destination_id=? AND state='sending' ''',
                       (state, code, request_id, now if state == 'accepted' else None, retry_at,
                        row['batch_id'], row['provider'], row['destination_id']))
            if (state == 'accepted' and row['provider'] == 'email'
                    and not db.execute('SELECT 1 FROM notification_operational_events WHERE batch_id=?', (row['batch_id'],)).fetchone()):
                # Legacy readers retain per-recipient proof while a media batch
                # is unfinished. The durable dispatch remains after settlement.
                db.execute('INSERT OR IGNORE INTO notification_deliveries(batch_id,email,sent_at) VALUES (?,?,?)',
                           (row['batch_id'], row['destination_id'], now))
            if state == 'retry' and code == 'quota':
                db.execute('''INSERT INTO notification_cooldowns VALUES (?,?,?) ON CONFLICT(provider,generation)
                              DO UPDATE SET until_at=MAX(until_at,excluded.until_at)''',
                           (row['provider'], row['provider_generation'], retry_at))
        return state

    def _settle(self, batch_id, now):
        with closing(self._connect()) as db, db:
            self.settle_batch(db, batch_id, now)

    @staticmethod
    def settle_batch(db, batch_id, now):
        states = {row[0] for row in db.execute('SELECT state FROM notification_dispatches WHERE batch_id=?', (batch_id,))}
        if states <= {'accepted', 'cancelled'}:
            db.execute("UPDATE notification_batches SET status='sent',detail='Notification delivery completed' WHERE id=?", (batch_id,))
            db.execute('UPDATE notification_runs SET finished_at=? WHERE batch_id=?', (now, batch_id))
            db.execute('DELETE FROM notification_queue WHERE batch_id=?', (batch_id,))
            db.execute('DELETE FROM notification_deliveries WHERE batch_id=?', (batch_id,))
        else:
            status = 'review' if states & {'review', 'rejected'} else 'building'
            db.execute('UPDATE notification_batches SET status=?,detail=? WHERE id=?',
                       (status, 'Notification delivery needs review' if status == 'review' else None, batch_id))

    @staticmethod
    def _event_value(row):
        payload = json.loads(row['payload_json'])
        if not isinstance(payload, dict) or row['kind'] not in OPERATIONAL_EVENTS | KEEP_COLLECTION_EVENTS:
            raise ValueError('Invalid recorded operational event')
        if row['kind'] in KEEP_EVENTS:
            fields = {key: payload[key] for key in
                      ('actor', 'actor_id', 'owner_id', 'collection_id', 'collection', 'title', 'days')}
        elif row['kind'] in EXPIRY_EVENTS:
            fields = {key: payload[key] for key in
                      ('collection_id', 'media_id', 'collection', 'title', 'year', 'expires_at')}
        elif row['kind'] == 'UPDATE_AVAILABLE':
            version = payload.get('version')
            if not isinstance(version, str) or not STABLE_VERSION.fullmatch(version):
                raise ValueError('Invalid recorded operational release')
            fields = {'version': version}
        else:
            entity, episode = payload.get('entity'), payload.get('episode')
            if (not isinstance(entity, str) or not re.fullmatch(r'[a-z0-9-]{1,80}', entity)
                    or type(episode) is not int or not 1 <= episode <= 1000000000
                    or row['kind'].startswith('CONNECTION_') and entity not in CONNECTIONS):
                raise ValueError('Invalid recorded operational transition')
            fields = {'entity': entity, 'episode': episode}
        if row['kind'] in KEEP_COLLECTION_EVENTS:
            fields['poster_url'] = payload.get('poster_url', '')
            fields['poster_id'] = payload.get('poster_id')
        return {'id': row['id'], 'kind': row['kind'], 'created_at': row['created_at'], **fields}

    def _process_events(self, callbacks, targets, enabled, now, limit):
        claimed = self._claim_events(targets, now, limit)
        report = {state: 0 for state in ('accepted', 'retry', 'review', 'rejected', 'cancelled')}
        with closing(self._connect()) as db:
            rows = [dict(row) for row in db.execute('''SELECT d.*,e.id AS event_id,e.kind,e.payload_json,e.created_at AS event_created
                FROM notification_dispatches d JOIN notification_operational_events e ON e.batch_id=d.batch_id
                WHERE d.state IN ('pending','retry') AND d.next_attempt<=? AND d.provider IN (SELECT value FROM json_each(?))
                ORDER BY e.id,d.provider,d.destination_id LIMIT ?''',
                (now, json.dumps(sorted(enabled)), limit))]
        for row in rows:
            try:
                live_enabled = frozenset(callbacks.enabled_providers()) & PROVIDERS
                if row['provider'] not in live_enabled:
                    continue
                target = _targets(callbacks.destinations(), live_enabled).get((row['provider'], row['destination_id']))
                if (not target or (not target.owner_verified and row['kind'] not in EXPIRY_EVENTS)
                        or target.generation != row['generation']
                        or target.provider_generation != row['provider_generation'] or row['kind'] not in target.events):
                    self._cancel(row)
                    report['cancelled'] += 1
                    continue
                event = self._event_value({'id': row['event_id'], 'kind': row['kind'],
                    'payload_json': row['payload_json'], 'created_at': row['event_created']})
                if event['kind'] in KEEP_EVENTS and not self.allows_keep(target, event['kind'], event):
                    self._cancel(row)
                    report['cancelled'] += 1
                    continue
                message = callbacks.render_event(target, event)
                if message is None:
                    self._cancel(row)
                    report['cancelled'] += 1
                    continue
                refreshed = _targets(callbacks.destinations(), frozenset(callbacks.enabled_providers()) & PROVIDERS).get((target.provider, target.id))
                if refreshed != target:
                    self._defer_preparation(row, now)
                    continue
            except Exception:
                self._defer_preparation(row, now)
                continue
            if not self._reserve(row, target, set(), now, operational_id=row['event_id']):
                continue
            try:
                outcome = callbacks.send(target, message)
            except Exception:
                outcome = Outcome('review', 'email_uncertain' if target.provider == 'email' else 'response_uncertain')
            report[self._finish(row, outcome, now)] += 1
        for batch_id in set(claimed) | {row['batch_id'] for row in rows}:
            self._settle(batch_id, now)
        return report

    def process(self, callbacks, *, now=None, quiet_seconds=600, batch_limit=16,
                include_media=True):
        """Prepare and deliver independently; no global email review barrier."""
        now = time.time() if now is None else now
        if (type(quiet_seconds) is not int or quiet_seconds < 0 or type(batch_limit) is not int
                or not 1 <= batch_limit <= 100 or type(include_media) is not bool):
            raise ValueError('Invalid notification processing limits')
        enabled = frozenset(callbacks.enabled_providers()) & PROVIDERS
        destinations = tuple(callbacks.destinations())
        targets = _targets(destinations, enabled)
        claim_targets = _targets(destinations, enabled | {'email'})
        # Saved recipient preferences remain distinct from an installation-wide
        # provider switch. A paused legacy email may resume when SMTP is enabled.
        if include_media:
            self.migrate_legacy(destinations, now=now)
        report = {state: 0 for state in ('accepted', 'retry', 'review', 'rejected', 'cancelled')}
        if include_media and 'email' not in enabled:
            report['cancelled'] += self._cancel_paused_email(claim_targets, now)
        if not enabled:
            return {'state': 'disabled', **report}
        claimed, batches = None, []
        if include_media:
            claimed = self._claim_batch(claim_targets, now, quiet_seconds)
        with closing(self._connect()) as db:
            # Review-only batches are not selected for resolution. Their records
            # remain available for an explicit owner decision.
            batches = [row[0] for row in db.execute('''SELECT r.batch_id FROM notification_runs r
                JOIN notification_batches b ON b.id=r.batch_id WHERE r.finished_at IS NULL
                AND NOT EXISTS (SELECT 1 FROM notification_operational_events e WHERE e.batch_id=r.batch_id)
                AND EXISTS (SELECT 1 FROM notification_dispatches d WHERE d.batch_id=r.batch_id
                  AND d.state IN ('pending','retry') AND d.next_attempt<=? AND d.provider IN (SELECT value FROM json_each(?)))
                ORDER BY b.created_at LIMIT ?''',
                (now, json.dumps(sorted(enabled)), batch_limit))] if include_media else []
        for batch_id in batches:
            events = self._events(batch_id)
            with closing(self._connect()) as db:
                rows = [dict(row) for row in db.execute("SELECT * FROM notification_dispatches WHERE batch_id=? AND state IN ('pending','retry') AND next_attempt<=? AND provider IN (SELECT value FROM json_each(?)) ORDER BY provider,destination_id",
                    (batch_id, now, json.dumps(sorted(enabled))))]
            try:
                items = callbacks.resolve(events)
            except Exception:
                for row in rows:
                    self._defer_preparation(row, now)
                continue
            for row in rows:
                key = (row['provider'], row['destination_id'])
                try:
                    live_enabled = frozenset(callbacks.enabled_providers()) & PROVIDERS
                    if row['provider'] not in live_enabled:
                        continue
                    live = _targets(callbacks.destinations(), live_enabled)
                    target = live.get(key)
                    if target is None or target.generation != row['generation'] or target.provider_generation != row['provider_generation']:
                        self._cancel(row)
                        report['cancelled'] += 1
                        continue
                    eligible = _eligible(self._events(batch_id), target)
                    recipient_items = _recipient_items(items, eligible)
                    if not recipient_items:
                        self._cancel(row)
                        report['cancelled'] += 1
                        continue
                    message = callbacks.render(target, recipient_items)
                    refreshed = _targets(callbacks.destinations(), frozenset(callbacks.enabled_providers()) & PROVIDERS).get(key)
                    if refreshed != target:
                        self._defer_preparation(row, now)
                        continue
                except Exception:
                    self._defer_preparation(row, now)
                    continue
                if not self._reserve(row, target, {event['id'] for event in eligible}, now):
                    continue
                try:
                    result = callbacks.send(target, message)
                except Exception:
                    result = Outcome('review', 'email_uncertain' if target.provider == 'email' else 'response_uncertain')
                report[self._finish(row, result, now)] += 1
            self._settle(batch_id, now)
        if claimed:
            self._settle(claimed, now)
        operational = self._process_events(callbacks, targets, enabled, now, batch_limit)
        for outcome in report:
            report[outcome] += operational[outcome]
        with closing(self._connect()) as db:
            held = db.execute("""SELECT 1 FROM notification_dispatches d
                WHERE d.state IN ('review','rejected') AND (? OR EXISTS
                (SELECT 1 FROM notification_operational_events e WHERE e.batch_id=d.batch_id))
                LIMIT 1""", (include_media,)).fetchone()
            unfinished_claim = claimed and db.execute('SELECT 1 FROM notification_runs WHERE batch_id=? AND finished_at IS NULL', (claimed,)).fetchone()
        state = 'review' if held else 'sent' if report['accepted'] else 'empty' if claimed and not batches and not unfinished_claim else 'waiting'
        return {'state': state, **report}

    def resolve_review(self, batch_id, provider, destination_id, *, action, now=None, guard=None):
        """Owner-authorized caller must explain duplicate risk before retry."""
        if action not in ('discard', 'retry'):
            raise ValueError('Invalid review action')
        now = time.time() if now is None else now
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if guard is not None:
                guard(db)
            if provider in CHANNEL_TABLES and action == 'retry':
                table = CHANNEL_TABLES[provider]
                if not db.execute(f'''SELECT 1 FROM notification_dispatches d
                        JOIN {table} c ON c.id=d.destination_id AND c.generation=d.generation
                        WHERE d.provider=? AND d.batch_id=? AND c.id=? AND c.enabled=1''',
                        (provider, batch_id, destination_id)).fetchone():
                    return False
            changed = db.execute("UPDATE notification_dispatches SET state=?,error_code=NULL,next_attempt=? WHERE batch_id=? AND provider=? AND destination_id=? AND state IN ('review','rejected') AND destination_id!='legacy-held'",
                                 ('pending' if action == 'retry' else 'cancelled', now,
                                  batch_id, provider, destination_id)).rowcount
            if destination_id == 'legacy-held' and action == 'discard':
                changed = db.execute("UPDATE notification_dispatches SET state='cancelled',error_code=NULL WHERE batch_id=? AND provider='email' AND destination_id='legacy-held' AND state='review'", (batch_id,)).rowcount
        self._settle(batch_id, now)
        return bool(changed)

    def latest_sends(self):
        """Return only the latest actual attempt per provider, without recipient data."""
        sends = {}
        with closing(self._connect(read_only=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_dispatches'").fetchone():
                return sends
            # Migrated receipts may have only an acceptance time. A queued
            # delivery (including a quota hold) has no attempt time yet.
            for provider in PROVIDERS:
                row = db.execute('''SELECT state, COALESCE(accepted_at,last_attempt) AS stamp
                    FROM notification_dispatches
                    WHERE provider=? AND state != 'cancelled'
                      AND COALESCE(accepted_at,last_attempt) IS NOT NULL
                    ORDER BY stamp DESC, rowid DESC LIMIT 1''', (provider,)).fetchone()
                if row:
                    sends[provider] = dict(row)
        return sends

    def history(self, user_id, before=None, *, activity=False, review=False, now=None,
                categories=(), match_activity=None, match_delivery=None):
        """Merge owner tests and dispatches by creation time with stable ties."""
        with closing(self._connect(read_only=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            queries = []
            selected = {'review'} if review else set(categories)
            review = 'review' in selected
            include_deliveries = not selected or 'deliveries' in selected or review
            params = review_params(user_id, now) if review else {}
            actions = [condition for key, condition in ACTIVITY_CATEGORIES.items() if key in selected]
            if review:
                actions.append(DELETION_REVIEW)
            # Filter each source before applying its page limit. The matchers use
            # the same public labels as the rendered rows, including aliases.
            if match_delivery:
                db.create_function('matches_delivery', 6, match_delivery)
            if activity and (not selected or actions) and 'activity_log' in tables:
                queries.append("""SELECT unixepoch(occurred_at) AS stamp, 2 AS test, id AS seq,
                    NULL AS batch_id, NULL AS provider, NULL AS destination_id, NULL AS state,
                    NULL AS request_id, NULL AS last_attempt, NULL AS accepted_at, NULL AS event_kind,
                    actor_name,description,occurred_at,NULL AS error_code,actor_id,action,NULL AS channel_generation FROM activity_log""")
                conditions = []
                if actions:
                    conditions.append('(' + ' OR '.join(actions) + ')')
                if match_activity:
                    db.create_function('matches_activity', 4, match_activity)
                    conditions.append('matches_activity(action, actor_id, actor_name, description)')
                # Older single-category links used an activity id as the cursor.
                if before and not include_deliveries and str(before).isdecimal():
                    if len(str(before)) > 19 or not 0 < int(before) < 2**63:
                        raise ValueError('Invalid history cursor')
                    conditions.append('id < :previous_id')
                    params['previous_id'] = int(before)
                    before = None
                if conditions:
                    queries[-1] += ' WHERE ' + ' AND '.join(conditions)
            review_deliveries = review and 'deliveries' not in selected
            if include_deliveries and 'notification_dispatches' in tables:
                queries.append(f"""SELECT d.created_at AS stamp, 0 AS test, d.rowid AS seq,
                    d.batch_id, d.provider, d.destination_id, d.state, d.request_id,
                    d.last_attempt, d.accepted_at, e.kind AS event_kind,
                    NULL AS actor_name,NULL AS description,NULL AS occurred_at,d.error_code,
                    NULL AS actor_id,NULL AS action,
                    CASE WHEN d.provider IN ({CHANNEL_SQL}) THEN d.generation END AS channel_generation
                    FROM notification_dispatches d LEFT JOIN notification_operational_events e
                    ON e.batch_id=d.batch_id""")
                if review_deliveries:
                    queries[-1] += ' WHERE ' + DELIVERY_REVIEW
                if match_delivery:
                    queries[-1] += (' AND ' if review_deliveries else ' WHERE ') + (
                        'matches_delivery(d.provider, d.destination_id, e.kind, d.state, 0, d.error_code)')
            if include_deliveries and 'notification_test_attempts' in tables:
                queries.append(f"""SELECT reserved_at AS stamp, 1 AS test, rowid AS seq,
                    id AS batch_id, kind AS provider,
                    CASE WHEN kind IN ({CHANNEL_SQL}) THEN credential_scope ELSE user_id END AS destination_id, state, request_id,
                    reserved_at AS last_attempt, finished_at AS accepted_at, NULL AS event_kind,
                    NULL AS actor_name,NULL AS description,NULL AS occurred_at,NULL AS error_code,
                    NULL AS actor_id,NULL AS action,NULL AS channel_generation FROM notification_test_attempts WHERE """ + TEST_OWNER)
                if review_deliveries:
                    queries[-1] += ' AND ' + TEST_REVIEW
                if match_delivery:
                    params['expired'] = review_params(user_id, now)['expired']
                    queries[-1] += (f" AND matches_delivery(kind, CASE WHEN kind IN ({CHANNEL_SQL}) THEN credential_scope END, NULL, CASE WHEN {TEST_REVIEW}"
                                    " THEN 'review' ELSE state END, 1, NULL)")
                params['actor'] = user_id
            if not queries:
                return [], None
            boundary = ''
            if before:
                if len(before) > 60:
                    raise ValueError('Invalid history cursor')
                stamp, test, seq = before.split(':')
                if not math.isfinite(float(stamp)) or test not in (('0', '1', '2') if activity else ('0', '1')) or not 0 < int(seq) < 2**63:
                    raise ValueError('Invalid history cursor')
                params.update(stamp=float(stamp), test=int(test), seq=int(seq))
                boundary = ' WHERE stamp <= :stamp AND (stamp,test,seq) < (:stamp,:test,:seq)'
            size = 50 if activity else 25
            params['limit'] = size + 1
            # Each source has a fixed tie rank. Use its time index and rowid
            # to read at most one page before merging the three timelines.
            pages = [f'SELECT * FROM (SELECT * FROM ({source}){boundary} '
                     'ORDER BY stamp DESC,seq DESC LIMIT :limit)' for source in queries]
            query = 'SELECT * FROM (' + ' UNION ALL '.join(pages) + ')'
            rows = [dict(row) for row in db.execute(query + ' ORDER BY stamp DESC,test DESC,seq DESC LIMIT :limit', params)]
        cursor = None
        if len(rows) > size:
            rows.pop()
            last = rows[-1]
            cursor = f"{last['stamp']}:{last['test']}:{last['seq']}"
        for row in rows:
            if not isinstance(row['request_id'], str) or not REQUEST_ID.fullmatch(row['request_id']):
                row['request_id'] = None
        return rows, cursor

    def snapshot(self, *, batch_id=None, limit=100):
        """Read-only safe status; credentials/messages/raw provider errors excluded."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError('Invalid notification history limit')
        try:
            self.path.stat()
        except FileNotFoundError:
            return []
        with closing(self._connect(read_only=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_dispatches'").fetchone():
                return []
            rows = db.execute('''SELECT d.batch_id,d.provider,d.destination_id,d.state,d.last_attempt,d.accepted_at,
                d.next_attempt,d.attempts,d.error_code,d.request_id,e.kind AS event_kind
                FROM notification_dispatches d LEFT JOIN notification_operational_events e ON e.batch_id=d.batch_id
                WHERE (? IS NULL OR d.batch_id=?) ORDER BY d.created_at DESC,d.provider,d.destination_id LIMIT ?''', (batch_id, batch_id, limit)).fetchall()
        return [{**dict(row), 'state': row['state'] if row['state'] in STATES else 'review',
                 'event_kind': row['event_kind'] if row['event_kind'] in OPERATIONAL_EVENTS | KEEP_COLLECTION_EVENTS else 'MEDIA_DIGEST',
                 'error_code': row['error_code'] if row['error_code'] in SAFE_CODES else None,
                 'request_id': row['request_id'] if isinstance(row['request_id'], str) and REQUEST_ID.fullmatch(row['request_id']) else None}
                for row in rows]
