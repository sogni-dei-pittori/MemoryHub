"""Tag (de)serialization, tolerant of rows written by older versions.

Early releases stored tags as a Python list repr (``['a', 'b']``) instead of
JSON. SQLite's ``json_each`` still parses those, so the filter matches them;
parsing must be equally tolerant or the same note renders without tags.
"""
from __future__ import annotations

import ast
import json


def parse_tags(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(t) for t in raw]
    if not isinstance(raw, str) or not raw.strip():
        return []

    parsed = None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        try:
            parsed = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            return []

    if not isinstance(parsed, list):
        return []
    return [str(t) for t in parsed if isinstance(t, (str, int, float))]


def dump_tags(tags: list[str]) -> str:
    return json.dumps(tags, ensure_ascii=False)
