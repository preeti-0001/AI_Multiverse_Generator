"""Media stages through ComfyUI (one GPU, jobs queued ahead), then assembly with FFmpeg.

world_design -> character_design -> [designs gate] -> voices -> dialogue_audio -> shots
-> keyframes -> clips -> music -> assemble -> [episode gate] -> publish

Every image in a world uses the world's art style: its visual_style text in the prompt
and its style image (the surface view) through IP-Adapter style transfer. In realistic mode
every prompt also gets the photoreal style and negative prompt from settings.

Faces stay the same: every picture of a character uses the character's fixed identity seed,
its fixed appearance text, one of its approved design images as an IP-Adapter reference for
body and outfit (the face portrait for close and medium shots, the front view otherwise), and,
with `image.use_faceid`, IP-Adapter FaceID on the face portrait, which matches the face itself
through an insightface embedding. Once the designs are approved the character is locked and
its design images are never made again.

Incremental: keyframes, clips, dialogue lines and music remember a fingerprint of everything
that shapes each file (prompt, seed, reference images, settings, workflow). On a re-run only
the items whose fingerprint changed are made again.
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
    Selection,
    Shot,
    ShotBoard,
    ShotPlan,
    StoryEvents,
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
) -> tuple[str, dict]:
    """Workflow and values for one image in the world's art style, optionally matched to a character:
    `character_ref` steers body and outfit, `face_ref` (a face portrait) steers the face through FaceID."""
    ic = ctx.settings.image
    style_rel = (world.get("images") or {}).get("style")
    style_path = ctx.abs(style_rel) if style_rel else None
    realistic = ctx.mode == "realistic"
    positive = ", ".join(x for x in (ic.realistic_style if realistic else "", world.get("visual_style", ""),
                                     prompt, ic.style_suffix) if x)
    negative = f"{ic.negative}, {ic.realistic_negative}" if realistic else ic.negative
    values: dict = {
        "checkpoint": world.get("checkpoint") or ic.checkpoint, "positive": positive,
        "negative": negative, "width": size[0], "height": size[1], "seed": seed,
        "steps": ic.steps, "cfg": ic.cfg, "sampler": ic.sampler, "scheduler": ic.scheduler, "prefix": prefix,
    }
    workflow = "image_plain"
    if ic.use_ipadapter and use_style and style_path and style_path.exists():
        workflow = "image_styled"
        values.update(style_image=style_path, style_weight=ic.style_weight, ipadapter_preset=ic.ipadapter_preset)
        if character_ref is not None and character_ref.exists():
            workflow = "image_styled_character"
            values.update(character_image=character_ref, character_weight=ic.character_weight)
            if ctx.settings.faceid_active and face_ref is not None and face_ref.exists():
                workflow = "image_styled_face"
                values.update(face_image=face_ref, face_weight=ic.faceid_weight, face_v2_weight=ic.faceid_v2_weight,
                              faceid_preset=ic.faceid_preset, faceid_lora_strength=ic.faceid_lora_strength,
                              faceid_provider=ic.faceid_provider)
    return workflow, values


def world_image(ctx: StoryContext, world: dict, prompt: str, seed: int, size: tuple[int, int], dest: Path,
                character_ref: Path | None = None, use_style: bool = True) -> Path:
    wf, values = image_job(ctx, world, prompt, seed, size, f"mvgen/{ctx.story_id}/{dest.stem}", character_ref, use_style)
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
    timeout = ctx.settings.comfyui.image_timeout

    def need(key: str, path: Path) -> bool:
        rel = images.get(key)
        return not (rel and ctx.abs(rel).exists()) or not path.exists()

    def save() -> None:
        images["species"] = species_images
        ctx.store.update_world(world_id, {"images": images, "image_location": ctx.rel(folder)})
        world["images"] = images

    system = world.get("star_system") or {}
    home = next((p for p in system.get("planets", []) if p.get("is_home_world")), {})
    locations = world.get("key_locations") or [{"name": world["name"], "description": world.get("description", "")}]
    note = _note_text(ctx, "world_design", world_id)
    _comfy(ctx)

    # 1. The surface view defines the world's style; everything else waits for it.
    surface = folder / "view_3_surface.png"
    if need("view_3_surface", surface):
        world_image(ctx, world, f"epic wide establishing landscape of {world['name']}: {locations[0]['name']}, "
                    f"{locations[0]['description']}, {world.get('description', '')}"
                    f"{note}{_note_text(ctx, 'world_design', world_id + '/view_3_surface')}",
                    _seed(ctx, world_id + "view_3_surface"), w_wide, surface, use_style=False)
        images["view_3_surface"] = ctx.rel(surface)
    images["style"] = images["view_3_surface"]
    save()

    # 2. The other views and the species, queued together.
    jobs, dests = [], {}
    views = [
        ("view_1_star_system", f"the {system.get('name', '')} star system seen from deep space: "
         + "; ".join(f"{s['name']}, {s['description']}" for s in system.get("stars", []))
         + "; planets: " + "; ".join(p["name"] for p in system.get("planets", [])), w_wide),
        ("view_2_planet", f"the planet {home.get('name', world['name'])} seen from orbit, {home.get('description', '')}, "
         f"moons: {', '.join(home.get('moons', [])) or 'none'}", w_wide),
    ]
    for key, prompt, size in views:
        path = folder / f"{key}.png"
        if need(key, path):
            extra = note + _note_text(ctx, "world_design", f"{world_id}/{key}")
            wf, values = image_job(ctx, world, prompt + extra, _seed(ctx, world_id + key), size,
                                   f"mvgen/{world_id}/{key}")
            jobs.append((key, wf, values))
            dests[key] = path
    all_species = [world.get("main_species")] + list(world.get("other_species") or [])
    for sp in [s for s in all_species if s]:
        path = folder / f"species_{slug(sp['name'])}.png"
        rel = species_images.get(sp["name"])
        if not (rel and ctx.abs(rel).exists()):
            prompt = (f"full body character design of a {sp['name']} ({sp.get('status', '')}): {sp.get('appearance', '')}, "
                      f"standing, plain light grey background{note}")
            wf, values = image_job(ctx, world, prompt, _seed(ctx, world_id + sp["name"]), portrait,
                                   f"mvgen/{world_id}/species")
            jobs.append(("species:" + sp["name"], wf, values))
            dests["species:" + sp["name"]] = path
    for key, refs in run_jobs(ctx, jobs, timeout):
        path = _first(ctx, refs, dests[key], key)
        if key.startswith("species:"):
            species_images[key.split(":", 1)[1]] = ctx.rel(path)
        else:
            images[key] = ctx.rel(path)
        save()

    manifest = {k: v for k, v in images.items() if k != "species"}
    manifest["species"] = species_images
    manifest["hashes"] = {k: file_sha(ctx.abs(v)) for k, v in manifest.items() if isinstance(v, str)}
    ctx.write_json("world_design.json", {"world_id": world_id, "folder": ctx.rel(folder), "images": manifest})


# ---- character design ---------------------------------------------------------------

def identity_prompt(doc: dict) -> str:
    """The fixed words that describe a character's look, used in every picture of them."""
    return f"{doc['name']}, a {doc.get('species', '')}, {doc.get('appearance', '')}"


def identity_seed(doc: dict) -> int:
    return int((doc.get("identity") or {}).get("seed") or stable_seed(doc["character_id"]) % 2**31)


def stage_character_design(ctx: StoryContext) -> None:
    """front, face portrait, side, full-body portrait and 5 outfits per character, saved in the library.
    A locked character (approved before) is never redrawn."""
    world = ctx.store.world(ctx.read_raw("world.json")["world_id"])
    portrait = (ctx.settings.image.portrait_width, ctx.settings.image.portrait_height)
    timeout = ctx.settings.comfyui.image_timeout
    out = {}
    _comfy(ctx)
    for member in ctx.cast():
        cid = member["character_id"]
        doc = ctx.store.character(cid)
        folder = ctx.abs(doc["image_location"]) if doc.get("image_location") else ctx.library / "characters" / cid
        images = dict(doc.get("images") or {})
        locked = (doc.get("identity") or {}).get("locked")
        who = identity_prompt(doc)
        seed = identity_seed(doc)
        note = _note_text(ctx, "character_design", cid)
        views = [(k, f"{who}, wearing {doc.get('clothing', '')}, {desc}") for k, desc in CHARACTER_VIEWS]
        for i, outfit in enumerate(doc.get("outfits", [])[:5], start=1):
            views.append((f"outfit_{i}", f"{who}, wearing {outfit['description']}, full body, front view, "
                                         f"plain light grey background"))
        missing = [(k, p) for k, p in views if not (images.get(k) and (folder / f"{k}.png").exists())]
        if missing and locked:
            raise RuntimeError(
                f"{cid} {doc['name']} is locked but is missing images {[k for k, _ in missing]}; restore them, "
                f"or unlock the character (mvgen kb unlock {cid}) to draw new ones, which changes the face")

        def save(key: str, path: Path, cid=cid, images=images, folder=folder) -> None:
            images[key] = ctx.rel(path)
            ctx.store.update_character(cid, {"images": images, "image_location": ctx.rel(folder)})

        # The anchors first (front, then the face from the front), then everything else in one queue.
        for anchor in ("front", "portrait_face"):
            item = next(((k, p) for k, p in missing if k == anchor), None)
            if item:
                ref = folder / "front.png" if anchor != "front" else None
                path = folder / f"{anchor}.png"
                world_image(ctx, world, item[1] + note + _note_text(ctx, "character_design", f"{cid}/{anchor}"),
                            seed, portrait, path, character_ref=ref)
                save(anchor, path)
        jobs = []
        for key, prompt in missing:
            if key in ("front", "portrait_face"):
                continue
            ref = folder / ("portrait_face.png" if key == "side" else "front.png")
            wf, values = image_job(ctx, world, prompt + note + _note_text(ctx, "character_design", f"{cid}/{key}"),
                                   seed, portrait, f"mvgen/{cid}/{key}", character_ref=ref,
                                   face_ref=folder / "portrait_face.png")
            jobs.append((key, wf, values))
        for key, refs in run_jobs(ctx, jobs, timeout):
            save(key, _first(ctx, refs, folder / f"{key}.png", key))
        out[cid] = {"folder": ctx.rel(folder), "images": images, "locked": bool(locked),
                    "hashes": {k: file_sha(ctx.abs(v)) for k, v in images.items()}}
    ctx.write_json("character_design.json", out)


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

def stage_shots(ctx: StoryContext) -> None:
    board = ctx.read_json("shot_plan.json", ShotBoard)
    sp = ctx.read_json("screenplay.json", Screenplay)
    timings = ctx.read_json("line_timings.json", LineTimings)
    cfg, vcfg, gap = ctx.settings.shots, ctx.settings.video, ctx.settings.audio.gap_between_lines
    clip_seconds = vcfg.frames / vcfg.fps
    seed_base = int(ctx.store.story(ctx.story_id)["seed"])
    scenes = {s.scene_id: s for s in sp.scenes}

    shots: list[Shot] = []
    video_count = 0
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

def _character_refs(ctx: StoryContext, doc: dict, shot_type: str) -> tuple[Path | None, Path | None]:
    """(body reference, face reference): the approved face portrait for close and medium shots and the
    front view otherwise, plus the face portrait for FaceID in every shot."""
    refs = (doc.get("identity") or {}).get("refs") or doc.get("images") or {}
    close = any(w in shot_type.lower() for w in CLOSE_SHOTS)
    rel = refs.get("portrait_face" if close else "front") or refs.get("front")
    face = refs.get("portrait_face")
    return (ctx.abs(rel) if rel else None), (ctx.abs(face) if face else None)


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
        if shot.character_id:
            doc = ctx.store.character(shot.character_id)
            if doc:
                who = f"{identity_prompt(doc)}, wearing {doc.get('clothing', '')}, "
                ref, face = _character_refs(ctx, doc, shot.shot_type)
                seed = (identity_seed(doc) + shot.index) % 2**31
        prompt = (f"{shot.shot_type} shot, {who}{shot.visual_description}, {shot.environment}, {shot.time_of_day}, "
                  f"cinematic composition{_note_text(ctx, 'keyframes', shot.shot_id, shot.scene_id)}")
        wf, values = image_job(ctx, world, prompt, seed, (ic.wide_width, ic.wide_height),
                               f"mvgen/{ctx.story_id}/{shot.shot_id}", character_ref=ref, face_ref=face)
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
            unet=vc.unet, text_encoder=vc.text_encoder, vae=vc.vae, shift=vc.shift,
            positive=f"{shot.motion}{note}. {shot.camera_move} camera. {shot.visual_description}. {vc.motion_suffix}",
            negative=vc.negative, start_image=ctx.dir / KEY_DIR / f"{shot.shot_id}.png",
            width=vc.width, height=vc.height, frames=vc.frames, seed=shot.seed, steps=vc.steps, cfg=vc.cfg,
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
    sel = ctx.read_json("selection.json", Selection)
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
        tags = (f"{scene.music or scene.mood}, {sel.genre_name} film score, {world.get('name', '')} atmosphere, "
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


# ---- publish (after the episode is approved) -----------------------------------------------

def stage_publish(ctx: StoryContext) -> None:
    """Record lasting events and make this story's new worlds and characters canon."""
    world_id = ctx.read_raw("world.json")["world_id"]
    cast_ids = {m["character_id"] for m in ctx.cast()}
    events = ctx.llm.structured(StoryEvents, ctx.prompts.render(
        "events_extract", cast="\n".join(f"- {m['character_id']} {m['name']}" for m in ctx.cast()),
        screenplay=ctx.read_text("script.md"),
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
    lock_cast(ctx)  # canon characters always keep their approved face
    for cid in cast_ids:
        st.update_character(cid, {"timeline_position": f"after {ctx.story_id}"})
    st.update_story(ctx.story_id, {"status": "published"})
    ctx.write_json("kb_changes.json", {"events": saved, "worlds_made_canon": worlds, "characters_made_canon": chars})
