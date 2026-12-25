"""The ordered list of stages, from selection to a published episode.

All LLM writing (story, script, storyboard) happens before the first GPU image job, and all
ComfyUI work happens in one stretch after it, so the GPU switches between Ollama and ComfyUI
as few times as possible.

Review gates (docs/REVIEW_PROTOCOL.md):
  world       after `world`        only when this story designed a new world
  cast        after `cast`         only when this story designed new characters
  screenplay  after `shot_plan`    script, continuity report, storyboard
  designs     after `character_design`   approving locks every character's face
  episode     after `assemble`     approving publishes to canon
"""
from __future__ import annotations

from .media import (
    stage_assemble,
    stage_character_design,
    stage_clips,
    stage_dialogue_audio,
    stage_keyframes,
    stage_music,
    stage_publish,
    stage_shots,
    stage_voices,
    stage_world_design,
)
from .stages import (
    Stage,
    StoryContext,
    _reject_cast,
    _reject_world,
    cast_has_new,
    stage_bible,
    stage_cast,
    stage_continuity,
    stage_plan,
    stage_premise,
    stage_scene_list,
    stage_screenplay,
    stage_selection,
    stage_shot_plan,
    stage_world,
    world_is_new,
)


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
    # --- story (LLM) ---
    Stage("selection", stage_selection, ["selection.json"]),
    Stage("world", stage_world, ["world.json"], deps=["selection"], prompts=["world_choice", "world_design"],
          uses_llm=True, gate="world", gate_when=world_is_new, on_reject=_reject_world),
    Stage("premise", stage_premise, ["premise.md"], deps=["selection", "world"], prompts=["premise"], uses_llm=True),
    Stage("plan", stage_plan, ["plan.json"], deps=["world", "premise"], prompts=["plan"], uses_llm=True),
    Stage("cast", stage_cast, ["cast.json"], deps=["world", "plan"], prompts=["character_design"], uses_llm=True,
          gate="cast", gate_when=cast_has_new, on_reject=_reject_cast),
    Stage("bible", stage_bible, ["story_bible.md"], deps=["world", "plan", "cast"]),
    Stage("scene_list", stage_scene_list, ["scene_list.json"], deps=["bible", "cast"], prompts=["scene_list"],
          uses_llm=True),
    Stage("screenplay", stage_screenplay, ["screenplay.json", "script.md", "scenes/"],
          deps=["world", "plan", "cast", "bible", "scene_list"], prompts=["scene_prose", "scene_extract"], uses_llm=True),
    Stage("continuity", stage_continuity, ["continuity_report.json"], deps=["world", "cast", "bible", "screenplay"],
          prompts=["continuity_soft"], uses_llm=True),
    Stage("shot_plan", stage_shot_plan, ["shot_plan.json"], deps=["screenplay", "continuity"], prompts=["shot_plan"],
          uses_llm=True, gate="screenplay", extra_hash=_settings("shots")),
    # --- designs (ComfyUI) ---
    Stage("world_design", stage_world_design, ["world_design.json"], deps=["world"], uses_comfy=True,
          extra_hash=IMAGE_WF),
    Stage("character_design", stage_character_design, ["character_design.json"],
          deps=["cast", "world_design"], uses_comfy=True, gate="designs", extra_hash=IMAGE_WF),
    # --- audio (ComfyUI) ---
    Stage("voices", stage_voices, ["voices.json"], deps=["cast"], uses_comfy=True,
          extra_hash=_workflows(lambda c: ("audio", c.settings.audio.voice_design_workflow))),
    Stage("dialogue_audio", stage_dialogue_audio, ["line_timings.json"], files=["audio/dialogue"],
          deps=["screenplay", "voices"], uses_comfy=True, incremental=True,
          extra_hash=_workflows(lambda c: ("audio", c.settings.audio.voice_clone_workflow))),
    # --- shots and pictures ---
    Stage("shots", stage_shots, ["shots.json"], deps=["shot_plan", "dialogue_audio"],
          extra_hash=_settings("shots", "video")),
    Stage("keyframes", stage_keyframes, [], files=["assets/keyframes"], incremental=True,
          deps=["shots", "world_design", "character_design"], uses_comfy=True, extra_hash=IMAGE_WF),
    Stage("clips", stage_clips, ["clips.json"], files=["videos/shots"], deps=["shots", "keyframes"], uses_comfy=True,
          incremental=True, extra_hash=_workflows(lambda c: ("video", c.settings.video.workflow))),
    Stage("music", stage_music, ["music.json"], files=["audio/music"], deps=["screenplay", "shots"], uses_comfy=True,
          incremental=True, extra_hash=_workflows(lambda c: ("audio", c.settings.audio.music_workflow))),
    # --- assembly (FFmpeg) ---
    Stage("assemble", stage_assemble, ["final_report.json"], files=["final"],
          deps=["shots", "keyframes", "clips", "dialogue_audio", "music"], gate="episode",
          extra_hash=_settings("export", "audio")),
    # --- canon ---
    Stage("publish", stage_publish, ["kb_changes.json"], deps=["assemble"], prompts=["events_extract"], uses_llm=True),
]

STAGE_INDEX = {s.name: i for i, s in enumerate(STAGES)}
GATES = {s.gate: s for s in STAGES if s.gate}

# What a reviewer sees and approves at each gate. An approval stays valid while these outputs
# are unchanged, and is void as soon as any of them changes.
REVIEWED = {
    "world": ["world"],
    "cast": ["cast"],
    "screenplay": ["bible", "scene_list", "screenplay", "continuity", "shot_plan"],
    "designs": ["world_design", "character_design"],
    "episode": ["assemble"],
}
