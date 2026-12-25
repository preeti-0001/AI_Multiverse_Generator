"""Data shapes for every stage. These Pydantic models are the only schema source:
the JSON schema sent to Ollama is generated from them."""
from __future__ import annotations

from pydantic import BaseModel, Field

# ---- scripts --------------------------------------------------------------------


class DialogueLine(BaseModel):
    character_id: str = Field(description="Speaker's character ID, or NARRATOR")
    text: str = Field(description="Only the spoken words, no stage directions")
    emotion: str
    on_screen: bool = Field(description="false if the speaker is off-screen or seen from behind")


class Scene(BaseModel):
    scene_id: str
    place_id: str = ""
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
    music: str = Field(default="", description="Mood and instruments for this scene's background music")
    outfits: dict[str, str] = Field(default_factory=dict, description="character_id -> outfit_id in this scene")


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


class StoryEvent(BaseModel):
    character_id: str = Field(description="Character affected, or empty string for a world event")
    kind: str = Field(description="death, injury, travel, reveal, meeting, gain or loss")
    detail: str


class StoryEvents(BaseModel):
    events: list[StoryEvent]


class ContinuityFinding(BaseModel):
    level: str  # error | warning | info
    check: str
    scene_id: str | None = None
    message: str


class ContinuityReport(BaseModel):
    passed: bool
    findings: list[ContinuityFinding]


# ---- production ---------------------------------------------------------------------


class LineTiming(BaseModel):
    scene_id: str
    index: int
    character_id: str
    speaker: str
    text: str
    emotion: str
    on_screen: bool
    seconds: float
    audio: str | None = None  # file under the story folder
    start: float = 0.0  # offset inside its shot


class LineTimings(BaseModel):
    method: str  # "tts" or "estimate"
    lines: list[LineTiming]


class ShotDraft(BaseModel):
    shot_type: str = Field(description="establishing, wide, medium, close-up or over-the-shoulder")
    character_id: str = Field(description="The one character in frame, or empty string for none")
    camera_move: str = Field(description="static, slow push in, slow pull out, pan left or pan right")
    visual_description: str = Field(description="What is in the frame, for the image prompt")
    motion: str = Field(description="One small, slow movement during the shot, for the video prompt")
    line_indexes: list[int] = Field(description="Indexes of the dialogue lines spoken during this shot")
    duration_seconds: float
    key_moment: bool = Field(default=False, description="true for the few most dramatic moments, which get animated")


class ShotDraftList(BaseModel):
    shots: list[ShotDraft]


class SceneShots(BaseModel):
    scene_id: str
    shots: list[ShotDraft]


class ShotBoard(BaseModel):
    """The storyboard written by the LLM before any GPU work. Durations are estimates;
    the `shots` stage fits them to the recorded dialogue."""
    scenes: list[SceneShots]


class Shot(BaseModel):
    shot_id: str
    scene_id: str
    index: int
    shot_type: str
    character_id: str | None
    outfit: str | None = None
    place_id: str = ""
    key_moment: bool = False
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
    mode: str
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
    dialogue_lines: int
    music_cues: int
    problems: list[str]
