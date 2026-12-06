"""World / genre / theme / format selection, in Python.

Small models pick the same "random" option again and again, so the choice is a
seeded weighted draw that down-weights recently used options.
"""
from __future__ import annotations

import random
import sqlite3
from typing import Any

from .. import db
from ..config import Settings
from ..kb.loader import split_ids
from .models import Selection


def _weight(row: dict[str, Any], col: str | None) -> float:
    if not col:
        return 1.0
    try:
        w = float(row.get(col) or 1.0)
    except ValueError:
        return 1.0
    return max(w, 0.0)


def _recent(conn: sqlite3.Connection, column: str, window: int) -> list[str]:
    rows = conn.execute(
        f"SELECT {column} AS v FROM stories WHERE {column} IS NOT NULL ORDER BY created_at DESC LIMIT ?",
        (window,),
    ).fetchall()
    return [r["v"] for r in rows]


def _pick(
    rng: random.Random, rows: list[dict[str, Any]], weight_col: str | None, recent: list[str], penalty: float
) -> dict[str, Any]:
    if not rows:
        raise ValueError("nothing to choose from")
    weights = []
    for r in rows:
        w = _weight(r, weight_col)
        w *= penalty ** recent.count(r["_id"])
        weights.append(w)
    if sum(weights) <= 0:
        weights = [1.0] * len(rows)
    return rng.choices(rows, weights=weights, k=1)[0]


def select(settings: Settings, conn: sqlite3.Connection, seed: int) -> Selection:
    rng = random.Random(seed)
    schema = settings.kb_schema
    window, penalty = settings.story.recent_window, settings.story.repeat_penalty

    worlds = db.records(conn, "worlds")
    w_schema = schema.table("worlds")
    world = _pick(rng, worlds, w_schema.weight_column, _recent(conn, "world_id", window), penalty)

    gf_schema = schema.table("genres_formats")
    gf = db.records(conn, "genres_formats")
    kind_col = gf_schema.kind_column
    if kind_col and any(kind_col in r for r in gf):
        genres = [r for r in gf if (r.get(kind_col) or "").lower() == "genre"]
        formats = [r for r in gf if (r.get(kind_col) or "").lower() == "format"]
    else:
        genres, formats = gf, []

    allowed_col = w_schema.allowed_genres_column
    allowed = split_ids(world.get(allowed_col, "")) if allowed_col else []
    if allowed:
        filtered = [g for g in genres if g["_id"] in allowed]
        genres = filtered or genres

    genre = _pick(rng, genres, gf_schema.weight_column, _recent(conn, "genre_id", window), penalty)
    fmt = (
        _pick(rng, formats, gf_schema.weight_column, _recent(conn, "format_id", window), penalty)
        if formats
        else None
    )
    themes = db.records(conn, "themes")
    theme = _pick(
        rng, themes, schema.table("themes").weight_column, _recent(conn, "theme_id", window), penalty
    )
    ideas = db.records(conn, "start_here")
    idea_world_col = schema.table("start_here").world_column
    if idea_world_col:
        matching = [i for i in ideas if (i.get(idea_world_col) or "") == world["_id"]]
        ideas = matching or [i for i in ideas if not i.get(idea_world_col)] or ideas
    idea = rng.choice(ideas) if ideas else None

    return Selection(
        seed=seed,
        world_id=world["_id"],
        world_name=world["_name"],
        genre_id=genre["_id"],
        genre_name=genre["_name"],
        theme_id=theme["_id"],
        theme_name=theme["_name"],
        format_id=fmt["_id"] if fmt else None,
        format_name=fmt["_name"] if fmt else None,
        start_idea_id=idea["_id"] if idea else None,
    )
