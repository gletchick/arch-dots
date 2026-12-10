"""Private, account-scoped SQLite storage and hashes compatible with Music Sync."""
import hashlib
import json
import os
import sqlite3
import struct
import threading
import time
import uuid
from pathlib import Path


def uid():
    return str(uuid.uuid4())


def field(value):
    data = str(value).encode('utf-8')
    return struct.pack('>I', len(data)) + data


def entity_hash(kind, item):
    digest = hashlib.sha256()
    if kind == 'playlists':
        values = [item['name'], *[x.lower() for x in item.get('track_ids', [])]]
    else:
        duration = item.get('duration_seconds')
        values = [item['name'], item.get('artist', ''), item.get('album') or '',
                  '' if duration is None else str(duration)]
    for value in values:
        digest.update(field(value))
    if kind == 'tracks' and item.get('path'):
        with open(item['path'], 'rb') as audio:
            for chunk in iter(lambda: audio.read(1024 * 1024), b''):
                digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_suffix('.tmp')
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        os.chmod(path, 0o600)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS entities (kind TEXT, id TEXT, body TEXT, PRIMARY KEY(kind,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, body TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS history (id TEXT PRIMARY KEY, played_at REAL, body TEXT)')
        self.db.commit()

    def get(self, kind, key):
        with self.lock:
            row = self.db.execute('SELECT body FROM entities WHERE kind=? AND id=?', (kind, key)).fetchone()
            return json.loads(row[0]) if row else None

    def all(self, kind, deleted=False):
        with self.lock:
            rows = self.db.execute('SELECT body FROM entities WHERE kind=? ORDER BY rowid DESC', (kind,)).fetchall()
            return [x for x in (json.loads(row[0]) for row in rows) if deleted or not x.get('deleted')]

    def put(self, kind, item):
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO entities VALUES (?,?,?)', (kind, item['id'], json.dumps(item)))

    def delete(self, kind, key):
        with self.lock, self.db:
            self.db.execute('DELETE FROM entities WHERE kind=? AND id=?', (kind, key))

    def setting(self, key, default=None):
        with self.lock:
            row = self.db.execute('SELECT body FROM settings WHERE key=?', (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def save_setting(self, key, value):
        with self.lock, self.db:
            self.db.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET body=excluded.body WHERE settings.body != excluded.body', (key, json.dumps(value)))

    def save_history(self, item):
        with self.lock, self.db:
            self.db.execute('INSERT INTO history VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body WHERE history.body != excluded.body', (item['id'], item['played_at'], json.dumps(item)))

    def history(self, limit=500):
        with self.lock:
            return [json.loads(x[0]) for x in self.db.execute('SELECT body FROM history ORDER BY played_at DESC LIMIT ?', (limit,))]

    def clear_history(self):
        with self.lock, self.db:
            self.db.execute('DELETE FROM history')

    def close(self):
        with self.lock:
            self.db.close()
