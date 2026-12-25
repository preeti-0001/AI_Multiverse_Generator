"""The ordered stages that turn an approved episode script into a published video.

The LLM writes the storyboard before the first GPU job, and all ComfyUI work happens in one
stretch after it, so the GPU switches between Ollama and ComfyUI as few times as possible.

Review gates (a story in quick mode skips both):
  images  after `keyframes`   every still, outfit and place, before any video is made
  video   after `assemble`    the finished episode; approving publishes it
"""
from __future__ import annotations

from .media import (
    stage_assemble,
    stage_clips,
    stage_designs,
    stage_dialogue_audio,
    stage_keyframes,
    stage_music,
    stage_publish,
    stage_shots,
    stage_voices,
)
from .stages import Stage, StoryContext, import_inputs, stage_import, stage_shot_plan


def _settings(*sections: str):
    def fn(ctx: StoryContext):
        return [getattr(ctx.settings, s).model_dump() for s in sections]
    return fn


def _workflows(*names):
    """Settings sections plus the workflow files a stage will submit."""
    def fn(ctx: StoryContext):
        out = []
        for get in names:
            section, name = get(ctx)
            out.append(getattr(ctx.settings, section).model_dump())
            if ctx.workflows is not None and name:
                try:
                    out.append(ctx.workflows.load(name).digest())
                except Exception as exc:  # the stage itself reports a missing workflow
                    out.append(f"missing:{exc}")
        return out
    return fn


IMAGE_WF = _workflows(lambda c: ("image", "image_plain"), lambda c: ("image", "image_styled"),
                      lambda c: ("image", "image_styled_character"), lambda c: ("image", "image_styled_face"))

STAGES: list[Stage] = [
    # --- text (LLM) ---
    Stage("import", stage_import, ["world.json", "cast.json", "screenplay.json", "script.md"],
          extra_hash=import_inputs),
    Stage("shot_plan", stage_shot_plan, ["shot_plan.json"], deps=["import"], prompts=["shot_plan"], uses_llm=True,
          extra_hash=_settings("shots")),
    # --- pictures and audio (ComfyUI) ---
    Stage("designs", stage_designs, ["designs.json"], deps=["import"], uses_comfy=True, extra_hash=IMAGE_WF),
    Stage("voices", stage_voices, ["voices.json"], deps=["import"], uses_comfy=True,
          extra_hash=_workflows(lambda c: ("audio", c.settings.audio.voice_design_workflow))),
    Stage("dialogue_audio", stage_dialogue_audio, ["line_timings.json"], files=["audio/dialogue"],
          deps=["import", "voices"], uses_comfy=True, incremental=True,
          extra_hash=_workflows(lambda c: ("audio", c.settings.audio.voice_clone_workflow))),
    Stage("shots", stage_shots, ["shots.json"], deps=["shot_plan", "dialogue_audio"],
          extra_hash=_settings("shots", "video")),
    Stage("keyframes", stage_keyframes, [], files=["assets/keyframes"], incremental=True,
          deps=["shots", "designs"], uses_comfy=True, gate="images", extra_hash=IMAGE_WF),
    Stage("clips", stage_clips, ["clips.json"], files=["videos/shots"], deps=["shots", "keyframes"], uses_comfy=True,
          incremental=True, extra_hash=_workflows(lambda c: ("video", c.settings.video.workflow))),
    Stage("music", stage_music, ["music.json"], files=["audio/music"], deps=["import", "shots"], uses_comfy=True,
          incremental=True, extra_hash=_workflows(lambda c: ("audio", c.settings.audio.music_workflow))),
    # --- assembly (FFmpeg) ---
    Stage("assemble", stage_assemble, ["final_report.json"], files=["final"],
          deps=["shots", "keyframes", "clips", "dialogue_audio", "music"], gate="video",
          extra_hash=_settings("export", "audio")),
    # --- memory ---
    Stage("publish", stage_publish, ["kb_changes.json"], deps=["assemble"], prompts=["episode_recap"], uses_llm=True),
]

STAGE_INDEX = {s.name: i for i, s in enumerate(STAGES)}
GATES = {s.gate: s for s in STAGES if s.gate}

# What a reviewer sees and approves at each gate. An approval stays valid while these outputs
# are unchanged, and is void as soon as any of them changes.
REVIEWED = {
    "images": ["designs", "shots", "keyframes"],
    "video": ["assemble"],
}
