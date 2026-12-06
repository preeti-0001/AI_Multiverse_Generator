"""Builds the slice of the knowledge base a prompt needs, instead of whole CSVs."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .. import db
from ..config import Settings
from .models import Selection


def compact(row: dict[str, Any], skip: tuple[str, ...] = ()) -> str:
    """One KB row as 'key: value; key: value', skipping empties and internal keys."""
    parts = [
        f"{k}: {v}"
        for k, v in row.items()
        if not k.startswith("_") and k not in skip and str(v).strip()
    ]
    return "; ".join(parts)


def world_characters(settings: Settings, conn: sqlite3.Connection, world_id: str) -> list[sqlite3.Row]:
    limit = settings.story.max_context_characters
    return conn.execute(
        "SELECT * FROM characters WHERE world_id = ? OR world_id IS NULL OR world_id = '' "
        "ORDER BY (status = 'alive') DESC, character_id LIMIT ?",
        (world_id, limit),
    ).fetchall()


def cast_text(chars: list[sqlite3.Row]) -> str:
    if not chars:
        return "(no existing characters in this world)"
    lines = []
    for c in chars:
        profile = json.loads(c["profile"] or "{}")
        extra = f" (alternate of {c['original_id']})" if c["original_id"] else ""
        lines.append(f"- {c['character_id']} {c['name']} [{c['status']}]{extra}: {compact(profile)}")
    return "\n".join(lines)


def relevant_rules(settings: Settings, conn: sqlite3.Connection, world_id: str, char_ids: list[str]) -> list[dict]:
    s = settings.kb_schema.table("continuity_rules")
    out = []
    for r in db.records(conn, "continuity_rules"):
        subject = (r.get(s.subject_column) or "").strip() if s.subject_column else ""
        if not subject or subject in ("*", world_id) or subject in char_ids:
            out.append(r)
    return out


def rules_text(rules: list[dict]) -> str:
    return "\n".join(f"- {compact(r)}" for r in rules) or "(none)"


def events_text(settings: Settings, conn: sqlite3.Connection, world_id: str, char_ids: list[str]) -> str:
    marks = ",".join("?" * len(char_ids)) or "''"
    rows = conn.execute(
        f"SELECT * FROM events WHERE world_id = ? OR character_id IN ({marks}) ORDER BY seq DESC, event_id DESC LIMIT ?",
        (world_id, *char_ids, settings.story.max_context_events),
    ).fetchall()
    if not rows:
        return "(no recorded events yet)"
    return "\n".join(
        f"- [{r['story_id'] or 'seed'}] {r['character_id'] or ''} {r['kind']}: {r['detail']}" for r in reversed(rows)
    )


def selection_text(conn: sqlite3.Connection, sel: Selection) -> str:
    world = db.record(conn, "worlds", sel.world_id) or {}
    genre = db.record(conn, "genres_formats", sel.genre_id) or {}
    theme = db.record(conn, "themes", sel.theme_id) or {}
    lines = [
        f"World {sel.world_id} {sel.world_name}: {compact(world)}",
        f"Genre {sel.genre_id} {sel.genre_name}: {compact(genre)}",
        f"Theme {sel.theme_id} {sel.theme_name}: {compact(theme)}",
    ]
    if sel.format_id:
        fmt = db.record(conn, "genres_formats", sel.format_id) or {}
        lines.append(f"Format {sel.format_id} {sel.format_name}: {compact(fmt)}")
    return "\n".join(lines)


def start_idea_text(conn: sqlite3.Connection, sel: Selection) -> str:
    if not sel.start_idea_id:
        return "(none)"
    idea = db.record(conn, "start_here", sel.start_idea_id) or {}
    return compact(idea) or "(none)"


def planner_text(conn: sqlite3.Connection) -> str:
    rows = db.records(conn, "story_planner")
    return "\n".join(f"- {r['_name']}: {compact(r)}" for r in rows) or "(none)"
