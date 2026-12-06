"""Checks that ComfyUI has the nodes and model files the configured workflows need."""
from __future__ import annotations

from ..config import Settings
from .client import ComfyClient
from .workflows import WorkflowError, WorkflowLibrary

# (class_type, input) -> settings value that must be one of the options ComfyUI lists
MODEL_INPUTS = {
    ("CheckpointLoaderSimple", "ckpt_name"): lambda s: s.image.checkpoint,
    ("UNETLoader", "unet_name"): lambda s: s.video.unet,
    ("CLIPLoader", "clip_name"): lambda s: s.video.text_encoder,
    ("VAELoader", "vae_name"): lambda s: s.video.vae,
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


def check_comfy(settings: Settings, comfy: ComfyClient, lib: WorkflowLibrary) -> list[str]:
    """Returns a list of problems; empty means ready."""
    problems: list[str] = []
    info = comfy.object_info()
    names = [settings.image.reference_workflow, "keyframe"]
    if settings.image.keyframe_workflow != "keyframe":
        names.append(settings.image.keyframe_workflow)
    if settings.video.enabled:
        names.append(settings.video.workflow)
    for name in names:
        try:
            wf = lib.load(name)
        except WorkflowError as exc:
            problems.append(str(exc))
            continue
        for cls in sorted(wf.class_types()):
            if cls not in info:
                hint = " (install ComfyUI_IPAdapter_plus)" if cls.startswith("IPAdapter") else " (update ComfyUI)"
                problems.append(f"{name}: node '{cls}' is not installed{hint}")
        for (cls, inp), get in MODEL_INPUTS.items():
            if cls not in wf.class_types() or cls not in info:
                continue
            req = info[cls].get("input", {}).get("required", {})
            options = _options(req.get(inp))
            wanted = get(settings)
            if options and wanted not in options:
                problems.append(f"{name}: '{wanted}' not found for {cls}.{inp}; ComfyUI has {options[:8]}")
    return sorted(set(problems))
