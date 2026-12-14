"""Per imported attachment sync state. Confirmed pulls preserve old materials."""
import sqlite3


def initialize_sync(path):
    with sqlite3.connect(path) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS tool_sync_state (connection_id TEXT NOT NULL,base_id TEXT NOT NULL,
            attachment_key TEXT NOT NULL,remote_version INTEGER NOT NULL,server_id TEXT NOT NULL,checked_at REAL NOT NULL,
            PRIMARY KEY(connection_id,base_id,attachment_key))''')
        db.execute('''CREATE TABLE IF NOT EXISTS tool_sync_plans (id TEXT PRIMARY KEY,owner TEXT NOT NULL,
            connection_id TEXT NOT NULL,base_id TEXT NOT NULL,attachment_key TEXT NOT NULL,remote_version INTEGER NOT NULL,
            server_id TEXT NOT NULL,created_at REAL NOT NULL,status TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS tool_sync_plan_content (
            plan_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, parser_name TEXT NOT NULL)''')
