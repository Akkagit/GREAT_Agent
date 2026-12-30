"""A profile change affects new generations, never the contents of existing ones."""

from unittest.mock import MagicMock

import pytest
from great_agent.pg import lexical_index


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        (None, "bm25-v4"),
        ("bm25-v2", "bm25-v2"),
        ("bm25-v3", "bm25-v3"),
        ("bm25-v4", "bm25-v4"),
    ],
)
def test_new_and_retained_analyzers(monkeypatch, profile, expected):
    key = "GREAT_AGENT_LEXICAL_ANALYZER"
    if profile is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, profile)
    assert lexical_index._new_analyzer() == expected

    for analyzer in ("bm25-v2", "bm25-v3", "bm25-v4"):
        cur = MagicMock()
        cur.__iter__.return_value = [("c", "thermo-\nmeter", "")]
        cur.fetchone.return_value = (1,)
        assert lexical_index._write(cur, 1, "v", analyzer) == 1
        rows = cur.copy.return_value.__enter__.return_value.write_row.call_args_list
        postings = [row.args[0][3] for row in rows if len(row.args[0]) == 5]
        assert "thermo" in postings
        assert ("thermometer" in postings) == (analyzer != "bm25-v2")
