"""SQLite: the canonical store once the seed CSVs are imported."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Every seed row from every CSV, with all its columns as JSON.
CREATE TABLE IF NOT EXISTS kb_records (
    table_name TEXT NOT NULL,
    record_id  TEXT NOT NULL,
    name       TEXT NOT NULL,
    data       TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'seed',   -- 'seed' or a story ID
    PRIMARY KEY (table_name, record_id)
);

CREATE TABLE IF NOT EXISTS characters (
    character_id TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    world_id     TEXT,
    original_id  TEXT,                         -- alternate selves point to their original
    status       TEXT NOT NULL DEFAULT 'alive',
    profile      TEXT NOT NULL DEFAULT '{}',
    source       TEXT NOT NULL DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS relationships (
    from_id  TEXT NOT NULL,
    to_id    TEXT NOT NULL,
    kind     TEXT NOT NULL,
    story_id TEXT,
    PRIMARY KEY (from_id, to_id, kind)
);

-- Continuity ledger: what happened, to whom, where, in what order.
CREATE TABLE IF NOT EXISTS events (
    event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    story_id     TEXT,
    world_id     TEXT,
    seq          INTEGER NOT NULL DEFAULT 0,   -- in-world order within the world
    character_id TEXT,
    kind         TEXT NOT NULL,               -- death, injury, travel, reveal, ...
    detail       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS stories (
    story_id    TEXT PRIMARY KEY,
    status      TEXT NOT NULL DEFAULT 'created',
    world_id    TEXT,
    genre_id    TEXT,
    theme_id    TEXT,
    format_id   TEXT,
    title       TEXT,
    created_at  TEXT NOT NULL,
    approved_at TEXT
);

CREATE TABLE IF NOT EXISTS stage_runs (
    story_id    TEXT NOT NULL,
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL,                -- running, done, failed
    input_hash  TEXT NOT NULL DEFAULT '',
    outputs     TEXT NOT NULL DEFAULT '[]',
    error       TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    started_at  TEXT,
    finished_at TEXT,
    PRIMARY KEY (story_id, stage)
);

CREATE TABLE IF NOT EXISTS kb_changes (
    story_id   TEXT PRIMARY KEY,
    changes    TEXT NOT NULL,
    applied    INTEGER NOT NULL DEFAULT 0,
    applied_at TEXT
);

CREATE TABLE IF NOT EXISTS id_counters (
    prefix TEXT PRIMARY KEY,
    value  INTEGER NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def records(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    """All KB rows of one table as dicts: {'id', 'name', **columns}."""
    rows = conn.execute(
        "SELECT record_id, name, data FROM kb_records WHERE table_name = ? ORDER BY record_id",
        (table,),
    ).fetchall()
    out = []
    for r in rows:
        item = json.loads(r["data"])
        item["_id"] = r["record_id"]
        item["_name"] = r["name"]
        out.append(item)
    return out


def record(conn: sqlite3.Connection, table: str, record_id: str) -> dict[str, Any] | None:
    r = conn.execute(
        "SELECT record_id, name, data FROM kb_records WHERE table_name = ? AND record_id = ?",
        (table, record_id),
    ).fetchone()
    if not r:
        return None
    item = json.loads(r["data"])
    item["_id"] = r["record_id"]
    item["_name"] = r["name"]
    return item
