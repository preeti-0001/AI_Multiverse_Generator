"""Import the seed CSVs into SQLite, and export the canonical tables back to CSV."""
from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

from .. import db
from ..config import Settings
from .checks import Issue, check_tables, has_errors
from .loader import KBTable, load_tables


class ImportRefused(RuntimeError):
    pass


def check(settings: Settings) -> tuple[dict[str, KBTable], list[Issue]]:
    tables = load_tables(settings.path("knowledge_base"), settings.kb_schema)
    return tables, check_tables(tables)


def import_seed(settings: Settings, conn: sqlite3.Connection, force: bool = False) -> list[Issue]:
    """Validate the CSVs and load them. Refuses to overwrite story-added data unless force."""
    tables, issues = check(settings)
    if has_errors(issues):
        return issues

    db.init_db(conn)
    if db.get_meta(conn, "seed_imported_at") and not force:
        raise ImportRefused(
            "The database already holds an imported knowledge base. Re-importing replaces "
            "seed rows and keeps story-added rows; pass --force to do it."
        )

    with db.transaction(conn):
        conn.execute("DELETE FROM kb_records WHERE source = 'seed'")
        conn.execute("DELETE FROM characters WHERE source = 'seed'")
        for name, t in tables.items():
            for row in t.rows:
                conn.execute(
                    "INSERT OR REPLACE INTO kb_records(table_name, record_id, name, data, source) "
                    "VALUES (?, ?, ?, ?, 'seed')",
                    (name, t.row_id(row), t.row_name(row), json.dumps(row, ensure_ascii=False)),
                )
        _load_characters(conn, tables["characters"])
        db.set_meta(conn, "seed_imported_at", db.now())
    return issues


def _load_characters(conn: sqlite3.Connection, t: KBTable) -> None:
    s = t.schema
    # Insert originals first so the original_id foreign key resolves.
    rows = sorted(t.rows, key=lambda r: bool(s.original_column and r.get(s.original_column)))
    for row in rows:
        conn.execute(
            "INSERT OR REPLACE INTO characters(character_id, name, world_id, original_id, status, profile, source) "
            "VALUES (?, ?, ?, ?, ?, ?, 'seed')",
            (
                t.row_id(row),
                t.row_name(row),
                (row.get(s.world_column) or None) if s.world_column else None,
                (row.get(s.original_column) or None) if s.original_column else None,
                ((row.get(s.status_column) or "alive") if s.status_column else "alive").lower(),
                json.dumps(row, ensure_ascii=False),
            ),
        )


def export(settings: Settings, conn: sqlite3.Connection) -> list[Path]:
    """Write every KB table (seed + approved story additions) to data/exports/."""
    out_dir = settings.path("exports")
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    names = [r["table_name"] for r in conn.execute("SELECT DISTINCT table_name FROM kb_records")]
    for name in names:
        rows = db.records(conn, name)
        columns: list[str] = []
        for r in rows:
            for k in r:
                if not k.startswith("_") and k not in columns:
                    columns.append(k)
        path = out_dir / f"{name}.csv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({c: r.get(c, "") for c in columns})
        written.append(path)
    return written
