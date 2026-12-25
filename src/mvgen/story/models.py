"""Data shapes for every stage. These Pydantic models are the only schema source:
the JSON schema sent to Ollama is generated from them."""
from __future__ import annotations

from pydantic import BaseModel, Field

# ---- selection and worlds ----------------------------------------------------


class Selection(BaseModel):
    seed: int
    genre_id: str
    genre_name: str
    theme_id: str
    theme_name: str
    format_id: str | None = None
    format_name: str | None = None
    start_idea_id: str | None = None
    world_mode: str  # "existing" or "new"
    world_hint_id: str | None = None  # existing world Python suggests when world_mode is "existing"


class WorldChoice(BaseModel):
    world_id: str = Field(description="ID of an existing world to reuse, or empty string for a new world")
    world_name: str = Field(description="Name of the world (existing or new)")
    concept: str = Field(description="For a new world: 2-3 sentences on what makes it distinctive")


class Star(BaseModel):
    name: str
    description: str


class Planet(BaseModel):
    name: str
    description: str
    is_home_world: bool
    moons: list[str]


class StarSystem(BaseModel):
    name: str
    stars: list[Star]
    planets: list[Planet]
    description: str


class Species(BaseModel):
    name: str
    status: str = Field(description="dominant, common, rare, rumoured or extinct")
    description: str
    appearance: str = Field(description="Visual description for an image")
    culture: str


class KeyLocation(BaseModel):
    name: str
    description: str


class WorldDesign(BaseModel):
    name: str
    description: str
    era: str
    current_year: int = Field(description="The year stories currently take place, in the world's own calendar")
    calendar: str = Field(description="How years are counted, e.g. 'Years after the Founding'")
    technology: str
    magic: str
    rules: list[str] = Field(description="Laws of this world that stories must never break")
    forbidden_terms: list[str] = Field(
        description="Single words for things that must never appear in this world, e.g. electricity, guns"
    )
    key_locations: list[KeyLocation]
    visual_style: str = Field(
        description="One art style for everything in this world: medium, rendering, palette, lighting, mood"
    )
    allowed_genres: list[str] = Field(description="Genre IDs that suit this world")
    star_system: StarSystem
    main_species: Species
    other_species: list[Species]


# ---- plan and characters ------------------------------------------------------


class PlanCharacter(BaseModel):
    character_id: str = Field(description="Existing character ID from the cast list, or empty string for a new character")
    name: str
    role: str = Field(description="protagonist, antagonist, supporting, ...")
    description: str = Field(description="For new characters: who they are, look and personality in one or two sentences")
    alternate_of: str = Field(description="For an alternate version of an existing character in another world: that character's ID, else empty")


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


class Outfit(BaseModel):
    name: str
    description: str = Field(description="Clothing only, for an image prompt")


class Relationship(BaseModel):
    character_id: str
    kind: str


class CharacterDesign(BaseModel):
    name: str
    role: str
    species: str
    birth_year: int = Field(description="Year of birth in the world's calendar")
    appearance: str = Field(description="Face, hair, body, skin, distinctive marks; no clothing")
    clothing: str = Field(description="Everyday outfit")
    outfits: list[Outfit] = Field(description="Exactly 5 different outfits")
    personality: str
    voice: str = Field(description="How they sound: gender, age, pitch, pace, accent, texture")
    relationships: list[Relationship]
    history: str
    timeline_position: str = Field(description="Where they are in their life story when this episode starts")


# ---- scenes ---------------------------------------------------------------------


class SceneOutline(BaseModel):
    scene_id: str = Field(description="SCENE_001, SCENE_002, ...")
    title: str
    beat: str = Field(description="The plan beat this scene shows: beginning, turning point, climax or ending")
    location: str
    time_of_day: str
    character_ids: list[str]
    summary: str = Field(description="2-3 sentences: what happens, and why (cause and effect)")
    ends_with: str = Field(description="One sentence: the situation at the end, which the next scene starts from")


class SceneList(BaseModel):
    scenes: list[SceneOutline]


class DialogueLine(BaseModel):
    character_id: str = Field(description="Speaker's character ID, or NARRATOR")
    text: str = Field(description="Only the spoken words, no stage directions")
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
    music: str = Field(default="", description="Mood and instruments for this scene's background music")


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
