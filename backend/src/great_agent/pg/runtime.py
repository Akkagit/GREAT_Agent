"""Bounded PG connections shared by repositories, independent of instance files."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from time import perf_counter

from cryptography.fernet import Fernet
from pydantic import BaseModel, ConfigDict
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError as DBAPIError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import sessionmaker


class DatabaseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    database: str
    user: str
    socket: Path
    site: str
    batch: str
    permit_writes: bool = False
    port: int = 5432
    pool_size: int = 6


@dataclass(frozen=True)
class RuntimePaths:
    release: Path
    instance: Path

    def validate(self):
        if self.instance.is_symlink() or not self.instance.is_absolute():
            raise ValueError("invalid instance")
        release = self.release.resolve(strict=True)
        if release.is_relative_to(
            self.instance.resolve()
        ) or self.instance.resolve().is_relative_to(release):
            raise ValueError("overlapping instance and release")
        if release.stat().st_mode & 0o022:
            raise ValueError("release directory must not be group/world writable")
        for rel in (
            "frontend/dist/index.html",
            "config/agent",
            "config/connector-release-keys.json",
        ):
            if not (release / rel).resolve(strict=True).is_relative_to(release):
                raise ValueError("resource outside release")
        return release


class CredentialProvider:
    def __init__(self):
        self.root = Path(os.environ["CREDENTIALS_DIRECTORY"])
        if (
            not self.root.is_absolute()
            or self.root.is_symlink()
            or self.root.stat().st_mode & 0o007
        ):
            raise RuntimeError("insecure credentials directory")

    def read(self, name):
        path = self.root / name
        if path.parent != self.root or path.is_symlink() or path.stat().st_mode & 0o007:
            raise RuntimeError("invalid credential file")
        value = path.read_bytes().rstrip(b"\r\n")
        if not value:
            raise RuntimeError("empty credential")
        return value

    def protect(self, value):
        return "v1:" + Fernet(self.read("app_key")).encrypt(value.encode()).decode()

    def unprotect(self, value):
        if not value.startswith("v1:"):
            raise RuntimeError("legacy credentials need authorized rebinding")
        return Fernet(self.read("app_key")).decrypt(value[3:].encode()).decode()


def postgres(unit):
    if isinstance(unit, (DatabaseContext, Store)):
        return True
    if hasattr(unit, "get_bind"):
        unit = unit.get_bind()
    return getattr(getattr(unit, "dialect", None), "name", "") == "postgresql"


class LockMetrics:
    """Bounded samples per gate. Labels never include accounts or version IDs."""

    def __init__(self):
        self.mutex = threading.Lock()
        self.samples = defaultdict(lambda: deque(maxlen=512))
        self.counts = Counter()

    def record(self, key, ms=None):
        with self.mutex:
            self.counts[key] += 1
            if ms is not None:
                self.samples[key].append(ms)
        if ms is None or ms >= 250:
            logging.getLogger(__name__).warning(
                "pg_operation event=%s milliseconds=%s",
                key,
                None if ms is None else round(ms, 1),
            )

    def snapshot(self):
        with self.mutex:
            result = {k: {"count": n} for k, n in self.counts.items()}
            for k, seq in self.samples.items():
                values = sorted(seq)
                result[k].update(
                    p95_ms=round(values[ceil(len(values) * 0.95) - 1], 3),
                    max_ms=round(values[-1], 3),
                )
            return result


def lock(unit, *, gate="writer", version_id=None):
    """Serialize cross-store transitions; index publications coordinate per version."""
    if postgres(unit):
        conn = unit.connection if isinstance(unit, Store) else unit
        if hasattr(conn, "get_bind"):
            conn = conn.connection()
        context = getattr(conn.engine, "great_database", None)
        label = "publication" if version_id is not None else gate
        if version_id is not None:
            stmt = (
                "SELECT id FROM app.knowledge_versions WHERE id=:key FOR NO KEY UPDATE"
            )
            key = version_id
        else:
            stmt = "SELECT name FROM ops.gates WHERE name=:key FOR UPDATE"
            key = gate
        start = perf_counter()
        try:
            row = conn.execute(text(stmt), {"key": key}).first()
        except DBAPIError as exc:
            if context:
                context.metrics.record(
                    label + "." + failure(exc), (perf_counter() - start) * 1000
                )
            raise
        if not row:
            raise RuntimeError("missing database lock target")
        if context:
            now = perf_counter()
            context.metrics.record(label + ".wait", (now - start) * 1000)
            conn.info.setdefault("great_locks", {}).setdefault(label, now)
    elif hasattr(unit, "get_bind"):
        unit.execute(text("BEGIN IMMEDIATE"))
    elif hasattr(unit, "exec_driver_sql"):
        unit.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        unit.execute("BEGIN IMMEDIATE")


def dialect_insert(session, model):
    if postgres(session):
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(model)


def failure(exc):
    if isinstance(exc, PoolTimeout):
        return "busy"
    root = getattr(exc, "orig", exc)
    code = getattr(root, "sqlstate", "") or ""
    if code == "55P03":
        return "busy"
    if code == "57014":
        return "timeout" if "statement timeout" in str(root) else "cancelled"
    if code in ("40001", "40P01"):
        return "retry_transaction"
    if (
        code.startswith("08")
        or code in ("57P01", "57P02", "57P03")
        or getattr(exc, "connection_invalidated", False)
    ):
        return "unknown_commit"
    if code == "23505":
        return "unique:" + (root.diag.constraint_name or "")
    return "internal"


INTEGRITY_ERRORS = (sqlite3.IntegrityError, IntegrityError)


def unique_violation(exc, index: str, sqlite_column: str) -> bool:
    """Translate only the identified conflict, never a check or a foreign key."""
    if isinstance(exc, sqlite3.IntegrityError):
        return str(exc) == "UNIQUE constraint failed: " + sqlite_column
    return failure(exc) == "unique:" + index


class PermitLost(RuntimeError):
    pass


class DatabaseContext:
    def __init__(self, settings, instance, run_root=None):
        self.parent = instance / "data"
        self.settings = settings
        self.credentials = CredentialProvider()
        Fernet(self.credentials.read("app_key"))
        if not settings.socket.is_absolute() or not 2 <= settings.pool_size <= 16:
            raise ValueError("invalid database settings")
        url = URL.create(
            "postgresql+psycopg",
            username=settings.user,
            password=self.credentials.read("db_password").decode(),
            database=settings.database,
            query={"host": str(settings.socket), "port": str(settings.port)},
        )
        self.engine = create_engine(
            url,
            pool_size=settings.pool_size,
            max_overflow=0,
            pool_pre_ping=True,
            pool_timeout=3,
            hide_parameters=True,
            connect_args={
                "connect_timeout": 5,
                "options": "-c search_path=pg_catalog,app,authn,skill,public "
                "-c timezone=UTC -c lock_timeout=2000 -c statement_timeout=15000",
            },
        )
        self.metrics = LockMetrics()
        self.engine.great_database = self
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        from sqlalchemy import event
        from sqlalchemy.orm.attributes import set_committed_value

        @event.listens_for(self.engine.pool, "checkin")
        def measure_until_checkin(dbapi_connection, record):
            for label, started in record.info.pop("great_locks", {}).items():
                self.metrics.record(
                    label + ".until_checkin", (perf_counter() - started) * 1000
                )

        base = (run_root or instance / "runs").resolve()

        @event.listens_for(self.sessions, "loaded_as_persistent")
        def localize_files(session, row):
            name = {"task_attempts": "log_path", "result_files": "path"}.get(
                row.__tablename__
            )
            if name and (value := getattr(row, name)):
                resolved = (base / value).resolve()
                if (
                    Path(value).is_absolute()
                    or not resolved.is_relative_to(base)
                    or resolved == base
                ):
                    raise RuntimeError("unexpected path in PG file manifest")
                set_committed_value(row, name, str(resolved))

        import asyncio

        self.pdf_slot = asyncio.Semaphore(1)
        self._role = None
        self._pid = None
        from .lexical_index import ProbeCache

        self._lexical_probe = ProbeCache()
        self._lexical_generation = None
        self.check()

        @event.listens_for(self.engine, "begin")
        def verify_permit(conn):
            # Once the API has started, a reconnect must never silently replace its
            # dedicated owner connection. A successor uses a new context and PID.
            pid = self._pid
            if not conn.scalar(
                text("""SELECT 1 FROM ops.site WHERE writable AND site=:s AND batch=:b
                    AND (CAST(:pid AS integer) IS NULL OR EXISTS (
                        SELECT FROM pg_catalog.pg_locks
                        WHERE pid=:pid AND locktype='advisory' AND granted
                        AND classid=18765 AND objid=1 AND objsubid=2
                    ))"""),
                {"s": settings.site, "b": settings.batch, "pid": pid},
            ):
                raise PermitLost("site, batch or API owner revoked")

    def acquire_api(self):
        if self._role is not None:
            raise PermitLost("already running")
        conn = self.engine.connect()
        try:
            conn.detach()
            if not conn.scalar(text("SELECT pg_try_advisory_lock(18765, 1)")):
                raise PermitLost("another API owns this database")
            self._pid = conn.scalar(text("SELECT pg_backend_pid()"))
            conn.commit()
            self._role = conn
        except BaseException:
            conn.close()
            raise

    def verify_api(self):
        if self._role is None or self._role.invalidated:
            raise PermitLost("API owner lost")
        try:
            if self._role.scalar(text("SELECT pg_backend_pid()")) != self._pid:
                raise PermitLost("owner connection changed")
            self._role.commit()
        except BaseException:
            self.release_api()
            raise

    def release_api(self):
        if self._role is not None:
            conn, self._role = self._role, None
            conn.close()

    def check(self):
        from . import lexical_index
        from .migrate import TABLES, full

        s = self.settings
        with self.engine.connect() as c:
            if not s.permit_writes or not c.scalar(
                text("""SELECT 1 FROM ops.site WHERE writable AND
                site=:site AND batch=:batch AND current_database()=:db
                AND current_setting('server_version_num')::int/10000=18
                AND (SELECT version_num FROM ops.alembic_version)=:revision
                AND EXISTS(SELECT FROM pg_extension WHERE extname='vector')
                AND EXISTS(SELECT FROM authn.account WHERE role='admin' AND enabled=1)"""),
                dict(
                    site=s.site,
                    batch=s.batch,
                    db=s.database,
                    revision=lexical_index.REVISION,
                ),
            ):
                raise RuntimeError("site, batch, database or release permit mismatch")
            required = {full(t) for t in TABLES} | {
                "authn.request_limits",
                "app.knowledge_segment_vectors",
                "app.knowledge_publications",
                "app.knowledge_terms",
                "ops.gates",
            }
            actual = set(
                c.scalars(
                    text(
                        "SELECT schemaname||'.'||tablename FROM pg_tables WHERE schemaname IN ('app','authn','skill','ops')"
                    )
                )
            )
            if not required <= actual:
                raise RuntimeError("incomplete PG baseline")
            if not lexical_index.TABLES <= actual:
                raise RuntimeError("incomplete PG lexical schema")
            self._lexical_generation = lexical_index.check_lexical(
                c.connection.driver_connection, s.user, cache=self._lexical_probe
            )

    @contextmanager
    def store(self):
        with self.engine.begin() as conn:
            yield Store(conn)


@contextmanager
def account_reader(db):
    if postgres(db):
        with db.store() as conn:
            yield conn
    else:
        from contextlib import closing

        with closing(
            sqlite3.connect(
                Path(db).with_name("web_auth.db").resolve().as_uri() + "?mode=ro",
                uri=True,
            )
        ) as conn:
            yield conn


class NamedRow(tuple):
    def __new__(cls, row):
        obj = super().__new__(cls, row)
        obj.fields = row._mapping
        return obj

    def keys(self):
        return self.fields.keys()

    def __getitem__(self, i):
        return self.fields[i] if isinstance(i, str) else super().__getitem__(i)


class Result:
    def __init__(self, result):
        self.result = result
        self.rowcount = result.rowcount
        self.description = [(k,) for k in result.keys()] if result.returns_rows else []

    def __iter__(self):
        return (NamedRow(row) for row in self.result)

    def fetchone(self):
        return next(iter(self), None)

    def fetchall(self):
        return list(self)


# The input is application-owned SQL. Bind parameters never enter the SQL text.
# Skip literal strings, comments and quoted identifiers during parameter binding.
_MARKERS = re.compile(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|--[^\n]*|/\*.*?\*/|\?""", re.S)


def bind(sql, args):
    values = {}

    def marker(m):
        if m[0] != "?":
            return m[0]
        name = "p" + str(len(values))
        values[name] = args[len(values)]
        return ":" + name

    statement = _MARKERS.sub(marker, sql)
    if len(values) != len(args):
        raise ValueError("parameter count")
    return text(statement), values


class Store:
    """Short DB-API style units of work sharing the caller's SQLAlchemy transaction."""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, args=()):
        if sql == "BEGIN":
            return None
        stmt, params = bind(sql, args)
        return Result(self.connection.execute(stmt, params))

    def commit(self):
        self.connection.commit()

    def executemany(self, sql, args):
        params = [bind(sql, a) for a in args]
        if params:
            return Result(self.connection.execute(params[0][0], [p[1] for p in params]))


def workspace(db):
    return "app" if postgres(db) else "work"


def creation_order(db):
    return "created_order" if postgres(db) else "rowid"


def reader(session):
    conn = session.connection()
    return Store(conn) if postgres(session) else conn.connection.driver_connection
