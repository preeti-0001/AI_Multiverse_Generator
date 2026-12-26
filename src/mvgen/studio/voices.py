"""A character's reference voice: designed from a description, or uploaded as a recording.

Every line the character speaks in any story is cloned from this one reference (see
story.media.stage_dialogue_audio), so changing it changes how they sound in the next render.
A short preview line can be spoken in the voice to hear it before using it.
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import TYPE_CHECKING

from ..story.media import _comfy, _run_to_file
from ..story.stages import stable_seed

if TYPE_CHECKING:
    from ..app import App

AUDIO_TYPES = {".flac", ".wav", ".mp3", ".ogg", ".m4a"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _folder(a: App, character_id: str) -> Path:
    return a.settings.path("library") / "characters" / character_id


def _ctx(a: App, character_id: str):
    ctx = a.story(character_id)
    _comfy(ctx)
    a.guard.for_comfyui()
    return ctx


def _clear(folder: Path, stem: str, keep: Path | None = None) -> None:
    for old in folder.glob(f"{stem}.*"):
        if old != keep:
            old.unlink(missing_ok=True)


def design(a: App, character_id: str, description: str = "", new_seed: bool = False) -> dict:
    """Design the character's voice from a description (their 'voice' field when none is given).
    `new_seed` gives a different voice for the same description."""
    doc = a.store.character(character_id)
    ac = a.settings.audio
    description = description.strip() or doc.get("voice") or "a clear natural voice"
    seed = random.randrange(2**31) if new_seed else stable_seed(character_id) % 2**31
    ctx = _ctx(a, character_id)
    folder = _folder(a, character_id)
    dest = folder / "voice_reference.flac"
    _run_to_file(ctx, ac.voice_design_workflow, {
        "text": ac.voice_sample_text, "instruct": description, "model_size": ac.tts_model_size,
        "language": ac.language, "seed": seed, "prefix": f"mvgen/voices/{character_id}",
    }, dest, a.settings.comfyui.audio_timeout)
    _clear(folder, "voice_reference", keep=dest)
    _clear(folder, "voice_preview")
    ref = {"path": ctx.rel(dest), "text": ac.voice_sample_text, "description": description,
           "source": "designed", "seed": seed}
    a.store.update_character(character_id, {"voice_reference": ref, "voice_preview": None})
    return ref


def upload(a: App, character_id: str, filename: str, data: bytes, transcript: str) -> dict:
    """Use a recording as the character's voice. `transcript` is exactly what is said in it;
    the voice cloner needs it to copy the voice well."""
    ext = Path(filename or "").suffix.lower()
    if ext not in AUDIO_TYPES:
        raise ValueError(f"choose an audio file ({', '.join(sorted(AUDIO_TYPES))})")
    if not data:
        raise ValueError("the audio file is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("the audio file is too large (20 MB at most; a 5–15 second clip is best)")
    transcript = transcript.strip()
    if not transcript:
        raise ValueError("type exactly what is said in the recording")
    folder = _folder(a, character_id)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"voice_reference{ext}"
    dest.write_bytes(data)
    _clear(folder, "voice_reference", keep=dest)
    _clear(folder, "voice_preview")
    ref = {"path": a.story(character_id).rel(dest), "text": transcript, "description": "uploaded recording", "source": "uploaded"}
    a.store.update_character(character_id, {"voice_reference": ref, "voice_preview": None})
    return ref


def preview(a: App, character_id: str, text: str) -> str:
    """Speak a line in the character's voice; returns the preview file's stored path."""
    doc = a.store.character(character_id)
    ref = doc.get("voice_reference") or {}
    if not (ref.get("path") and a.settings.path_of(ref["path"]).exists()):
        raise ValueError(f"{doc['name']} has no voice yet; design or upload one first")
    text = text.strip()
    if not text:
        raise ValueError("type a line to hear")
    ac = a.settings.audio
    ctx = _ctx(a, character_id)
    dest = _folder(a, character_id) / "voice_preview.flac"
    _run_to_file(ctx, ac.voice_clone_workflow, {
        "reference_audio": a.settings.path_of(ref["path"]), "reference_text": ref["text"], "text": text,
        "model_size": ac.tts_model_size, "language": ac.language,
        "seed": stable_seed(character_id + text) % 2**31, "prefix": f"mvgen/voices/{character_id}/preview",
    }, dest, a.settings.comfyui.audio_timeout)
    rel = ctx.rel(dest)
    a.store.update_character(character_id, {"voice_preview": {"path": rel, "text": text}})
    return rel
