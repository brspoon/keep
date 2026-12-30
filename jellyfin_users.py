"""Keep's read-only view of one Jellyfin server, separate from owner choices."""
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone

import plex_user_defaults
from service_discovery import JellyfinClient, JellyfinVerificationError, jellyfin_folders

REFRESH = 600
MAX_AGE = 900
RETRY = 60


def init_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jellyfin_directory (
        server TEXT PRIMARY KEY, attempted REAL NOT NULL DEFAULT 0,
        verified REAL NOT NULL DEFAULT 0, users TEXT NOT NULL DEFAULT '{}',
        libraries TEXT NOT NULL DEFAULT '{}')""")


def read(db, server):
    # Earlier development databases may still have unused follow/indefinite columns.
    row = db.execute('''SELECT server, attempted, verified, users, libraries
                        FROM jellyfin_directory WHERE server=?''', (server,)).fetchone()
    if not row:
        return dict(server=server, verified=0, attempted=0, fresh=False, users={}, libraries={},
                    defaults=plex_user_defaults.settings(db))
    data = dict(row, defaults=plex_user_defaults.settings(db))
    data['fresh'] = (data['attempted'] == data['verified'] and 0 <= time.time() - data['verified'] < MAX_AGE)
    for key in ('libraries', 'users'):
        data[key] = json.loads(data[key])
    return data


def connection_current(db, connection):
    row = db.execute("""SELECT m.value FROM installation_metadata m
        JOIN installation i ON i.id=1 AND i.complete=1
        JOIN user_profiles p ON p.plex_id=i.owner
        WHERE m.name='jellyfin_connection' AND i.owner=? AND p.auth_type='jellyfin'
            AND p.status='active'""", ('jellyfin:' + connection['admin']['id'],)).fetchone()
    return bool(row and json.loads(row[0]) == connection)


def pause(db, connection, started):
    """A failed owner check supersedes previously verified access, never a newer sync."""
    with db:
        db.execute('BEGIN IMMEDIATE')
        if connection_current(db, connection):
            db.execute("""UPDATE jellyfin_directory SET attempted=?, verified=0
                          WHERE server=? AND attempted<=?""", (started, connection['server']['id'], started))


def sync(db, connection, version, *, scheduled=False, verified=None):
    """Verify before reads. No network calls inside the write transaction."""
    server = connection['server']['id']
    owner = 'jellyfin:' + connection['admin']['id']
    previous = read(db, server)
    started = time.time()
    if scheduled and 0 <= started - previous['attempted'] < (REFRESH if previous['fresh'] else RETRY):
        return previous
    client = JellyfinClient(connection['url'], version, connection['device'])
    try:
        if not verified and client.identify()['id'] != server:
            raise JellyfinVerificationError('Jellyfin server changed.')
        admin = verified or client.admin(server, connection['admin']['id'], connection['admin']['token'])
        users = client.users(server, admin)
    except JellyfinVerificationError:
        users = None

    with db:
        db.execute('BEGIN IMMEDIATE')
        if not connection_current(db, connection):
            raise JellyfinVerificationError('Jellyfin changed during sync. Try again.')
        current = read(db, server)
        if current['attempted'] != previous['attempted']:
            raise JellyfinVerificationError('Another sync finished. Refresh the page.')
        db.execute('INSERT OR IGNORE INTO jellyfin_directory(server) VALUES (?)', (server,))
        db.execute("""UPDATE jellyfin_directory SET attempted=?, verified=0 WHERE server=?""", (started, server))
        if users is not None:
            watermark = plex_user_defaults.queue_watermark(db)
            new_members = []
            for uid, user in users.items():
                # NULL local_sections follows verified shares, regardless of the
                # email and management defaults. Elevated permissions start off.
                created = db.execute("""INSERT INTO user_profiles
                    (plex_id, plex_username, auth_type, local_sections, email_watermark)
                    VALUES (?, ?, 'jellyfin', NULL, ?) ON CONFLICT(plex_id) DO NOTHING""",
                    (uid, user['name'], watermark)).rowcount
                if created:
                    if uid != owner and user['state'] == 'active':
                        new_members.append(uid)
                else:
                    db.execute("""UPDATE user_profiles SET plex_username=? WHERE plex_id=?
                                  AND auth_type='jellyfin' AND plex_username<>?""",
                               (user['name'], uid, user['name']))
            if new_members:
                plex_user_defaults.enroll_new_jellyfin_users(db, new_members, owner)
            for uid, before in current['users'].items():
                if uid != owner and before['state'] == 'active' and users.get(uid, {}).get('state') != 'active':
                    db.execute("""UPDATE user_profiles SET session_version=session_version+1
                        WHERE plex_id=? AND auth_type='jellyfin'""", (uid,))
            db.execute("""UPDATE jellyfin_directory SET verified=?, users=?, libraries=?
                          WHERE server=?""", (started, json.dumps(users), json.dumps(admin['libraries']), server))
    return read(db, server)


def view(profile, directory, owner):
    """Resolve grants on every request. Never union manual choices with server access."""
    uid = profile['plex_id']
    local = profile['auth_type'] == 'local'
    user = directory['users'].get(uid, {})
    state = 'active' if local else user.get('state', 'missing')
    libraries = directory['libraries']
    allowed = set(libraries) if local else jellyfin_folders(user, libraries)
    if not directory['fresh']:
        state = 'unverified'
    if state != 'active':
        allowed.clear()
    follow = not local and profile['local_sections'] is None
    selected = set()
    if not follow:
        try:
            ids = json.loads(profile['local_sections'] or '[]')
            if isinstance(ids, list) and all(isinstance(k, str) for k in ids):
                selected = allowed.intersection(ids)
        except ValueError:
            pass
    active = profile['status'] == 'active' and state == 'active'
    effective = (allowed if follow else selected) if active else set()
    return dict(uid=uid, local=local, owner=uid == owner, state=state, status=profile['status'],
                name=profile['display_name'] or profile['full_name'] or profile['plex_username'] or profile['email'],
                display=profile['display_name'], full_name=profile['full_name'],
                follow=follow, allowed=[k for k in libraries if k in allowed],
                selected=selected, effective=[k for k in libraries if k in effective],
                active=active, indefinite=bool(profile['can_keep_indefinitely']),
                remove=bool(profile['can_remove_any']), version=profile['session_version'])


def revision(directory, account=None):
    # Ignore unchanged periodic refreshes, detect changed policy or a concurrent editor.
    fields = [directory['server'], directory['libraries']]
    if account:
        fields.extend([account['uid'], account['version'], account['allowed'], account['state'],
                       account['status'], account['follow'], sorted(account['selected']),
                       account['indefinite'], account['remove'], account['display'], account['full_name']])
    else:
        fields.append(directory['defaults'])
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def save(db, directory, account, form):
    """Called only in the owner's transaction after a fresh directory read."""
    selected = set(form.getlist('library_key'))
    follow = not account['local'] and form.get('follow') == '1'
    if (account['owner'] or account['state'] != 'active' or not directory['fresh']
            or form.getlist('follow') not in ([], ['1'])
            or not selected.issubset(account['allowed'])
            or (account['local'] and not selected)):
        raise ValueError('Select only libraries available to this account.')
    db.execute("""UPDATE user_profiles SET local_sections=?, can_keep_indefinitely=?,
                  can_remove_any=? WHERE plex_id=?""",
               (None if follow else json.dumps(sorted(selected)), form.get('can_keep_indefinitely') == '1',
                form.get('can_remove_any') == '1', account['uid']))


def holder_access(db, connection, uid, library):
    """Require both current server access and any narrower Keep grant."""
    if not connection_current(db, connection):
        return False
    directory = read(db, connection['server']['id'])
    profile = db.execute("SELECT * FROM user_profiles WHERE plex_id=? AND auth_type='jellyfin'", (uid,)).fetchone()
    owner = 'jellyfin:' + connection['admin']['id']
    return bool(profile and library in view(profile, directory, owner)['effective'])


def _play_time(value):
    if not isinstance(value, str):
        raise JellyfinVerificationError('Unknown playback time.')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise JellyfinVerificationError('Missing playback time zone.')
    return stamp.astimezone(timezone.utc)


def holder_playback(connection, version, uid, library, key, show, cutoff, now, deadline):
    """A watched flag alone can be a manual mark. Require matching native activity."""
    admin, server = connection['admin'], connection['server']['id']
    client = JellyfinClient(connection['url'], version, connection['device'])
    user = uid.removeprefix('jellyfin:')
    result = client.watched_item(server, admin['token'], user, key, library, show)
    if not result or time.monotonic() >= deadline:
        return None, {}
    title, item, data = result
    if (not isinstance(data, dict) or data.get('Played') is not True
            or type(data.get('PlayCount')) is not int or data['PlayCount'] < 1
            or type(data.get('PlaybackPositionTicks')) is not int or data['PlaybackPositionTicks'] != 0):
        return None, {}
    watched = _play_time(data.get('LastPlayedDate'))
    if not cutoff < watched <= now:
        return None, {}
    starts, stops = [], []
    for kind, date in client.playback_events(admin['token'], user, item, cutoff, now):
        stamp = _play_time(date)
        if cutoff < stamp <= now:
            (starts if kind == 'VideoPlayback' else stops).append(stamp)
    # Jellyfin can record the play date at start or update it on completion.
    # Require both endpoints after opt-in, with no newer unfinished playback.
    if not starts or not stops or max(stops) <= max(starts):
        return None, {}
    if min(abs(max(starts) - watched), abs(max(stops) - watched)) > timedelta(seconds=5):
        return None, {}
    return {'title': title}, {'jellyfin': watched}
