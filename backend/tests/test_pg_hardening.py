"""Portable regressions. check_pg.sh repeats these checks against PostgreSQL 18."""

import secrets
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest
from great_agent.connectors.models import ConnectorError, digest
from great_agent.connectors.repository import ConnectorRepository
from great_agent.pg.runtime import LockMetrics, unique_violation
from great_agent.pg.search import query_parts
from great_agent.registration_sms import RegistrationSms, SmsError
from sqlalchemy.exc import IntegrityError


def test_two_preapproved_devices_replay_and_collision(tmp_path):
    repo = ConnectorRepository(tmp_path / "app.db")
    owner = "account:1"
    token = secrets.token_urlsafe(32)

    def approve():
        pending = repo.begin_authorization(
            installation_id=str(uuid4()),
            name="client",
            platform="windows-x64",
            version="1.5.1",
            token_commitment=digest(token),
        )
        repo.lookup_authorization(owner, pending["user_code"])
        repo.approve_authorization(owner, pending["request_id"])
        return pending["device_code"]

    a, b = approve(), approve()
    first = repo.activate(a, token)
    assert repo.activate(a, token) == first
    with pytest.raises(ConnectorError) as caught:
        repo.activate(b, token)
    assert (caught.value.status_code, caught.value.code) == (409, "TOKEN_ALREADY_BOUND")
    with repo.db() as db:
        assert db.execute("SELECT count(*) FROM connector_devices").fetchone()[0] == 1


@pytest.mark.parametrize(
    "state,idx,matched",
    [
        ("23505", "uq_account_1", True),
        ("23505", "account_pkey", False),
        ("23503", "uq_account_1", False),
        ("23514", "uq_account_1", False),
    ],
)
def test_exact_constraint_only(state, idx, matched):
    err = IntegrityError(
        "",
        {},
        SimpleNamespace(sqlstate=state, diag=SimpleNamespace(constraint_name=idx)),
    )
    assert unique_violation(err, "uq_account_1", "account.username") is matched


def test_phone_constraints_remain_distinct():
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE registration_phone(phone BLOB PRIMARY KEY, account_id INTEGER UNIQUE, verified_at INTEGER);
            CREATE TABLE account_phone_tail(account_id INTEGER PRIMARY KEY, tail TEXT);
            CREATE TABLE account_invitation(phone BLOB PRIMARY KEY);
        """)

        def bind(phone, uid):
            RegistrationSms.bind_verified(db, phone, "13000000000", uid, 1)

        bind(b"first", 1)
        for phone, uid, code in [
            (b"first", 2, "PHONE_BOUND"),
            (b"second", 1, "ACCOUNT_PHONE_BOUND"),
        ]:
            with pytest.raises(SmsError) as caught:
                bind(phone, uid)
            assert (caught.value.status_code, caught.value.code) == (409, code)


@pytest.mark.parametrize(
    "original,alias",
    [
        ("精密单点定位", "ppp"),
        ("卫星轨道", "orbit"),
        ("卫星钟差", "clock"),
        ("电离层", "ionospheric"),
        ("对流层", "troposphere"),
        ("北斗", "beidou"),
        ("模糊度固定", "ambiguity <-> resolution"),
        ("PPP-B2b", "pppb2b"),
        ("clock", "卫星 <-> 星钟 <-> 钟差"),
        ("宽巷", "wide <-> lane"),
        ("周跳", "cycle <-> slip"),
        ("载波相位", "carrier <-> phase"),
        ("实时多频", "real <-> time"),
        ("BDS-3", "bds <-> 3"),
    ],
)
def test_lexical_aliases(original, alias):
    expression, _ = query_parts(original)
    assert alias in expression


def test_punctuation_and_single_char_bounds():
    assert query_parts("钟") == ("", ["钟"])
    assert query_parts("A | !*& 鍾 海 差 钟 星 钟")[1] == ["鍾", "海", "差", "钟"]
    assert query_parts("bdsx")[0] == "bdsx"
    assert (
        query_parts("What are the raw GNSS observations?")[0]
        == "raw | gnss | observations"
    )
    assert query_parts("in")[0] == "in"
    assert query_parts("'|!& :()")[0] == ""
    assert (
        len(query_parts(" ".join(str(n) for n in range(1000)))[0].split(" | ")) <= 128
    )


def test_lock_metrics_bound_sample_not_count():
    metrics = LockMetrics()
    for i in range(600):
        metrics.record("writer.wait", i / 10)
    assert metrics.snapshot()["writer.wait"] == {
        "count": 600,
        "p95_ms": 57.4,
        "max_ms": 59.9,
    }
    assert len(metrics.samples["writer.wait"]) == 512
