"""Checks that ComfyUI has the nodes and model files the configured workflows need."""
from __future__ import annotations

from ..config import Settings
from .client import ComfyClient
from .workflows import WorkflowError, WorkflowLibrary

NODE_PACKS = {
    "IPAdapter": "ComfyUI_IPAdapter_plus",
    "AILab_Qwen3TTS": "ComfyUI-QwenTTS",
}


def _options(spec) -> list:
    """Combo options from /object_info, old ([[...]]) or new (["COMBO", {"options": [...]}]) style."""
    if not spec:
        return []
    first = spec[0]
    if isinstance(first, list):
        return first
    if first == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1].get("options", [])
    return []


def required_workflows(settings: Settings) -> dict[str, list[tuple[str, str, str]]]:
    """workflow name -> [(class_type, input, wanted model file)]"""
    ckpt = ("CheckpointLoaderSimple", "ckpt_name", settings.image.checkpoint)
    wf: dict[str, list[tuple[str, str, str]]] = {"image_plain": [ckpt]}
    if settings.image.use_ipadapter:
        wf["image_styled"] = [ckpt]
        wf["image_styled_character"] = [ckpt]
    if settings.video.enabled:
        wf[settings.video.workflow] = [("UNETLoader", "unet_name", settings.video.unet),
                                       ("CLIPLoader", "clip_name", settings.video.text_encoder),
                                       ("VAELoader", "vae_name", settings.video.vae)]
    if settings.audio.tts_enabled:
        wf[settings.audio.voice_design_workflow] = []
        wf[settings.audio.voice_clone_workflow] = []
    if settings.audio.music_enabled:
        wf[settings.audio.music_workflow] = [("CheckpointLoaderSimple", "ckpt_name", settings.audio.music_checkpoint)]
    return wf


def check_comfy(settings: Settings, comfy: ComfyClient, lib: WorkflowLibrary) -> list[str]:
    problems: list[str] = []
    info = comfy.object_info()
    for name, models in required_workflows(settings).items():
        try:
            wf = lib.load(name)
        except WorkflowError as exc:
            problems.append(str(exc))
            continue
        for cls in sorted(wf.class_types()):
            if cls not in info:
                pack = next((p for prefix, p in NODE_PACKS.items() if cls.startswith(prefix)), None)
                hint = f" (install {pack})" if pack else " (update ComfyUI)"
                problems.append(f"{name}: node '{cls}' is not installed{hint}")
        for cls, inp, wanted in models:
            if cls not in info:
                continue
            options = _options(info[cls].get("input", {}).get("required", {}).get(inp))
            if options and wanted not in options:
                problems.append(f"{name}: '{wanted}' not found for {cls}.{inp}; ComfyUI has {options[:8]}")
    return sorted(set(problems))
