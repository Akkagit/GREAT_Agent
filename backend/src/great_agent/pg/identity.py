"""Round-trip the existing request identity without normalizing the JSON body."""

import json

_TAGS = ("execution", "settings", "skills")


def split_identity(value: str, ceiling: int = 3) -> tuple[int, str, str]:
    if not isinstance(value, str):
        raise ValueError("non-text identity")
    if "\0" not in value:
        return 1, "plain", value
    tag, sep, payload = value[1:].partition(":")
    if (
        not value.startswith("\0")
        or not sep
        or tag not in _TAGS[:ceiling]
        or "\0" in payload
    ):
        raise ValueError("invalid identity envelope")
    pair = json.loads(payload)
    if (
        not isinstance(pair, list)
        or len(pair) != 2
        or not isinstance(pair[1], (str, dict, list)[_TAGS.index(tag)])
    ):
        raise ValueError("invalid identity payload")
    split_identity(pair[0], _TAGS.index(tag))
    return 1, tag, payload


def join_identity(version: int, kind: str, payload: str) -> str:
    raw = payload if kind == "plain" else "\0" + kind + ":" + payload
    if split_identity(raw) != (version, kind, payload):
        raise ValueError("invalid persisted identity")
    return raw
