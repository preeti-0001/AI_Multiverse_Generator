"""Hard continuity checks in Python. The LLM only adds soft notes (warnings).

Machine-checkable rule types in Continuity_Rules.csv:
  character_dead          subject=character ID          -> may not appear
  world_forbids           subject=world ID, value=term  -> term may not appear in scenes in that world
  character_world_locked  subject=character ID, value=world ID -> may not appear in other worlds
  requires_crossing       subject=character ID or *     -> appearing outside the home world
                                                            needs a 'travel' event to this world
Rows with any other rule_type are guidance for the LLM.
"""
from __future__ import annotations

import re
import sqlite3

from .. import db
from ..config import Settings
from ..story.models import ContinuityFinding, Plan, Screenplay

HARD_RULE_TYPES = {"character_dead", "world_forbids", "character_world_locked", "requires_crossing"}
NARRATOR = "NARRATOR"


def split_rules(settings: Settings, rules: list[dict]) -> tuple[list[dict], list[dict]]:
    s = settings.kb_schema.table("continuity_rules")
    hard, soft = [], []
    for r in rules:
        rtype = (r.get(s.rule_type_column) or "").strip().lower() if s.rule_type_column else ""
        (hard if rtype in HARD_RULE_TYPES else soft).append(r)
    return hard, soft


def _scene_text(scene) -> str:
    parts = [scene.action, scene.environment, scene.camera_notes, scene.mood, scene.sound, *scene.props]
    parts += [d.text for d in scene.dialogues]
    return " ".join(parts).lower()


def check(
    settings: Settings,
    conn: sqlite3.Connection,
    screenplay: Screenplay,
    plan: Plan,
    new_ids: set[str],
) -> list[ContinuityFinding]:
    s = settings.kb_schema.table("continuity_rules")
    world_id = screenplay.world_id
    findings: list[ContinuityFinding] = []

    def add(level: str, check: str, message: str, scene_id: str | None = None) -> None:
        findings.append(ContinuityFinding(level=level, check=check, scene_id=scene_id, message=message))

    known = {r["character_id"]: r for r in conn.execute("SELECT * FROM characters")}
    dead_events = {
        r["character_id"]
        for r in conn.execute("SELECT character_id FROM events WHERE kind = 'death' AND character_id IS NOT NULL")
    }
    travel = {
        (r["character_id"], r["world_id"])
        for r in conn.execute("SELECT character_id, world_id FROM events WHERE kind = 'travel'")
    }

    # Structure
    seen_scene_ids: set[str] = set()
    for scene in screenplay.scenes:
        if scene.scene_id in seen_scene_ids:
            add("error", "scene_order", f"duplicate scene ID {scene.scene_id}", scene.scene_id)
        seen_scene_ids.add(scene.scene_id)
    if len(screenplay.scenes) > settings.story.max_scenes:
        add("error", "milestone_limits", f"{len(screenplay.scenes)} scenes; limit is {settings.story.max_scenes}")

    planned_ids = {c.character_id for c in plan.characters if c.character_id}
    all_ids: set[str] = set()
    for scene in screenplay.scenes:
        all_ids.update(scene.character_ids)
        for cid in scene.character_ids:
            if cid in new_ids:
                continue
            if cid not in known:
                add("error", "character_exists", f"{cid} is not a known or planned character", scene.scene_id)
            elif cid not in planned_ids:
                add("warning", "character_planned", f"{cid} appears but was not in the plan", scene.scene_id)
        for line in scene.dialogues:
            if line.character_id == NARRATOR:
                continue
            if line.character_id not in scene.character_ids:
                add(
                    "error",
                    "dialogue_speaker",
                    f"{line.character_id} speaks but is not listed in the scene",
                    scene.scene_id,
                )
        if len(scene.dialogues) > settings.story.max_dialogue_lines_per_scene:
            add(
                "warning",
                "milestone_limits",
                f"{len(scene.dialogues)} lines; limit is {settings.story.max_dialogue_lines_per_scene}",
                scene.scene_id,
            )

    if len(all_ids) > settings.story.max_characters:
        add("error", "milestone_limits", f"{len(all_ids)} characters; limit is {settings.story.max_characters}")

    # Status from the ledger and the character table
    for cid in sorted(all_ids & set(known)):
        if cid in dead_events or known[cid]["status"] == "dead":
            add("error", "character_dead", f"{cid} {known[cid]['name']} is dead in the canon")

    # Machine-checkable rules
    hard, _ = split_rules(settings, db.records(conn, "continuity_rules"))
    for rule in hard:
        rtype = (rule.get(s.rule_type_column) or "").strip().lower()
        subject = (rule.get(s.subject_column) or "").strip() if s.subject_column else ""
        value = (rule.get(s.value_column) or "").strip() if s.value_column else ""
        rid = rule["_id"]
        if rtype == "character_dead" and subject in all_ids:
            add("error", f"rule {rid}", f"{subject} may not appear (marked dead)")
        elif rtype == "world_forbids" and subject == world_id and value:
            pattern = re.compile(r"\b" + re.escape(value.lower()) + r"\b")
            for scene in screenplay.scenes:
                if pattern.search(_scene_text(scene)):
                    add("error", f"rule {rid}", f"'{value}' is forbidden in {world_id}", scene.scene_id)
        elif rtype == "character_world_locked" and subject in all_ids and value and value != world_id:
            add("error", f"rule {rid}", f"{subject} is locked to world {value}")
        elif rtype == "requires_crossing":
            targets = all_ids if subject in ("", "*") else ({subject} & all_ids)
            for cid in sorted(targets):
                row = known.get(cid)
                if row and row["world_id"] and row["world_id"] != world_id and (cid, world_id) not in travel:
                    add(
                        "error",
                        f"rule {rid}",
                        f"{cid} belongs to {row['world_id']}; appearing in {world_id} needs a crossing "
                        f"event or an alternate version",
                    )

    # Without an explicit rule, cross-world appearances are still worth a look.
    for cid in sorted(all_ids & set(known)):
        row = known[cid]
        if row["world_id"] and row["world_id"] != world_id and (cid, world_id) not in travel:
            if not any(f.check.startswith("rule") and cid in f.message for f in findings):
                add("warning", "cross_world", f"{cid} is from {row['world_id']} but appears in {world_id}")

    for cid in sorted(new_ids & all_ids):
        add("info", "new_character", f"{cid} is new and will be registered on approval")
    return findings


def passed(findings: list[ContinuityFinding]) -> bool:
    return not any(f.level == "error" for f in findings)
