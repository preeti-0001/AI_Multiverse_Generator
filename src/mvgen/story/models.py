"""Data shapes for every story stage. These Pydantic models are the only schema
source: the JSON schema sent to Ollama is generated from them."""
from __future__ import annotations

from pydantic import BaseModel, Field


class Selection(BaseModel):
    seed: int
    world_id: str
    world_name: str
    genre_id: str
    genre_name: str
    theme_id: str
    theme_name: str
    format_id: str | None = None
    format_name: str | None = None
    start_idea_id: str | None = None


class PlanCharacter(BaseModel):
    character_id: str = Field(
        description="Existing character ID from the cast list, or empty string for a new character"
    )
    name: str
    role: str = Field(description="protagonist, antagonist, supporting, ...")
    description: str = Field(description="For new characters: appearance and personality. Else may be empty.")


class Plan(BaseModel):
    title: str
    logline: str
    main_conflict: str
    setting: str
    characters: list[PlanCharacter]
    beginning: str
    turning_points: list[str]
    climax: str
    ending: str
    connections: list[str] = Field(description="Links to existing characters, events or worlds")


class SceneOutline(BaseModel):
    scene_id: str = Field(description="SCENE_001, SCENE_002, ...")
    title: str
    location: str
    time_of_day: str
    character_ids: list[str]
    summary: str = Field(description="2-3 sentences: what happens")


class SceneList(BaseModel):
    scenes: list[SceneOutline]


class DialogueLine(BaseModel):
    character_id: str = Field(description="Speaker's character ID, or NARRATOR")
    text: str
    emotion: str
    on_screen: bool = Field(description="false if the speaker is off-screen or seen from behind")


class Scene(BaseModel):
    scene_id: str
    location: str
    time_of_day: str
    character_ids: list[str]
    action: str
    dialogues: list[DialogueLine]
    environment: str
    props: list[str]
    camera_notes: str
    mood: str
    sound: str


class Screenplay(BaseModel):
    story_id: str
    title: str
    world_id: str
    scenes: list[Scene]


class SoftNote(BaseModel):
    scene_id: str
    note: str


class SoftNotes(BaseModel):
    notes: list[SoftNote]


class ContinuityFinding(BaseModel):
    level: str  # error | warning | info
    check: str
    scene_id: str | None = None
    message: str


class ContinuityReport(BaseModel):
    passed: bool
    findings: list[ContinuityFinding]


# ---- production (cast, timing, shots, media) ------------------------------

class CastMember(BaseModel):
    character_id: str
    name: str
    role: str
    is_new: bool
    visual: str = Field(description="Appearance and clothing used in every image prompt")


class Cast(BaseModel):
    style: str
    world_style: str
    members: list[CastMember]


class LineTiming(BaseModel):
    scene_id: str
    index: int
    character_id: str
    text: str
    emotion: str
    on_screen: bool
    seconds: float
    start: float = 0.0  # offset inside its shot, filled in by shot planning


class LineTimings(BaseModel):
    method: str  # "estimate" until TTS exists, then "tts"
    lines: list[LineTiming]


class ShotDraft(BaseModel):
    shot_type: str = Field(description="establishing, wide, medium, close-up or over-the-shoulder")
    character_id: str = Field(description="The one character in frame, or empty string for none")
    camera_move: str = Field(description="static, slow push in, slow pull out, pan left or pan right")
    visual_description: str = Field(description="What is in the frame, for the image prompt")
    motion: str = Field(description="One simple movement during the shot, for the video prompt")
    line_indexes: list[int] = Field(description="Indexes of the dialogue lines spoken during this shot")
    duration_seconds: float


class ShotDraftList(BaseModel):
    shots: list[ShotDraft]


class Shot(BaseModel):
    shot_id: str
    scene_id: str
    index: int
    shot_type: str
    character_id: str | None
    camera_move: str
    visual_description: str
    motion: str
    environment: str
    time_of_day: str
    lines: list[LineTiming]
    duration: float
    mode: str  # "video" or "still"
    seed: int


class ShotPlan(BaseModel):
    total_seconds: float
    shots: list[Shot]


class ClipRecord(BaseModel):
    shot_id: str
    mode: str  # "video" or "still"
    clip: str | None = None
    note: str = ""


class ClipManifest(BaseModel):
    clips: list[ClipRecord]


class FinalReport(BaseModel):
    episode: str
    subtitles: str | None
    expected_seconds: float
    actual_seconds: float
    shots: int
    video_shots: int
    still_shots: int
    problems: list[str]
