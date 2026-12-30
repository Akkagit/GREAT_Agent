"""Fast invariants. The real two-connection suite lives in scripts/pg_rehearsal.py."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from great_agent.pg.identity import join_identity, split_identity
from great_agent.pg.migrate import TABLES, checksum, order
from great_agent.pg.runtime import bind, failure
from great_agent.pg.search import tokens, vector
from sqlalchemy.exc import TimeoutError


@pytest.mark.parametrize("message", ["中文\nGNSS", 'C2I "B2b"', r"literal \u0000"])
@pytest.mark.parametrize("flags", range(8))
def test_identity_bytes(message, flags):
    value = message
    for bit, (tag, item) in enumerate(
        [
            ("execution", "E"),
            ("settings", {"depth": "quick"}),
            ("skills", [{"id": "A", "version_id": "1"}]),
        ]
    ):
        if flags & (1 << bit):
            value = "\0" + tag + ":" + json.dumps([value, item], ensure_ascii=False)
    assert join_identity(*split_identity(value)).encode() == value.encode()


@pytest.mark.parametrize(
    "bad",
    [
        "a\0b",
        "\0unknown:[]",
        "\0execution:{}",
        '\0skills:["m",1]',
        '\0settings:["\\u0000bad",{}]',
        '\0execution:["\\u0000skills:[\\"m\\",[]]","x"]',
    ],
)
def test_reject_corruption(bad):
    with pytest.raises(ValueError):
        split_identity(bad)


def test_contract_and_utc():
    tabs = list(order(TABLES))
    assert len(tabs) == len(set(tabs)) == 108
    assert (
        tabs.index("knowledge_documents")
        < tabs.index("knowledge_jobs")
        < tabs.index("knowledge_versions")
    )
    now = datetime(2026, 12, 31, 16, 0, 0, 1, tzinfo=timezone.utc)
    local = now.astimezone(timezone(timedelta(hours=8)))

    def digest(v):
        return checksum("account", [{"id": 1, "value": v}])

    assert digest(local) == digest(now)
    assert digest(1) != digest("1") != digest(True)
    assert failure(TimeoutError()) == "busy"


def test_placeholders_are_only_parameters():
    stmt, params = bind("SELECT '?' AS example, ? AS bound /* ? */", ["x' OR true --"])
    assert "OR true" not in str(stmt) and params == {"p0": "x' OR true --"}
    with pytest.raises(ValueError):
        bind("SELECT '?'", [3])


def test_tokens_and_bad_vectors():
    exact, _, pairs = tokens("PPP-B2b PPP-AR BDS-3 C2I C1P 精密定位")
    assert exact.split() == ["pppb2b", "pppar", "bds3", "c2i", "c1p"]
    assert pairs == "精密 密定 定位"
    for v in ([0.0] * 384, [1.0] * 383, [float("nan")] * 384):
        with pytest.raises(ValueError):
            vector(v)
