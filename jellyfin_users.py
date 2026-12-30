"""Keep's read-only view of one Jellyfin server, separate from owner choices."""
import hashlib
import json
import time

from service_discovery import JellyfinClient, JellyfinVerificationError, jellyfin_folders

REFRESH = 600
MAX_AGE = 900
RETRY = 60


def init_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jellyfin_directory (
        server TEXT PRIMARY KEY, attempted REAL NOT NULL DEFAULT 0,
        verified REAL NOT NULL DEFAULT 0, users TEXT NOT NULL DEFAULT '{}',
        libraries TEXT NOT NULL DEFAULT '{}', follow INTEGER NOT NULL DEFAULT 1,
        indefinite INTEGER NOT NULL DEFAULT 0)""")


def read(db, server):
    row = db.execute('SELECT * FROM jellyfin_directory WHERE server=?', (server,)).fetchone()
    if not row:
        return dict(server=server, verified=0, attempted=0, fresh=False, users={}, libraries={},
                    follow=True, indefinite=False)
    data = dict(row)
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
            for uid, user in users.items():
                # A rename is the only profile edit discovery may make to existing users.
                db.execute("""INSERT INTO user_profiles
                    (plex_id,plex_username,auth_type,local_sections,can_keep_indefinitely)
                    VALUES (?,?,'jellyfin',?,?)
                    ON CONFLICT(plex_id) DO UPDATE SET plex_username=excluded.plex_username
                    WHERE user_profiles.auth_type='jellyfin'
                      AND user_profiles.plex_username<>excluded.plex_username""",
                           (uid, user['name'], None if current['follow'] else '[]', current['indefinite']))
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
        fields.extend([bool(directory['follow']), bool(directory['indefinite'])])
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
