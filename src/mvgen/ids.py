"""Unique, never-reused IDs backed by the database."""
from __future__ import annotations

import re
import sqlite3

_ID_RE = re.compile(r"^(?P<prefix>[A-Z]+)_(?P<num>\d+)$")


def _max_existing(conn: sqlite3.Connection, prefix: str) -> int:
    """Highest number already used with this prefix anywhere we store IDs."""
    best = 0
    queries = [
        "SELECT record_id AS id FROM kb_records",
        "SELECT character_id AS id FROM characters",
        "SELECT story_id AS id FROM stories",
    ]
    for q in queries:
        for row in conn.execute(q):
            m = _ID_RE.match(row["id"] or "")
            if m and m.group("prefix") == prefix:
                best = max(best, int(m.group("num")))
    return best


def next_id(conn: sqlite3.Connection, prefix: str, width: int = 4) -> str:
    """Next ID like CHAR_0007. Must be called inside a transaction or followed by commit."""
    prefix = prefix.upper()
    row = conn.execute("SELECT value FROM id_counters WHERE prefix = ?", (prefix,)).fetchone()
    current = row["value"] if row else 0
    value = max(current, _max_existing(conn, prefix)) + 1
    conn.execute(
        "INSERT INTO id_counters(prefix, value) VALUES (?, ?) "
        "ON CONFLICT(prefix) DO UPDATE SET value = excluded.value",
        (prefix, value),
    )
    return f"{prefix}_{value:0{width}d}"
