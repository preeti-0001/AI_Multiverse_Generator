"""Review of an episode's render: what to check at each gate, and how a note changes the episode.

At a gate the reviewer can:
  approve   the gate opens and the render continues
  revise    leave a note for one shot, scene or the storyboard; the next render re-makes just that
  reject    throw a stage and everything after it away; the next render makes them fresh

Notes are standing instructions: they stay attached, so a later re-render still follows them.
(The story steps and the episode script are reviewed in the studio flow, before rendering.)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .models import ShotPlan
from .pipeline import STAGE_INDEX
from .runner import ApprovalRefused, waiting_gate
from .stages import StoryContext


@dataclass
class Guide:
    title: str
    intro: str
    checklist: list[str]
    approve_effect: str


GUIDES: dict[str, Guide] = {
    "images": Guide(
        "Pictures",
        "Every shot as a still, before any video is made. Redrawing a still is cheap; a clip is not.",
        [
            "Is every character the same person in every shot, wearing the right outfit for the scene?",
            "Does each place look the same in every shot set there?",
            "Any deformed hands, eyes or faces, text or watermarks?",
            "Does each picture show what the script says happens?",
        ],
        "Approving locks every character's face. Then the key shots are animated, music is made and the "
        "episode is put together.",
    ),
    "video": Guide(
        "Episode",
        "The finished episode. Approving publishes it: its recap and events go into the world's memory.",
        [
            "Is every character the same person in every shot?",
            "Does each line have the right voice, and are the subtitles in time?",
            "Is the motion natural (no morphing or melting faces)?",
            "Is the music under the dialogue? Is the pacing right?",
        ],
        "The episode is published and later episodes remember it.",
    ),
}

REVISABLE = ("shot_plan", "keyframes", "clips", "music")


class ReviewError(ValueError):
    pass


@dataclass
class Packet:
    episode_id: str
    gate: str | None
    guide: Guide | None
    shots: list[dict] = field(default_factory=list)      # {"shot", "image", "clip"} for the gallery
    video: str | None = None
    report: dict | None = None


def packet(ctx: StoryContext) -> Packet:
    gate = waiting_gate(ctx)
    p = Packet(ctx.story_id, gate, GUIDES.get(gate) if gate else None)
    if ctx.has("shots.json"):
        clips = {}
        if ctx.has("clips.json"):
            clips = {c["shot_id"]: c for c in ctx.read_raw("clips.json")["clips"]}
        for s in ctx.read_json("shots.json", ShotPlan).shots:
            img = ctx.dir / "assets" / "keyframes" / f"{s.shot_id}.png"
            clip = clips.get(s.shot_id, {}).get("clip")
            p.shots.append({"shot": s.model_dump(), "image": ctx.rel(img) if img.exists() else None,
                            "clip": ctx.rel(ctx.dir / clip) if clip else None})
    if ctx.has("final_report.json"):
        p.report = ctx.read_raw("final_report.json")
        p.video = p.report.get("episode")
    return p


def revise(ctx: StoryContext, note: str, stage: str, target: str = "") -> dict:
    """Leave a note for a stage (optionally one shot or scene). The next render applies it."""
    note = (note or "").strip()
    if not note:
        raise ReviewError("write what should change")
    if stage not in REVISABLE:
        raise ReviewError(f"notes can go to {', '.join(REVISABLE)}, not '{stage}'")
    row = ctx.store.stage_run(ctx.story_id, stage)
    if not row or row["status"] != "done":
        raise ReviewError(f"stage '{stage}' has not run yet")
    if ctx.store.stage_run(ctx.story_id, "publish"):
        raise ApprovalRefused("this episode is published")
    saved = ctx.store.add_note(ctx.story_id, gate=waiting_gate(ctx) or "", stage=stage, target=target, note=note)
    redo = [s for s in STAGE_INDEX if STAGE_INDEX[s] >= STAGE_INDEX[stage]]
    return {"note": saved, "redo_from": stage, "redo": redo}
