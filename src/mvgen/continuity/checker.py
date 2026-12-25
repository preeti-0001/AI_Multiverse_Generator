"""Hard continuity checks in Python. The LLM only adds soft notes (warnings).

Checked here:
  - every character exists (or was created for this story) and speakers are in their scene
  - dead characters (status "dead" or a death event) never appear
  - the world's forbidden_terms never appear in its scenes
  - characters with world_locked: true never leave their world
  - with the global requires_crossing rule, a character outside their home world needs
    a 'travel' event into this world, or must be an alternate version native to it
  - first-milestone limits (scenes, characters, lines)
  - realistic mode: supernatural words in a world without magic (warning)
"""
from __future__ import annotations

import re

from ..config import Settings
from ..store import Store
from ..story.models import ContinuityFinding, Screenplay

NARRATOR = "NARRATOR"
SUPERNATURAL = ("magic", "spell", "teleport", "superpower", "telepathy", "telepathic", "wizard", "witchcraft",
                "levitate", "levitates", "resurrect", "resurrects", "invisible")


def _scene_text(scene) -> str:
    parts = [scene.action, scene.environment, scene.camera_notes, scene.mood, scene.sound, *scene.props]
    parts += [d.text for d in scene.dialogues]
    return " ".join(parts).lower()


def check(
    settings: Settings, store: Store, screenplay: Screenplay, world: dict, cast: list[dict], story_id: str | None = None
) -> list[ContinuityFinding]:
    world_id = screenplay.world_id
    findings: list[ContinuityFinding] = []

    def add(level: str, check: str, message: str, scene_id: str | None = None) -> None:
        findings.append(ContinuityFinding(level=level, check=check, scene_id=scene_id, message=message))

    cast_ids = {m["character_id"] for m in cast}
    new_ids = {m["character_id"] for m in cast if m.get("is_new")}

    seen: set[str] = set()
    for scene in screenplay.scenes:
        if scene.scene_id in seen:
            add("error", "scene_order", f"duplicate scene ID {scene.scene_id}", scene.scene_id)
        seen.add(scene.scene_id)
    if len(screenplay.scenes) > settings.story.max_scenes:
        add("error", "milestone_limits", f"{len(screenplay.scenes)} scenes; limit is {settings.story.max_scenes}")

    all_ids: set[str] = set()
    for scene in screenplay.scenes:
        all_ids.update(scene.character_ids)
        for cid in scene.character_ids:
            if cid not in cast_ids:
                add("error", "character_exists", f"{cid} is not in the cast", scene.scene_id)
        for line in scene.dialogues:
            if line.character_id != NARRATOR and line.character_id not in scene.character_ids:
                add("error", "dialogue_speaker", f"{line.character_id} speaks but is not in the scene", scene.scene_id)
        if len(scene.dialogues) > settings.story.max_dialogue_lines_per_scene:
            add("warning", "milestone_limits",
                f"{len(scene.dialogues)} lines; limit is {settings.story.max_dialogue_lines_per_scene}", scene.scene_id)
    if len(all_ids) > settings.story.max_characters:
        add("error", "milestone_limits", f"{len(all_ids)} characters; limit is {settings.story.max_characters}")

    docs = {cid: store.character(cid) for cid in all_ids}
    dead = {e["character_id"] for e in store.events(character_ids=list(all_ids), limit=1000) if e["kind"] == "death"}
    travel = {(e.get("character_id"), e.get("world_id"))
              for e in store.events(character_ids=list(all_ids), limit=1000) if e["kind"] == "travel"}
    crossing_rule = any(r.get("rule_type") == "requires_crossing" for r in store.reference("rules"))

    for cid in sorted(all_ids):
        doc = docs.get(cid)
        if not doc:
            continue
        if cid in dead or doc.get("status") == "dead":
            add("error", "character_dead", f"{cid} {doc['name']} is dead in the canon")
        home = doc.get("world_id")
        if home and home != world_id:
            if doc.get("world_locked"):
                add("error", "character_world_locked", f"{cid} never leaves world {home}")
            elif (cid, world_id) not in travel:
                level = "error" if crossing_rule else "warning"
                add(level, "requires_crossing",
                    f"{cid} belongs to {home}; appearing in {world_id} needs a crossing event or an alternate version")

    for term in world.get("forbidden_terms", []):
        pattern = re.compile(r"\b" + re.escape(term.lower()) + r"\b")
        for scene in screenplay.scenes:
            if pattern.search(_scene_text(scene)):
                add("error", "world_forbids", f"'{term}' does not exist in {world.get('name', world_id)}", scene.scene_id)

    magic = str(world.get("magic") or "").strip().lower()
    if settings.story.mode == "realistic" and magic in ("", "none", "no magic", "n/a"):
        for word in SUPERNATURAL:
            pattern = re.compile(r"\b" + word + r"\b")
            for scene in screenplay.scenes:
                if pattern.search(_scene_text(scene)):
                    add("warning", "realism", f"'{word}' in a world without magic (realistic mode)", scene.scene_id)

    for cid in sorted(new_ids & all_ids):
        add("info", "new_character", f"{cid} was created for this story and becomes canon when the episode is approved")
    return findings


def passed(findings: list[ContinuityFinding]) -> bool:
    return not any(f.level == "error" for f in findings)
