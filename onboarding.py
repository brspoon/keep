"""Local operator bootstrap and short-lived, server-side sign-in flow storage.

Run `python -m onboarding bootstrap` in the application's runtime environment.
No Flask import is needed and no Plex credentials are printed.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
import helper_retirement

TTL = 600


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Onboarding:
    def __init__(self,path,legacy_owner='',*,initialize=True):
        self.path=path
        if initialize:
            self._initialize_schema(legacy_owner)

    def _initialize_schema(self,legacy_owner):
        helper_retirement.check_retired_helper_state(root=helper_retirement.FIXED_ROOT)
        if legacy_owner and not re.fullmatch(r'[1-9][0-9]*', legacy_owner):
            raise ValueError('PLEX_OWNER_ID must be a positive numeric Plex account ID')
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS installation (id INTEGER PRIMARY KEY CHECK(id=1), owner TEXT NOT NULL, complete INTEGER NOT NULL DEFAULT 0)')
            db.execute('CREATE TABLE IF NOT EXISTS installation_metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO installation_metadata VALUES ('plex_client_id', ?)", (secrets.token_urlsafe(24),))
            db.execute('CREATE TABLE IF NOT EXISTS bootstrap (id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS plex_flows (digest TEXT PRIMARY KEY, binding TEXT NOT NULL, purpose TEXT NOT NULL, payload TEXT NOT NULL, expires REAL NOT NULL)')
            row = db.execute('SELECT owner FROM installation WHERE id=1').fetchone()
            if legacy_owner:
                if row and row[0] != legacy_owner:
                    raise ValueError('PLEX_OWNER_ID conflicts with persisted ownership; refusing reassignment')
                db.execute('INSERT OR IGNORE INTO installation VALUES (1, ?, 1)', (legacy_owner,))
                db.execute('DELETE FROM bootstrap')

    @contextmanager
    def db(self,write=True,*,authority=False):
        if write and authority:
            helper_retirement.check_retired_helper_state(root=helper_retirement.FIXED_ROOT)
        uri=Path(self.path).absolute().as_uri()+'?mode=ro'
        db=sqlite3.connect(self.path,timeout=10) if write else sqlite3.connect(uri,uri=True,timeout=10)
        try:
            with db:
                if write:
                    db.execute('PRAGMA secure_delete=ON')
                    db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    def owner(self):
        with self.db(write=False) as db:
            row = db.execute('SELECT owner FROM installation WHERE id=1').fetchone()
            return row[0] if row else ''

    def client_id(self):
        with self.db(write=False) as db:
            return db.execute("SELECT value FROM installation_metadata WHERE name='plex_client_id'").fetchone()[0]

    def pending(self):
        with self.db(write=False) as db:
            row = db.execute('SELECT complete FROM installation WHERE id=1').fetchone()
            return not row or not row[0]

    def issue(self):
        code = secrets.token_urlsafe(32)
        with self.db(authority=True) as db:
            if db.execute('SELECT 1 FROM installation').fetchone():
                raise ValueError('Ownership is already established; bootstrap is disabled')
            # Old data without an explicit owner must be recovered deliberately.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='user_profiles'").fetchone():
                if db.execute('SELECT 1 FROM user_profiles LIMIT 1').fetchone():
                    raise ValueError('Existing profiles require PLEX_OWNER_ID; bootstrap is disabled')
            db.execute('INSERT OR REPLACE INTO bootstrap VALUES (1, ?, ?)', (digest(code), time.time() + TTL))
        return code

    def valid_code(self, code):
        return self.valid_digest(digest(code))

    def valid_digest(self, code_digest):
        with self.db(write=False) as db:
            return bool(db.execute('SELECT 1 FROM bootstrap WHERE digest=? AND expires>? '
                                   'AND NOT EXISTS (SELECT 1 FROM installation)',
                                   (code_digest, time.time())).fetchone())

    def claim(self, code_digest, verified_owner):
        if not re.fullmatch(r'[1-9][0-9]*', verified_owner):
            raise ValueError('Invalid verified Plex identity')
        with self.db(authority=True) as db:
            self._consume_setup_code(db, code_digest)
            db.execute('INSERT INTO installation VALUES (1, ?, 0)', (verified_owner,))

    @staticmethod
    def _consume_setup_code(db, code_digest):
        if db.execute('SELECT 1 FROM installation').fetchone():
            raise ValueError('Ownership is already established')
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='user_profiles'").fetchone():
            if db.execute('SELECT 1 FROM user_profiles LIMIT 1').fetchone():
                raise ValueError('Existing profiles require owner recovery')
        changed = db.execute('DELETE FROM bootstrap WHERE digest=? AND expires>?', (code_digest, time.time())).rowcount
        if changed != 1:
            raise ValueError('Bootstrap code expired or already used')

    def jellyfin_connection(self):
        with self.db(write=False) as db:
            row = db.execute("""SELECT value FROM installation_metadata
                WHERE name='jellyfin_connection'""").fetchone()
            return json.loads(row[0]) if row else None

    def renew_jellyfin(self, data, admin):
        """Allow the same owner to replace a revoked device credential on sign-in."""
        owner = 'jellyfin:' + admin['id']
        with self.db(authority=True) as db:
            row = db.execute("""SELECT m.value FROM installation_metadata m
                JOIN installation i ON i.id=1 AND i.complete=1
                JOIN user_profiles u ON u.plex_id=i.owner
                WHERE m.name='jellyfin_connection' AND i.owner=? AND u.status='active'
                  AND u.auth_type='jellyfin'""", (owner,)).fetchone()
            if not row:
                return None
            saved = json.loads(row[0])
            if (saved['server']['id'] != data['server']['id'] or saved['url'] != data['url']
                    or saved['admin']['id'] != admin['id']):
                return None
            updated = dict(saved, device=data['device'], admin=admin, server=data['server'])
            db.execute("UPDATE installation_metadata SET value=? WHERE name='jellyfin_connection'",
                       (json.dumps(updated),))
            db.execute('UPDATE user_profiles SET plex_username=? WHERE plex_id=?', (admin['name'], owner))
            return saved

    def finish_pairing(self, db, provider, data):
        """Guard the settings write inside the same transaction as ownership."""
        helper_retirement.check_retired_helper_state(root=helper_retirement.FIXED_ROOT)
        if provider == 'plex':
            changed = db.execute('UPDATE installation SET complete=1 WHERE id=1 AND owner=? AND complete=0',
                                 (data['owner'],)).rowcount
            if changed != 1:
                raise ValueError('Plex setup is no longer pending')
            return
        if provider != 'jellyfin':
            raise ValueError('Unknown provider')
        self._consume_setup_code(db, data['bootstrap'])
        admin = data['admin']
        owner = 'jellyfin:' + admin['id']
        connection = {key: data[key] for key in ('server', 'url', 'device', 'admin')}
        db.execute('INSERT INTO installation_metadata VALUES (?, ?)',
                   ('jellyfin_connection', json.dumps(connection)))
        db.execute("""INSERT INTO user_profiles (plex_id, plex_username, auth_type)
                      VALUES (?, ?, 'jellyfin')""", (owner, admin['name']))
        db.execute('INSERT INTO installation VALUES (1, ?, 1)', (owner,))

    def put_flow(self, binding, purpose, payload):
        key = secrets.token_urlsafe(32)
        with self.db() as db:
            # An abandoned pairing owns a temporary remote session. Invalidate
            # it immediately but let the worker log it out off the request path.
            db.execute("UPDATE plex_flows SET expires=min(expires, ?) WHERE binding=? AND purpose='pair-jellyfin'",
                       (time.time(), digest(binding)))
            db.execute("DELETE FROM plex_flows WHERE binding=? AND purpose!='pair-jellyfin'", (digest(binding),))
            db.execute('INSERT INTO plex_flows VALUES (?, ?, ?, ?, ?)',
                       (digest(key), digest(binding), purpose, json.dumps(payload), time.time() + TTL))
        return key

    def take_flow(self, key, binding, *, consume=True):
        with self.db() as db:
            row = db.execute('SELECT purpose, payload FROM plex_flows WHERE digest=? AND binding=? AND expires>?',
                             (digest(key), digest(binding), time.time())).fetchone()
            if row and consume:
                db.execute('DELETE FROM plex_flows WHERE digest=?', (digest(key),))
            return (row[0], json.loads(row[1])) if row else None

    def expired_jellyfin_pairing(self):
        """Claim at most one abandoned device per worker pass. Release the DB before logout."""
        now = time.time()
        with self.db(write=False) as db:
            row = db.execute("""SELECT digest FROM plex_flows WHERE purpose='pair-jellyfin'
                                AND expires<=? ORDER BY expires LIMIT 1""", (now,)).fetchone()
        if not row:
            return None
        with self.db() as db:
            expired = db.execute("SELECT payload FROM plex_flows WHERE digest=? AND expires<=?", (row[0], now)).fetchone()
            if expired:
                db.execute('DELETE FROM plex_flows WHERE digest=?', row)
                return json.loads(expired[0])

    def cleanup(self):
        # Most requests have nothing to purge. Avoid queuing behind writers
        # just to visit a page or fetch an image.
        now = time.time()
        # Bound local retention even if the background worker is stopped.
        stale = "expires<=? AND (purpose!='pair-jellyfin' OR expires<=?)"
        cutoff = (now, now - TTL)
        with self.db(write=False) as db:
            if not db.execute(f"""SELECT 1 FROM plex_flows WHERE {stale}
                                 UNION ALL SELECT 1 FROM bootstrap WHERE expires<=?
                                 LIMIT 1""", (*cutoff, now)).fetchone():
                return
        with self.db() as db:
            db.execute(f"DELETE FROM plex_flows WHERE {stale}", cutoff)
            db.execute('DELETE FROM bootstrap WHERE expires<=?', (now,))

    def finish(self):
        with self.db(authority=True) as db:
            db.execute('UPDATE installation SET complete=1 WHERE id=1')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['bootstrap'])
    parser.parse_args()
    os.umask(0o077)
    path = os.environ.get('KEEP_DB_PATH', '/app/data/keep.sqlite3')
    try:
        helper_retirement.check_retired_helper_state(root=helper_retirement.FIXED_ROOT)
        os.makedirs(os.path.dirname(os.path.abspath(path)),exist_ok=True)
        print(Onboarding(path,os.environ.get('PLEX_OWNER_ID','')).issue())
    except helper_retirement.HelperRetirementError:
        parser.exit(1,'The retired maintenance helper has unresolved state. Stop it and finish or recover its operation before continuing.\n')
    except ValueError as error:
        parser.exit(1, str(error) + '\n')
