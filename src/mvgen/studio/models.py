"""Shapes of everything the LLM writes in the studio flow. The JSON schema sent to the model is
generated from these models, so they are the only schema source."""
from __future__ import annotations

from pydantic import BaseModel, Field

from ..story.models import DialogueLine, StoryEvent

# ---- worlds (three small calls: core, cosmos, geography) ------------------------------


class Calendar(BaseModel):
    name: str = Field(description="How years are counted, e.g. 'Years after the Flood'")
    current_year: int = Field(description="The year stories currently take place")
    description: str = Field(description="One sentence: months, seasons or festivals")


class Species(BaseModel):
    name: str
    description: str
    appearance: str = Field(description="What they look like, for an image")
    culture: str


class WorldCore(BaseModel):
    name_options: list[str] = Field(description="Exactly 3 different names for the world, short and memorable")
    summary: str = Field(description="3-4 sentences: what this world is and what makes it distinctive")
    rules: list[str] = Field(description="4-6 laws of this world that stories must never break")
    calendar: Calendar
    main_species: Species
    other_species: list[Species] = Field(description="0-3 other species; empty if only the main species exists")


class Star(BaseModel):
    name: str
    description: str


class Planet(BaseModel):
    name: str
    description: str
    is_home_world: bool = Field(description="true for exactly one planet: where stories happen")
    moons: list[str]


class SolarSystem(BaseModel):
    name: str
    stars: list[Star]
    description: str


class WorldCosmos(BaseModel):
    solar_system: SolarSystem
    planets: list[Planet] = Field(description="2-6 planets, exactly one with is_home_world true")


class Region(BaseModel):
    name: str
    kind: str = Field(description="kingdom, country, empire, republic, tribe lands, city-state, wilds, sea or desert")
    terrain: str = Field(description="One of: plains, forest, mountains, desert, swamp, tundra, hills, coast, islands, jungle")
    description: str = Field(description="One or two sentences: people, power, mood")
    ruler: str = Field(description="Who rules it, or empty string")
    x: int = Field(description="Map position of its centre, 5-95 from west to east")
    y: int = Field(description="Map position of its centre, 5-95 from north to south")


class Faction(BaseModel):
    name: str
    description: str
    goal: str
    region: str = Field(description="Name of the region it is based in, or empty string")


class PlaceDraft(BaseModel):
    name: str
    kind: str = Field(description="city, village, castle, temple, forest, harbour, ruin, tavern, lab, ...")
    region: str = Field(description="Name of the region it lies in")
    description: str = Field(description="One or two sentences: what happens here")
    visual: str = Field(description="What it looks like for an image: architecture, materials, light, scale")
    x: int = Field(description="Map position 5-95, near its region's centre")
    y: int = Field(description="Map position 5-95, near its region's centre")


class WorldGeography(BaseModel):
    regions: list[Region] = Field(description="4-8 regions that together cover the home world's main continent")
    factions: list[Faction] = Field(description="3-5 factions")
    places: list[PlaceDraft] = Field(description="6-10 specific places to film, spread over the regions")


# ---- stories ------------------------------------------------------------------------


class EpisodeSummary(BaseModel):
    title: str
    summary: str = Field(description="3-4 sentences: what happens in this episode and how it ends")


class StoryOutline(BaseModel):
    title: str
    logline: str = Field(description="One sentence: who wants what, and what stands in the way")
    synopsis: str = Field(description="One paragraph: the whole story")
    tone: str = Field(description="A few words, e.g. 'tense, hopeful, bittersweet'")
    beginning: str
    middle: str
    ending: str
    episodes: list[EpisodeSummary]


class CastPick(BaseModel):
    character_id: str = Field(description="ID of an existing character to reuse, or empty string for a new one")
    name: str
    role: str = Field(description="protagonist, antagonist, mentor, ally, rival, ...")
    description: str = Field(description="For a new character: who they are in one or two sentences")
    why: str = Field(description="Why this story needs them, in one sentence")


class CastProposal(BaseModel):
    members: list[CastPick]


class OutfitDraft(BaseModel):
    name: str = Field(description="Short name, e.g. 'travel cloak' or 'court dress'")
    description: str = Field(description="Clothing only, for an image prompt")


class CharacterSheet(BaseModel):
    name: str
    role: str
    species: str
    gender: str
    age: int
    appearance: str = Field(description="Face, hair, eyes, skin, build, one distinctive mark; no clothing")
    personality: str
    voice: str = Field(description="How they sound: gender, age, pitch, pace, accent, texture")
    history: str
    outfits: list[OutfitDraft] = Field(description="2-3 outfits; the first is their everyday clothing")


class PlacePick(BaseModel):
    place_id: str = Field(description="ID of an existing place to reuse, or empty string for a new one")
    name: str
    kind: str
    region: str = Field(description="Name of an existing region")
    description: str
    visual: str = Field(description="For a new place: what it looks like for an image")
    why: str


class RelicPick(BaseModel):
    relic_id: str = Field(description="ID of an existing artifact to reuse, or empty string for a new one")
    name: str
    description: str
    visual: str = Field(description="What it looks like")
    owner: str = Field(description="Character ID of its owner, or empty string")


class SettingProposal(BaseModel):
    places: list[PlacePick]
    relics: list[RelicPick] = Field(description="0-4 important objects the story turns on")


# ---- episodes -------------------------------------------------------------------------


class Appearance(BaseModel):
    character_id: str
    outfit_id: str = Field(description="ID of one of this character's outfits, or empty string for a new outfit")
    new_outfit_name: str = Field(description="Only for a new outfit, else empty string")
    new_outfit_description: str = Field(description="Only for a new outfit: clothing only, else empty string")


class SceneOutline(BaseModel):
    place_id: str = Field(description="ID of one of the story's places")
    time_of_day: str = Field(description="dawn, morning, noon, afternoon, dusk, evening or night")
    characters: list[Appearance]
    summary: str = Field(description="2-3 sentences: what happens and why")
    ends_with: str = Field(description="One sentence: the situation at the end, where the next scene starts")


class EpisodeOutline(BaseModel):
    title: str
    summary: str
    scenes: list[SceneOutline]


class SceneWriting(BaseModel):
    action: str = Field(description="What we see happen, 2-4 sentences, present tense")
    dialogues: list[DialogueLine]
    mood: str
    camera_notes: str = Field(description="How it is filmed, in a few words")
    music: str = Field(description="Mood and instruments of the background music")


class EpisodeRecap(BaseModel):
    recap: str = Field(description="4-6 sentences: what happened in this episode, for later episodes to remember")
    events: list[StoryEvent]


class SuggestedEpisode(BaseModel):
    title: str
    summary: str
