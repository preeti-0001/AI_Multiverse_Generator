"""Builds the slice of the knowledge base a prompt needs."""
from __future__ import annotations

from typing import Any

from ..store import Store

SKIP_KEYS = {"name_key", "created_at", "updated_at", "images", "image_location", "canon_status",
             "created_by_story", "voice_reference", "checkpoint", "source"}


def compact(row: dict[str, Any], skip: set[str] = SKIP_KEYS) -> str:
    parts = []
    for k, v in row.items():
        if k.startswith("_") or k in skip or v in (None, "", [], {}):
            continue
        if isinstance(v, list):
            v = "; ".join(x if isinstance(x, str) else compact(x) for x in v)
        elif isinstance(v, dict):
            v = compact(v)
        parts.append(f"{k}: {v}")
    return "; ".join(parts)


def world_text(world: dict) -> str:
    sp = world.get("main_species") or {}
    others = ", ".join(f"{s['name']} ({s.get('status', '')})" for s in world.get("other_species", []))
    locs = "; ".join(f"{l['name']}: {l['description']}" for l in world.get("key_locations", []))
    return (
        f"World {world['world_id']} {world['name']}: {world.get('description', '')}\n"
        f"Era: {world.get('era', '')}. Current year: {world.get('current_year', '')} ({world.get('calendar', '')})\n"
        f"Technology: {world.get('technology', '')}\nMagic: {world.get('magic', '')}\n"
        f"Main species: {sp.get('name', '')}: {sp.get('description', '')}\nOther species: {others}\n"
        f"Key locations: {locs}\nRules: {'; '.join(world.get('rules', []))}\n"
        f"Never appears here: {', '.join(world.get('forbidden_terms', []))}"
    )


def worlds_list(worlds: list[dict]) -> str:
    return "\n".join(f"- {w['world_id']} {w['name']}: {w.get('description', '')[:160]}" for w in worlds) or "(none yet)"


def character_line(c: dict) -> str:
    extra = f" (alternate of {c['original_id']})" if c.get("original_id") else ""
    return (
        f"- {c['character_id']} {c['name']} [{c.get('status', 'alive')}]{extra}, {c.get('role', '')}, "
        f"{c.get('species', '')}: {c.get('appearance', '')}; personality: {c.get('personality', '')}; "
        f"history: {c.get('history', '')}"
    )


def cast_text(chars: list[dict]) -> str:
    return "\n".join(character_line(c) for c in chars) or "(no existing characters in this world yet)"


def rules_text(store: Store, world: dict | None) -> str:
    lines = [f"- {r['description']}" for r in store.reference("rules")]
    if world:
        lines += [f"- {world['name']}: {r}" for r in world.get("rules", [])]
        if world.get("forbidden_terms"):
            lines.append(f"- {world['name']} never has: {', '.join(world['forbidden_terms'])}")
    return "\n".join(lines) or "(none)"


def events_text(store: Store, world_id: str, char_ids: list[str], limit: int) -> str:
    rows = store.events(world_id=world_id, character_ids=char_ids, limit=limit)
    return "\n".join(
        f"- [{r.get('story_id') or ''}] {r.get('character_id') or ''} {r['kind']}: {r.get('detail', '')}" for r in rows
    ) or "(no recorded events yet)"


def genre_theme_text(store: Store, sel) -> str:
    genre = store.reference_one("genres", sel.genre_id) or {}
    theme = store.reference_one("themes", sel.theme_id) or {}
    lines = [f"Genre: {sel.genre_name}: {compact(genre)}", f"Theme: {sel.theme_name}: {compact(theme)}"]
    if sel.format_id:
        lines.append(f"Format: {sel.format_name}: {compact(store.reference_one('genres', sel.format_id) or {})}")
    return "\n".join(lines)


def idea_text(store: Store, sel) -> str:
    idea = store.reference_one("start_ideas", sel.start_idea_id) if sel.start_idea_id else None
    return f"{idea['title']}: {idea['prompt']}" if idea else "(none)"


def planner_text(store: Store) -> str:
    return "\n".join(f"- {r['name']}: {r['description']}" for r in store.reference("story_planner")) or "(none)"
