"""Media stages through ComfyUI (one GPU job at a time), then assembly with FFmpeg.

world_design -> character_design -> [designs gate] -> voices -> dialogue_audio -> shots
-> keyframes -> clips -> music -> assemble -> [episode gate] -> publish

Every image in a world uses the world's art style: its visual_style text in the prompt
and its style image (the surface view) through IP-Adapter style transfer. Characters
also use their own front image through IP-Adapter, so they look the same everywhere.

Each stage saves every item as it finishes, so a crash resumes at the next missing item.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import shutil
from pathlib import Path

from ..comfyui.client import ComfyError, ComfyUnavailable
from ..media import ffmpeg
from .models import (
    ClipManifest,
    ClipRecord,
    FinalReport,
    LineTiming,
    LineTimings,
    Screenplay,
    Selection,
    Shot,
    ShotDraftList,
    ShotPlan,
    StoryEvents,
)
from .stages import NARRATOR, StoryContext, screenplay_text

log = logging.getLogger(__name__)

KEY_DIR = "assets/keyframes"
CLIP_DIR = "videos/shots"
DIALOGUE_DIR = "audio/dialogue"
MUSIC_DIR = "audio/music"
FINAL_DIR = "final"

CHARACTER_VIEWS = [
    ("front", "full body, front view, standing straight, arms relaxed, facing the viewer, plain light grey background"),
    ("side", "full body, side profile view facing left, standing, plain light grey background"),
    ("portrait_face", "close-up portrait of the face, head and shoulders, looking at the viewer, plain light grey background"),
    ("portrait_full_body", "full body three-quarter view, natural confident pose, in their home environment"),
]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "item"


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.exists() else "missing"


# ---- ComfyUI helpers ----------------------------------------------------------

def _comfy(ctx: StoryContext):
    if ctx.comfy is None or ctx.workflows is None:
        raise RuntimeError("ComfyUI client is not configured")
    ctx.comfy.health()
    return ctx.comfy, ctx.workflows


def _upload(ctx: StoryContext, path: Path) -> str:
    """Upload once per file content; the name encodes the content so ComfyUI never mixes files up."""
    name = f"mvgen_{file_sha(path)}{path.suffix}"
    return ctx.comfy.upload_image(path, name)


def _run_to_file(ctx: StoryContext, workflow: str, values: dict, dest: Path, timeout: float) -> Path:
    graph = ctx.workflows.load(workflow).build(**values)
    refs = ctx.comfy.run(graph, timeout=timeout)
    if not refs:
        raise ComfyError(f"{workflow} produced no output")
    return ctx.comfy.download(refs[0], dest)


def world_image(
    ctx: StoryContext, world: dict, prompt: str, seed: int, size: tuple[int, int], dest: Path,
    character_ref: Path | None = None, use_style: bool = True,
) -> Path:
    """One image in the world's art style, optionally matched to a character's front image."""
    ic = ctx.settings.image
    style_rel = (world.get("images") or {}).get("style")
    style_path = ctx.abs(style_rel) if style_rel else None
    positive = f"{world.get('visual_style', '')}, {prompt}, {ic.style_suffix}"
    values = {
        "checkpoint": world.get("checkpoint") or ic.checkpoint, "positive": positive,
        "negative": ic.negative, "width": size[0], "height": size[1], "seed": seed,
        "steps": ic.steps, "cfg": ic.cfg, "sampler": ic.sampler, "scheduler": ic.scheduler,
        "prefix": f"mvgen/{ctx.story_id}/{dest.stem}",
    }
    workflow = "image_plain"
    if ic.use_ipadapter and use_style and style_path and style_path.exists():
        workflow = "image_styled"
        values.update(style_image=_upload(ctx, style_path), style_weight=ic.style_weight,
                      ipadapter_preset=ic.ipadapter_preset)
        if character_ref is not None and character_ref.exists():
            workflow = "image_styled_character"
            values.update(character_image=_upload(ctx, character_ref), character_weight=ic.character_weight)
    dest.parent.mkdir(parents=True, exist_ok=True)
    return _run_to_file(ctx, workflow, values, dest, ctx.settings.comfyui.image_timeout)


def _seed(ctx: StoryContext, key: str) -> int:
    return int(hashlib.sha256(f"{key}".encode()).hexdigest()[:8], 16)


# ---- world design ---------------------------------------------------------------

def stage_world_design(ctx: StoryContext) -> None:
    """World views (star system, planet, surface) and species images, saved in the library."""
    world_id = ctx.read_raw("world.json")["world_id"]
    world = ctx.store.world(world_id)
    folder = ctx.abs(world["image_location"]) if world.get("image_location") else ctx.library / "worlds" / world_id
    images = dict(world.get("images") or {})
    species_images = dict(images.get("species") or {})
    w_wide = (ctx.settings.image.wide_width, ctx.settings.image.wide_height)
    portrait = (ctx.settings.image.portrait_width, ctx.settings.image.portrait_height)

    def need(key: str, path: Path) -> bool:
        rel = images.get(key)
        return not (rel and ctx.abs(rel).exists()) or not path.exists()

    def save(key: str, path: Path) -> None:
        images[key] = ctx.rel(path)
        images["species"] = species_images
        ctx.store.update_world(world_id, {"images": images, "image_location": ctx.rel(folder)})
        world["images"] = images

    system = world.get("star_system") or {}
    home = next((p for p in system.get("planets", []) if p.get("is_home_world")), {})
    locations = world.get("key_locations") or [{"name": world["name"], "description": world.get("description", "")}]
    tasks = [
        ("view_3_surface", "view_3_surface.png",
         f"epic wide establishing landscape of {world['name']}: {locations[0]['name']}, {locations[0]['description']}, "
         f"{world.get('description', '')}", False),
        ("view_1_star_system", "view_1_star_system.png",
         f"the {system.get('name', '')} star system seen from deep space: "
         + "; ".join(f"{s['name']}, {s['description']}" for s in system.get("stars", []))
         + "; planets: " + "; ".join(p["name"] for p in system.get("planets", [])), True),
        ("view_2_planet", "view_2_planet.png",
         f"the planet {home.get('name', world['name'])} seen from orbit, {home.get('description', '')}, "
         f"moons: {', '.join(home.get('moons', [])) or 'none'}", True),
    ]
    _comfy(ctx)
    for key, fname, prompt, styled in tasks:
        path = folder / fname
        if need(key, path):
            world_image(ctx, world, prompt, _seed(ctx, world_id + key), w_wide, path, use_style=styled)
            save(key, path)
        if key == "view_3_surface" and images.get("style") != images[key]:
            images["style"] = images[key]  # the surface view defines the world's art style
            save("style", path)

    all_species = [world.get("main_species")] + list(world.get("other_species") or [])
    for sp in [s for s in all_species if s]:
        path = folder / f"species_{slug(sp['name'])}.png"
        rel = species_images.get(sp["name"])
        if not (rel and ctx.abs(rel).exists()):
            prompt = (f"full body character design of a {sp['name']} ({sp.get('status', '')}): {sp.get('appearance', '')}, "
                      f"standing, plain light grey background")
            world_image(ctx, world, prompt, _seed(ctx, world_id + sp["name"]), portrait, path)
            species_images[sp["name"]] = ctx.rel(path)
            save("species", path)

    manifest = {k: v for k, v in images.items() if k != "species"}
    manifest["species"] = species_images
    manifest["hashes"] = {k: file_sha(ctx.abs(v)) for k, v in manifest.items() if isinstance(v, str)}
    ctx.write_json("world_design.json", {"world_id": world_id, "folder": ctx.rel(folder), "images": manifest})


# ---- character design ---------------------------------------------------------------

def stage_character_design(ctx: StoryContext) -> None:
    """front, side, face portrait, full-body portrait and 5 outfits per character, saved in the library."""
    world = ctx.store.world(ctx.read_raw("world.json")["world_id"])
    portrait = (ctx.settings.image.portrait_width, ctx.settings.image.portrait_height)
    out = {}
    _comfy(ctx)
    for member in ctx.cast():
        cid = member["character_id"]
        doc = ctx.store.character(cid)
        folder = ctx.abs(doc["image_location"]) if doc.get("image_location") else ctx.library / "characters" / cid
        images = dict(doc.get("images") or {})
        who = f"{doc['name']}, a {doc.get('species', '')}, {doc.get('appearance', '')}"
        views = [(k, f"{who}, wearing {doc.get('clothing', '')}, {desc}") for k, desc in CHARACTER_VIEWS]
        for i, outfit in enumerate(doc.get("outfits", [])[:5], start=1):
            views.append((f"outfit_{i}", f"{who}, wearing {outfit['description']}, full body, front view, "
                                         f"plain light grey background"))
        for key, prompt in views:
            path = folder / f"{key}.png"
            if images.get(key) and path.exists():
                continue
            ref = folder / "front.png" if key != "front" else None
            world_image(ctx, world, prompt, _seed(ctx, cid + key), portrait, path, character_ref=ref)
            images[key] = ctx.rel(path)
            ctx.store.update_character(cid, {"images": images, "image_location": ctx.rel(folder)})
        out[cid] = {"folder": ctx.rel(folder), "images": images,
                    "hashes": {k: file_sha(ctx.abs(v)) for k, v in images.items()}}
    ctx.write_json("character_design.json", out)


# ---- voices and dialogue ---------------------------------------------------------------

def _voice_ref(ctx: StoryContext, key: str, description: str, dest: Path) -> dict:
    ac = ctx.settings.audio
    _run_to_file(ctx, ac.voice_design_workflow, {
        "text": ac.voice_sample_text, "instruct": description, "model_size": ac.tts_model_size,
        "language": ac.language, "seed": _seed(ctx, key) % 2**31, "prefix": f"mvgen/voices/{dest.parent.name}",
    }, dest, ctx.settings.comfyui.audio_timeout)
    return {"path": ctx.rel(dest), "text": ac.voice_sample_text, "description": description}


def stage_voices(ctx: StoryContext) -> None:
    """One designed reference voice per character (and the narrator), reused for every line they speak."""
    ac = ctx.settings.audio
    voices = {}
    if not ac.tts_enabled:
        ctx.write_json("voices.json", {"enabled": False, "voices": {}})
        return
    _comfy(ctx)
    for member in ctx.cast():
        doc = ctx.store.character(member["character_id"])
        ref = doc.get("voice_reference") or {}
        if not (ref.get("path") and ctx.abs(ref["path"]).exists()):
            folder = ctx.abs(doc["image_location"]) if doc.get("image_location") else ctx.library / "characters" / doc["character_id"]
            ref = _voice_ref(ctx, doc["character_id"], doc.get("voice") or "a clear natural voice",
                             folder / "voice_reference.flac")
            ctx.store.update_character(doc["character_id"], {"voice_reference": ref})
        voices[doc["character_id"]] = ref
    narrator_meta = ctx.store.db.meta.find_one({"_id": "narrator_voice"}) or {}
    path = ctx.library / "narrator" / "voice_reference.flac"
    if narrator_meta.get("description") != ac.narrator_voice or not path.exists():
        ref = _voice_ref(ctx, "narrator", ac.narrator_voice, path)
        ctx.store.db.meta.update_one({"_id": "narrator_voice"}, {"$set": ref}, upsert=True)
        narrator_meta = ref
    voices[NARRATOR] = {k: narrator_meta[k] for k in ("path", "text", "description")}
    for v in voices.values():
        v["hash"] = file_sha(ctx.abs(v["path"]))
    ctx.write_json("voices.json", {"enabled": True, "voices": voices})


def stage_dialogue_audio(ctx: StoryContext) -> None:
    """Every line spoken in its character's voice; timings come from the real audio."""
    sp = ctx.read_json("screenplay.json", Screenplay)
    voices = ctx.read_raw("voices.json")
    names = {m["character_id"]: m["name"] for m in ctx.cast()}
    ac, ec, sc = ctx.settings.audio, ctx.settings.export, ctx.settings.shots
    lines: list[LineTiming] = []
    if voices.get("enabled"):
        _comfy(ctx)
    for scene in sp.scenes:
        for i, d in enumerate(scene.dialogues):
            text = ffmpeg.clean_line(d.text)
            speaker = "" if d.character_id == NARRATOR else names.get(d.character_id, d.character_id)
            line = LineTiming(scene_id=scene.scene_id, index=i, character_id=d.character_id, speaker=speaker,
                              text=text, emotion=d.emotion, on_screen=d.on_screen, seconds=0.0)
            if voices.get("enabled") and text:
                v = voices["voices"].get(d.character_id) or voices["voices"][NARRATOR]
                dest = ctx.dir / DIALOGUE_DIR / f"{scene.scene_id}_{i:02d}.flac"
                if not dest.exists():
                    _run_to_file(ctx, ac.voice_clone_workflow, {
                        "reference_audio": _upload(ctx, ctx.abs(v["path"])), "reference_text": v["text"],
                        "text": text, "model_size": ac.tts_model_size, "language": ac.language,
                        "seed": _seed(ctx, f"{ctx.story_id}{scene.scene_id}{i}") % 2**31,
                        "prefix": f"mvgen/{ctx.story_id}/line",
                    }, dest, ctx.settings.comfyui.audio_timeout)
                line.audio = ctx.rel(dest)
                line.seconds = round(ffmpeg.probe_duration(ec, dest), 3)
            else:
                line.seconds = round(max(1.2, len(text.split()) / sc.words_per_second) + sc.line_padding, 2)
            lines.append(line)
    ctx.write_json("line_timings.json", LineTimings(method="tts" if voices.get("enabled") else "estimate", lines=lines))


# ---- shots ---------------------------------------------------------------------------

def stage_shots(ctx: StoryContext) -> None:
    sp = ctx.read_json("screenplay.json", Screenplay)
    timings = ctx.read_json("line_timings.json", LineTimings)
    cfg, vcfg, gap = ctx.settings.shots, ctx.settings.video, ctx.settings.audio.gap_between_lines
    clip_seconds = vcfg.frames / vcfg.fps
    seed_base = int(ctx.store.story(ctx.story_id)["seed"])

    shots: list[Shot] = []
    video_count = 0
    for scene in sp.scenes:
        scene_lines = [t for t in timings.lines if t.scene_id == scene.scene_id]
        n = len(scene_lines)

        def validate(dl: ShotDraftList, _chars=frozenset(scene.character_ids), _n=n) -> list[str]:
            p = []
            if not 1 <= len(dl.shots) <= cfg.max_shots_per_scene:
                p.append(f"use between 1 and {cfg.max_shots_per_scene} shots, not {len(dl.shots)}")
            used: list[int] = []
            for k, s in enumerate(dl.shots, start=1):
                if s.character_id and s.character_id not in _chars:
                    p.append(f"shot {k}: character_id must be one of {sorted(_chars)} or empty")
                used += s.line_indexes
            if sorted(used) != list(range(_n)):
                p.append(f"every line index 0..{_n - 1} must appear exactly once across shots; got {used}")
            elif used != sorted(used):
                p.append("line indexes must stay in order across shots")
            return p

        lines_text = "\n".join(f"{t.index}: {t.character_id}, {t.seconds}s, {t.text}" for t in scene_lines) or "(no dialogue)"
        scene_text = (f"Location: {scene.location}, {scene.time_of_day}\nAction: {scene.action}\n"
                      f"Environment: {scene.environment}\nProps: {', '.join(scene.props)}\n"
                      f"Camera: {scene.camera_notes}\nMood: {scene.mood}")
        drafts = ctx.llm.structured(ShotDraftList, ctx.prompts.render(
            "shot_plan", scene_id=scene.scene_id, max_shots=cfg.max_shots_per_scene, scene=scene_text,
            characters=", ".join(scene.character_ids) or "(none)", lines=lines_text,
            min_seconds=cfg.min_seconds, max_seconds=cfg.max_seconds,
        ), validate=validate)

        for k, d in enumerate(drafts.shots, start=1):
            shot_lines = [scene_lines[i].model_copy() for i in d.line_indexes]
            offset = 0.4
            for t in shot_lines:
                t.start = round(offset, 3)
                offset += t.seconds + gap
            needed = offset + 0.3 if shot_lines else 0
            duration = round(max(min(max(d.duration_seconds, cfg.min_seconds), cfg.max_seconds), needed), 2)
            wants_video = (vcfg.enabled and duration <= clip_seconds * vcfg.max_stretch
                           and (vcfg.max_clips == 0 or video_count < vcfg.max_clips))
            video_count += int(wants_video)
            shot_id = f"{scene.scene_id}_SHOT_{k:02d}"
            shots.append(Shot(
                shot_id=shot_id, scene_id=scene.scene_id, index=k, shot_type=d.shot_type,
                character_id=d.character_id or None, camera_move=d.camera_move,
                visual_description=d.visual_description, motion=d.motion, environment=scene.environment,
                time_of_day=scene.time_of_day, lines=shot_lines, duration=duration,
                mode="video" if wants_video else "still", seed=_seed(ctx, f"{seed_base}:{shot_id}"),
            ))
    ctx.write_json("shots.json", ShotPlan(total_seconds=round(sum(s.duration for s in shots), 2), shots=shots))


# ---- keyframes and clips ---------------------------------------------------------------

def stage_keyframes(ctx: StoryContext) -> None:
    world = ctx.store.world(ctx.read_raw("world.json")["world_id"])
    plan = ctx.read_json("shots.json", ShotPlan)
    ic = ctx.settings.image
    _comfy(ctx)
    (ctx.dir / KEY_DIR).mkdir(parents=True, exist_ok=True)
    for shot in plan.shots:
        dest = ctx.dir / KEY_DIR / f"{shot.shot_id}.png"
        if dest.exists():
            continue
        ref, who = None, ""
        if shot.character_id:
            doc = ctx.store.character(shot.character_id)
            if doc:
                who = f"{doc['name']}, {doc.get('appearance', '')}, wearing {doc.get('clothing', '')}, "
                front = (doc.get("images") or {}).get("front")
                ref = ctx.abs(front) if front else None
        prompt = f"{shot.shot_type} shot, {who}{shot.visual_description}, {shot.environment}, {shot.time_of_day}, cinematic composition"
        world_image(ctx, world, prompt, shot.seed, (ic.wide_width, ic.wide_height), dest, character_ref=ref)


def stage_clips(ctx: StoryContext) -> None:
    plan = ctx.read_json("shots.json", ShotPlan)
    vc, ec = ctx.settings.video, ctx.settings.export
    records = {r.shot_id: r for r in (ctx.read_json("clips.json", ClipManifest).clips if ctx.has("clips.json") else [])}
    (ctx.dir / CLIP_DIR).mkdir(parents=True, exist_ok=True)
    if any(s.mode == "video" for s in plan.shots):
        comfy, lib = _comfy(ctx)
        workflow = lib.load(vc.workflow)
    for shot in plan.shots:
        if shot.shot_id in records:
            continue
        if shot.mode != "video":
            records[shot.shot_id] = ClipRecord(shot_id=shot.shot_id, mode="still")
            continue
        out = ctx.dir / CLIP_DIR / f"{shot.shot_id}.mp4"
        try:
            graph = workflow.build(
                unet=vc.unet, text_encoder=vc.text_encoder, vae=vc.vae, shift=vc.shift,
                positive=f"{shot.motion}. {shot.camera_move} camera. {shot.visual_description}. {vc.motion_suffix}",
                negative=vc.negative, start_image=_upload(ctx, ctx.dir / KEY_DIR / f"{shot.shot_id}.png"),
                width=vc.width, height=vc.height, frames=vc.frames, seed=shot.seed, steps=vc.steps, cfg=vc.cfg,
                sampler=vc.sampler, scheduler=vc.scheduler, tile_size=vc.tile_size, temporal_size=vc.temporal_size,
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
            raise
        except (ComfyError, ffmpeg.FFmpegError) as exc:
            log.warning("%s: video failed, using a still instead: %s", shot.shot_id, exc)
            records[shot.shot_id] = ClipRecord(shot_id=shot.shot_id, mode="still", note=f"video failed: {exc}")
        ctx.write_json("clips.json", ClipManifest(clips=[records[s.shot_id] for s in plan.shots if s.shot_id in records]))
    ctx.write_json("clips.json", ClipManifest(clips=[records[s.shot_id] for s in plan.shots]))


# ---- music ---------------------------------------------------------------------------

KEYS = ["C major", "A minor", "D minor", "G major", "E minor", "F major", "D major", "B minor"]


def stage_music(ctx: StoryContext) -> None:
    ac = ctx.settings.audio
    sp = ctx.read_json("screenplay.json", Screenplay)
    plan = ctx.read_json("shots.json", ShotPlan)
    sel = ctx.read_json("selection.json", Selection)
    cues = {}
    if not ac.music_enabled:
        ctx.write_json("music.json", {"enabled": False, "cues": {}})
        return
    _comfy(ctx)
    world = ctx.store.world(ctx.read_raw("world.json")["world_id"])
    for scene in sp.scenes:
        seconds = sum(s.duration for s in plan.shots if s.scene_id == scene.scene_id)
        if seconds <= 0:
            continue
        dest = ctx.dir / MUSIC_DIR / f"{scene.scene_id}.flac"
        length = float(math.ceil(seconds) + 2)
        if not dest.exists():
            tags = (f"{scene.music or scene.mood}, {sel.genre_name} film score, {world.get('name', '')} atmosphere, "
                    f"instrumental, no vocals, soft background music")
            seed = _seed(ctx, f"{ctx.story_id}{scene.scene_id}music") % 2**31
            _run_to_file(ctx, ac.music_workflow, {
                "checkpoint": ac.music_checkpoint, "tags": tags, "lyrics": "[Instrumental]", "bpm": 80,
                "keyscale": KEYS[seed % len(KEYS)], "prompt_duration": length, "seconds": length,
                "seed": seed, "prompt_seed": seed, "prefix": f"mvgen/{ctx.story_id}/music",
            }, dest, ctx.settings.comfyui.audio_timeout)
        cues[scene.scene_id] = {"path": ctx.rel(dest), "seconds": seconds}
    ctx.write_json("music.json", {"enabled": True, "cues": cues})


# ---- assembly ---------------------------------------------------------------------------

def stage_assemble(ctx: StoryContext) -> None:
    plan = ctx.read_json("shots.json", ShotPlan)
    clips = {c.shot_id: c for c in ctx.read_json("clips.json", ClipManifest).clips}
    music = ctx.read_raw("music.json")
    ec, ac = ctx.settings.export, ctx.settings.audio
    final = ctx.dir / FINAL_DIR
    seg_dir = final / "segments"
    segments, cues, srt_entries, problems = [], [], [], []
    scene_start: dict[str, float] = {}
    t0 = 0.0
    for shot in plan.shots:
        scene_start.setdefault(shot.scene_id, t0)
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
            if line.audio:
                cues.append(ffmpeg.AudioCue(ctx.abs(line.audio), start, ac.dialogue_volume))
            text = f"{line.speaker}: {line.text}" if (ec.speaker_names and line.speaker) else line.text
            srt_entries.append((start, start + line.seconds, text))
        t0 += shot.duration
    total = round(t0, 3)

    for scene_id, cue in (music.get("cues") or {}).items():
        if scene_id in scene_start:
            cues.append(ffmpeg.AudioCue(ctx.abs(cue["path"]), scene_start[scene_id], ac.music_volume,
                                        max_seconds=cue["seconds"]))

    video = ffmpeg.concat_video(ec, segments, final / "video_only.mp4")
    audio = ffmpeg.mix_audio(ec, cues, total, final / "audio_mix.wav")
    srt = None
    if srt_entries and ec.subtitles != "none":
        srt = final / "subtitles.srt"
        srt.write_text(ffmpeg.build_srt(srt_entries), encoding="utf-8")
    episode = ffmpeg.mux(ec, video, audio, srt, final / "episode.mp4")
    shutil.rmtree(seg_dir, ignore_errors=True)
    video.unlink(missing_ok=True)
    audio.unlink(missing_ok=True)

    actual = ffmpeg.probe_duration(ec, episode)
    if abs(actual - total) > 0.5 + 0.02 * total:
        problems.append(f"episode is {actual:.1f}s but the shot plan adds up to {total:.1f}s")
    kinds = {s["codec_type"] for s in ffmpeg.probe_streams(ec, episode)}
    if not {"video", "audio"} <= kinds:
        problems.append(f"episode streams are {sorted(kinds)}")
    failed = [c.shot_id for c in clips.values() if c.note]
    if failed:
        problems.append(f"video failed and stills were used for: {', '.join(failed)}")
    ctx.write_json("final_report.json", FinalReport(
        episode=ctx.rel(episode), subtitles=ctx.rel(srt) if srt else None, expected_seconds=total,
        actual_seconds=round(actual, 2), shots=len(plan.shots),
        video_shots=sum(1 for c in clips.values() if c.mode == "video"),
        still_shots=sum(1 for c in clips.values() if c.mode != "video"),
        dialogue_lines=sum(1 for c in cues if c.max_seconds is None), music_cues=len(music.get("cues") or {}),
        problems=problems,
    ))


# ---- publish (after the episode is approved) -----------------------------------------------

def stage_publish(ctx: StoryContext) -> None:
    """Record lasting events and make this story's new worlds and characters canon."""
    sp = ctx.read_json("screenplay.json", Screenplay)
    world_id = ctx.read_raw("world.json")["world_id"]
    cast_ids = {m["character_id"] for m in ctx.cast()}
    events = ctx.llm.structured(StoryEvents, ctx.prompts.render(
        "events_extract", cast="\n".join(f"- {m['character_id']} {m['name']}" for m in ctx.cast()),
        screenplay=screenplay_text(sp),
    ))
    st = ctx.store
    st.db.events.delete_many({"story_id": ctx.story_id})  # re-running publish replaces this story's events
    last = st.db.events.find_one({"world_id": world_id}, sort=[("seq", -1)])
    seq = (last or {}).get("seq", 0)
    saved = []
    for e in events.events:
        cid = e.character_id if e.character_id in cast_ids else None
        seq += 1
        st.add_event({"story_id": ctx.story_id, "world_id": world_id, "seq": seq, "character_id": cid,
                      "kind": e.kind.lower(), "detail": e.detail})
        if cid and e.kind.lower() == "death":
            st.update_character(cid, {"status": "dead"})
        saved.append(e.model_dump())
    worlds, chars = st.promote_drafts(ctx.story_id)
    for cid in cast_ids:
        st.update_character(cid, {"timeline_position": f"after {ctx.story_id}"})
    st.update_story(ctx.story_id, {"status": "published"})
    ctx.write_json("kb_changes.json", {"events": saved, "worlds_made_canon": worlds, "characters_made_canon": chars})
