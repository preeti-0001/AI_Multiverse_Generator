"""Production stages: cast -> line timings -> shot plan (no GPU)."""
from __future__ import annotations

import hashlib
import json

from .. import db
from . import context as kbctx
from .models import (
    Cast,
    CastMember,
    LineTiming,
    LineTimings,
    Plan,
    Screenplay,
    Selection,
    Shot,
    ShotDraftList,
    ShotPlan,
)
from .stages import NARRATOR, NEW_PREFIX, StoryContext


def _visual(profile: dict) -> str:
    keys = ("appearance", "clothing")
    parts = [str(profile[k]).strip() for k in keys if str(profile.get(k, "")).strip()]
    return ", ".join(parts) if parts else kbctx.compact(profile)


def stage_cast(ctx: StoryContext) -> None:
    sel = ctx.read_json("selection.json", Selection)
    plan = ctx.read_json("plan.json", Plan)
    world = db.record(ctx.conn, "worlds", sel.world_id) or {}
    theme = db.record(ctx.conn, "themes", sel.theme_id) or {}
    members, new_chars = [], []
    for c in plan.characters:
        row = ctx.conn.execute("SELECT * FROM characters WHERE character_id = ?", (c.character_id,)).fetchone()
        if row:
            visual = _visual(json.loads(row["profile"] or "{}"))
            members.append(CastMember(character_id=c.character_id, name=row["name"], role=c.role, is_new=False, visual=visual))
        else:
            members.append(CastMember(character_id=c.character_id, name=c.name, role=c.role, is_new=True, visual=c.description))
            new_chars.append({
                "provisional_id": c.character_id, "name": c.name, "role": c.role,
                "world_id": sel.world_id, "description": c.description,
            })
    style = ", ".join(p for p in (ctx.settings.image.style, str(theme.get("visual_style", ""))) if p)
    cast = Cast(style=style, world_style=str(world.get("visual_style", "")), members=members)
    ctx.write_json("cast.json", cast)
    # Proposed knowledge-base changes. Nothing is applied until the episode is approved.
    ctx.write_json("kb_changes.json", {"story_id": ctx.story_id, "new_characters": new_chars, "events": []})


def stage_timings(ctx: StoryContext) -> None:
    sp = ctx.read_json("screenplay.json", Screenplay)
    cfg = ctx.settings.shots
    lines = []
    for scene in sp.scenes:
        for i, d in enumerate(scene.dialogues):
            words = len(d.text.split())
            seconds = round(max(1.2, words / cfg.words_per_second) + cfg.line_padding, 2)
            lines.append(LineTiming(
                scene_id=scene.scene_id, index=i, character_id=d.character_id, text=d.text,
                emotion=d.emotion, on_screen=d.on_screen, seconds=seconds,
            ))
    ctx.write_json("line_timings.json", LineTimings(method="estimate", lines=lines))


def _seed(story_seed: int, key: str) -> int:
    return int(hashlib.sha256(f"{story_seed}:{key}".encode()).hexdigest()[:8], 16)


def stage_shots(ctx: StoryContext) -> None:
    sp = ctx.read_json("screenplay.json", Screenplay)
    timings = ctx.read_json("line_timings.json", LineTimings)
    story_seed = int(ctx.read_raw("story.json")["seed"])
    cfg, vcfg = ctx.settings.shots, ctx.settings.video
    clip_seconds = vcfg.frames / vcfg.fps

    shots: list[Shot] = []
    video_count = 0
    for scene in sp.scenes:
        scene_lines = [t for t in timings.lines if t.scene_id == scene.scene_id]
        n = len(scene_lines)

        def validate(dl: ShotDraftList, _chars=frozenset(scene.character_ids), _n=n) -> list[str]:
            problems = []
            if not 1 <= len(dl.shots) <= cfg.max_shots_per_scene:
                problems.append(f"use between 1 and {cfg.max_shots_per_scene} shots, not {len(dl.shots)}")
            used: list[int] = []
            for k, s in enumerate(dl.shots, start=1):
                if s.character_id and s.character_id not in _chars:
                    problems.append(f"shot {k}: character_id must be one of {sorted(_chars)} or empty")
                used += s.line_indexes
            if sorted(used) != list(range(_n)):
                problems.append(f"every line index 0..{_n - 1} must appear exactly once across shots; got {used}")
            elif used != sorted(used):
                problems.append("line indexes must stay in order across shots")
            return problems

        lines_text = "\n".join(f"{t.index}: {t.character_id}, {t.seconds}s, {t.text}" for t in scene_lines) or "(no dialogue)"
        scene_text = (
            f"Location: {scene.location}, {scene.time_of_day}\nAction: {scene.action}\n"
            f"Environment: {scene.environment}\nProps: {', '.join(scene.props)}\nCamera: {scene.camera_notes}\nMood: {scene.mood}"
        )
        messages = ctx.prompts.render(
            "shot_plan", scene_id=scene.scene_id, max_shots=cfg.max_shots_per_scene, scene=scene_text,
            characters=", ".join(scene.character_ids) or "(none)", lines=lines_text,
            min_seconds=cfg.min_seconds, max_seconds=cfg.max_seconds,
        )
        drafts = ctx.llm.structured(ShotDraftList, messages, validate=validate)

        for k, d in enumerate(drafts.shots, start=1):
            shot_lines = [scene_lines[i].model_copy() for i in d.line_indexes]
            needed = sum(t.seconds for t in shot_lines) + (0.6 if shot_lines else 0)
            duration = round(min(max(d.duration_seconds, cfg.min_seconds), cfg.max_seconds), 2)
            duration = round(max(duration, needed), 2)
            offset = 0.3
            for t in shot_lines:
                t.start = round(offset, 2)
                offset += t.seconds
            wants_video = (
                vcfg.enabled
                and duration <= clip_seconds * vcfg.max_stretch
                and (vcfg.max_clips == 0 or video_count < vcfg.max_clips)
            )
            video_count += int(wants_video)
            shot_id = f"{scene.scene_id}_SHOT_{k:02d}"
            shots.append(Shot(
                shot_id=shot_id, scene_id=scene.scene_id, index=k, shot_type=d.shot_type,
                character_id=d.character_id or None, camera_move=d.camera_move,
                visual_description=d.visual_description, motion=d.motion,
                environment=scene.environment, time_of_day=scene.time_of_day,
                lines=shot_lines, duration=duration, mode="video" if wants_video else "still",
                seed=_seed(story_seed, shot_id),
            ))
    total = round(sum(s.duration for s in shots), 2)
    ctx.write_json("shots.json", ShotPlan(total_seconds=total, shots=shots))


__all__ = ["stage_cast", "stage_timings", "stage_shots", "NARRATOR", "NEW_PREFIX"]
