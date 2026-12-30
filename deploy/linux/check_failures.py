"""Fault injection on an expendable lab clone. Requires a local owner and an API role."""

import os
import secrets
import sys
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient
from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.pg.runtime import DatabaseContext, PermitLost, failure
from great_agent.web_auth import COOKIE, token_hash
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


def check(settings):
    s = settings.database
    if (
        not __debug__
        or settings.profile != "cloud"
        or s.site != "lab"
        or not s.database.startswith("great_lab_")
        or s.database != os.environ["PGDATABASE"]
        or s.socket != Path(os.environ["PGHOST"])
        or s.port != int(os.environ["PGPORT"])
    ):
        raise RuntimeError("local disposable clone required")
    for change in (
        {"permit_writes": False},
        {"batch": s.batch + "-wrong"},
        {"site": "unlicensed"},
    ):
        try:
            DatabaseContext(s.model_copy(update=change), settings.project_root)
        except RuntimeError as exc:
            assert "mismatch" in str(exc)
        else:
            raise AssertionError("invalid permit accepted")
    print("wrong batch, site and disabled local permit refused")
    app = build_app(settings)
    ctx = settings.store
    with psycopg.connect(autocommit=True) as admin:
        assert admin.info.dbname == s.database
        assert admin.execute("SELECT site,batch,writable FROM ops.site").fetchall() == [
            (s.site, s.batch, True)
        ]
        with ctx.engine.connect() as conn:
            assert not conn.scalar(
                text("SELECT has_table_privilege(current_user,'ops.site','update')")
            )
            assert not conn.scalar(
                text("SELECT has_schema_privilege(current_user,'app','create')")
            )
        nonce = secrets.token_bytes(32)
        try:
            with ctx.engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO authn.request_limits VALUES(:key,now())"),
                    dict(key=nonce),
                )
                conn.connection.driver_connection.close()
        except DBAPIError as exc:
            assert failure(exc) == "unknown_commit", failure(exc)
        else:
            raise AssertionError("faulted connection committed")
        assert not admin.execute(
            "SELECT 1 FROM authn.request_limits WHERE bucket=%s", (nonce,)
        ).fetchone()
        print("API role restricted, disconnected transaction classified and reconciled")
        with TestClient(app, base_url="https://great-assistant.com") as client:
            probe = app.state.web_auth_store.create_probe_session()
            client.cookies.set(COOKIE, probe)
            endpoint = "/api/v1/health"
            try:
                assert client.get(endpoint).status_code == 200
                admin.execute("UPDATE ops.site SET writable=false")
                res = client.get(endpoint)
                assert res.status_code == 503 and "set-cookie" not in res.headers, (
                    res.status_code
                )
                assert res.headers["retry-after"] == "30"
            finally:
                admin.execute("UPDATE ops.site SET writable=true")
                admin.execute(
                    "DELETE FROM authn.session WHERE token=%s", (token_hash(probe),)
                )
            print("server-side permit revoked, no session deletion")
        # A lost leader cannot use pooled connections, even if its API process lives on.
        try:
            with ctx.engine.begin() as conn:
                conn.execute(text("SELECT 1"))
        except PermitLost:
            pass
        else:
            raise AssertionError("former API owner could start a transaction")
        print("old API owner fenced after shutdown")
    ctx.engine.dispose()


if __name__ == "__main__":
    check(AppSettings.load(Path(sys.argv[1]), {}))
