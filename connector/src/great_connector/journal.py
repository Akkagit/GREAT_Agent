"""Crash-safe execution/outbox records; document metadata remains DPAPI encrypted."""
from contextlib import contextmanager
import json
import sqlite3
import time
from uuid import UUID

from .state import check_path


class ExecutionJournal:
    def __init__(self, store):
        self.store = store
        self.path = check_path(store.root / 'execution.sqlite3')
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS executions (id TEXT PRIMARY KEY, created_at REAL NOT NULL, ciphertext TEXT NOT NULL)')

    @contextmanager
    def db(self):
        with sqlite3.connect(check_path(self.path), timeout=10) as db:
            db.execute('PRAGMA synchronous=FULL')
            yield db

    def get(self, identifier):
        identifier = str(UUID(identifier))
        with self.db() as db:
            row = db.execute('SELECT ciphertext FROM executions WHERE id=?', (identifier,)).fetchone()
        if row:
            return json.loads(self.store.vault.unprotect(row[0]))
        # Read the previous release's protected cache without deleting it.
        old = self.store.read('job-' + identifier)
        if old:
            self.put(identifier, {**old, 'phase': 'prepared'})
        return old

    def put(self, identifier, record):
        payload = self.store.vault.protect(json.dumps(record, ensure_ascii=False, allow_nan=False))
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO executions VALUES (?,?,?)',
                       (str(UUID(identifier)), record.get('created_at', time.time()), payload))

    def expired(self, now):
        with self.db() as db:
            rows = db.execute('SELECT id,ciphertext FROM executions WHERE created_at<? LIMIT 2000', (now - 86400,)).fetchall()
        return [(row[0], json.loads(self.store.vault.unprotect(row[1]))) for row in rows]

    def remove(self, identifier):
        with self.db() as db:
            db.execute('DELETE FROM executions WHERE id=?', (str(UUID(identifier)),))
