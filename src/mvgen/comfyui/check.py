"""Checks that ComfyUI has the nodes and model files the configured workflows need."""
from __future__ import annotations

import re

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
        if settings.faceid_active:
            wf["image_styled_face"] = [ckpt]
    if settings.video.enabled:
        wf[settings.video.workflow] = [("UNETLoader", "unet_name", settings.video.run_unet),
                                       ("CLIPLoader", "clip_name", settings.video.text_encoder),
                                       ("VAELoader", "vae_name", settings.video.vae)]
    if settings.audio.tts_enabled:
        wf[settings.audio.voice_design_workflow] = []
        wf[settings.audio.voice_clone_workflow] = []
    if settings.audio.music_enabled:
        wf[settings.audio.music_workflow] = [("CheckpointLoaderSimple", "ckpt_name", settings.audio.music_checkpoint)]
    return wf


# SDXL FaceID presets -> (models/ipadapter file, models/loras file or None), as ComfyUI_IPAdapter_plus finds them.
FACEID_FILES = {
    "FACEID": (r"faceid.sdxl\.(safetensors|bin)$", r"faceid.sdxl.lora\.safetensors$"),
    "FACEID PLUS V2": (r"faceid.plusv2.sdxl\.(safetensors|bin)$", r"faceid.plusv2.sdxl.lora\.safetensors$"),
    "FACEID PORTRAIT (style transfer)": (r"portrait.sdxl\.(safetensors|bin)$", None),
    "FACEID PORTRAIT UNNORM - SDXL only (strong)": (r"portrait.sdxl.unnorm\.(safetensors|bin)$", None),
}
FACEID_NAMES = {
    "FACEID": ("ip-adapter-faceid_sdxl.bin", "ip-adapter-faceid_sdxl_lora.safetensors"),
    "FACEID PLUS V2": ("ip-adapter-faceid-plusv2_sdxl.bin", "ip-adapter-faceid-plusv2_sdxl_lora.safetensors"),
    "FACEID PORTRAIT (style transfer)": ("ip-adapter-faceid-portrait_sdxl.bin", None),
    "FACEID PORTRAIT UNNORM - SDXL only (strong)": ("ip-adapter-faceid-portrait_sdxl_unnorm.bin", None),
}
CLIP_VISION = r"(ViT.H.14.*s32B.b79K|ipadapter.*sd15|sd1.?5.*model)\.(bin|safetensors)"


def check_faceid(settings: Settings, comfy: ComfyClient) -> list[str]:
    """FaceID's files are picked by name pattern inside the node, so /object_info can't show them;
    check the model folders instead (ComfyUI's /models/<folder> endpoint)."""
    preset = settings.image.faceid_preset
    if preset not in FACEID_FILES:
        return [f"image.faceid_preset '{preset}' is not an SDXL FaceID preset; use one of {sorted(FACEID_FILES)}"]
    lister = getattr(comfy, "list_models", None)
    if lister is None:
        return []
    ip_pat, lora_pat = FACEID_FILES[preset]
    ip_name, lora_name = FACEID_NAMES[preset]
    problems = []
    for folder, pattern, name in (("ipadapter", ip_pat, ip_name), ("loras", lora_pat, lora_name),
                                  ("clip_vision", CLIP_VISION, "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors")):
        if pattern is None:
            continue
        files = lister(folder)
        if files is not None and not any(re.search(pattern, f, re.IGNORECASE) for f in files):
            problems.append(f"FaceID ({preset}): put {name} in ComfyUI\\models\\{folder}\\")
    return problems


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
    if settings.faceid_active:
        problems += check_faceid(settings, comfy)
    return sorted(set(problems))
