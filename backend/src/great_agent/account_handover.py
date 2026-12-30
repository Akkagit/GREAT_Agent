"""Read only ownership metadata. Never copy private contents into account responses."""
from great_agent.pg import runtime as pg
from dataclasses import dataclass
import hashlib
import json
import time

from fastapi import HTTPException


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


@dataclass
class Workspace:
    app: object

    def attach(self, db):
        settings = getattr(self.app.state, "settings", None)
        if settings is None:  # Auth-only service has no workspace.
            self.tables = set()
            return
        if (not getattr(settings, "database_path", None) or
                not getattr(self.app.state, "solver_configuration_store", None)):
            raise HTTPException(503, "无法确认业务数据位置，操作已中止。")
        if pg.postgres(db):
            if settings.store.engine is not db.connection.engine:
                raise HTTPException(503, "交接目标库不一致。")
            from great_agent.pg.migrate import TABLES
            self.tables = set(TABLES)
        else:
            db.execute("ATTACH DATABASE ? AS work", (settings.database_path.resolve().as_uri() + "?mode=rw",))
            self.tables = {row[0] for row in db.execute("SELECT name FROM work.sqlite_master WHERE type='table'")}
        required = {"knowledge_base_access", "connector_devices", "connector_jobs", "tool_connections",
                    "tool_bridge_devices", "tool_bridge_jobs", "tool_mcp_services", "source_import_operations",
                    "service_grants", "service_instances", "tool_write_grants", "tool_bridge_pairs",
                    "connector_authorizations", "connector_requests"}
        knowledge = {"knowledge_documents", "knowledge_jobs"}
        if not required.issubset(self.tables) or len(knowledge & self.tables) == 1:
            raise HTTPException(503, "无法检查资料归属，操作已中止。")

    def inspect(self, db, user_id, archived=None):
        if not self.tables:
            return {}, {}, None
        owner = f"account:{user_id}"

        def ids(sql):
            if pg.postgres(db):
                sql = sql.replace("work.", "app.")
            return sorted(row[0] for row in db.execute(sql, (owner, int(time.time())) if "j.expires" in sql else (owner,)))

        libraries = ids("SELECT base_id FROM work.knowledge_base_access WHERE owner=? AND visibility='private'")
        devices = ids("SELECT device_id FROM work.connector_devices WHERE owner=? AND status!='revoked'")
        devices += ids("SELECT connection_id FROM work.tool_bridge_devices WHERE owner=? AND revoked=0")
        devices += ids("""SELECT id FROM work.tool_connections WHERE owner=? AND backend NOT IN ('bridge','connector')
                        AND (enabled=1 OR credential!='')""")
        devices += ids("SELECT id FROM work.tool_mcp_services WHERE owner=? AND (enabled=1 OR credential!='')")
        jobs = ids("""SELECT job_id FROM work.connector_jobs WHERE owner=?
                    AND state IN ('queued','leased','running')""")
        jobs += ids("""SELECT id FROM work.source_import_operations WHERE owner=?
                     AND state IN ('queued','waiting_file','materializing')""")
        jobs += ids("""SELECT j.id FROM work.tool_bridge_jobs j JOIN work.tool_bridge_devices d
                     ON j.connection_id=d.connection_id WHERE d.owner=? AND j.status IN ('queued','leased')
                     AND j.expires>?""")
        if {"knowledge_documents", "knowledge_jobs"} <= self.tables:
            jobs += ids("""SELECT j.id FROM work.knowledge_jobs j
                JOIN work.knowledge_documents d ON j.document_id=d.id
                JOIN work.knowledge_base_access a ON a.base_id=d.base_id
                WHERE a.owner=? AND a.visibility='private' AND j.status IN ('queued','parsing','indexing','running')""")
        folder = self.app.state.solver_configuration_store.owner_root(owner)
        files = []
        try:
            folders = sorted(folder.iterdir())
        except FileNotFoundError:
            folders = []
        for item in folders:
            if item.is_dir():
                files.append((item.name, (item / "original.xml").stat().st_mtime_ns,
                              (item / "revisions").stat().st_mtime_ns, (item / "files").stat().st_mtime_ns))
        config_revision = fingerprint(sorted(files))
        groups = {"libraries": libraries, "devices": devices, "jobs": jobs,
                  "configs": files if archived != config_revision else []}
        return {k: len(v) for k, v in groups.items() if v}, groups, config_revision


def revoke(db, owner):
    # Invalidate outstanding pairing codes too. Service history and imported files survive.
    db.execute(f"UPDATE {pg.workspace(db)}.connector_devices SET status='revoked' WHERE owner=?", (owner,))
    db.execute(f"UPDATE {pg.workspace(db)}.service_instances SET enabled=0 WHERE owner=?", (owner,))
    db.execute(f"DELETE FROM {pg.workspace(db)}.service_grants WHERE owner=?", (owner,))
    db.execute(f"DELETE FROM {pg.workspace(db)}.connector_requests WHERE owner=?", (owner,))
    db.execute(f"UPDATE {pg.workspace(db)}.connector_authorizations SET expires=0 WHERE owner=?", (owner,))
    db.execute(f"DELETE FROM {pg.workspace(db)}.tool_bridge_pairs WHERE owner=?", (owner,))
    db.execute(f"UPDATE {pg.workspace(db)}.tool_bridge_devices SET revoked=1 WHERE owner=?", (owner,))
    db.execute(f"""DELETE FROM {pg.workspace(db)}.tool_write_grants WHERE connection_id IN
                  (SELECT id FROM {pg.workspace(db)}.tool_connections WHERE owner=?)""", (owner,))
    for table in ("tool_connections", "tool_mcp_services"):
        db.execute(f"UPDATE {pg.workspace(db)}.{table} SET enabled=0,credential='' WHERE owner=?", (owner,))


def handle(db, action, user, tasks, revision, recipient, authorized):
    user_id = user["id"]
    owner = f"account:{user_id}"
    if not tasks:
        raise HTTPException(409, "已无待交接事项，请刷新。")
    db.execute("INSERT INTO account_handover(account_id) VALUES(?) ON CONFLICT(account_id) DO NOTHING", (user_id,))
    if action == "notify" and user["enabled"]:
        db.execute("UPDATE account_handover SET notified=? WHERE account_id=?", (time.time(), user_id))
        return
    if action == "archive" and tasks.get("configs") and not user["enabled"]:
        # Keep the isolated, non-reusable ID namespace. No file move or ACL expansion.
        db.execute("UPDATE account_handover SET archived=? WHERE account_id=?", (revision, user_id))
        return
    if action == "revoke" and tasks.get("devices"):
        revoke(db, owner)
        db.execute(f"""UPDATE {pg.workspace(db)}.connector_jobs SET state='cancelled',finished_at=? WHERE owner=?
                      AND state IN ('queued','leased','running')""", (time.time(), owner))
        db.execute(f"""UPDATE {pg.workspace(db)}.source_import_operations SET state='cancelled',error_code='IMPORT_CANCELLED'
                      WHERE owner=? AND state IN ('queued','waiting_file','materializing')""", (owner,))
        db.execute(f"""UPDATE {pg.workspace(db)}.tool_bridge_jobs SET status='cancelled' WHERE status IN ('queued','leased')
                      AND connection_id IN (SELECT connection_id FROM {pg.workspace(db)}.tool_bridge_devices WHERE owner=?)""", (owner,))
        return
    if action == "transfer" and tasks.get("libraries"):
        if not authorized:
            raise HTTPException(403, "请先取得资料所有人授权并确认接收人同意。")
        if tasks.get("jobs"):
            raise HTTPException(409, "还有运行中的任务，完成或终止后再移交。")
        if not recipient or recipient == user_id or not db.execute(
                "SELECT id FROM account WHERE enabled=1 AND id=?", (recipient,)).fetchone():
            raise HTTPException(409, "请选择其他已启用的接收账户。")
        db.execute(f"""UPDATE {pg.workspace(db)}.knowledge_base_access SET owner=?
                   WHERE owner=? AND visibility='private'""", (f"account:{recipient}", owner))
        return
    raise HTTPException(409, "当前状态不能执行这项操作，请刷新清单。")
