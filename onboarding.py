"""Local operator bootstrap and short-lived, server-side sign-in flow storage.

Run `python -m onboarding bootstrap` in the application's runtime environment.
No application startup is needed and no Plex credentials are printed.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
import helper_retirement
from deployment_transport import validate_origin

TTL = 600
JELLYFIN_RECOVERY = 'jellyfin-recovery'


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

    @staticmethod
    def _keep_address(db, base):
        row = db.execute("SELECT value FROM installation_metadata WHERE name='keep_address'").fetchone()
        record = json.loads(row[0]) if row else {}
        url = base
        managed = record.get('base') == base and bool(record.get('url'))
        if managed:
            url = record['url']
            validate_origin(url, 'https' if url.startswith('https://') else 'lan-http')
        return dict(base=base, url=url, managed=managed, revision=record.get('revision', ''))

    def keep_address(self, base):
        with self.db(write=False) as db:
            return self._keep_address(db, base)

    @staticmethod
    def _save_address(db, change):
        if not change:
            return
        current = Onboarding._keep_address(db, change['base'])
        owner = db.execute('SELECT owner FROM installation WHERE id=1').fetchone()
        if (current['revision'] != change['revision'] or change['expires'] <= time.time()
                or (owner[0] if owner else '') != change['owner']):
            raise ValueError('Address change expired. Start again at the current Keep address.')
        url = change['target']
        validate_origin(url, 'https' if url.startswith('https://') else 'lan-http')
        record = dict(url=url, base=change['base'], revision=secrets.token_urlsafe(16))
        db.execute("INSERT OR REPLACE INTO installation_metadata VALUES ('keep_address', ?)",
                   (json.dumps(record),))

    def change_address(self, change):
        if not change['owner']:
            raise ValueError('Owner sign-in required.')
        with self.db(authority=True) as db:
            self._save_address(db, change)

    def reset_address(self):
        with self.db(authority=True) as db:
            # Rotate the revision so outstanding flows cannot undo recovery.
            db.execute("INSERT OR REPLACE INTO installation_metadata VALUES ('keep_address', ?)",
                       (json.dumps(dict(revision=secrets.token_urlsafe(16))),))

    def claim(self, code_digest, verified_owner, change=None):
        if not re.fullmatch(r'[1-9][0-9]*', verified_owner):
            raise ValueError('Invalid verified Plex identity')
        with self.db(authority=True) as db:
            self._consume_setup_code(db, code_digest)
            self._save_address(db, change)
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

    @staticmethod
    def active_jellyfin(db):
        row = db.execute("""SELECT m.value, i.owner FROM installation_metadata m
                JOIN installation i ON i.id=1 AND i.complete=1
                JOIN user_profiles u ON u.plex_id=i.owner
                WHERE m.name='jellyfin_connection' AND u.status='active'
                  AND u.auth_type='jellyfin'""").fetchone()
        if row:
            saved = json.loads(row[0])
            if row[1] == 'jellyfin:' + saved['admin']['id']:
                return saved
        return None

    def issue_jellyfin_recovery(self):
        """Issue a host code independently of any verified notification method."""
        if not self.owner().startswith('jellyfin:'):
            raise ValueError('An active Jellyfin installation is required.')
        with self.db(write=False) as db:
            saved = self.active_jellyfin(db)
        if not saved:
            raise ValueError('An active Jellyfin installation is required.')
        # One outstanding code. A new issue replaces the previous code. No change
        # to ownership, credentials or bootstrap eligibility.
        return self.put_flow(JELLYFIN_RECOVERY, JELLYFIN_RECOVERY, digest(json.dumps(saved, sort_keys=True)))

    def take_jellyfin_recovery(self, code):
        flow = self.take_flow(code, JELLYFIN_RECOVERY)
        if flow and flow[0] == JELLYFIN_RECOVERY:
            with self.db(write=False) as db:
                saved = self.active_jellyfin(db)
            if saved and flow[1] == digest(json.dumps(saved, sort_keys=True)):
                return saved
        return None

    def renew_jellyfin(self, data, admin, *, guard=None):
        """Rotate the original owner's device, changing address only after verified reconnect."""
        owner = 'jellyfin:' + admin['id']
        with self.db(authority=True) as db:
            saved = self.active_jellyfin(db)
            if not saved:
                return None
            if (saved['server']['id'] != data['server']['id'] or saved['admin']['id'] != admin['id']
                    or (guard is None and saved['url'] != data['url'])):
                return None
            if guard is not None:
                guard(saved)
            updated = dict(saved, url=data['url'], device=data['device'], admin=admin, server=data['server'])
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
        self._save_address(db, data.get('change'))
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
        with self.db(write=consume) as db:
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


RECOVERY_CONFIG = 'jellyfin_recovery_method'


class RecoveryError(ValueError):
    """Safe text for the owner or signed-out browser."""


def _revision(value):
    return digest(json.dumps(value, sort_keys=True))


class NotificationEmailVerification:
    """One short-lived notification address challenge per signed-in browser."""
    purpose = 'verify-notification-email'

    def __init__(self, secret, browser, user_id, version, server, previous, generation):
        self.key = secret.encode()
        self.account = digest(self.purpose + ':' + user_id)
        self.binding = digest(json.dumps([self.account, browser, version, server, previous, generation]))
        self.generation = generation

    def _proof(self, address, nonce, code):
        message = json.dumps([self.binding, address, nonce, code]).encode()
        return hmac.digest(self.key, message, 'sha256').hex()

    def _row(self, db):
        return db.execute('SELECT digest,payload FROM plex_flows WHERE binding=? AND purpose=? AND expires>?',
                          (self.binding, self.purpose, time.time())).fetchone()

    def pending(self, db):
        row = self._row(db)
        return json.loads(row[1])['address'] if row else ''

    def cancel(self, db):
        db.execute('DELETE FROM plex_flows WHERE binding=? AND purpose=?', (self.binding, self.purpose))

    def reserve(self, db, address):
        # Throttle across sessions and recipients. Never hold the writer lock during SMTP.
        now = time.time()
        purpose = self.purpose + '-cooldown'
        target = hmac.digest(self.key, (purpose + address).encode(), 'sha256').hex()
        if db.execute('SELECT 1 FROM plex_flows WHERE purpose=? AND binding IN (?,?) AND expires>?',
                      (purpose, self.account, target, now)).fetchone():
            raise ValueError('Wait a minute before requesting another code.')
        nonce = secrets.token_hex(16)
        for key in (self.account, target):
            db.execute('INSERT OR REPLACE INTO plex_flows VALUES (?,?,?,?,?)',
                       (digest(purpose + key), key, purpose, nonce, now + 60))
        return nonce

    def issue(self, db, address, nonce, code):
        row = db.execute('SELECT payload FROM plex_flows WHERE binding=? AND purpose=? AND expires>?',
                         (self.account, self.purpose + '-cooldown', time.time())).fetchone()
        if not row or row[0] != nonce:
            raise ValueError('This request is out of date. Request a new code.')
        self.cancel(db)
        data = dict(address=address, nonce=nonce, attempts=0)
        db.execute('INSERT INTO plex_flows VALUES (?,?,?,?,?)', (self._proof(address, nonce, code),
                   self.binding, self.purpose, json.dumps(data), time.time() + TTL))

    def verify(self, db, code):
        # Invalid attempts must commit too. Return the error outside the transaction.
        row = self._row(db)
        if not row:
            return '', 'This code is no longer active. Request a new code.'
        proof, data = row[0], json.loads(row[1])
        if re.fullmatch(r'[0-9]{8}', code) and hmac.compare_digest(
                proof, self._proof(data['address'], data['nonce'], code)):
            self.cancel(db)
            return data['address'], ''
        data['attempts'] += 1
        if data['attempts'] >= 5:
            self.cancel(db)
            return '', 'Too many incorrect attempts. Request a new code.'
        db.execute('UPDATE plex_flows SET payload=? WHERE digest=?', (json.dumps(data), proof))
        return '', 'That code didn’t match. Check the latest email and try again.'


class JellyfinRecovery:
    """Keep a single verified destination. Pending changes never replace the active one."""

    def __init__(self, store, settings, secret, browser, *, enrolling=False):
        self.store = store
        self.settings = settings
        self.secret = secret
        self.enrolling = enrolling
        self.purpose = 'verify-recovery' if enrolling else 'recover-address'
        self.binding = digest(self.purpose + ':' + browser)
        with store.db(write=False) as db:
            self.saved = store.active_jellyfin(db)
            self.config = self._config(db)
        self.options = settings.recovery_methods() if self.saved and (self.config or enrolling) else {}
        self.current = self.resolve(self.config)

    @staticmethod
    def _config(db):
        row = db.execute('SELECT value FROM installation_metadata WHERE name=?', (RECOVERY_CONFIG,)).fetchone()
        return json.loads(row[0]) if row else {}

    def resolve(self, config):
        method = self.options.get(config.get('key'))
        if (method and method.generation == config.get('generation')
                and self.saved['server']['id'] == config.get('server')
                and self.saved['admin']['id'] == config.get('owner')):
            return method
        return None

    def candidate(self, key, email):
        method = self.options.get(key)
        if not method:
            raise RecoveryError('Choose a connected recovery method.')
        if method.provider == 'email':
            if not email.isprintable() or len(email) > 254 or not re.fullmatch(
                    r'[^@\s<>,;:"()]+@[^@\s<>,;:"()]+\.[^@\s<>,;:"()]+', email):
                raise RecoveryError('Enter one private recovery email address.')
        else:
            email = ''
        return dict(key=key, generation=method.generation, email=email, owner=self.saved['admin']['id'],
                    server=self.saved['server']['id'], revision=secrets.token_hex(16))

    def _check(self, db):
        if (not self.saved or self.store.active_jellyfin(db) != self.saved or self._config(db) != self.config):
            raise RecoveryError('The connection or recovery settings changed. Start again.')

    def _proof(self, nonce, code):
        return hmac.digest(self.secret.encode(), f'{self.binding}:{nonce}:{code}'.encode(), 'sha256').hex()

    def _reserve(self):
        # A browser cannot invalidate a different browser's code or the host code.
        # Bound delivery across clients even if the request IP changes.
        now = time.time()
        cooldown = self.purpose + '-cooldown'
        with self.store.db() as db:
            self._check(db)
            if db.execute('SELECT 1 FROM plex_flows WHERE purpose=? AND expires>?', (cooldown, now)).fetchone():
                raise RecoveryError('Wait a minute before requesting another code.')
            db.execute('INSERT OR REPLACE INTO plex_flows VALUES (?,?,?,?,?)',
                       (digest(cooldown), digest(cooldown), cooldown, '{}', now + 60))

    def send(self, config, send_mail):
        method = self.resolve(config)
        if not method or (not self.enrolling and config != self.config):
            raise RecoveryError('This recovery method is unavailable.')
        self._reserve()
        code = f'{secrets.randbelow(100000000):08d}'
        nonce = secrets.token_hex(16)
        payload = dict(config=config, previous=_revision(self.config), connection=_revision(self.saved),
                       attempts=0, nonce=nonce)
        try:
            accepted = self.settings.deliver_recovery(method, config['email'], send_mail, code, verify=self.enrolling)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            accepted = False
        if not accepted:
            raise DeliveryError(f'Keep couldn’t send a code via {method.label}.')
        with self.store.db() as db:
            self._check(db)
            self.cancel(db)
            db.execute('INSERT INTO plex_flows VALUES (?,?,?,?,?)', (
                self._proof(nonce, code), self.binding, self.purpose, json.dumps(payload), time.time() + TTL))

    def cancel(self, db):
        db.execute('DELETE FROM plex_flows WHERE binding=? AND purpose=?', (self.binding, self.purpose))

    def remove(self):
        if not self.enrolling:
            raise RecoveryError('Only the owner can change recovery settings.')
        with self.store.db(authority=True) as db:
            self._check(db)
            db.execute('DELETE FROM installation_metadata WHERE name=?', (RECOVERY_CONFIG,))
            db.execute("DELETE FROM plex_flows WHERE purpose IN ('verify-recovery','recover-address')")

    def _pending(self, db):
        row = db.execute('SELECT digest,payload FROM plex_flows WHERE binding=? AND purpose=? AND expires>?',
                         (self.binding, self.purpose, time.time())).fetchone()
        if row:
            data = json.loads(row[1])
            if (data['previous'] == _revision(self.config) and data['connection'] == _revision(self.saved)
                    and self.resolve(data['config'])):
                return row[0], data
        return None, None

    def pending(self):
        with self.store.db(write=False) as db:
            _, data = self._pending(db)
            return data['config'] if data else None

    def verify(self, code):
        with self.store.db(authority=self.enrolling) as db:
            self._check(db)
            proof, data = self._pending(db)
            if not data:
                return False
            if not hmac.compare_digest(proof, self._proof(data['nonce'], code)):
                data['attempts'] += 1
                if data['attempts'] >= 5:
                    self.cancel(db)
                else:
                    db.execute('UPDATE plex_flows SET payload=? WHERE digest=?', (json.dumps(data), proof))
                return False
            self.cancel(db)
            if self.enrolling:
                db.execute('INSERT OR REPLACE INTO installation_metadata VALUES (?,?)',
                           (RECOVERY_CONFIG, json.dumps(data['config'])))
                db.execute("DELETE FROM plex_flows WHERE purpose IN ('verify-recovery','recover-address')")
            return True


class DeliveryError(RecoveryError):
    """The configured service could not confirm a send."""


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['bootstrap', 'recover-jellyfin', 'reset-address'])
    args = parser.parse_args()
    os.umask(0o077)
    path = os.environ.get('KEEP_DB_PATH', '/app/data/keep.sqlite3')
    try:
        helper_retirement.check_retired_helper_state(root=helper_retirement.FIXED_ROOT)
        if args.command == 'reset-address':
            Onboarding(path, initialize=False).reset_address()
            print('Keep is using the installation address again.')
        elif args.command == 'recover-jellyfin':
            print(Onboarding(path, initialize=False).issue_jellyfin_recovery())
        else:
            os.makedirs(os.path.dirname(os.path.abspath(path)),exist_ok=True)
            print(Onboarding(path,os.environ.get('PLEX_OWNER_ID','')).issue())
    except sqlite3.Error:
        parser.exit(1, 'Keep could not access the installation database. Check the data volume and try again.\n')
    except helper_retirement.HelperRetirementError:
        parser.exit(1,'The retired maintenance helper has unresolved state. Stop it and finish or recover its operation before continuing.\n')
    except ValueError as error:
        parser.exit(1, str(error) + '\n')
