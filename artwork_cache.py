"""Disposable, bounded disk cache. Authorization always belongs to the caller."""
from contextlib import closing
from concurrent.futures import Future
import hashlib
import json
import sqlite3
import threading
import time

_locks = [threading.Lock() for _ in range(64)]


class OwnerInventory:
    """One short-lived display list per Arr service. Never used for authorization."""

    def __init__(self):
        self.lock = threading.Lock()
        self.entries = {}

    def clear(self):
        with self.lock:
            self.entries.clear()

    def read(self, service, scope, loader, *, refresh=False):
        # A click can arrive while the landing page is preparing this same list.
        # Retain the future, so clearing the cache also detaches unfinished work.
        with self.lock:
            entry = self.entries.get(service)
            hit = entry and not refresh and entry[0] == scope and entry[1] > time.monotonic()
            if hit:
                pending = entry[2]
            else:
                pending = Future()
                self.entries[service] = (scope, time.monotonic() + 30, pending)
        if hit:
            return json.loads(pending.result())
        retain = False
        try:
            rows = loader()
            # Leave image paths, episode inventories and other service payloads
            # out of the in-memory copy. The artwork cache has its own lifetime.
            cards = []
            for item in rows:
                if not isinstance(item, dict):
                    continue
                card = {k: item.get(k) for k in ('id', 'title', 'year', 'tmdbId', 'tvdbId',
                                                 'path', 'rootFolderPath', 'added', 'hasFile', 'sizeOnDisk')}
                card['statistics'] = {k: (item.get('statistics') or {}).get(k)
                                      for k in ('episodeFileCount', 'movieFileCount', 'sizeOnDisk')}
                if isinstance(item.get('movieFile'), dict):
                    card['movieFile'] = {'size': item['movieFile'].get('size')}
                cards.append(card)
            payload = json.dumps(cards, separators=(',', ':')).encode()
            retain = len(payload) <= 4 * 1024 * 1024
            pending.set_result(payload)
            return rows
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            if not retain:
                with self.lock:
                    entry = self.entries.get(service)
                    if entry and entry[2] is pending:
                        del self.entries[service]


def namespace(service, settings):
    prefix = service.upper()
    return hashlib.sha256(json.dumps([service, settings(prefix + '_URL'),
                                    settings(prefix + '_API_KEY')]).encode()).hexdigest()


class ArtworkCache:
    def __init__(self, path, limit=128 * 1024 * 1024):
        self.path, self.limit = str(path), limit
        with closing(self.connect()) as db:
            db.execute('PRAGMA auto_vacuum=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS entries (key TEXT PRIMARY KEY, body BLOB NOT NULL, kind TEXT NOT NULL, expires REAL NOT NULL, used REAL NOT NULL)')

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def get(self, key):
        now = time.time()
        with closing(self.connect()) as db, db:
            row = db.execute('SELECT body,kind,used FROM entries WHERE key=? AND expires>?',
                             (key, now)).fetchone()
            if row:
                # Approximate LRU without a disk sync for every visible poster.
                # This never extends the lifetime of a cached entry.
                if row[2] <= now - 60:
                    db.execute('UPDATE entries SET used=? WHERE key=? AND used=?', (now, key, row[2]))
                return bytes(row[0]), row[1]

    def put(self, key, body, kind, ttl):
        if len(body) > self.limit:
            return
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM entries WHERE expires<=? OR key=?', (now, key))
            size = db.execute('SELECT COALESCE(SUM(length(body)),0) FROM entries').fetchone()[0]
            for old, length in db.execute('SELECT key,length(body) FROM entries ORDER BY used').fetchall():
                if size + len(body) <= self.limit:
                    break
                db.execute('DELETE FROM entries WHERE key=?', (old,))
                size -= length
            db.execute('INSERT INTO entries VALUES (?,?,?,?,?)', (key, body, kind, now + ttl, now))

    def load(self, key, loader, ttl):
        # Coalesce simultaneous misses without holding a database transaction over HTTP.
        with _locks[int(hashlib.sha256(key.encode()).hexdigest(), 16) % len(_locks)]:
            result = self.get(key)
            if result is None:
                result = loader()
                self.put(key, *result, ttl)
            return result

    def forget(self, prefix):
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM entries WHERE substr(key,1,?)=?', (len(prefix), prefix))

    def remember_item(self, key, item):
        # Only fields needed for artwork routing and library authorization.
        data = {name: item.get(name) for name in ('id', 'path', 'rootFolderPath', 'images', 'tmdbId', 'tvdbId', 'seasons')}
        self.put(key + ':metadata', json.dumps(data).encode(), 'application/json', 60)

    def remember_inventory(self, namespace, items):
        # Batch inventory hints in one transaction, not one disk sync per title.
        now = time.time()
        rows = []
        total = 0
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get('id'), int):
                continue
            data = {name: item.get(name) for name in ('id', 'path', 'rootFolderPath', 'images', 'tmdbId', 'tvdbId', 'seasons')}
            body = json.dumps(data).encode()
            if total + len(body) > self.limit // 4:
                break
            total += len(body)
            rows.append((namespace + ':' + str(item['id']) + ':metadata', body, 'application/json', now + 60, now))
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM entries WHERE expires<=?', (now,))
            db.executemany('''INSERT INTO entries VALUES (?,?,?,?,?)
                ON CONFLICT(key) DO UPDATE SET body=excluded.body, kind=excluded.kind,
                  expires=excluded.expires, used=excluded.used
                WHERE entries.body != excluded.body OR entries.expires <= excluded.used + 30''', rows)
            size = db.execute('SELECT COALESCE(SUM(length(body)),0) FROM entries').fetchone()[0]
            for key, length in db.execute('SELECT key,length(body) FROM entries ORDER BY used').fetchall():
                if size <= self.limit:
                    break
                db.execute('DELETE FROM entries WHERE key=?', (key,))
                size -= length
