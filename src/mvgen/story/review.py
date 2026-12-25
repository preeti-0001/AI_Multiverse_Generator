"""Human review protocol: what to check at each gate, and how a reviewer's input changes the story.

At every gate the reviewer does one of four things (docs/REVIEW_PROTOCOL.md):
  approve   the gate opens and the next run continues
  revise    leave a note for a stage (optionally for one item); the next run re-makes that stage
            from its previous version plus the note, and keeps everything the note does not touch
  edit      replace an artifact (or a draft world/character) directly; later stages re-run
  reject    throw a stage and everything after it away; the next run writes them fresh

Notes are standing instructions: they stay attached to the stage, so a later re-run (for
example after an upstream edit) still follows them.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from ..store import CANON, DRAFT
from . import context as kbctx
from .models import ContinuityReport, Plan, Scene, SceneList, Screenplay, ShotBoard, ShotPlan
from .pipeline import STAGE_INDEX
from .runner import ApprovalRefused, waiting_gate
from .stages import StoryContext


@dataclass
class Guide:
    title: str
    intro: str
    checklist: list[str]
    stages: list[str]                 # stages a note at this gate can go to, most likely first
    approve_effect: str


GUIDES: dict[str, Guide] = {
    "world": Guide(
        "World design",
        "This story created a new world. Everything later (story, characters, every picture) is built on it.",
        [
            "Is it believable as a real place: society, technology and history fit together?",
            "In realistic mode: no unexplained magic or impossible technology?",
            "Are the 2-6 key locations specific enough to film?",
            "Is visual_style one clear look (photoreal live-action in realistic mode)?",
            "Are the rules and forbidden terms right? Is the year and calendar right?",
            "Is it clearly different from the worlds that already exist?",
        ],
        ["world"],
        "The premise, plan and characters are written next.",
    ),
    "cast": Guide(
        "Characters",
        "New characters were designed for this story. Their appearance text decides their face in every picture.",
        [
            "Is each appearance specific: face shape, eyes, hair, skin, build and one distinctive mark?",
            "Do names, species and age (birth year) fit the world and their role?",
            "Does each personality fit what the plan asks them to do?",
            "Would the voice description let you hear one clear voice?",
            "Are the characters easy to tell apart (looks, voice, clothing)?",
        ],
        ["cast", "plan"],
        "The story bible, scenes and script are written next.",
    ),
    "screenplay": Guide(
        "Story and script",
        "The full script, its continuity check and the storyboard. Nothing has been drawn yet: changes are cheap now.",
        [
            "Does the plot follow the story bible's beats, in order, with a clear conflict and ending?",
            "Does every scene follow from the one before (cause and effect, no coincidences)?",
            "Does each character act and speak like themselves, with the same name throughout?",
            "Is the dialogue natural and short, and does every line belong to the right speaker?",
            "Are there continuity errors or warnings to fix?",
            "Storyboard: one character per shot, slow and simple motion, every line in a shot?",
        ],
        ["screenplay", "scene_list", "plan", "premise", "shot_plan"],
        "World and character images are drawn next (GPU).",
    ),
    "designs": Guide(
        "World and character images",
        "Approving locks every character's look: their face and body references are used in every later picture.",
        [
            "Is each character the same person in every view (front, face, side, outfits)?",
            "Does each face match the appearance text?",
            "Any deformed hands, eyes or faces, or text and watermarks?",
            "Do all images share the world's one style (photoreal in realistic mode)?",
            "Do the world views and species images match the world design?",
        ],
        ["character_design", "world_design"],
        "Voices, dialogue, keyframes, clips and music are made next. Faces are locked.",
    ),
    "episode": Guide(
        "Episode",
        "The finished video. Approving publishes the story: its new world, characters and events become canon.",
        [
            "Is every character the same person in every shot?",
            "Does each spoken line have the right voice and speaker?",
            "Are subtitles readable and in time with the voices?",
            "Is the motion natural (no morphing, flicker or melting faces)?",
            "Is the music under the dialogue, never over it? Is the pacing right?",
        ],
        ["keyframes", "clips", "music", "shot_plan", "screenplay"],
        "The story is published to canon.",
    ),
}

REVISABLE = ("world", "premise", "plan", "cast", "scene_list", "screenplay", "shot_plan", "world_design",
             "character_design", "keyframes", "clips", "music")

EDITABLE: dict[str, type[BaseModel] | None] = {
    "premise.md": None, "plan.json": Plan, "scene_list.json": SceneList, "screenplay.json": Screenplay,
    "shot_plan.json": ShotBoard, "story_bible.md": None,
}


class ReviewError(ValueError):
    pass


@dataclass
class Packet:
    story_id: str
    gate: str | None
    guide: Guide | None
    sections: list[dict] = field(default_factory=list)   # {"title", "text"?, "images"?: [(label, rel path)]}
    targets: list[dict] = field(default_factory=list)    # {"stage", "target", "label"}


# ---- what to show at each gate -------------------------------------------------------

def _design_text(doc: dict, keys: tuple[str, ...]) -> str:
    out = []
    for k in keys:
        v = doc.get(k)
        if v in (None, "", [], {}):
            continue
        if isinstance(v, (list, dict)):
            v = kbctx.compact(v) if isinstance(v, dict) else "; ".join(
                x if isinstance(x, str) else kbctx.compact(x) for x in v)
        out.append(f"{k}: {v}")
    return "\n".join(out)


WORLD_KEYS = ("name", "description", "era", "current_year", "calendar", "technology", "magic", "rules",
              "forbidden_terms", "key_locations", "visual_style", "main_species", "other_species")
CHAR_KEYS = ("name", "role", "species", "birth_year", "appearance", "clothing", "personality", "voice", "history",
             "timeline_position")


def packet(ctx: StoryContext) -> Packet:
    gate = waiting_gate(ctx)
    p = Packet(ctx.story_id, gate, GUIDES.get(gate) if gate else None)
    if gate == "world":
        w = ctx.store.world(ctx.read_raw("world.json")["world_id"])
        p.sections.append({"title": f"{w['world_id']} {w['name']} (new)", "text": _design_text(w, WORLD_KEYS)})
        p.targets.append({"stage": "world", "target": "", "label": f"the world {w['name']}"})
    elif gate == "cast":
        for m in ctx.cast():
            c = ctx.store.character(m["character_id"])
            tag = "new" if m["is_new"] else "existing, locked" if (c.get("identity") or {}).get("locked") else "existing"
            p.sections.append({"title": f"{c['character_id']} {c['name']} ({tag})", "text": _design_text(c, CHAR_KEYS)})
            if m["is_new"]:
                p.targets.append({"stage": "cast", "target": c["character_id"], "label": c["name"]})
        p.targets.append({"stage": "plan", "target": "", "label": "the plan (who is in the story)"})
    elif gate == "screenplay":
        report = ctx.read_json("continuity_report.json", ContinuityReport)
        p.sections.append({"title": "Script", "text": ctx.read_text("script.md")})
        p.sections.append({"title": "Continuity: " + ("passed" if report.passed else "FAILED"), "text": "\n".join(
            f"[{f.level}]{' ' + f.scene_id if f.scene_id else ''} {f.check}: {f.message}" for f in report.findings)
            or "no findings"})
        board = ctx.read_json("shot_plan.json", ShotBoard)
        p.sections.append({"title": "Storyboard", "text": "\n".join(
            f"{s.scene_id} shot {k}: {d.shot_type}, {d.character_id or 'no character'}, {d.camera_move}: "
            f"{d.visual_description} / motion: {d.motion} / lines {d.line_indexes}"
            for s in board.scenes for k, d in enumerate(s.shots, start=1))})
        p.sections.append({"title": "Story bible", "text": ctx.read_text("story_bible.md")})
        outline = ctx.read_json("scene_list.json", SceneList)
        p.targets += [{"stage": "screenplay", "target": "", "label": "the whole script"}]
        p.targets += [{"stage": "screenplay", "target": s.scene_id, "label": f"{s.scene_id} {s.title}"}
                      for s in outline.scenes]
        p.targets += [{"stage": "scene_list", "target": "", "label": "the scene outline"},
                      {"stage": "plan", "target": "", "label": "the plot plan"},
                      {"stage": "shot_plan", "target": "", "label": "the storyboard"}]
        p.targets += [{"stage": "shot_plan", "target": s.scene_id, "label": f"storyboard of {s.scene_id}"}
                      for s in outline.scenes]
    elif gate == "designs":
        wd = ctx.read_raw("world_design.json")
        imgs = wd["images"]
        p.sections.append({"title": f"World {wd['world_id']}", "images": [
            (k, v) for k, v in imgs.items() if isinstance(v, str) and k not in ("style", "hashes")]
            + [(f"species: {k}", v) for k, v in (imgs.get("species") or {}).items()]})
        world = ctx.store.world(wd["world_id"])
        if world.get("created_by_story") == ctx.story_id and world.get("canon_status") == DRAFT:
            p.targets.append({"stage": "world_design", "target": wd["world_id"], "label": "all world images"})
            for k in ("view_1_star_system", "view_2_planet"):
                p.targets.append({"stage": "world_design", "target": f"{wd['world_id']}/{k}", "label": k})
        for cid, info in ctx.read_raw("character_design.json").items():
            doc = ctx.store.character(cid)
            locked = info.get("locked")
            p.sections.append({"title": f"{cid} {doc['name']}" + (" (locked)" if locked else ""),
                               "text": doc.get("appearance", ""), "images": list(info["images"].items())})
            if not locked:
                p.targets.append({"stage": "character_design", "target": cid, "label": f"all images of {doc['name']}"})
                p.targets += [{"stage": "character_design", "target": f"{cid}/{k}", "label": f"{doc['name']}: {k}"}
                              for k in info["images"] if k != "front"]
    elif gate == "episode":
        report = ctx.read_raw("final_report.json")
        p.sections.append({"title": "Episode", "video": report["episode"], "text":
                           f"{report['actual_seconds']}s, {report['shots']} shots ({report['video_shots']} video, "
                           f"{report['still_shots']} still), {report['dialogue_lines']} lines, "
                           f"{report['music_cues']} music cues" + "".join(f"\n! {x}" for x in report["problems"])})
        plan = ctx.read_json("shots.json", ShotPlan)
        p.sections.append({"title": "Keyframes", "images": [
            (s.shot_id, ctx.rel(ctx.dir / "assets" / "keyframes" / f"{s.shot_id}.png")) for s in plan.shots]})
        p.targets += [{"stage": "keyframes", "target": s.shot_id, "label": f"picture of {s.shot_id}"} for s in plan.shots]
        p.targets += [{"stage": "clips", "target": s.shot_id, "label": f"motion of {s.shot_id}"}
                      for s in plan.shots if s.mode == "video"]
        scenes = sorted({s.scene_id for s in plan.shots})
        p.targets += [{"stage": "music", "target": sc, "label": f"music of {sc}"} for sc in scenes]
        p.targets += [{"stage": "shot_plan", "target": sc, "label": f"storyboard of {sc}"} for sc in scenes]
        p.targets += [{"stage": "screenplay", "target": sc, "label": f"script of {sc}"} for sc in scenes]
    return p


# ---- revise ----------------------------------------------------------------------------

def revise(ctx: StoryContext, note: str, stage: str | None = None, target: str = "") -> dict:
    """Leave a reviewer note. Returns the saved note plus what the next run will redo."""
    note = (note or "").strip()
    if not note:
        raise ReviewError("write what should change")
    gate = waiting_gate(ctx)
    if stage is None:
        if not gate:
            raise ReviewError("the story is not waiting at a gate; name the stage to revise")
        stage = GUIDES[gate].stages[0]
    if stage not in REVISABLE:
        raise ReviewError(f"notes can go to {', '.join(REVISABLE)}, not '{stage}'")
    row = ctx.store.stage_run(ctx.story_id, stage)
    if not row or row["status"] != "done":
        raise ReviewError(f"stage '{stage}' has not run yet")
    if ctx.store.stage_run(ctx.story_id, "publish"):
        raise ApprovalRefused("this story is published; start a new story instead")
    st = ctx.store

    if stage in ("world", "world_design"):
        world = st.world(ctx.read_raw("world.json")["world_id"])
        if world.get("canon_status") == CANON or world.get("created_by_story") != ctx.story_id:
            raise ReviewError(f"{world['world_id']} is canon and shared with other stories; it can't be changed here")
        if stage == "world_design":
            _drop_world_images(ctx, world, target)
    if stage in ("cast", "character_design"):
        cid = target.split("/")[0]
        new = {m["character_id"] for m in ctx.cast() if m["is_new"]}
        if cid and cid not in {m["character_id"] for m in ctx.cast()}:
            raise ReviewError(f"{cid} is not in this story's cast")
        for c in ([cid] if cid else sorted(new)):
            doc = st.character(c)
            if (doc.get("identity") or {}).get("locked"):
                raise ReviewError(f"{c} {doc['name']}'s look is locked; unlock it first (mvgen kb unlock {c})")
            if stage == "cast" and c not in new:
                raise ReviewError(f"{c} is an existing character; edit the plan to change who appears")
        if stage == "character_design":
            for c in ([cid] if cid else sorted(new)):
                _drop_character_images(ctx, c, target.split("/", 1)[1] if "/" in target else "")

    saved = st.add_note(ctx.story_id, gate=gate or "", stage=stage, target=target, note=note)
    redo = [s for s in STAGE_INDEX if STAGE_INDEX[s] >= STAGE_INDEX[stage]]
    return {"note": saved, "redo_from": stage, "redo": redo}


def _drop_world_images(ctx: StoryContext, world: dict, target: str) -> None:
    view = target.split("/", 1)[1] if "/" in target else ""
    images = dict(world.get("images") or {})
    if view and view not in ("view_3_surface", "style"):
        doomed = {view: images.get(view)}
    else:  # the surface view is the style image: everything follows it
        doomed = {k: v for k, v in images.items() if isinstance(v, str)}
        doomed.update({f"species:{k}": v for k, v in (images.get("species") or {}).items()})
    for key, rel in doomed.items():
        if rel:
            ctx.abs(rel).unlink(missing_ok=True)
        if key.startswith("species:"):
            images.get("species", {}).pop(key.split(":", 1)[1], None)
        else:
            images.pop(key, None)
    ctx.store.update_world(world["world_id"], {"images": images})


def _drop_character_images(ctx: StoryContext, cid: str, view: str) -> None:
    doc = ctx.store.character(cid)
    images = dict(doc.get("images") or {})
    if view and view not in ("front", "portrait_face"):
        doomed = [view]
    elif view == "portrait_face":  # every view except the front follows the face
        doomed = [k for k in images if k != "front"]
    else:
        doomed = list(images)
    for k in doomed:
        rel = images.pop(k, None)
        if rel:
            ctx.abs(rel).unlink(missing_ok=True)
    ctx.store.update_character(cid, {"images": images})


# ---- edit ------------------------------------------------------------------------------

def edit_artifact(ctx: StoryContext, name: str, content: Any) -> None:
    """Replace a story artifact after checking it against its schema."""
    if name not in EDITABLE and not name.startswith("scenes/"):
        raise ReviewError(f"editable artifacts are {', '.join(EDITABLE)} and scenes/*")
    if isinstance(content, str) and (name.endswith(".json")):
        try:
            content = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ReviewError(f"not valid JSON: {exc}") from None
    model = EDITABLE.get(name) or (Scene if name.startswith("scenes/") and name.endswith(".json") else None)
    if model is not None:
        try:
            content = model.model_validate(content).model_dump(mode="json")
        except ValidationError as exc:
            raise ReviewError("; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:8])) from None
    ctx.store.put_artifact(ctx.story_id, name, content, by="human")
    if name == "screenplay.json":
        outline = ctx.read_json("scene_list.json", SceneList) if ctx.has("scene_list.json") else None
        ctx.store.put_artifact(ctx.story_id, "script.md",
                               kbctx.script_text(Screenplay.model_validate(content), ctx.names(), outline), by="human")


def edit_character(ctx: StoryContext, character_id: str, fields: dict) -> None:
    """Change a character's design fields. Locked characters refuse look changes."""
    doc = ctx.store.character(character_id)
    if not doc:
        raise ReviewError(f"no character {character_id}")
    allowed = set(CHAR_KEYS) | {"outfits", "relationships"}
    bad = [k for k in fields if k not in allowed]
    if bad:
        raise ReviewError(f"editable fields are {sorted(allowed)}, not {bad}")
    ctx.store.update_character(character_id, fields)
    if {"name", "species", "appearance"} & set(fields):
        _drop_character_images(ctx, character_id, "")  # a new look needs new design images
    if ctx.has("cast.json"):  # refresh this story's snapshot so later stages re-run
        cast = ctx.read_raw("cast.json")
        doc = ctx.store.character(character_id)
        for m in cast["members"]:
            if m["character_id"] == character_id:
                m.update(name=doc["name"], species=doc.get("species", ""), voice=doc.get("voice", ""),
                         visual=", ".join(x for x in (doc.get("appearance", ""), doc.get("clothing", "")) if x))
        ctx.store.put_artifact(ctx.story_id, "cast.json", cast, by="human")


def edit_world(ctx: StoryContext, world_id: str, fields: dict) -> None:
    w = ctx.store.world(world_id)
    if not w:
        raise ReviewError(f"no world {world_id}")
    if w.get("canon_status") == CANON:
        raise ReviewError(f"{world_id} is canon and shared with other stories")
    bad = [k for k in fields if k not in WORLD_KEYS]
    if bad:
        raise ReviewError(f"editable fields are {list(WORLD_KEYS)}, not {bad}")
    ctx.store.update_world(world_id, fields)
    if ctx.has("world.json") and ctx.read_raw("world.json")["world_id"] == world_id:
        snap = ctx.read_raw("world.json")
        snap["world"] = ctx.store.world(world_id)
        ctx.store.put_artifact(ctx.story_id, "world.json", snap, by="human")
