"""Short, fixed-format text about worlds, characters, places and stories for prompts.

The model only ever sees these summaries, never whole documents: that keeps every prompt small
enough for a 4B model's context, and the same facts are always worded the same way.
"""
from __future__ import annotations

import json
from typing import Any

from ..story.context import mode_rules
from .presets import basics_text

NONE = "(none)"


def world_brief(w: dict, full: bool = False) -> str:
    cal = w.get("calendar") or {}
    lines = [f"World {w['world_id']} = {w.get('name', '')}", w.get("summary", ""), basics_text(w.get("basics") or {})]
    if cal:
        lines.append(f"Calendar: {cal.get('name', '')}; the current year is {cal.get('current_year', '')}.")
    if w.get("rules"):
        lines.append("Rules that are never broken:\n" + "\n".join(f"- {r}" for r in w["rules"]))
    sp = w.get("main_species") or {}
    if sp:
        others = ", ".join(s.get("name", "") for s in w.get("other_species") or [])
        lines.append(f"Main species: {sp.get('name', '')}: {sp.get('description', '')}"
                     + (f" Other species: {others}." if others else ""))
    if w.get("regions"):
        lines.append("Regions: " + "; ".join(f"{r['name']} ({r.get('kind', '')}, {r.get('terrain', '')})"
                                             for r in w["regions"]))
    if full and w.get("factions"):
        lines.append("Factions: " + "; ".join(f"{f['name']}: {f.get('goal', '')}" for f in w["factions"]))
    return "\n".join(x for x in lines if x)


def writing_rules(w: dict) -> str:
    return mode_rules(w.get("mode", "stylized"))


def character_line(c: dict, with_wardrobe: bool = False) -> str:
    link = c.get("linked_from") or {}
    extra = f" ({link.get('kind', 'linked')} from {link.get('character_id')})" if link else ""
    line = (f"- {c['character_id']} {c['name']}{extra}: {c.get('role', '')}, {c.get('species', '')}, "
            f"{c.get('gender', '')}, age {c.get('age', '?')}, {c.get('status', 'alive')}. "
            f"Personality: {c.get('personality', '')}")
    if with_wardrobe:
        outfits = "; ".join(f"{o['outfit_id']} = {o['name']}" for o in c.get("wardrobe") or [])
        line += f"\n  outfits: {outfits or 'none yet'}"
    return line


def characters_text(chars: list[dict], with_wardrobe: bool = False) -> str:
    return "\n".join(character_line(c, with_wardrobe) for c in chars) or NONE


def place_line(p: dict) -> str:
    return f"- {p['place_id']} {p['name']} ({p.get('kind', '')}, {p.get('region', '')}): {p.get('description', '')}"


def places_text(places: list[dict]) -> str:
    return "\n".join(place_line(p) for p in places) or NONE


def relic_line(r: dict) -> str:
    owner = f", owned by {r['owner']}" if r.get("owner") else ""
    return f"- {r['relic_id']} {r['name']}{owner}: {r.get('description', '')}"


def relics_text(relics: list[dict]) -> str:
    return "\n".join(relic_line(r) for r in relics) or NONE


def outline_text(o: dict) -> str:
    if not o:
        return NONE
    eps = "\n".join(f"  {i}. {e.get('title', '')}: {e.get('summary', '')}"
                    for i, e in enumerate(o.get("episodes") or [], start=1))
    return (f"Title: {o.get('title', '')}\nLogline: {o.get('logline', '')}\nTone: {o.get('tone', '')}\n"
            f"Synopsis: {o.get('synopsis', '')}\nBeginning: {o.get('beginning', '')}\nMiddle: {o.get('middle', '')}\n"
            f"Ending: {o.get('ending', '')}\nEpisodes:\n{eps}")


def stories_text(stories: list[dict]) -> str:
    out = []
    for s in stories:
        o = s.get("outline") or {}
        out.append(f"- {s['story_id']} {o.get('title') or s.get('title', '')}: {o.get('logline', '') or s.get('idea', '')}"
                   + (f" Summary so far: {s['summary']}" if s.get("summary") else ""))
    return "\n".join(out) or NONE


def revision_block(note: str, previous: Any = None) -> str:
    if not (note or "").strip():
        return NONE
    lines = ["The creator asked for these changes. Apply them exactly and keep everything else as it was:",
             f"- {note.strip()}"]
    if previous:
        prev = previous if isinstance(previous, str) else json.dumps(previous, ensure_ascii=False, indent=1)
        lines += ["", "Previous version:", prev.strip()[:6000]]
    return "\n".join(lines)
