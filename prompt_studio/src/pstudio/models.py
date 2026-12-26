"""Data models.

Two kinds:
- *Out models (WorldOut, PlacesOut, ...) are what the LLM fills in. Keep them flat and plain:
  a 4B local model has to produce them reliably.
- Stored models (Project, Place, Character, Story, ...) hold the design plus ids and uploads.
  One Project (= one world) is one JSON file.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, Field


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- LLM outputs
class NamedText(BaseModel):
    name: str
    description: str


class WorldOut(BaseModel):
    name: str
    logline: str = Field(description="one sentence pitch of the world")
    overview: str = Field(description="2-3 paragraphs: what this world is like to live in")
    rules: list[str] = Field(description="4-6 rules of how the world works (magic, technology, society)")
    factions: list[NamedText]
    species: list[NamedText]
    look: str = Field(description="the visual style for every image: medium, lighting, colour, era, mood")
    palette: str = Field(description="5-6 key colours, comma separated")


class PlaceOut(BaseModel):
    name: str
    kind: str = Field(description="city, forest, tavern, throne room, spaceship deck, ...")
    description: str = Field(description="2-3 sentences: what the place is and why it matters")
    mood: str
    visual: str = Field(description="what a camera sees: architecture, materials, light, weather, props. No people.")


class PlacesOut(BaseModel):
    places: list[PlaceOut]


class EpisodeSummary(BaseModel):
    number: int
    title: str
    summary: str


class OutlineOut(BaseModel):
    title: str
    logline: str
    synopsis: str = Field(description="2-4 paragraphs")
    themes: list[str]
    episodes: list[EpisodeSummary]


class CastPick(BaseModel):
    character_id: str = Field(description="exact ID of an existing character, or empty for a new one")
    name: str
    role: str
    description: str = Field(description="for a new character: who they are in 1-2 sentences")
    why: str


class CastOut(BaseModel):
    cast: list[CastPick]


class Voice(BaseModel):
    gender: str = ""
    age: str = ""
    pitch: str = ""
    pace: str = ""
    accent: str = ""
    texture: str = Field(default="", description="e.g. breathy, gravelly, warm, crisp")
    description: str = Field(default="", description="one sentence for a voice actor")
    sample_line: str = Field(default="", description="one line this character would say, 10-20 words")


class CharacterOut(BaseModel):
    species: str
    age: str
    summary: str = Field(description="2 paragraphs explaining the design: who they are and why they look this way")
    appearance: str = Field(description="face and body only in fixed concrete words; no clothing, no mood")
    personality: str
    history: str
    mannerisms: str = Field(description="how they move, stand and gesture")
    expressions: list[str] = Field(description="4-6 signature facial expressions")
    outfits: list[NamedText]
    voice: Voice


class CastInScene(BaseModel):
    character_id: str
    outfit: str = Field(description="name of one of the character's outfits")


class Line(BaseModel):
    speaker_id: str
    emotion: str = ""
    text: str


class SceneOut(BaseModel):
    place_name: str
    time_of_day: str
    characters: list[CastInScene]
    action: str = Field(description="what happens in the scene, 2-4 sentences")
    lines: list[Line]


class ScriptOut(BaseModel):
    scenes: list[SceneOut]


class ShotOut(BaseModel):
    framing: str = Field(description="extreme wide, wide, medium, close-up, over-the-shoulder, ...")
    camera_move: str = Field(description="static, slow push in, pan left, orbit, ...")
    composition: str = Field(description="what is in frame and where; the place and what characters do. No faces or clothes.")
    character_ids: list[str]
    motion: str = Field(description="the movement to animate in this shot, one or two small actions")
    duration: int = Field(description="seconds, 3-10")
    line_indexes: list[int]


class Music(BaseModel):
    genre: str = ""
    mood: str = ""
    instruments: str = ""
    tempo: str = ""
    ambience: str = Field(default="", description="background sound of the place")


class ShotsOut(BaseModel):
    shots: list[ShotOut]
    music: Music


# --------------------------------------------------------------------- stored
class Upload(BaseModel):
    path: str              # relative to the project folder
    name: str              # original file name
    media: str             # image | audio | video
    at: str = Field(default_factory=now)


class Entity(BaseModel):
    id: str = Field(default_factory=new_id)
    uploads: dict[str, Upload] = {}


class World(BaseModel):
    name: str = ""
    logline: str = ""
    overview: str = ""
    rules: list[str] = []
    factions: list[NamedText] = []
    species: list[NamedText] = []
    look: str = ""
    palette: str = ""


class Place(Entity, PlaceOut):
    pass


class Character(Entity):
    name: str
    role: str = ""
    brief: str = ""
    design: CharacterOut | None = None


class Shot(Entity, ShotOut):
    pass


class Scene(Entity, SceneOut):
    place_id: str = ""
    shots: list[Shot] = []
    music: Music | None = None


class Episode(Entity):
    number: int
    title: str = ""
    summary: str = ""
    scenes: list[Scene] = []


class CastEntry(BaseModel):
    character_id: str
    role: str = ""
    why: str = ""


class Story(Entity):
    title: str = ""
    idea: str = ""
    episodes_wanted: int = 3
    logline: str = ""
    synopsis: str = ""
    themes: list[str] = []
    cast: list[CastEntry] = []
    episodes: list[Episode] = []


class Project(BaseModel):
    id: str = Field(default_factory=new_id)
    created: str = Field(default_factory=now)
    # the brief the user typed
    title: str = ""
    style: str = ""
    genre: str = ""
    magic: str = ""
    tech: str = ""
    idea: str = ""
    world: World = World()
    places: list[Place] = []
    characters: list[Character] = []
    stories: list[Story] = []

    # ---- lookups ---------------------------------------------------------
    def place(self, pid: str) -> Place | None:
        return next((p for p in self.places if p.id == pid), None)

    def place_named(self, name: str) -> Place | None:
        n = name.strip().lower()
        return next((p for p in self.places if p.name.strip().lower() == n), None)

    def character(self, cid: str) -> Character | None:
        return next((c for c in self.characters if c.id == cid), None)

    def story(self, sid: str) -> Story | None:
        return next((s for s in self.stories if s.id == sid), None)

    def entity(self, eid: str) -> Entity | None:
        """Any place, character, story, episode, scene or shot by id."""
        for p in self.places:
            if p.id == eid:
                return p
        for c in self.characters:
            if c.id == eid:
                return c
        for s in self.stories:
            if s.id == eid:
                return s
            for e in s.episodes:
                if e.id == eid:
                    return e
                for sc in e.scenes:
                    if sc.id == eid:
                        return sc
                    for sh in sc.shots:
                        if sh.id == eid:
                            return sh
        return None

    @property
    def display_name(self) -> str:
        return self.world.name or self.title or "Untitled world"
