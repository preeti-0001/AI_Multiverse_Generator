"""Episode media through ComfyUI (one GPU, jobs queued ahead), then assembly with FFmpeg.

designs -> voices -> dialogue_audio -> shots -> keyframes -> [images gate] -> clips -> music
-> assemble -> [video gate] -> publish

Every picture in a world uses the world's art style. A keyframe set in a place uses the place's
reference image as its style image, so the place looks the same in every shot and every episode.
A character in a shot is matched to the image of the outfit they wear in that scene (body and
clothes) and to their approved face portrait (IP-Adapter FaceID).

Only key shots (the storyboard's key moments, about video.key_shot_ratio of all shots) become
video clips; the rest are stills with a slow pan or zoom. That keeps a 2-5 minute episode within
a night's rendering on 8 GB.

Incremental: keyframes, clips, dialogue lines and music remember a fingerprint of everything
that shapes each file. On a re-run only the items whose fingerprint changed are made again.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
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
    Shot,
    ShotBoard,
    ShotPlan,
)
from .stages import NARRATOR, StoryContext, estimate_seconds, stable_seed

log = logging.getLogger(__name__)

KEY_DIR = "assets/keyframes"
CLIP_DIR = "videos/shots"
DIALOGUE_DIR = "audio/dialogue"
MUSIC_DIR = "audio/music"
FINAL_DIR = "final"

# Order matters: the front view is the anchor, the face portrait is made from it,
# and every other view follows the face portrait.
CHARACTER_VIEWS = [
    ("front", "full body, front view, standing straight, arms relaxed, facing the viewer, plain light grey background"),
    ("portrait_face", "close-up portrait of the face, head and shoulders, looking at the viewer, plain light grey background"),
    ("side", "full body, side profile view facing left, standing, plain light grey background"),
    ("portrait_full_body", "full body three-quarter view, natural confident pose, in their home environment"),
]
CLOSE_SHOTS = ("close", "medium", "over-the-shoulder", "over the shoulder")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "item"


@lru_cache(maxsize=4096)
def _sha_cached(path: str, size: int, mtime_ns: int) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()[:16]


def file_sha(path: Path) -> str:
    """Content hash, computed once per file version (keyed by size and modification time)."""
    try:
        st = Path(path).stat()
    except OSError:
        return "missing"
    return _sha_cached(str(path), st.st_size, st.st_mtime_ns)


def fingerprint(*parts) -> str:
    def norm(x):
        return f"file:{file_sha(x)}" if isinstance(x, Path) else x
    raw = json.dumps([norm(p) if not isinstance(p, dict) else {k: norm(v) for k, v in p.items()} for p in parts],
                     sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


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


def _graph(ctx: StoryContext, workflow: str, values: dict) -> dict:
    """Paths in values are uploaded first (inputs such as style_image, start_image, reference_audio)."""
    ready = {k: (_upload(ctx, v) if isinstance(v, Path) else v) for k, v in values.items()}
    return ctx.workflows.load(workflow).build(**ready)


def run_jobs(ctx: StoryContext, jobs: list[tuple[str, str, dict]], timeout: float) -> Iterator[tuple[str, list[dict]]]:
    """(key, workflow, values) jobs, queued ahead in ComfyUI. Yields (key, output refs) in order."""
    if not jobs:
        return
    graphs = ((key, _graph(ctx, wf, values)) for key, wf, values in jobs)
    run_many = getattr(ctx.comfy, "run_many", None)
    if run_many is None:
        for key, g in graphs:
            yield key, ctx.comfy.run(g, timeout=timeout)
        return
    yield from run_many(graphs, timeout, ctx.settings.comfyui.queue_ahead)


def _first(ctx: StoryContext, refs: list[dict], dest: Path, what: str) -> Path:
    if not refs:
        raise ComfyError(f"{what} produced no output")
    return ctx.comfy.download(refs[0], dest)


def _run_to_file(ctx: StoryContext, workflow: str, values: dict, dest: Path, timeout: float) -> Path:
    for _, refs in run_jobs(ctx, [(dest.name, workflow, values)], timeout):
        return _first(ctx, refs, dest, workflow)
    raise ComfyError(f"{workflow} produced no output")


def image_job(
    ctx: StoryContext, world: dict, prompt: str, seed: int, size: tuple[int, int], prefix: str,
    character_ref: Path | None = None, use_style: bool = True, face_ref: Path | None = None,
    style_ref: Path | None = None, design: bool = False, character_weight: float | None = None,
    extra_negative: str = "",
) -> tuple[str, dict]:
    """Workflow and values for one image in the world's art style, optionally matched to a character:
    `character_ref` steers body and outfit, `face_ref` (a face portrait) steers the face through FaceID.
    `style_ref` replaces the world's style image (a place's reference image, for keyframes there).

    `design` is for a character's reference pictures (one person on a plain background): the art style
    keeps its look words but loses its background/scenery/lens words, the world's style image (a wide
    landscape) steers less so it can't paint its scenery and colours in, and cropping is pushed away."""
    from ..studio.presets import ART_STYLE_INDEX

    ic = ctx.settings.image
    style_rel = (world.get("images") or {}).get("style")
    style_path = style_ref if style_ref is not None and style_ref.exists() else (ctx.abs(style_rel) if style_rel else None)
    preset = ART_STYLE_INDEX.get((world.get("basics") or {}).get("art_style", ""))
    visual = world.get("visual_style", "")
    if design:
        visual = design_style(visual)
    # the subject comes first: SDXL reads the prompt in 77-token pieces and the first piece counts most
    positive = ", ".join(x for x in (prompt, visual, ic.style_suffix) if x) if design else \
        ", ".join(x for x in (visual, prompt, ic.style_suffix) if x)
    negative = ", ".join(x for x in (ic.negative, preset.negative if preset else "",
                                     ic.design_negative if design else "", extra_negative) if x)
    values: dict = {
        "checkpoint": world.get("checkpoint") or ic.checkpoint, "positive": positive,
        "negative": negative, "width": size[0], "height": size[1], "seed": seed,
        "steps": ic.steps, "cfg": ic.cfg, "sampler": ic.sampler, "scheduler": ic.scheduler, "prefix": prefix,
    }
    workflow = "image_plain"
    if ic.use_ipadapter and use_style and style_path and style_path.exists():
        workflow = "image_styled"
        values.update(style_image=style_path, style_weight=ic.design_style_weight if design else ic.style_weight,
                      ipadapter_preset=ic.ipadapter_preset)
        if character_ref is not None and character_ref.exists():
            workflow = "image_styled_character"
            values.update(character_image=character_ref,
                          character_weight=ic.character_weight if character_weight is None else character_weight)
            if ctx.settings.faceid_active and face_ref is not None and face_ref.exists():
                workflow = "image_styled_face"
                values.update(face_image=face_ref, face_weight=ic.faceid_weight, face_v2_weight=ic.faceid_v2_weight,
                              faceid_preset=ic.faceid_preset, faceid_lora_strength=ic.faceid_lora_strength,
                              faceid_provider=ic.faceid_provider)
    return workflow, values


# Art-style phrases that describe a scene rather than a look; dropped from a character's design pictures.
_SCENE_WORDS = re.compile(r"background|scenery|landscape|environment|depth of field|bokeh|lens|establishing", re.I)


def design_style(visual_style: str) -> str:
    """The world's art style without its scene words, e.g. "anime key visual, clean cel shading,
    detailed painted background" -> "anime key visual, clean cel shading"."""
    return ", ".join(p.strip() for p in visual_style.split(",") if p.strip() and not _SCENE_WORDS.search(p))


def world_image(ctx: StoryContext, world: dict, prompt: str, seed: int, size: tuple[int, int], dest: Path,
                character_ref: Path | None = None, use_style: bool = True, design: bool = False,
                extra_negative: str = "") -> Path:
    wf, values = image_job(ctx, world, prompt, seed, size, f"mvgen/{ctx.story_id}/{dest.stem}", character_ref, use_style,
                           design=design, extra_negative=extra_negative)
    dest.parent.mkdir(parents=True, exist_ok=True)
    return _run_to_file(ctx, wf, values, dest, ctx.settings.comfyui.image_timeout)


def _seed(ctx: StoryContext, key: str) -> int:
    return stable_seed(key)


def _note_text(ctx: StoryContext, stage: str, *targets: str) -> str:
    """Reviewer notes for these items, added to the end of a generation prompt."""
    notes = [n["note"] for n in ctx.store.notes(ctx.story_id, stage) if n["target"] in targets]
    return (", " + ", ".join(notes)) if notes else ""


def _wf_digest(ctx: StoryContext, name: str) -> str:
    try:
        return ctx.workflows.load(name).digest()
    except Exception:
        return "missing"


# ---- designs: the reference images an episode needs -------------------------------------

def identity_prompt(doc: dict) -> str:
    """The fixed words that describe a character's look, used in every picture of them."""
    return f"{doc['name']}, a {doc.get('species', '')}, {doc.get('appearance', '')}"


def identity_seed(doc: dict) -> int:
    return int((doc.get("identity") or {}).get("seed") or stable_seed(doc["character_id"]) % 2**31)


def stage_designs(ctx: StoryContext) -> None:
    """Draw whatever this episode needs and does not have yet: character faces, the outfits worn
    in its scenes, and its places. Everything drawn is kept in the library for later episodes."""
    from ..studio import images

    app = ctx.app
    sp = ctx.read_json("screenplay.json", Screenplay)
    _comfy(ctx)
    outfits: dict[str, set[str]] = {}
    for scene in sp.scenes:
        for cid, oid in scene.outfits.items():
            outfits.setdefault(cid, set()).add(oid)
    out = {"characters": {}, "places": {}}
    for cid, oids in outfits.items():
        images.character(app, cid)
        images.outfits(app, cid, [o for o in oids if o])
        doc = ctx.store.character(cid)
        out["characters"][cid] = {"images": doc.get("images") or {},
                                  "outfits": {o["outfit_id"]: o.get("image") for o in doc.get("wardrobe") or []}}
    place_ids = sorted({s.place_id for s in sp.scenes if s.place_id})
    images.places(app, place_ids)
    for pid in place_ids:
        out["places"][pid] = ((ctx.store.place(pid) or {}).get("images") or {}).get("main")
    files = [v for c in out["characters"].values() for v in [*c["images"].values(), *c["outfits"].values()] if v]
    files += [v for v in out["places"].values() if v]
    out["hashes"] = {rel: file_sha(ctx.abs(rel)) for rel in files}
    ctx.write_json("designs.json", out)


def lock_cast(ctx: StoryContext) -> list[str]:
    """Called when the designs are approved: freeze each character's face references."""
    locked = []
    for member in ctx.cast():
        doc = ctx.store.character(member["character_id"])
        if not doc or (doc.get("identity") or {}).get("locked"):
            continue
        images = doc.get("images") or {}
        refs = {k: images[k] for k in ("front", "portrait_face") if k in images}
        ctx.store.lock_character(doc["character_id"], refs, {k: file_sha(ctx.abs(v)) for k, v in images.items()})
        locked.append(doc["character_id"])
    return locked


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
            folder = ctx.library / "characters" / doc["character_id"]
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
    """Every line spoken in its character's voice; timings come from the real audio.
    Only lines whose text or voice changed are spoken again."""
    sp = ctx.read_json("screenplay.json", Screenplay)
    voices = ctx.read_raw("voices.json")
    names = ctx.names()
    ac, ec = ctx.settings.audio, ctx.settings.export
    lines: list[LineTiming] = []
    jobs, dests = [], {}
    enabled = voices.get("enabled")
    if enabled:
        _comfy(ctx)
    wf_digest = _wf_digest(ctx, ac.voice_clone_workflow) if enabled else ""
    keep = set()
    for scene in sp.scenes:
        for i, d in enumerate(scene.dialogues):
            text = ffmpeg.clean_line(d.text)
            speaker = "" if d.character_id == NARRATOR else names.get(d.character_id, d.character_id)
            line = LineTiming(scene_id=scene.scene_id, index=i, character_id=d.character_id, speaker=speaker,
                              text=text, emotion=d.emotion, on_screen=d.on_screen, seconds=0.0)
            lines.append(line)
            if not (enabled and text):
                line.seconds = estimate_seconds(ctx.settings, text)
                continue
            v = voices["voices"].get(d.character_id) or voices["voices"][NARRATOR]
            dest = ctx.dir / DIALOGUE_DIR / f"{scene.scene_id}_{i:02d}.flac"
            key = dest.name
            keep.add(key)
            values = {
                "reference_audio": ctx.abs(v["path"]), "reference_text": v["text"], "text": text,
                "model_size": ac.tts_model_size, "language": ac.language,
                "seed": _seed(ctx, f"{ctx.story_id}{scene.scene_id}{i}") % 2**31, "prefix": f"mvgen/{ctx.story_id}/line",
            }
            fp = fingerprint(values, wf_digest)
            line.audio = ctx.rel(dest)
            if not ctx.item_fresh("dialogue_audio", key, fp, dest):
                jobs.append((key, ac.voice_clone_workflow, values))
                dests[key] = (dest, fp)
    for key, refs in run_jobs(ctx, jobs, ctx.settings.comfyui.audio_timeout):
        dest, fp = dests[key]
        _first(ctx, refs, dest, key)
        ctx.item_done("dialogue_audio", key, fp)
    for line in lines:
        if line.audio:
            line.seconds = round(ffmpeg.probe_duration(ec, ctx.abs(line.audio)), 3)
    _prune(ctx.dir / DIALOGUE_DIR, keep)
    ctx.write_json("line_timings.json", LineTimings(method="tts" if enabled else "estimate", lines=lines))


def _prune(folder: Path, keep: set[str]) -> None:
    """Remove files from earlier versions of the story that no longer belong to any item."""
    if folder.is_dir():
        for p in folder.iterdir():
            if p.is_file() and p.name not in keep:
                p.unlink()


# ---- shots: the storyboard fitted to the real audio ---------------------------------------

def pick_key_shots(board: ShotBoard, vcfg) -> set[int]:
    """Indexes (over the whole episode) of the shots to animate: the storyboard's key moments, at most
    key_shot_ratio of all shots, spread evenly over the episode when there are more key moments than that."""
    flat = [d for e in board.scenes for d in e.shots]
    if not vcfg.enabled or not flat:
        return set()
    budget = max(1, round(len(flat) * vcfg.key_shot_ratio))
    if vcfg.max_clips:
        budget = min(budget, vcfg.max_clips)
    keys = [i for i, d in enumerate(flat) if d.key_moment]
    if len(keys) <= budget:
        return set(keys)
    step = len(keys) / budget
    return {keys[int(k * step)] for k in range(budget)}


def stage_shots(ctx: StoryContext) -> None:
    board = ctx.read_json("shot_plan.json", ShotBoard)
    sp = ctx.read_json("screenplay.json", Screenplay)
    timings = ctx.read_json("line_timings.json", LineTimings)
    cfg, vcfg, gap = ctx.settings.shots, ctx.settings.video, ctx.settings.audio.gap_between_lines
    clip_seconds = vcfg.frames / vcfg.fps
    seed_base = stable_seed(ctx.story_id) % 100000
    scenes = {s.scene_id: s for s in sp.scenes}

    shots: list[Shot] = []
    chosen = pick_key_shots(board, vcfg)
    n = 0
    for entry in board.scenes:
        scene = scenes[entry.scene_id]
        scene_lines = [t for t in timings.lines if t.scene_id == scene.scene_id]
        for k, d in enumerate(entry.shots, start=1):
            shot_lines = [scene_lines[i].model_copy() for i in d.line_indexes if i < len(scene_lines)]
            offset = 0.4
            for t in shot_lines:
                t.start = round(offset, 3)
                offset += t.seconds + gap
            needed = offset + 0.3 if shot_lines else 0
            duration = round(max(min(max(d.duration_seconds, cfg.min_seconds), cfg.max_seconds), needed), 2)
            wants_video = n in chosen and duration <= clip_seconds * vcfg.max_stretch
            n += 1
            shot_id = f"{scene.scene_id}_SHOT_{k:02d}"
            shots.append(Shot(
                shot_id=shot_id, scene_id=scene.scene_id, index=k, shot_type=d.shot_type,
                character_id=d.character_id or None, outfit=scene.outfits.get(d.character_id) or None,
                place_id=scene.place_id, key_moment=d.key_moment, camera_move=d.camera_move,
                visual_description=d.visual_description, motion=d.motion, environment=scene.environment,
                time_of_day=scene.time_of_day, lines=shot_lines, duration=duration,
                mode="video" if wants_video else "still", seed=_seed(ctx, f"{seed_base}:{shot_id}"),
            ))
    ctx.write_json("shots.json", ShotPlan(total_seconds=round(sum(s.duration for s in shots), 2), shots=shots))


# ---- keyframes and clips ---------------------------------------------------------------

def _character_refs(ctx: StoryContext, doc: dict, shot_type: str, outfit_id: str | None) -> tuple[Path | None, Path | None]:
    """(body reference, face reference): the approved face portrait for close and medium shots, and the
    image of the outfit worn in this scene (else the front view) otherwise; the face portrait for FaceID."""
    refs = (doc.get("identity") or {}).get("refs") or doc.get("images") or {}
    images = doc.get("images") or {}
    outfit = next((o for o in doc.get("wardrobe") or [] if o["outfit_id"] == outfit_id), None)
    close = any(w in shot_type.lower() for w in CLOSE_SHOTS)
    body = (outfit or {}).get("image") or refs.get("front") or images.get("front")
    rel = (refs.get("portrait_face") or images.get("portrait_face")) if close else body
    face = refs.get("portrait_face") or images.get("portrait_face")
    return (ctx.abs(rel) if rel else None), (ctx.abs(face) if face else None)


def _outfit_text(doc: dict, outfit_id: str | None) -> str:
    outfit = next((o for o in doc.get("wardrobe") or [] if o["outfit_id"] == outfit_id), None)
    outfit = outfit or next(iter(doc.get("wardrobe") or []), None)
    return outfit["description"] if outfit else ""


def stage_keyframes(ctx: StoryContext) -> None:
    world = ctx.store.world(ctx.read_raw("world.json")["world_id"])
    plan = ctx.read_json("shots.json", ShotPlan)
    ic = ctx.settings.image
    _comfy(ctx)
    (ctx.dir / KEY_DIR).mkdir(parents=True, exist_ok=True)
    jobs, dests, keep = [], {}, set()
    for shot in plan.shots:
        dest = ctx.dir / KEY_DIR / f"{shot.shot_id}.png"
        keep.add(dest.name)
        ref, face, who, seed = None, None, "", shot.seed
        place = ctx.store.place(shot.place_id) if shot.place_id else None
        place_rel = ((place or {}).get("images") or {}).get("main")
        if shot.character_id:
            doc = ctx.store.character(shot.character_id)
            if doc:
                who = f"{identity_prompt(doc)}, wearing {_outfit_text(doc, shot.outfit)}, "
                ref, face = _character_refs(ctx, doc, shot.shot_type, shot.outfit)
                seed = (identity_seed(doc) + shot.index) % 2**31
        prompt = (f"{shot.shot_type} shot, {who}{shot.visual_description}, {shot.environment}, {shot.time_of_day}, "
                  f"cinematic composition{_note_text(ctx, 'keyframes', shot.shot_id, shot.scene_id)}")
        wf, values = image_job(ctx, world, prompt, seed, (ic.wide_width, ic.wide_height),
                               f"mvgen/{ctx.story_id}/{shot.shot_id}", character_ref=ref, face_ref=face,
                               style_ref=ctx.abs(place_rel) if place_rel else None)
        fp = fingerprint(wf, values, _wf_digest(ctx, wf))
        if not ctx.item_fresh("keyframes", shot.shot_id, fp, dest):
            jobs.append((shot.shot_id, wf, values))
            dests[shot.shot_id] = (dest, fp)
    for key, refs in run_jobs(ctx, jobs, ctx.settings.comfyui.image_timeout):
        dest, fp = dests[key]
        _first(ctx, refs, dest, key)
        ctx.item_done("keyframes", key, fp)
    _prune(ctx.dir / KEY_DIR, keep)


def stage_clips(ctx: StoryContext) -> None:
    plan = ctx.read_json("shots.json", ShotPlan)
    vc, ec = ctx.settings.video, ctx.settings.export
    old = {r.shot_id: r for r in (ctx.read_json("clips.json", ClipManifest).clips if ctx.has("clips.json") else [])}
    records: dict[str, ClipRecord] = {}
    (ctx.dir / CLIP_DIR).mkdir(parents=True, exist_ok=True)
    jobs, info = [], {}
    if any(s.mode == "video" for s in plan.shots):
        _comfy(ctx)
    wf_digest = _wf_digest(ctx, vc.workflow) if any(s.mode == "video" for s in plan.shots) else ""
    for shot in plan.shots:
        if shot.mode != "video":
            records[shot.shot_id] = ClipRecord(shot_id=shot.shot_id, mode="still")
            continue
        out = ctx.dir / CLIP_DIR / f"{shot.shot_id}.mp4"
        note = _note_text(ctx, "clips", shot.shot_id, shot.scene_id)
        values = dict(
            unet=vc.run_unet, text_encoder=vc.text_encoder, vae=vc.vae, shift=vc.shift,
            positive=f"{shot.motion}{note}. {shot.camera_move} camera. {shot.visual_description}. {vc.motion_suffix}",
            negative=vc.negative, start_image=ctx.dir / KEY_DIR / f"{shot.shot_id}.png",
            width=vc.width, height=vc.height, frames=vc.frames, seed=shot.seed, steps=vc.run_steps, cfg=vc.run_cfg,
            sampler=vc.sampler, scheduler=vc.scheduler, tile_size=vc.tile_size, temporal_size=vc.temporal_size,
            prefix=f"mvgen/{ctx.story_id}/{shot.shot_id}",
        )
        fp = fingerprint(values, wf_digest)
        prev = old.get(shot.shot_id)
        if ctx.item_fresh("clips", shot.shot_id, fp, out) and prev and prev.mode == "video":
            records[shot.shot_id] = prev
            continue
        jobs.append((shot.shot_id, vc.workflow, values))
        info[shot.shot_id] = (out, fp)

    def save() -> None:
        ctx.write_json("clips.json", ClipManifest(clips=[records[s.shot_id] for s in plan.shots if s.shot_id in records]))

    pending = iter(jobs)
    while True:
        try:
            for key, refs in run_jobs(ctx, list(pending), ctx.settings.comfyui.video_timeout):
                out, fp = info[key]
                frame_dir = ctx.dir / CLIP_DIR / f"{key}_frames"
                try:
                    frames = [ctx.comfy.download(r, frame_dir / f"{i:05d}.png") for i, r in enumerate(refs)]
                    if len(frames) < 2:
                        raise ComfyError(f"expected video frames, got {len(frames)} file(s)")
                    ffmpeg.frames_to_clip(ec, frames, vc.fps, out)
                    records[key] = ClipRecord(shot_id=key, mode="video", clip=f"{CLIP_DIR}/{key}.mp4")
                    ctx.item_done("clips", key, fp)
                except (ComfyError, ffmpeg.FFmpegError) as exc:
                    log.warning("%s: video failed, using a still instead: %s", key, exc)
                    records[key] = ClipRecord(shot_id=key, mode="still", note=f"video failed: {exc}")
                finally:
                    shutil.rmtree(frame_dir, ignore_errors=True)
                save()
            break
        except ComfyUnavailable:
            raise
        except ComfyError as exc:
            # A job failed even when retried alone: record it as a still and go on with the rest.
            failed = next(k for k, _, _ in jobs if k not in records)
            log.warning("%s: video failed, using a still instead: %s", failed, exc)
            records[failed] = ClipRecord(shot_id=failed, mode="still", note=f"video failed: {exc}")
            pending = iter([j for j in jobs if j[0] not in records])
            save()
    _prune(ctx.dir / CLIP_DIR, {Path(r.clip).name for r in records.values() if r.clip})
    ctx.write_json("clips.json", ClipManifest(clips=[records[s.shot_id] for s in plan.shots]))


# ---- music ---------------------------------------------------------------------------

KEYS = ["C major", "A minor", "D minor", "G major", "E minor", "F major", "D major", "B minor"]


def stage_music(ctx: StoryContext) -> None:
    ac = ctx.settings.audio
    sp = ctx.read_json("screenplay.json", Screenplay)
    plan = ctx.read_json("shots.json", ShotPlan)
    cues = {}
    if not ac.music_enabled:
        ctx.write_json("music.json", {"enabled": False, "cues": {}})
        return
    _comfy(ctx)
    world = ctx.store.world(ctx.read_raw("world.json")["world_id"])
    wf_digest = _wf_digest(ctx, ac.music_workflow)
    jobs, dests = [], {}
    for scene in sp.scenes:
        seconds = sum(s.duration for s in plan.shots if s.scene_id == scene.scene_id)
        if seconds <= 0:
            continue
        dest = ctx.dir / MUSIC_DIR / f"{scene.scene_id}.flac"
        length = float(math.ceil(seconds) + 2)
        story = ctx.store.story(ctx.episode().get("story_id", "")) or {}
        tone = (story.get("outline") or {}).get("tone", "")
        tags = (f"{scene.music or scene.mood}, {tone} film score, {world.get('name', '')} atmosphere, "
                f"instrumental, no vocals, soft background music{_note_text(ctx, 'music', scene.scene_id)}")
        seed = _seed(ctx, f"{ctx.story_id}{scene.scene_id}music") % 2**31
        values = {"checkpoint": ac.music_checkpoint, "tags": tags, "lyrics": "[Instrumental]", "bpm": 80,
                  "keyscale": KEYS[seed % len(KEYS)], "prompt_duration": length, "seconds": length,
                  "seed": seed, "prompt_seed": seed, "prefix": f"mvgen/{ctx.story_id}/music"}
        fp = fingerprint(values, wf_digest)
        if not ctx.item_fresh("music", scene.scene_id, fp, dest):
            jobs.append((scene.scene_id, ac.music_workflow, values))
            dests[scene.scene_id] = (dest, fp)
        cues[scene.scene_id] = {"path": ctx.rel(dest), "seconds": seconds}
    for key, refs in run_jobs(ctx, jobs, ctx.settings.comfyui.audio_timeout):
        dest, fp = dests[key]
        _first(ctx, refs, dest, key)
        ctx.item_done("music", key, fp)
    _prune(ctx.dir / MUSIC_DIR, {Path(c["path"]).name for c in cues.values()})
    ctx.write_json("music.json", {"enabled": True, "cues": cues})


# ---- assembly ---------------------------------------------------------------------------

def stage_assemble(ctx: StoryContext) -> None:
    plan = ctx.read_json("shots.json", ShotPlan)
    clips = {c.shot_id: c for c in ctx.read_json("clips.json", ClipManifest).clips}
    music = ctx.read_raw("music.json")
    ec, ac = ctx.settings.export, ctx.settings.audio
    final = ctx.dir / FINAL_DIR
    seg_dir = final / "segments"
    cues, srt_entries, problems = [], [], []
    scene_start: dict[str, float] = {}
    tasks = []
    t0 = 0.0
    for shot in plan.shots:
        scene_start.setdefault(shot.scene_id, t0)
        seg = seg_dir / f"{shot.shot_id}.mp4"
        rec = clips.get(shot.shot_id)
        if rec and rec.mode == "video" and rec.clip:
            tasks.append((ffmpeg.video_segment, (ec, ctx.dir / rec.clip, shot.duration, seg)))
        else:
            keyframe = ctx.dir / KEY_DIR / f"{shot.shot_id}.png"
            if not keyframe.exists():
                raise FileNotFoundError(f"missing keyframe {keyframe}")
            tasks.append((ffmpeg.still_segment, (ec, keyframe, shot.duration, shot.camera_move, seg)))
        for line in shot.lines:
            start = t0 + line.start
            if line.audio:
                cues.append(ffmpeg.AudioCue(ctx.abs(line.audio), start, ac.dialogue_volume))
            text = f"{line.speaker}: {line.text}" if (ec.speaker_names and line.speaker) else line.text
            srt_entries.append((start, start + line.seconds, text))
        t0 += shot.duration
    total = round(t0, 3)

    # Segments are independent: encode them in parallel (FFmpeg itself is the bottleneck).
    with ThreadPoolExecutor(max_workers=max(1, ec.workers)) as pool:
        segments = list(pool.map(lambda t: t[0](*t[1]), tasks))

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


# ---- publish (after the video is approved) ----------------------------------------------------

def stage_publish(ctx: StoryContext) -> None:
    """The episode's recap and lasting events go into memory; deaths change character status."""
    from ..studio.models import EpisodeRecap

    ep = ctx.episode()
    world_id = ctx.read_raw("world.json")["world_id"]
    cast_ids = {m["character_id"] for m in ctx.cast()}
    out = ctx.llm.structured(EpisodeRecap, ctx.prompts.render(
        "episode_recap", cast="\n".join(f"- {m['character_id']} {m['name']}" for m in ctx.cast()),
        script=ctx.read_text("script.md"),
    ))
    st = ctx.store
    st.db.events.delete_many({"story_id": ctx.story_id})  # re-running publish replaces this episode's events
    last = st.db.events.find_one({"world_id": world_id}, sort=[("seq", -1)])
    seq = (last or {}).get("seq", 0)
    saved = []
    for e in out.events:
        cid = e.character_id if e.character_id in cast_ids else None
        seq += 1
        st.add_event({"story_id": ctx.story_id, "parent_story": ep.get("story_id"), "world_id": world_id, "seq": seq,
                      "character_id": cid, "kind": e.kind.lower(), "detail": e.detail})
        if cid and e.kind.lower() == "death":
            st.update_character(cid, {"status": "dead"})
        saved.append(e.model_dump())
    lock_cast(ctx)
    report = ctx.read_raw("final_report.json")
    st.update_episode(ctx.story_id, {"recap": out.recap, "status": "published", "video": report.get("episode")})
    if ctx.embedder:
        ctx.embedder.index("episodes", st.find("episodes", {"episode_id": ctx.story_id})[0])
    ctx.write_json("kb_changes.json", {"recap": out.recap, "events": saved})
