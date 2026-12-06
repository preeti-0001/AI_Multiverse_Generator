"""The ordered list of stages, from world selection to the final episode."""
from __future__ import annotations

from .media import stage_assemble, stage_clips, stage_keyframes, stage_references
from .production import stage_cast, stage_shots, stage_timings
from .stages import (
    Stage,
    StoryContext,
    stage_continuity,
    stage_plan,
    stage_premise,
    stage_scene_list,
    stage_screenplay,
    stage_selection,
)


def _settings(*sections: str):
    def fn(ctx: StoryContext):
        return [getattr(ctx.settings, s).model_dump() for s in sections]
    return fn


def _with_workflows(*names_fn):
    """Hash the media settings and the workflow files a stage will submit."""
    def fn(ctx: StoryContext):
        out = []
        for get in names_fn:
            section, name = get(ctx)
            out.append(getattr(ctx.settings, section).model_dump())
            if ctx.workflows is not None and name:
                try:
                    out.append(ctx.workflows.load(name).digest())
                except Exception as exc:  # missing workflow: the stage itself will report it
                    out.append(f"missing:{exc}")
        return out
    return fn


STAGES: list[Stage] = [
    # --- story (LLM) ---
    Stage("selection", stage_selection, ["selection.json"]),
    Stage("premise", stage_premise, ["premise.md"], deps=["selection"], prompts=["premise"], uses_llm=True),
    Stage("plan", stage_plan, ["plan.json"], deps=["selection", "premise"], prompts=["plan"], uses_llm=True),
    Stage("scene_list", stage_scene_list, ["scene_list.json"], deps=["plan"], prompts=["scene_list"], uses_llm=True),
    Stage(
        "screenplay", stage_screenplay, ["screenplay.json", "scenes"],
        deps=["selection", "plan", "scene_list"], prompts=["scene_prose", "scene_extract"], uses_llm=True,
    ),
    Stage(
        "continuity", stage_continuity, ["continuity_report.json"],
        deps=["selection", "plan", "screenplay"], prompts=["continuity_soft"], uses_llm=True, gate="screenplay",
    ),
    # --- production planning ---
    Stage("cast", stage_cast, ["cast.json", "kb_changes.json"], deps=["selection", "plan"],
          extra_hash=_settings("image")),
    Stage("timings", stage_timings, ["line_timings.json"], deps=["screenplay"], extra_hash=_settings("shots")),
    Stage(
        "shots", stage_shots, ["shots.json"], deps=["screenplay", "timings"], prompts=["shot_plan"],
        uses_llm=True, extra_hash=_settings("shots", "video"),
    ),
    # --- media (ComfyUI, one GPU job at a time) ---
    Stage(
        "references", stage_references, ["assets/characters"], deps=["cast"], uses_comfy=True, gate="designs",
        extra_hash=_with_workflows(lambda c: ("image", c.settings.image.reference_workflow)),
    ),
    Stage(
        "keyframes", stage_keyframes, ["assets/keyframes"], deps=["cast", "shots", "references"], uses_comfy=True,
        extra_hash=_with_workflows(
            lambda c: ("image", "keyframe"), lambda c: ("image", c.settings.image.keyframe_workflow)
        ),
    ),
    Stage(
        "clips", stage_clips, ["clips.json", "videos/shots"], deps=["shots", "keyframes"], uses_comfy=True,
        extra_hash=_with_workflows(lambda c: ("video", c.settings.video.workflow)),
    ),
    # --- assembly (FFmpeg) ---
    Stage(
        "assemble", stage_assemble, ["final/episode.mp4", "final_report.json"],
        deps=["shots", "keyframes", "clips"], gate="episode", extra_hash=_settings("export"),
    ),
]

STAGE_INDEX = {s.name: i for i, s in enumerate(STAGES)}
