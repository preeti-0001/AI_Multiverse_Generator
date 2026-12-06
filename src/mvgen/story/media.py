"""GPU media stages through ComfyUI, then assembly with FFmpeg.

references -> keyframes -> clips -> assemble. Each stage saves every item as it
finishes, so a crash resumes at the next missing item.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from ..comfyui.client import ComfyError, ComfyUnavailable
from ..media import ffmpeg
from .models import (
    Cast,
    ClipManifest,
    ClipRecord,
    FinalReport,
    ShotPlan,
)
from .stages import StoryContext

log = logging.getLogger(__name__)

REF_DIR = "assets/characters"
KEY_DIR = "assets/keyframes"
CLIP_DIR = "videos/shots"
FINAL_DIR = "final"


def _need_comfy(ctx: StoryContext):
    if ctx.comfy is None or ctx.workflows is None:
        raise RuntimeError("ComfyUI client is not configured")
    ctx.comfy.health()  # fail fast with a clear message if ComfyUI is not running
    return ctx.comfy, ctx.workflows


def _image_values(ctx: StoryContext, positive: str, seed: int, width: int, height: int, prefix: str) -> dict:
    ic = ctx.settings.image
    return {
        "checkpoint": ic.checkpoint, "positive": positive, "negative": ic.negative,
        "width": width, "height": height, "seed": seed, "steps": ic.steps, "cfg": ic.cfg,
        "sampler": ic.sampler, "scheduler": ic.scheduler, "prefix": prefix,
    }


def _run_one_image(ctx: StoryContext, workflow: str, values: dict, dest: Path) -> Path:
    comfy, lib = ctx.comfy, ctx.workflows
    graph = lib.load(workflow).build(**values)
    refs = comfy.run(graph, timeout=ctx.settings.comfyui.image_timeout)
    if not refs:
        raise ComfyError(f"{workflow} produced no image")
    return comfy.download(refs[0], dest)


def library_reference(ctx: StoryContext, character_id: str) -> Path:
    """Approved references for existing characters live here and are reused across stories."""
    return ctx.settings.root / "assets_library" / "characters" / character_id / "reference.png"


# ---- references ----------------------------------------------------------

def stage_references(ctx: StoryContext) -> None:
    _need_comfy(ctx)
    cast = ctx.read_json("cast.json", Cast)
    seed_base = int(ctx.read_raw("story.json")["seed"])
    ic = ctx.settings.image
    (ctx.dir / REF_DIR).mkdir(parents=True, exist_ok=True)
    for i, m in enumerate(cast.members):
        dest = ctx.dir / REF_DIR / m.character_id / "reference.png"
        if dest.exists():
            continue
        lib_ref = library_reference(ctx, m.character_id)
        if not m.is_new and lib_ref.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(lib_ref, dest)
            continue
        positive = (
            f"{cast.style}, character reference portrait of {m.name}, {m.visual}, "
            f"upper body, face clearly visible, looking at the camera, plain light grey background"
        )
        values = _image_values(ctx, positive, seed_base + i, ic.reference_width, ic.reference_height,
                               f"mvgen/{ctx.story_id}/ref_{m.character_id}")
        _run_one_image(ctx, ic.reference_workflow, values, dest)


# ---- keyframes -------------------------------------------------------------

def stage_keyframes(ctx: StoryContext) -> None:
    comfy, _ = _need_comfy(ctx)
    cast = ctx.read_json("cast.json", Cast)
    plan = ctx.read_json("shots.json", ShotPlan)
    ic = ctx.settings.image
    members = {m.character_id: m for m in cast.members}
    uploaded: dict[str, str] = {}
    (ctx.dir / KEY_DIR).mkdir(parents=True, exist_ok=True)
    for shot in plan.shots:
        dest = ctx.dir / KEY_DIR / f"{shot.shot_id}.png"
        if dest.exists():
            continue
        member = members.get(shot.character_id or "")
        who = f"{member.name}, {member.visual}, " if member else ""
        positive = (
            f"{cast.style}, {cast.world_style}, {shot.shot_type} shot, {who}{shot.visual_description}, "
            f"{shot.environment}, {shot.time_of_day}"
        )
        values = _image_values(ctx, positive, shot.seed, ic.keyframe_width, ic.keyframe_height,
                               f"mvgen/{ctx.story_id}/key_{shot.shot_id}")
        workflow = "keyframe"
        if member and ic.keyframe_workflow != "keyframe":
            ref = ctx.dir / REF_DIR / member.character_id / "reference.png"
            if ref.exists():
                if member.character_id not in uploaded:
                    uploaded[member.character_id] = comfy.upload_image(
                        ref, f"mvgen_{ctx.story_id}_{member.character_id}.png"
                    )
                workflow = ic.keyframe_workflow
                values.update(
                    reference_image=uploaded[member.character_id],
                    ipadapter_preset=ic.ipadapter_preset,
                    ipadapter_weight=ic.ipadapter_weight,
                )
        _run_one_image(ctx, workflow, values, dest)


# ---- clips -------------------------------------------------------------------

def stage_clips(ctx: StoryContext) -> None:
    plan = ctx.read_json("shots.json", ShotPlan)
    vc, ec = ctx.settings.video, ctx.settings.export
    manifest_path = ctx.dir / "clips.json"
    records = {
        r.shot_id: r
        for r in (ctx.read_json("clips.json", ClipManifest).clips if manifest_path.exists() else [])
    }
    (ctx.dir / CLIP_DIR).mkdir(parents=True, exist_ok=True)
    video_shots = [s for s in plan.shots if s.mode == "video"]
    if video_shots:
        comfy, lib = _need_comfy(ctx)
        workflow = lib.load(vc.workflow)
    for shot in plan.shots:
        if shot.shot_id in records:
            continue
        if shot.mode != "video":
            records[shot.shot_id] = ClipRecord(shot_id=shot.shot_id, mode="still")
            continue
        keyframe = ctx.dir / KEY_DIR / f"{shot.shot_id}.png"
        out = ctx.dir / CLIP_DIR / f"{shot.shot_id}.mp4"
        try:
            name = comfy.upload_image(keyframe, f"mvgen_{ctx.story_id}_{shot.shot_id}.png")
            graph = workflow.build(
                unet=vc.unet, text_encoder=vc.text_encoder, vae=vc.vae, shift=vc.shift,
                positive=f"{shot.motion}. {shot.camera_move}. {shot.visual_description}",
                negative=vc.negative, start_image=name, width=vc.width, height=vc.height,
                frames=vc.frames, seed=shot.seed, steps=vc.steps, cfg=vc.cfg,
                sampler=vc.sampler, scheduler=vc.scheduler,
                prefix=f"mvgen/{ctx.story_id}/{shot.shot_id}",
            )
            refs = comfy.run(graph, timeout=ctx.settings.comfyui.video_timeout)
            frame_dir = ctx.dir / CLIP_DIR / f"{shot.shot_id}_frames"
            frames = [comfy.download(r, frame_dir / f"{i:05d}.png") for i, r in enumerate(refs)]
            if len(frames) < 2:
                raise ComfyError(f"expected video frames, got {len(frames)} file(s)")
            ffmpeg.frames_to_clip(ec, frames, vc.fps, out)
            shutil.rmtree(frame_dir, ignore_errors=True)
            records[shot.shot_id] = ClipRecord(shot_id=shot.shot_id, mode="video", clip=f"{CLIP_DIR}/{shot.shot_id}.mp4")
        except ComfyUnavailable:
            raise  # ComfyUI is down: stop and let the user restart it, then resume
        except (ComfyError, ffmpeg.FFmpegError) as exc:
            log.warning("%s: video failed, using a still instead: %s", shot.shot_id, exc)
            records[shot.shot_id] = ClipRecord(shot_id=shot.shot_id, mode="still", note=f"video failed: {exc}")
        # Save progress after every shot
        ctx.write_json("clips.json", ClipManifest(clips=[records[s.shot_id] for s in plan.shots if s.shot_id in records]))
    ctx.write_json("clips.json", ClipManifest(clips=[records[s.shot_id] for s in plan.shots]))


# ---- assembly -------------------------------------------------------------

def stage_assemble(ctx: StoryContext) -> None:
    plan = ctx.read_json("shots.json", ShotPlan)
    clips = {c.shot_id: c for c in ctx.read_json("clips.json", ClipManifest).clips}
    ec = ctx.settings.export
    seg_dir = ctx.dir / FINAL_DIR / "segments"
    segments, problems = [], []
    srt_entries, t0 = [], 0.0
    for shot in plan.shots:
        seg = seg_dir / f"{shot.shot_id}.mp4"
        rec = clips.get(shot.shot_id)
        if rec and rec.mode == "video" and rec.clip:
            ffmpeg.video_segment(ec, ctx.dir / rec.clip, shot.duration, seg)
        else:
            keyframe = ctx.dir / KEY_DIR / f"{shot.shot_id}.png"
            if not keyframe.exists():
                raise FileNotFoundError(f"missing keyframe {keyframe}")
            ffmpeg.still_segment(ec, keyframe, shot.duration, shot.camera_move, seg)
        segments.append(seg)
        for line in shot.lines:
            start = t0 + line.start
            end = min(start + line.seconds, t0 + shot.duration)
            srt_entries.append((start, end, line.text))
        t0 += shot.duration

    srt = None
    if srt_entries and ec.subtitles != "none":
        srt = ctx.dir / FINAL_DIR / "subtitles.srt"
        srt.write_text(
            "\n".join(
                f"{i}\n{ffmpeg.srt_time(a)} --> {ffmpeg.srt_time(b)}\n{text}\n"
                for i, (a, b, text) in enumerate(srt_entries, start=1)
            ),
            encoding="utf-8",
        )
    episode = ctx.dir / FINAL_DIR / "episode.mp4"
    ffmpeg.concat(ec, segments, episode, srt)
    shutil.rmtree(seg_dir, ignore_errors=True)

    actual = ffmpeg.probe_duration(ec, episode)
    if abs(actual - plan.total_seconds) > 0.5 + 0.02 * plan.total_seconds:
        problems.append(f"episode is {actual:.1f}s but the shot plan adds up to {plan.total_seconds:.1f}s")
    kinds = {s["codec_type"] for s in ffmpeg.probe_streams(ec, episode)}
    if not {"video", "audio"} <= kinds:
        problems.append(f"episode streams are {sorted(kinds)}")
    failed = [c.shot_id for c in clips.values() if c.note]
    if failed:
        problems.append(f"video failed and stills were used for: {', '.join(failed)}")
    ctx.write_json("final_report.json", FinalReport(
        episode=f"{FINAL_DIR}/episode.mp4", subtitles=f"{FINAL_DIR}/subtitles.srt" if srt else None,
        expected_seconds=plan.total_seconds, actual_seconds=round(actual, 2), shots=len(plan.shots),
        video_shots=sum(1 for c in clips.values() if c.mode == "video"),
        still_shots=sum(1 for c in clips.values() if c.mode != "video"), problems=problems,
    ))
