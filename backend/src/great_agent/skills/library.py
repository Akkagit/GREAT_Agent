"""Transactional shared catalog with immutable, content-addressed ZIP versions."""
from __future__ import annotations
from great_agent.pg import runtime as pg

from contextlib import closing, contextmanager
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from uuid import uuid4
from urllib.parse import quote
from zipfile import ZipFile

from .archive import build_version, inspect_archive
from .errors import SkillError
from .runtime import SkillRuntime, is_reference


class SkillLibrary:
    def __init__(self, root: Path, *, database=None):
        self.database = database
        self.root = Path(root)
        self.versions = self.root / "versions"
        self.versions.mkdir(parents=True, exist_ok=True)
        if database is not None:
            return
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS skills (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, identity TEXT NOT NULL,
                    entry_path TEXT NOT NULL, current_version TEXT NOT NULL, installed_by TEXT NOT NULL,
                    enabled INTEGER NOT NULL, installed INTEGER NOT NULL, UNIQUE(source,identity,entry_path));
                CREATE TABLE IF NOT EXISTS versions (
                    id TEXT PRIMARY KEY, skill_id TEXT NOT NULL, sha TEXT NOT NULL, data TEXT NOT NULL,
                    installed_by TEXT NOT NULL, UNIQUE(skill_id,sha));
                CREATE TABLE IF NOT EXISTS previews (
                    id TEXT PRIMARY KEY, actor TEXT NOT NULL, created REAL NOT NULL,
                    data TEXT NOT NULL, archive BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS selections (
                    scope TEXT PRIMARY KEY, ids TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS skill_events (
                    id INTEGER PRIMARY KEY, skill_id TEXT NOT NULL, version_id TEXT NOT NULL,
                    action TEXT NOT NULL, actor TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS zip_aliases (
                    identity TEXT NOT NULL, entry_path TEXT NOT NULL, skill_id TEXT NOT NULL,
                    PRIMARY KEY(identity, entry_path));
            """)

    @contextmanager
    def _db(self, write=False):
        if self.database is not None:
            with self.database.store() as db:
                if write:
                    pg.lock(db)
                yield db
            return
        db = sqlite3.connect(self.root / "catalog.sqlite3", timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _source_entry(db, data, entry_path):
        row = db.execute("SELECT * FROM skills WHERE source=? AND identity=? AND entry_path=?",
                         (data["source"], data["identity"], entry_path)).fetchone()
        if row is None and data["source"] == "zip":
            row = db.execute("""SELECT s.* FROM skills s JOIN zip_aliases a ON a.skill_id=s.id
                             WHERE a.identity=? AND a.entry_path=?""", (data["identity"], entry_path)).fetchone()
        return row

    def prepare(self, package, actor: str):
        candidates = inspect_archive(package.archive, package.selected_path)
        data = {k: getattr(package, k) for k in ("source", "identity", "origin_url", "version", "revision")}
        data["reference"] = data["identity"]
        if package.source == "github" and package.selected_path:
            # The same entry can be discovered from its repository or its tree URL.
            data["identity"] = data["identity"].removesuffix("/" + quote(package.selected_path, safe="/"))
        data["candidates"] = [{k: c[k] for k in ("entry_path", "name", "description", "license", "compatibility")}
                              for c in candidates]
        preview_id = uuid4().hex
        with self._db(write=True) as db:
            db.execute("DELETE FROM previews WHERE created < ?", (time.time() - 1800,))
            # Keep recent abandoned previews bounded per account.
            db.execute("""DELETE FROM previews WHERE actor=? AND id NOT IN (
                       SELECT id FROM previews WHERE actor=? ORDER BY created DESC,id DESC LIMIT 4
                       )""", (actor, actor))
            db.execute("INSERT INTO previews VALUES (?,?,?,?,?)",
                       (preview_id, actor, time.time(), json.dumps(data), package.archive))
            for candidate in candidates:
                current = self._source_entry(db, data, candidate["entry_path"])
                if current:
                    old_files = {f["path"]: f["sha256"] for f in self._detail(db, current["id"])["files"]}
                    new_files = {f["path"]: f["sha256"] for f in candidate["files"]}
                    candidate.update(existing_skill_id=current["id"], installed=bool(current["installed"]),
                                     requires_admin=not current["installed"] or old_files != new_files)
        return {"preview_id": preview_id, "candidates": candidates, "source": data["source"],
                "version": data["version"]}

    def install(self, preview_id, entry_path, *, actor, is_admin=False, update_skill_id=None, actor_label=None):
        if update_skill_id is not None and not is_admin:
            raise SkillError("skill_admin_required", "更新共享技能需要管理员权限。", 403)
        with self._db() as db:
            row = db.execute("SELECT data,archive FROM previews WHERE id=? AND actor=? AND created>=?",
                             (preview_id, actor, time.time() - 1800)).fetchone()
        if row is None:
            raise SkillError("preview_unavailable", "安装预览已过期或不可用。", 404)
        data = json.loads(row["data"])
        candidate = next((c for c in data["candidates"] if c["entry_path"] == entry_path), None)
        if candidate is None:
            raise SkillError("invalid_skill_entry", "请选择本次预览列出的技能入口。")
        with tempfile.NamedTemporaryFile(dir=self.root, suffix=".tmp", delete=False) as stage:
            stage_path = Path(stage.name)
        try:
            files = build_version(row["archive"], entry_path, stage_path)
            with stage_path.open("rb") as handle:
                digest = file_digest(handle, "sha256").hexdigest()
            with self._db(write=True) as db:
                current = self._source_entry(db, data, entry_path)
                if current is None and update_skill_id is not None and data["source"] == "zip":
                    # Local release filenames and wrapper directories commonly change.
                    current = db.execute("SELECT * FROM skills WHERE id=? AND source='zip'", (update_skill_id,)).fetchone()
                    if current:
                        db.execute("INSERT INTO zip_aliases VALUES (?,?,?)", (data["identity"], entry_path, current["id"]))
                if update_skill_id is not None and (not current or current["id"] != update_skill_id):
                    raise SkillError("skill_identity_mismatch", "更新包与原技能的来源或入口不一致。", 409)
                skill_id = current["id"] if current else uuid4().hex
                prior = db.execute("SELECT id FROM versions WHERE skill_id=? AND sha=?",
                                   (skill_id, digest)).fetchone()
                if current and update_skill_id is None and (current["installed"] or not is_admin):
                    if prior and current["current_version"] == prior["id"] and current["installed"]:
                        return self._detail(db, skill_id)
                    raise SkillError("skill_update_required", "更改或恢复已有技能需要管理员显式更新。", 409)
                version_id = prior["id"] if prior else uuid4().hex
                reference = current["identity"] if current and data["source"] == "zip" else data["reference"]
                meta = {**candidate, "reference": reference, "origin_url": data["origin_url"], "version": data["version"] or digest[:12],
                        "revision": data["revision"], "files": files}
                if not prior:
                    destination = self.versions / (digest + ".zip")
                    if not destination.exists():
                        if self.database is not None:
                            from great_agent.pg.file_access import publish_access
                            publish_access(self.root, stage_path, destination)
                        stage_path.replace(destination)
                    db.execute("INSERT INTO versions VALUES (?,?,?,?,?)",
                               (version_id, skill_id, digest, json.dumps(meta), actor))
                if current:
                    db.execute("""UPDATE skills SET current_version=?,enabled=CASE WHEN installed=0
                               THEN 1 ELSE enabled END,installed=1 WHERE id=?""", (version_id, skill_id))
                else:
                    db.execute("INSERT INTO skills VALUES (?,?,?,?,?,?,1,1)",
                               (skill_id, data["source"], data["identity"], entry_path, version_id, actor_label or actor))
                action = "install" if not current else "update" if current["installed"] else "restore"
                self._event(db, skill_id, version_id, action, actor)
                return self._detail(db, skill_id)
        finally:
            stage_path.unlink(missing_ok=True)

    @staticmethod
    def _detail(db, skill_id, prefix=""):
        row = db.execute(f"""SELECT s.*,v.sha,v.data FROM {prefix}skills s JOIN {prefix}versions v
                          ON v.id=s.current_version WHERE s.id=?""", (skill_id,)).fetchone()
        if row is None:
            raise SkillError("skill_not_found", "技能不存在。", 404)
        meta = json.loads(row["data"])
        return {**meta, "id": skill_id, "source": row["source"],
                "version_id": row["current_version"], "sha256": row["sha"], "enabled": bool(row["enabled"]),
                "installed": bool(row["installed"]), "installed_by": row["installed_by"]}

    def list_skills(self):
        with self._db() as db:
            return [self._detail(db, r["id"]) for r in db.execute(
                f"SELECT id FROM skills WHERE installed=1 ORDER BY {pg.creation_order(db)} DESC")]

    def detail(self, skill_id):
        with self._db() as db:
            return self._detail(db, skill_id)

    @staticmethod
    def _event(db, skill_id, version_id, action, actor):
        db.execute("INSERT INTO skill_events(skill_id,version_id,action,actor,created) VALUES (?,?,?,?,?)",
                   (skill_id, version_id, action, actor, time.time()))

    def set_enabled(self, skill_id, enabled, *, actor="local"):
        with self._db(write=True) as db:
            current = self._detail(db, skill_id)
            if not current["installed"]:
                raise SkillError("skill_uninstalled", "技能已卸载。", 409)
            db.execute("UPDATE skills SET enabled=? WHERE id=?", (int(enabled), skill_id))
            if not enabled:
                self._remove_selections(db, skill_id)
            if current["enabled"] != enabled:
                self._event(db, skill_id, current["version_id"], "enable" if enabled else "disable", actor)
            return self._detail(db, skill_id)

    def uninstall(self, skill_id, *, actor="local"):
        with self._db(write=True) as db:
            current = self._detail(db, skill_id)
            db.execute("UPDATE skills SET enabled=0,installed=0 WHERE id=?", (skill_id,))
            self._remove_selections(db, skill_id)
            if current["installed"]:
                self._event(db, skill_id, current["version_id"], "uninstall", actor)
            return self._detail(db, skill_id)

    def _archive_path(self, skill_id, version_id):
        with self._db() as db:
            row = db.execute("SELECT sha FROM versions WHERE skill_id=? AND id=?",
                             (skill_id, version_id)).fetchone()
        if not row:
            raise SkillError("skill_version_missing", "技能版本不存在。", 404)
        return self.versions / (row["sha"] + ".zip")

    def export(self, skill_id, version_id=None):
        if version_id is None:
            version_id = self.detail(skill_id)["version_id"]
        return self._archive_path(skill_id, version_id).read_bytes()

    def immutable_version(self, version_id):
        """Resolve an accepted parser job without following catalog updates."""
        with self._db() as db:
            row = db.execute('SELECT * FROM versions WHERE id=?', (version_id,)).fetchone()
            if row is None:
                raise SkillError('skill_version_missing', '技能版本不存在。', 404)
            return {**json.loads(row['data']), 'id': row['skill_id'],
                    'version_id': row['id'], 'sha256': row['sha']}

    @staticmethod
    def _selected(db, scope, prefix=""):
        row = db.execute(f"SELECT ids FROM {prefix}selections WHERE scope=?", (scope,)).fetchone()
        if not row:
            return []
        return [i for i in json.loads(row["ids"]) if db.execute(
            f"SELECT 1 FROM {prefix}skills WHERE id=? AND enabled=1 AND installed=1", (i,)).fetchone()]

    def get_selection(self, scope):
        with self._db() as db:
            return self._selected(db, scope)

    @staticmethod
    def _save(db, scope, ids, prefix=""):
        db.execute(f"INSERT INTO {prefix}selections(scope,ids) VALUES (?,?) ON CONFLICT(scope) DO UPDATE SET ids=excluded.ids", (scope, json.dumps(ids)))

    def _remove_selections(self, db, skill_id):
        rows = db.execute(("SELECT scope,ids FROM selections WHERE EXISTS (SELECT FROM "
                           "jsonb_array_elements_text(ids::jsonb) val WHERE val=?)" if pg.postgres(db) else
                           "SELECT scope,ids FROM selections WHERE EXISTS (SELECT 1 FROM json_each(selections.ids) WHERE value=?)"),
                          (skill_id,)).fetchall()
        for row in rows:
            self._save(db, row["scope"], [i for i in json.loads(row["ids"]) if i != skill_id])

    def set_selection(self, scope, skill_ids):
        self.freeze_selection(scope, skill_ids)
        return list(skill_ids)

    def freeze_selection(self, scope, skill_ids=None):
        with self._db(write=skill_ids is not None) as db:
            ids = self._selected(db, scope) if skill_ids is None else skill_ids
            result = self._freeze(db, ids)
            if skill_ids is not None:
                self._save(db, scope, ids)
            return result

    def stage_turn_selection(self, connection, scope, skill_ids=None):
        """Participate in the caller's SQLite acceptance transaction.

        The caller detaches this connection from its pool, so closing it also
        releases the attached catalog. Only this cursor uses named SQLite rows.
        """
        if pg.postgres(connection):
            if self.database is None or self.database.engine is not connection.engine:
                raise RuntimeError("skill database mismatch")
            db = pg.Store(connection)
            ids = self._selected(db, scope, "skill.") if skill_ids is None else skill_ids
            result = self._freeze(db, ids, "skill.")
            if skill_ids is not None:
                self._save(db, scope, ids, "skill.")
            return result
        prefix = "turn_skill_catalog."
        connection.exec_driver_sql("ATTACH DATABASE ? AS turn_skill_catalog",
                                   (str(self.root.resolve() / "catalog.sqlite3"),))
        with closing(connection.connection.dbapi_connection.cursor()) as db:
            db.row_factory = sqlite3.Row
            ids = self._selected(db, scope, prefix) if skill_ids is None else skill_ids
            result = self._freeze(db, ids, prefix)
            if skill_ids is not None:
                self._save(db, scope, ids, prefix)
            return result

    def freeze(self, skill_ids):
        with self._db() as db:
            return self._freeze(db, skill_ids)

    def _freeze(self, db, skill_ids, prefix=""):
        if len(skill_ids) > 5 or len(set(skill_ids)) != len(skill_ids):
            raise SkillError("skill_selection_invalid", "每次最多选择五个不同的技能。", 422)
        snapshot = []
        total = 0
        for skill_id in skill_ids:
            skill = self._detail(db, skill_id, prefix)
            if not skill["installed"] or not skill["enabled"]:
                raise SkillError("skill_disabled", "所选技能已停用或卸载。", 409)
            with ZipFile(self.versions / (skill["sha256"] + ".zip")) as archive:
                text = archive.read("SKILL.md").decode("utf-8-sig")
            total += len(text)
            if total > 24000:
                raise SkillError("skill_budget_exceeded", "所选技能说明总长度超过 24000 字符。", 422)
            record = {k: skill[k] for k in ("id", "name", "version", "version_id", "sha256")}
            record.update(instructions=text, references=[f["path"] for f in skill["files"] if is_reference(f["path"])])
            snapshot.append(record)
        return snapshot

    def runtime(self, snapshot):
        return SkillRuntime(snapshot, self._archive_path)
