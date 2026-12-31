"""Worker integration for durable notifications without importing the Flask app.

Helpers read saved preferences and effective settings afresh. Delivery and
recovery are explicit worker operations; constructing this adapter sends
nothing and does not create or change any database tables.
"""
from collections.abc import Mapping
from contextlib import closing
import copy
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
from html import escape
import math
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

import background_jobs
import discord_webhook
import notifications
from notification_settings import CHANNELS
import pushover


CONNECTION_LABELS = {
    'plex': 'Plex', 'jellyfin': 'Jellyfin', 'maintainerr': 'Maintainerr', 'radarr': 'Radarr',
    'sonarr': 'Sonarr', 'seerr': 'Seerr', 'tautulli': 'Tautulli',
    'email': 'Email', 'pushover': 'Pushover',
}
JOB_LABELS = {row[0]: row[1] for row in (*background_jobs.JOBS, background_jobs.JELLYFIN_ACCESS)}
SELF_JOBS = frozenset(('email-digest', 'notification-delivery', 'notification-digest'))


@dataclass(frozen=True)
class Helpers:
    store: object
    settings: object
    collections: object
    # Include enabled recipients with an empty collection set for owner alerts.
    # Original saved address spelling is retained for the SMTP recipient.
    email_preferences: object
    email_enabled: object
    value: object
    reconcile: object
    resolve: object
    build_email: object
    # The app supplies its fresh SMTP-settings wrapper, not a stale pass snapshot.
    send_email: object
    send_push: object = None
    build_event_email: object = None
    filter_email_items: object = None
    email_generation: object = None
    email_watermark: object = None
    poster: object = None


@dataclass(frozen=True)
class Message:
    subject: str = field(repr=False)
    text: str = field(repr=False)
    html: str = field(default='', repr=False)
    url: str = field(default='', repr=False)
    items: tuple = field(default=(), repr=False)
    media: bool = False
    filtered_items: tuple = field(default=(), repr=False)


def collection_label(name):
    for suffix in (' Leaving Plex Soon', ' Leaving Jellyfin Soon'):
        if name.endswith(suffix):
            return name.removesuffix(suffix)
    return name


def _email_id(address):
    if (not isinstance(address, str) or not 1 <= len(address) <= 256
            or any(ord(char) < 32 or ord(char) == 127 for char in address)):
        raise ValueError('Invalid notification recipient')
    return address.strip().casefold()


def _link(value):
    if not value:
        return ''
    if (not isinstance(value, str) or len(value) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError('Keep URL is unavailable')
    try:
        parsed = urlsplit(value)
        valid = parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username and not parsed.password
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('Keep URL is unavailable')
    return value


def _observed_time(value, now):
    return (type(value) in (int, float) and math.isfinite(value)
            and 0 <= value <= now + 30)


def recorded_connections(path):
    """Read existing canonical probe observations without schema or HTTP work."""
    path = Path(path)
    try:
        path.stat()
    except FileNotFoundError:
        return {}
    with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=0.25)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='automatic_connection_checks'").fetchone():
            return {}
        return {row['service']: dict(row) for row in db.execute('SELECT * FROM automatic_connection_checks')
                if row['service'] in notifications.CONNECTIONS}


class Runtime:
    def __init__(self, helpers):
        self.helpers = helpers
        self._posters = {}
        self._artwork_deadline = None

    def enabled_providers(self):
        providers = {'email'} if self.helpers.email_enabled() else set()
        try:
            ready = self.helpers.settings().installation_view()['ready']
        except ValueError:
            # A malformed environment-managed push setting must not stop email.
            ready = False
        if ready:
            providers.add('pushover')
        providers.update(self.helpers.settings().enabled_channels())
        return providers

    def _emails(self, collections):
        preferences = self.helpers.email_preferences()
        if not isinstance(preferences, Mapping):
            raise ValueError('Notification recipient preferences are unavailable')
        grouped = {}
        for address, selected in sorted(preferences.items(), key=lambda item: (item[0].casefold(), item[0])):
            identity = _email_id(address)
            if not identity:
                raise ValueError('Invalid notification recipient')
            chosen = {cid for cid in selected if type(cid) is int and cid > 0 and cid in collections}
            if identity in grouped:
                grouped[identity][1].update(chosen)
            else:
                grouped[identity] = (address, chosen)
        return grouped

    def _email_target(self, identity, selected):
        metadata = self.helpers.settings().email_event_preferences(identity)
        generation = metadata['generation']
        automatic = False
        if self.helpers.email_generation is not None:
            token = self.helpers.email_generation(identity)
            if not isinstance(token, str) or len(token) > 1024:
                raise ValueError('Email routing generation is unavailable')
            automatic = bool(token) and not token.startswith('account:')
            if token:
                generation = hashlib.sha256((generation + '\0' + token).encode()).hexdigest()
        return notifications.Destination('email', identity, generation,
            frozenset(selected), notifications.MEDIA_EVENTS if automatic else metadata['events'],
            owner_verified=False if automatic else metadata['owner_verified'],
            after_queue_id=self.helpers.email_watermark(identity) if self.helpers.email_watermark else 0)

    def destinations(self):
        collections = frozenset(self.helpers.collections())
        email = [self._email_target(identity, selected)
                 for identity, (_, selected) in self._emails(collections).items()]
        try:
            push = self.helpers.settings().destinations(available_collections=collections)
        except ValueError:
            push = []
        return email + list(push) + self.helpers.settings().channel_destinations(collections)

    def _poster(self, item):
        image = discord_webhook.poster(item.get('poster_url'))
        media_id = str(item.get('poster_id') or '')
        if image or not self.helpers.poster or not media_id.isdecimal() or len(media_id) > 19:
            return image
        # Share lookups across channels in this worker pass. Stop starting new
        # requests if the optional artwork service is slow.
        if self._artwork_deadline is None:
            self._artwork_deadline = time.monotonic() + 4
        if media_id not in self._posters and time.monotonic() < self._artwork_deadline:
            try:
                self._posters[media_id] = discord_webhook.poster(self.helpers.poster(media_id))
            except Exception:
                self._posters[media_id] = ''
        return self._posters.get(media_id, '')

    def _url(self):
        return _link(self.helpers.value('KEEP_URL'))

    def _email_items(self, target, items):
        originals = tuple(copy.deepcopy(tuple(items)))
        if self.helpers.filter_email_items is None:
            return originals
        filtered = self.helpers.filter_email_items(target, list(copy.deepcopy(originals)))
        if not isinstance(filtered, (list, tuple)):
            raise ValueError('Email item scope is unavailable')
        # A scope filter may remove items, not add or alter private media data.
        remaining = list(originals)
        for item in filtered:
            try:
                remaining.remove(item)
            except ValueError:
                raise ValueError('Email item scope changed the media inventory') from None
        return tuple(filtered)

    def render(self, target, items):
        url = self._url()
        if target.provider == 'email':
            if not url:
                raise ValueError('Digest needs Keep URL')
            originals = tuple(copy.deepcopy(tuple(items)))
            filtered = self._email_items(target, originals)
            if not filtered:
                return Message('', '', url=url, items=originals, media=True)
            subject, html, text = self.helpers.build_email(list(filtered), url)
            return Message(subject, text, html, url, originals, True, tuple(copy.deepcopy(filtered)))
        if target.provider in CHANNELS:
            return CHANNELS[target.provider].digest(items, url, artwork=self._poster)
        return Message('Keep', pushover.digest_message(items), url=url if len(url) <= 512 else '')

    def render_event(self, target, event):
        kind = event['kind']
        if kind in notifications.EXPIRY_EVENTS:
            if kind not in target.events or event['collection_id'] not in target.collections:
                return None
            if target.provider == 'email':
                if self.helpers.filter_email_items is None or not self._email_items(target, [event]):
                    return None
            elif target.provider not in ('pushover', *CHANNELS) or not target.owner_verified:
                return None
            title = event['title'] + (f" ({event['year']})" if event['year'] else '')
            collection = collection_label(event['collection'])
            if kind == notifications.KEEP_EXPIRING:
                subject = 'Protection expiring soon'
                deadline = datetime.fromisoformat(event['expires_at']).strftime('%b %d, %Y at %H:%M UTC')
                text = f'Protection for {title} in {collection} expires on {deadline}. Open Kept to review it.'
            else:
                subject = 'Protection expired'
                text = f'Temporary protection for {title} in {collection} ended automatically.'
            if target.provider == 'pushover':
                subject = 'Keep: ' + subject
        elif kind in notifications.KEEP_EVENTS:
            if not notifications.Store.allows_keep(target, kind, event):
                raise ValueError('Keep notification preferences changed')
            actor, title, days = event['actor'], event['title'], event['days']
            collection = event['collection']
            if target.provider in CHANNELS:
                if not target.include_names:
                    actor = 'Someone'
                collection = collection_label(collection)
            duration = f"{days} {'day' if days == 1 else 'days'}"
            subject = 'Keep: ' + notifications.KEEP_LABELS[kind]
            text = {
                'KEEP_ADDED': f'{actor} kept {title} for {duration}.',
                'KEEP_EXTENDED': f'{actor} extended the Keep for {title} by {duration}.',
                'KEEP_REMOVED': f'{actor} removed {title} from Kept.',
                'KEEP_INDEFINITE': f'{actor} kept {title} indefinitely.',
            }[kind] + '\n' + collection
        elif kind == 'UPDATE_AVAILABLE':
            version = event.get('version')
            if not isinstance(version, str) or not notifications.STABLE_VERSION.fullmatch(version):
                raise ValueError('Invalid recorded release')
            subject, text = 'Keep update available', f'Keep {version} is available. Open About to review the release.'
        elif kind in ('CONNECTION_FAILED', 'CONNECTION_RESTORED'):
            label = CONNECTION_LABELS[event['entity']]
            restored = kind == 'CONNECTION_RESTORED'
            subject = f'Keep: {label} connection ' + ('restored' if restored else 'unavailable')
            text = f'{label} connection ' + ('is working again.' if restored else 'needs attention. Open Notifications or Connections to review its status.')
        elif kind in ('JOB_FAILED', 'JOB_RESTORED'):
            label = JOB_LABELS[event['entity']]
            restored = kind == 'JOB_RESTORED'
            subject = f'Keep: {label} ' + ('recovered' if restored else 'needs attention')
            text = f'{label} ' + ('completed successfully again.' if restored else 'needs attention. Open Jobs to review its status.')
        else:
            raise ValueError('Invalid recorded notification event')
        url = self._url()
        if kind == notifications.KEEP_EXPIRING and url:
            url = url.rstrip('/') + '/kept'
        if target.provider in CHANNELS:
            path = ''
            if kind in notifications.KEEP_EVENTS and kind != 'KEEP_REMOVED':
                path = '/kept'
            elif kind == 'UPDATE_AVAILABLE':
                path = '/settings/about'
            elif kind.startswith('CONNECTION_'):
                path = '/settings/notifications' if event['entity'] in ('email', 'pushover') else '/settings/connections'
            elif kind.startswith('JOB_'):
                path = '/settings/jobs'
                subject = 'Keep job recovered' if restored else 'Keep job failed'
                text = f'{label} · Open Jobs for details.'
            if url and path:
                url = url.rstrip('/') + path
            image = self._poster(event) if CHANNELS[target.provider].ARTWORK else ''
            return CHANNELS[target.provider].notice(subject, text.replace('\n', ' · '), url, image, kind=kind)
        if target.provider == 'email' and self.helpers.build_event_email is not None:
            subject, html, text = self.helpers.build_event_email(subject, text, url)
            return Message(subject, text, html, url)
        html = '<p>' + escape(text) + '</p>'
        if url:
            html += '<p><a href="' + escape(url, quote=True) + '">Open Keep</a></p>'
        return Message(subject, text, html, url if target.provider == 'email' or len(url) <= 512 else '')

    def _send_email(self, target, message):
        try:
            if 'email' not in self.enabled_providers():
                return notifications.Outcome('cancelled', 'preferences_changed')
            collections = frozenset(self.helpers.collections())
            saved = self._emails(collections).get(target.id)
            if not saved or self._email_target(target.id, saved[1]) != target:
                return notifications.Outcome('cancelled', 'preferences_changed')
            outgoing = message
            if message.media:
                filtered = self._email_items(target, message.items)
                if not filtered:
                    return notifications.Outcome('cancelled', 'preferences_changed')
                if filtered != message.filtered_items:
                    url = self._url()
                    if not url:
                        raise ValueError('Digest needs Keep URL')
                    subject, html, text = self.helpers.build_email(list(filtered), url)
                    outgoing = Message(subject, text, html, url)
                # Filtering may perform a live scope lookup. Recheck changes
                # made during it before entering the transport boundary.
                saved = self._emails(frozenset(self.helpers.collections())).get(target.id)
                if not saved or self._email_target(target.id, saved[1]) != target:
                    return notifications.Outcome('cancelled', 'preferences_changed')
            if 'email' not in self.enabled_providers():
                return notifications.Outcome('cancelled', 'preferences_changed')
        except (ValueError, PermissionError):
            return notifications.Outcome('cancelled', 'preferences_changed')
        except Exception:
            # Nothing has reached SMTP. A transient proof/database failure can
            # retry safely; it must not become an uncertain SMTP delivery.
            return notifications.Outcome('retry', 'connect_failed')
        self.helpers.send_email([saved[0]], outgoing.subject, outgoing.html, outgoing.text)
        return notifications.Outcome('accepted')

    def send(self, target, message):
        if target.provider == 'email':
            return self._send_email(target, message)
        if target.provider not in self.enabled_providers():
            return notifications.Outcome('cancelled', 'preferences_changed')
        collections = frozenset(self.helpers.collections())
        if target.provider in CHANNELS:
            endpoint = self.helpers.settings().channel_endpoint(target, collections)
            if endpoint is None:
                return notifications.Outcome('cancelled', 'preferences_changed')
            return CHANNELS[target.provider].send(endpoint, message)
        credentials = self.helpers.settings().sending_credentials(target, available_collections=collections)
        if credentials is None:
            return notifications.Outcome('cancelled', 'preferences_changed')
        sender = self.helpers.send_push or pushover.send
        result = sender(credentials.app_token, credentials.user_key, message.text,
            title=message.subject, device=credentials.device, url=message.url)
        return notifications.Outcome(result.state, result.code, result.request_id, result.retry_at)

    def callbacks(self):
        return notifications.Callbacks(self.enabled_providers, self.destinations,
            self.helpers.resolve, self.render, self.send, self.render_event)

    def recover_after_lock(self, *, now=None):
        """Once after the existing worker lock, never during a web request."""
        now = time.time() if now is None else now
        try:
            self.helpers.settings().synchronize(now=now)
        except ValueError:
            pass
        store = self.helpers.store()
        migrated = store.migrate_legacy(self.destinations(), now=now)
        interrupted = store.recover_interrupted()
        return {'migrated': migrated, 'interrupted': interrupted}

    def process_digest(self, *, now=None, quiet_seconds=600):
        """Keep the app's string results and propagate reconciliation failures."""
        now = time.time() if now is None else now
        store, callbacks = self.helpers.store(), self.callbacks()
        if self.enabled_providers():
            try:
                self.helpers.reconcile()
            except Exception:
                # Operational delivery is independent of private upstream media
                # availability. Never claim or settle unreconciled media here.
                try:
                    store.process(callbacks, now=now, quiet_seconds=quiet_seconds, include_media=False)
                except Exception:
                    # Preserve the original reconciliation error for native job
                    # reporting. Durable operational work remains for next pass.
                    pass
                raise
        return store.process(callbacks, now=now, quiet_seconds=quiet_seconds)['state']

    def process_operational(self, *, now=None):
        return self.helpers.store().process(self.callbacks(), now=now, include_media=False)['state']

    def observe_recorded(self, *, connections, jobs, releases, current_connection_scopes,
                         current_job_scopes, now=None, excluded_job_ids=SELF_JOBS):
        """Record fixed, sanitized transitions from worker observations only.

        Scope maps contain only currently configured services/jobs. Connection
        scopes are effective credential fingerprints; Seerr job scopes are its
        active namespace. General job scopes use None, matching native records.
        No connection probe, release lookup or private service request is made.
        """
        now = time.time() if now is None else now
        store, count = self.helpers.store(), 0
        job_scopes = {job_id: scope for job_id, scope in current_job_scopes.items()
                      if job_id in background_jobs.JOB_IDS
                      and (scope is None or isinstance(scope, str) and len(scope) <= 128)}
        store.synchronize_job_scopes(job_scopes, allowed_job_ids=background_jobs.JOB_IDS, now=now)
        for service, scope in current_connection_scopes.items():
            row = connections.get(service)
            if (service not in notifications.CONNECTIONS or not isinstance(scope, str)
                    or not 1 <= len(scope) <= 128 or not isinstance(row, Mapping)
                    or row.get('fingerprint') != scope or not _observed_time(row.get('checked'), now)
                    or type(row.get('failures')) is not int or row['failures'] < 0):
                continue
            # Connections displays one failure as Retrying. Leave any prior
            # failed episode in place until a definite successful check, and
            # alert only after the same repeated-failure threshold as the UI.
            if row['failures'] == 1:
                continue
            count += bool(store.observe_connection(service, 'failed' if row['failures'] else 'healthy', scope=scope, now=now))
        for job_id, scope in job_scopes.items():
            row = jobs.get(job_id)
            if (job_id not in background_jobs.JOB_IDS or job_id in excluded_job_ids
                    or job_id.startswith('probe-') or job_id == 'connection-monitor'
                    or not isinstance(row, Mapping) or (row.get('scope') or None) != (scope or None)
                    or scope is not None and (not isinstance(scope, str) or len(scope) > 128)
                    or not isinstance(row.get('run_token'), str) or not 1 <= len(row['run_token']) <= 128
                    or any(ord(char) < 33 or ord(char) == 127 for char in row['run_token'])
                    or not _observed_time(row.get('finished'), now)
                    or row.get('status') not in ('success', 'failed', 'review')):
                continue
            count += bool(store.observe_job(job_id, 'healthy' if row['status'] == 'success' else 'failed',
                run_token=row['run_token'], finished_at=row['finished'],
                scope=scope or '', allowed_job_ids=background_jobs.JOB_IDS, now=now))
        if (isinstance(releases, Mapping) and releases.get('status') == 'success'
                and releases.get('stale') is False and releases.get('comparison') == 'update_available'
                and releases.get('update_available') is True
                and isinstance(releases.get('latest_version'), str)
                and notifications.STABLE_VERSION.fullmatch(releases['latest_version'])):
            count += bool(store.observe_update(releases['latest_version'], now=now))
        return count
