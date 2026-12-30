"""Private resumable research checkpoints, never exposed as public chat timings."""
from great_agent.pg import runtime as pg
import json
from pathlib import Path
import sqlite3
import time

from .zotero import ToolError


class ZoteroResearchStore:
    def __init__(self, path):
        self.path = (path if pg.postgres(path) else Path(path))
        if pg.postgres(path):
            return
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS tool_zotero_research (
                    run_id TEXT PRIMARY KEY, owner TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    state TEXT NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS tool_zotero_research_owner
                    ON tool_zotero_research(owner, conversation_id, updated);
            ''')

    def save(self, owner, conversation_id, run_id, state):
        encoded = json.dumps(state, ensure_ascii=False, separators=(',', ':'))
        if len(encoded.encode('utf-8')) > 24 * 1024 * 1024:
            raise ToolError('检索记录超过单次盘点容量，请缩小文献库范围。', 413)
        with (self.path.store() if pg.postgres(self.path) else sqlite3.connect(self.path, timeout=15)) as db:
            row = db.execute('SELECT owner,conversation_id FROM tool_zotero_research WHERE run_id=?', (run_id,)).fetchone()
            if row and row != (owner, conversation_id):
                raise ToolError('文献检索记录不可用。', 404)
            db.execute('INSERT INTO tool_zotero_research VALUES (?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET state=excluded.state,updated=excluded.updated',
                (run_id, owner, conversation_id, encoded, time.time()))

    def latest(self, owner, conversation_id, run_id=None):
        with (self.path.store() if pg.postgres(self.path) else sqlite3.connect(self.path, timeout=15)) as db:
            sql = 'SELECT run_id,state FROM tool_zotero_research WHERE owner=? AND conversation_id=?'
            args = [owner, conversation_id]
            if run_id:
                sql += ' AND run_id=?'
                args.append(run_id)
            row = db.execute(sql + ' ORDER BY updated DESC LIMIT 1', args).fetchone()
        return {'run_id': row[0], 'state': json.loads(row[1])} if row else None
