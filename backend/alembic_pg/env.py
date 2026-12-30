"""PostgreSQL-only branch. Explicit local target, no passwords in the ini file."""

import os
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool


def run():
    target = context.get_x_argument(as_dictionary=True).get("database")
    if (
        context.is_offline_mode()
        or not target
        or not target.startswith("great_")
        or target != os.environ.get("PGDATABASE")
        or not Path(os.environ.get("PGHOST", "")).is_absolute()
    ):
        raise RuntimeError(
            "explicit local great_* PGDATABASE with a Unix socket required"
        )
    engine = create_engine(
        "postgresql+psycopg://", poolclass=pool.NullPool, hide_parameters=True
    )
    with engine.begin() as connection:
        query = connection.exec_driver_sql
        info = query("""SELECT current_database(),current_setting('server_version_num')::integer/10000,
            EXISTS(SELECT FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
                WHERE e.extname='vector' AND n.nspname='public'),inet_server_addr()""").one()
        if tuple(info) != (target, 18, True, None):
            raise RuntimeError("wrong local PostgreSQL target or extension")
        query("SET LOCAL lock_timeout='2s'")
        query("SET LOCAL search_path=pg_catalog,public")
        query("SELECT pg_advisory_xact_lock(18765,1)")
        schemas = set(
            query(
                "SELECT nspname FROM pg_namespace WHERE nspname IN ('app','authn','skill','ops')"
            ).scalars()
        )
        if not schemas:
            query("CREATE SCHEMA ops")
        else:
            if (
                len(schemas) != 4
                or not query("SELECT to_regclass('ops.alembic_version')").scalar()
            ):
                raise RuntimeError("unexpected partial baseline")
            if query("SELECT EXISTS(SELECT FROM ops.site WHERE writable)").scalar():
                raise RuntimeError("writes must be disabled before migration")
        context.configure(
            connection=connection, version_table_schema="ops", transactional_ddl=True
        )
        with context.begin_transaction():
            context.run_migrations()


run()
