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


# ---- story mode ------------------------------------------------------------------

REALISTIC_RULES = """Realistic mode. The story must be believable:
- Every event has a visible cause; nothing is solved by luck, coincidence or a sudden new power.
- People act on clear, human motives and react the way real people would (fear, doubt, hesitation).
- Physics, time and distance are respected: nobody is in two places at once, travel takes time,
  injuries and losses have lasting consequences.
- Only the world's stated technology exists. No magic, spells, superpowers or monsters unless the
  world's description says they are real; otherwise they are at most rumours or beliefs.
- Dialogue sounds like real people: short, natural sentences; no speeches, no exposition dumps.
- Keep names, ages, looks, places and the timeline exactly as given. Never rename anyone."""

STYLIZED_RULES = """Stylized mode. The story may be fantastical, but it follows its own world's rules,
keeps cause and effect clear, and keeps names, looks, places and the timeline exactly as given."""


def mode_rules(mode: str) -> str:
    return REALISTIC_RULES if mode == "realistic" else STYLIZED_RULES


def age_text(c: dict, current_year: Any) -> str:
    try:
        return f"age {int(current_year) - int(c['birth_year'])}"
    except (KeyError, TypeError, ValueError):
        return "age unknown"


# ---- story bible: the fixed facts every later prompt repeats ----------------------

def story_bible(mode: str, world: dict, plan: dict, chars: list[dict], roles: dict[str, str]) -> str:
    """Plain, fixed-format reference. Every scene, shot and check prompt gets the same text,
    so the model never has to remember a fact from an earlier call."""
    year = world.get("current_year", "")
    lines = [
        f"# Story bible: {plan.get('title', '')}",
        "",
        "## Rules of writing",
        mode_rules(mode),
        "",
        f"## World {world['world_id']} = {world['name']}",
        f"Year: {year} ({world.get('calendar', '')}). Era: {world.get('era', '')}.",
        f"Technology: {world.get('technology', '')}",
        f"Magic: {world.get('magic', '') or 'none'}",
        "Places:",
        *[f"- {l['name']}: {l['description']}" for l in world.get("key_locations", [])],
        "World rules:",
        *[f"- {r}" for r in world.get("rules", [])],
    ]
    if world.get("forbidden_terms"):
        lines.append(f"Never exists here: {', '.join(world['forbidden_terms'])}")
    lines += ["", "## Characters (use exactly these IDs and names; looks never change)"]
    for c in chars:
        lines.append(
            f"- {c['character_id']} = {c['name']} | {roles.get(c['character_id']) or c.get('role', '')} | "
            f"{c.get('species', '')}, {age_text(c, year)} | {c.get('status', 'alive')}"
        )
        lines.append(f"  looks: {c.get('appearance', '')}")
        lines.append(f"  wears: {c.get('clothing', '')}")
        lines.append(f"  personality: {c.get('personality', '')}")
        if c.get("history"):
            lines.append(f"  history: {c['history']}")
    lines += [
        "", "## Plot (in this order)",
        f"1. Beginning: {plan.get('beginning', '')}",
        *[f"{i}. Turning point: {t}" for i, t in enumerate(plan.get("turning_points", []), start=2)],
        f"{len(plan.get('turning_points', [])) + 2}. Climax: {plan.get('climax', '')}",
        f"{len(plan.get('turning_points', [])) + 3}. Ending: {plan.get('ending', '')}",
        f"Conflict: {plan.get('main_conflict', '')}",
    ]
    if plan.get("connections"):
        lines += ["", "## Links to canon", *[f"- {c}" for c in plan["connections"]]]
    return "\n".join(lines) + "\n"


# ---- script: one fixed, line-numbered format for humans and models ------------------

def script_text(sp, names: dict[str, str], outline=None) -> str:
    """SCENE / PRESENT / ACTION / L1.. lines. Line IDs are SCENE_001:L1 etc. and match line_timings."""
    beats = {o.scene_id: o for o in (outline.scenes if outline else [])}
    out = [f"TITLE: {sp.title}", f"WORLD: {sp.world_id}", ""]
    for n, sc in enumerate(sp.scenes, start=1):
        o = beats.get(sc.scene_id)
        present = ", ".join(f"{c} ({names.get(c, c)})" for c in sc.character_ids) or "nobody"
        out.append(f"SCENE {n} [{sc.scene_id}] {sc.location.upper()} - {sc.time_of_day.upper()}")
        if o and o.beat:
            out.append(f"BEAT: {o.beat}")
        out.append(f"PRESENT: {present}")
        out.append(f"ACTION: {sc.action}")
        for i, d in enumerate(sc.dialogues, start=1):
            who = "NARRATOR" if d.character_id == "NARRATOR" else f"{d.character_id} ({names.get(d.character_id, d.character_id)})"
            where = "on screen" if d.on_screen else "off screen"
            out.append(f"  L{i} {who} [{d.emotion}, {where}]: \"{d.text}\"")
        out.append(f"SETTING: {sc.environment}. Props: {', '.join(sc.props) or 'none'}.")
        out.append(f"CAMERA: {sc.camera_notes}. MOOD: {sc.mood}. SOUND: {sc.sound}. MUSIC: {sc.music}")
        if o and o.ends_with:
            out.append(f"ENDS WITH: {o.ends_with}")
        out.append("")
    return "\n".join(out)
