"""Writing rules per world mode, and the fixed script format."""
from __future__ import annotations

from typing import Any


SKIP_KEYS = {"name_key", "created_at", "updated_at", "images", "image_location", "canon_status",
             "created_by_story", "voice_reference", "voice_preview", "checkpoint", "source"}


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


# ---- script: one fixed, line-numbered format for humans and models ------------------

def script_text(sp, names: dict[str, str], ends: dict[str, str] | None = None) -> str:
    """SCENE / PRESENT / ACTION / L1.. lines. Line IDs are SCENE_001:L1 etc. and match line_timings."""
    ends = ends or {}
    out = [f"TITLE: {sp.title}", f"WORLD: {sp.world_id}", ""]
    for n, sc in enumerate(sp.scenes, start=1):
        present = ", ".join(f"{c} ({names.get(c, c)})" for c in sc.character_ids) or "nobody"
        out.append(f"SCENE {n} [{sc.scene_id}] {sc.location.upper()} - {sc.time_of_day.upper()}")
        out.append(f"PRESENT: {present}")
        out.append(f"ACTION: {sc.action}")
        for i, d in enumerate(sc.dialogues, start=1):
            who = "NARRATOR" if d.character_id == "NARRATOR" else f"{d.character_id} ({names.get(d.character_id, d.character_id)})"
            where = "on screen" if d.on_screen else "off screen"
            out.append(f"  L{i} {who} [{d.emotion}, {where}]: \"{d.text}\"")
        out.append(f"SETTING: {sc.environment}. Props: {', '.join(sc.props) or 'none'}.")
        out.append(f"CAMERA: {sc.camera_notes}. MOOD: {sc.mood}. SOUND: {sc.sound}. MUSIC: {sc.music}")
        if ends.get(sc.scene_id):
            out.append(f"ENDS WITH: {ends[sc.scene_id]}")
        out.append("")
    return "\n".join(out)
