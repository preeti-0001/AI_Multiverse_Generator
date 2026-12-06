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
