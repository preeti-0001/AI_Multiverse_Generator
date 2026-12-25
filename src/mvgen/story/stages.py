"""Story stages: selection -> world -> premise -> plan -> cast -> bible -> scene list -> screenplay
-> continuity -> shot plan.

Every JSON/Markdown output is a story artifact in MongoDB. The runner decides
whether a stage needs to run; stages only do the work.

Consistency:
  - The story bible (story_bible.md) holds the fixed facts (world, characters with IDs, ages and
    looks, plot beats) and is repeated verbatim in every scene and shot prompt.
  - Each scene is written from the previous scene's real ending, and the outline's location,
    time and cast are copied into the extracted scene, so the script cannot drift from the outline.
  - script.md is the whole screenplay in one fixed, line-numbered format.

Human review (docs/REVIEW_PROTOCOL.md): reviewer notes for a stage reach its prompt as a
"revision" block with the previous version, and re-running the stage applies them. A draft
world or character made by this story is revised in place: same ID, same folder.
"""
from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ..config import Settings
from ..continuity import checker
from ..gpu import GpuGuard
from ..llm.ollama import OllamaClient
from ..llm.prompts import PromptLibrary
from ..store import DRAFT, Store, name_key
from . import context as kbctx
from .models import (
    CharacterDesign,
    ContinuityFinding,
    ContinuityReport,
    Plan,
    Scene,
    SceneList,
    SceneShots,
    Screenplay,
    Selection,
    ShotBoard,
    ShotDraftList,
    SoftNotes,
    WorldChoice,
    WorldDesign,
)

if TYPE_CHECKING:
    from ..comfyui.client import ComfyClient
    from ..comfyui.workflows import WorkflowLibrary

NARRATOR = "NARRATOR"
NO_REVISION = "(none)"


@dataclass
class StoryContext:
    settings: Settings
    store: Store
    llm: OllamaClient
    prompts: PromptLibrary
    guard: GpuGuard
    story_id: str
    comfy: ComfyClient | None = None
    workflows: WorkflowLibrary | None = None

    @property
    def dir(self) -> Path:
        """Folder for this story's images, audio and video."""
        return self.settings.story_dir(self.story_id)

    @property
    def library(self) -> Path:
        return self.settings.path("library")

    @property
    def mode(self) -> str:
        return self.settings.story.mode

    def rel(self, path: Path) -> str:
        """Paths saved in MongoDB are relative to the project root, with forward slashes."""
        try:
            return Path(path).resolve().relative_to(self.settings.root.resolve()).as_posix()
        except ValueError:
            return Path(path).as_posix()

    def abs(self, rel: str) -> Path:
        return self.settings.path_of(rel)

    # artifacts (MongoDB)
    def read_json(self, name: str, model: type[BaseModel]):
        return model.model_validate(self.store.get_artifact(self.story_id, name))

    def read_raw(self, name: str) -> Any:
        return self.store.get_artifact(self.story_id, name)

    def write_json(self, name: str, obj: BaseModel | dict) -> None:
        data = obj.model_dump(mode="json") if isinstance(obj, BaseModel) else obj
        self.store.put_artifact(self.story_id, name, data)

    def read_text(self, name: str) -> str:
        return self.store.get_artifact(self.story_id, name)

    def write_text(self, name: str, text: str) -> None:
        self.store.put_artifact(self.story_id, name, text)

    def has(self, name: str) -> bool:
        return self.store.has_artifact(self.story_id, name)

    # cached lookups
    def world(self) -> dict:
        return self.read_raw("world.json")["world"]

    def cast(self) -> list[dict]:
        return self.read_raw("cast.json")["members"]

    def names(self) -> dict[str, str]:
        return {m["character_id"]: m["name"] for m in self.cast()}

    # reviewer notes
    def notes(self, stage: str, target: str | None = None) -> list[dict]:
        """Notes for a stage. With a target: the notes for that item plus the stage-wide ones."""
        rows = self.store.notes(self.story_id, stage)
        if target is None:
            return rows
        return [n for n in rows if not n["target"] or n["target"] == target]

    def revision(self, stage: str, target: str | None = None, previous: Any = None) -> str:
        notes = self.notes(stage, target)
        if not notes:
            return NO_REVISION
        return revision_block(notes, previous)

    # incremental media items
    def item_fresh(self, stage: str, key: str, fp: str, path: Path) -> bool:
        return path.exists() and self.store.item_fp(self.story_id, stage, key) == fp

    def item_done(self, stage: str, key: str, fp: str) -> None:
        self.store.set_item(self.story_id, stage, key, fp)


def revision_block(notes: list[dict], previous: Any = None) -> str:
    lines = ["A human reviewer asked for these changes. Apply every note exactly, and keep everything",
             "the notes do not mention as it was:"]
    lines += [f"- {n['note']}" + (f" (about {n['target']})" if n.get("target") else "") for n in notes]
    if previous:
        prev = previous if isinstance(previous, str) else json.dumps(previous, ensure_ascii=False, indent=1)
        lines += ["", "Previous version:", prev.strip()]
    return "\n".join(lines)


@dataclass
class Stage:
    name: str
    fn: Callable[[StoryContext], None]
    outputs: list[str]                       # artifact names; "folder/" means every artifact under it
    files: list[str] = field(default_factory=list)   # paths under the story folder (media)
    deps: list[str] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    uses_llm: bool = False
    uses_comfy: bool = False
    gate: str | None = None
    gate_when: Callable[[StoryContext], bool] | None = None  # the gate only waits when this is true
    incremental: bool = False                # keeps its files when inputs change; checks each item itself
    version: int = 1
    extra_hash: Callable[[StoryContext], Any] | None = None
    on_reject: Callable[[StoryContext], None] | None = None  # extra cleanup when a human rejects the stage


# ---- helpers -----------------------------------------------------------------

def _pick(rng: random.Random, rows: list[dict], recent: list[str], penalty: float, key: str) -> dict:
    if not rows:
        raise ValueError("nothing to choose from; run `mvgen init` to load the seed data")
    weights = []
    for r in rows:
        try:
            w = max(float(r.get("weight", 1) or 1), 0.0)
        except (TypeError, ValueError):
            w = 1.0
        weights.append(w * penalty ** recent.count(r[key]))
    if sum(weights) <= 0:
        weights = [1.0] * len(rows)
    return rng.choices(rows, weights=weights, k=1)[0]


def stable_seed(key: str) -> int:
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)


def _cast_text(ctx: StoryContext) -> str:
    return "\n".join(
        f"- {m['character_id']} {m['name']} ({m['role']}, {m['species']}): {m['visual']}" for m in ctx.cast()
    )


def _plan_summary(plan: Plan) -> str:
    return (
        f"Title: {plan.title}\nLogline: {plan.logline}\nConflict: {plan.main_conflict}\n"
        f"Setting: {plan.setting}\nBeginning: {plan.beginning}\nTurning points: {'; '.join(plan.turning_points)}\n"
        f"Climax: {plan.climax}\nEnding: {plan.ending}"
    )


def _open_notes(ctx: StoryContext, stage: str, doc: dict, target: str | None) -> list[dict]:
    """Notes for this world/character that its document has not taken in yet."""
    applied = set(doc.get("applied_notes") or [])
    return [n for n in ctx.notes(stage, target) if n["note_id"] not in applied]


def _design_fields(doc: dict, model: type[BaseModel]) -> dict:
    return {k: doc.get(k) for k in model.model_fields}


# ---- stages ----------------------------------------------------------------------

def stage_selection(ctx: StoryContext) -> None:
    s = ctx.settings.story
    story = ctx.store.story(ctx.story_id)
    rng = random.Random(int(story["seed"]))
    st = ctx.store

    worlds = st.worlds()  # canon only
    world_mode, hint = "new", None
    if worlds and rng.random() >= s.new_world_chance:
        hint = _pick(rng, worlds, st.recent_values("world_id", s.recent_window), s.repeat_penalty, "world_id")
        world_mode = "existing"

    rows = st.reference("genres")
    genres = [g for g in rows if g.get("kind") == "genre"]
    formats = [g for g in rows if g.get("kind") == "format"]
    if hint and hint.get("allowed_genres"):
        genres = [g for g in genres if g["id"] in hint["allowed_genres"]] or genres
    genre = _pick(rng, genres, st.recent_values("genre_id", s.recent_window), s.repeat_penalty, "id")
    fmt = _pick(rng, formats, st.recent_values("format_id", s.recent_window), s.repeat_penalty, "id") if formats else None
    theme = _pick(rng, st.reference("themes"), st.recent_values("theme_id", s.recent_window), s.repeat_penalty, "id")
    ideas = st.reference("start_ideas")
    idea = rng.choice(ideas) if ideas else None

    sel = Selection(
        seed=int(story["seed"]), genre_id=genre["id"], genre_name=genre["name"], theme_id=theme["id"],
        theme_name=theme["name"], format_id=fmt["id"] if fmt else None, format_name=fmt["name"] if fmt else None,
        start_idea_id=idea["id"] if idea else None, world_mode=world_mode,
        world_hint_id=hint["world_id"] if hint else None,
    )
    ctx.write_json("selection.json", sel)
    st.update_story(ctx.story_id, {"genre_id": sel.genre_id, "theme_id": sel.theme_id, "format_id": sel.format_id})


REALISTIC_STYLE_WORDS = ("photo", "realis", "live-action", "live action", "cinematic", "film")


def _world_validator(ctx: StoryContext) -> Callable[[WorldDesign], list[str]]:
    def validate(d: WorldDesign) -> list[str]:
        p = []
        homes = [x for x in d.star_system.planets if x.is_home_world]
        if len(homes) != 1:
            p.append("star_system.planets: exactly one planet must have is_home_world true")
        if not d.star_system.stars:
            p.append("star_system.stars: give at least one star")
        if not 1 <= len(d.other_species) <= 4:
            p.append("other_species: give 1 to 4 species")
        if not 2 <= len(d.key_locations) <= 6:
            p.append("key_locations: give 2 to 6 locations")
        if len(d.visual_style.split()) < 8:
            p.append("visual_style: describe the art style in at least one full sentence")
        if ctx.mode == "realistic" and not any(w in d.visual_style.lower() for w in REALISTIC_STYLE_WORDS):
            p.append("visual_style: realistic mode needs photorealistic live-action cinematography, "
                     "e.g. 'photorealistic live-action film, natural light, 35mm, muted colour grade'")
        bad = [t for t in d.forbidden_terms if len(t.split()) > 2]
        if bad:
            p.append(f"forbidden_terms must be single words or short terms, not {bad}")
        return p
    return validate


def _world_design_prompt(ctx: StoryContext, sel: Selection, name: str, concept: str, existing: list[dict],
                         revision: str) -> list[dict]:
    st = ctx.store
    return ctx.prompts.render(
        "world_design", world_name=name, concept=concept,
        genre_theme=kbctx.genre_theme_text(st, sel), idea=kbctx.idea_text(st, sel),
        genres=", ".join(f"{g['id']} {g['name']}" for g in st.reference("genres") if g.get("kind") == "genre"),
        other_worlds=kbctx.worlds_list([w for w in existing if w.get("name") != name]),
        mode_rules=kbctx.mode_rules(ctx.mode), revision=revision,
    )


def stage_world(ctx: StoryContext) -> None:
    """Reuse a world if it exists in the database; otherwise design and save a new one (as a draft).
    A draft this story made earlier is kept, and revised in place when a reviewer left notes."""
    sel = ctx.read_json("selection.json", Selection)
    st = ctx.store
    existing = st.worlds(story_id=ctx.story_id)

    mine = next((w for w in existing if w.get("created_by_story") == ctx.story_id
                 and w.get("canon_status") == DRAFT), None)
    if mine:
        notes = _open_notes(ctx, "world", mine, None)
        if notes:
            design = ctx.llm.structured(
                WorldDesign,
                _world_design_prompt(ctx, sel, mine["name"], mine.get("description", ""), existing,
                                     revision_block(notes, _design_fields(mine, WorldDesign))),
                validate=_world_validator(ctx),
            )
            fields = design.model_dump()
            fields["allowed_genres"] = _allowed_genres(st, design, sel)
            fields["applied_notes"] = list(mine.get("applied_notes") or []) + [n["note_id"] for n in notes]
            fields["images"] = {}  # its look may have changed: design images are made again
            st.update_world(mine["world_id"], fields)
            mine = st.world(mine["world_id"])
        _save_world(ctx, mine, created=True)
        return

    if sel.world_mode == "existing" and sel.world_hint_id:
        world = st.find_world(world_id=sel.world_hint_id, story_id=ctx.story_id)
        if world:
            _save_world(ctx, world, created=False)
            return

    choice = ctx.llm.structured(
        WorldChoice,
        ctx.prompts.render(
            "world_choice", worlds=kbctx.worlds_list(existing), genre_theme=kbctx.genre_theme_text(st, sel),
            idea=kbctx.idea_text(st, sel), mode=sel.world_mode, mode_rules=kbctx.mode_rules(ctx.mode),
        ),
    )
    world = st.find_world(world_id=choice.world_id, name=choice.world_name, story_id=ctx.story_id)
    if world:
        _save_world(ctx, world, created=False)
        return

    design = ctx.llm.structured(
        WorldDesign,
        _world_design_prompt(ctx, sel, choice.world_name, choice.concept, existing, NO_REVISION),
        validate=_world_validator(ctx),
    )
    world_id = st.next_id("WORLD")
    doc = design.model_dump()
    doc.update(
        world_id=world_id, allowed_genres=_allowed_genres(st, design, sel), weight=1.0, canon_status=DRAFT,
        created_by_story=ctx.story_id, image_location=ctx.rel(ctx.library / "worlds" / world_id),
        images={}, checkpoint=None, mode=ctx.mode,
        applied_notes=[n["note_id"] for n in ctx.notes("world")],
    )
    world = st.insert_world(doc)
    _save_world(ctx, world, created=True)


def _allowed_genres(st: Store, design: WorldDesign, sel: Selection) -> list[str]:
    genre_ids = [g["id"] for g in st.reference("genres") if g.get("kind") == "genre"]
    allowed = [g for g in design.allowed_genres if g in genre_ids]
    if sel.genre_id not in allowed:
        allowed.append(sel.genre_id)
    return allowed


def _save_world(ctx: StoryContext, world: dict, created: bool) -> None:
    ctx.write_json("world.json", {"world_id": world["world_id"], "created": created, "world": world})
    ctx.store.update_story(ctx.story_id, {"world_id": world["world_id"]})


def _reject_world(ctx: StoryContext) -> None:
    ctx.store.delete_drafts(ctx.story_id, "worlds")


def world_is_new(ctx: StoryContext) -> bool:
    return bool(ctx.has("world.json") and ctx.read_raw("world.json").get("created"))


def stage_premise(ctx: StoryContext) -> None:
    sel = ctx.read_json("selection.json", Selection)
    world = ctx.world()
    chars = ctx.store.characters(world_id=world["world_id"], story_id=ctx.story_id,
                                 limit=ctx.settings.story.max_context_characters)
    ids = [c["character_id"] for c in chars]
    messages = ctx.prompts.render(
        "premise", world=kbctx.world_text(world), genre_theme=kbctx.genre_theme_text(ctx.store, sel),
        start_idea=kbctx.idea_text(ctx.store, sel), cast=kbctx.cast_text(chars),
        rules=kbctx.rules_text(ctx.store, world),
        events=kbctx.events_text(ctx.store, world["world_id"], ids, ctx.settings.story.max_context_events),
        target_seconds=ctx.settings.story.target_seconds, max_characters=ctx.settings.story.max_characters,
        mode_rules=kbctx.mode_rules(ctx.mode),
        revision=ctx.revision("premise", previous=ctx.store.previous_artifact(ctx.story_id, "premise.md")),
    )
    ctx.write_text("premise.md", ctx.llm.chat(messages) + "\n")


def stage_plan(ctx: StoryContext) -> None:
    sel = ctx.read_json("selection.json", Selection)
    world = ctx.world()
    chars = ctx.store.characters(world_id=world["world_id"], story_id=ctx.story_id,
                                 limit=ctx.settings.story.max_context_characters)
    others = [c for c in ctx.store.characters(story_id=ctx.story_id) if c["world_id"] != world["world_id"]]
    limit = ctx.settings.story.max_characters

    def validate(plan: Plan) -> list[str]:
        p = []
        if not 1 <= len(plan.characters) <= limit:
            p.append(f"characters: use between 1 and {limit} characters, not {len(plan.characters)}")
        for c in plan.characters:
            if c.character_id and not ctx.store.find_character(character_id=c.character_id, story_id=ctx.story_id):
                p.append(f"character_id '{c.character_id}' does not exist; use an ID from the list or an empty string")
            if c.alternate_of and not ctx.store.find_character(character_id=c.alternate_of, story_id=ctx.story_id):
                p.append(f"alternate_of '{c.alternate_of}' does not exist; use an existing ID or an empty string")
            if not c.character_id and not c.description.strip():
                p.append(f"new character '{c.name}' needs a description")
        names = [name_key(c.name) for c in plan.characters]
        if len(set(names)) != len(names):
            p.append("characters: every character needs a different name")
        if not plan.turning_points:
            p.append("turning_points: give at least one")
        return p

    messages = ctx.prompts.render(
        "plan", world=kbctx.world_text(world), genre_theme=kbctx.genre_theme_text(ctx.store, sel),
        premise=ctx.read_text("premise.md"), planner=kbctx.planner_text(ctx.store), cast=kbctx.cast_text(chars),
        other_worlds_cast=kbctx.cast_text(others[:8]) if others else "(none)",
        rules=kbctx.rules_text(ctx.store, world), max_characters=limit, mode_rules=kbctx.mode_rules(ctx.mode),
        revision=ctx.revision("plan", previous=ctx.store.previous_artifact(ctx.story_id, "plan.json")),
    )
    plan = ctx.llm.structured(Plan, messages, validate=validate)
    ctx.write_json("plan.json", plan)
    ctx.store.update_story(ctx.story_id, {"title": plan.title})


def stage_cast(ctx: StoryContext) -> None:
    """Reuse characters that exist in the database; design and save new ones (as drafts).
    This story's own drafts are kept between runs (same ID, same face) and revised in place
    when a reviewer left notes; drafts the plan no longer uses are deleted."""
    plan = ctx.read_json("plan.json", Plan)
    world = ctx.world()
    st = ctx.store
    members, created = [], []
    for pc in plan.characters:
        doc = st.find_character(character_id=pc.character_id, name=pc.name, world_id=world["world_id"],
                                story_id=ctx.story_id)
        if doc is None:
            doc = _design_character(ctx, pc, plan, world)
        elif doc.get("created_by_story") == ctx.story_id and doc.get("canon_status") == DRAFT:
            notes = _open_notes(ctx, "cast", doc, doc["character_id"])
            if notes:
                doc = _design_character(ctx, pc, plan, world, revise=doc, notes=notes)
        if doc.get("created_by_story") == ctx.story_id and doc.get("canon_status") == DRAFT:
            created.append(doc["character_id"])
        members.append({
            "character_id": doc["character_id"], "name": doc["name"], "role": pc.role or doc.get("role", ""),
            "species": doc.get("species", ""), "is_new": doc["character_id"] in created,
            "visual": ", ".join(x for x in (doc.get("appearance", ""), doc.get("clothing", "")) if x),
            "voice": doc.get("voice", ""),
        })
    keep = [m["character_id"] for m in members]
    st.db.characters.delete_many({"created_by_story": ctx.story_id, "canon_status": DRAFT,
                                  "character_id": {"$nin": keep}})
    ctx.write_json("cast.json", {"world_id": world["world_id"], "members": members, "created": created})


def _design_character(ctx: StoryContext, pc, plan: Plan, world: dict, revise: dict | None = None,
                      notes: list[dict] | None = None) -> dict:
    st = ctx.store
    known = [c for c in st.characters(story_id=ctx.story_id) if not revise or c["character_id"] != revise["character_id"]]
    known_ids = {c["character_id"] for c in known}
    species = [world.get("main_species", {}).get("name", "")] + [s["name"] for s in world.get("other_species", [])]
    year = int(world.get("current_year") or 0)

    def validate(d: CharacterDesign) -> list[str]:
        p = []
        if len(d.outfits) != 5:
            p.append(f"outfits: give exactly 5 outfits, not {len(d.outfits)}")
        if year and d.birth_year > year:
            p.append(f"birth_year must be at most the current year {year}")
        if len(d.appearance.split()) < 12:
            p.append("appearance: describe face shape, eyes, hair, skin, build and one distinctive mark (12+ words)")
        return p

    design = ctx.llm.structured(
        CharacterDesign,
        ctx.prompts.render(
            "character_design", world=kbctx.world_text(world), character_name=pc.name, role=pc.role,
            description=pc.description, plan=_plan_summary(plan), species=", ".join(s for s in species if s),
            known=kbctx.cast_text(known[:10]), current_year=year or "unknown",
            alternate=(kbctx.character_line(st.character(pc.alternate_of)) if pc.alternate_of else "(not an alternate)"),
            mode_rules=kbctx.mode_rules(ctx.mode),
            revision=revision_block(notes, _design_fields(revise, CharacterDesign)) if revise and notes else NO_REVISION,
        ),
        validate=validate,
    )
    fields = design.model_dump()
    fields["relationships"] = [r for r in fields["relationships"] if r["character_id"] in known_ids]
    if revise:
        cid = revise["character_id"]
        fields["name"] = revise["name"]  # the plan, scenes and other notes refer to this name
        fields["applied_notes"] = list(revise.get("applied_notes") or []) + [n["note_id"] for n in notes or []]
        fields["images"] = {}            # the look changed: design images are made again
        fields["voice_reference"] = None
        st.update_character(cid, fields)
        return st.character(cid)
    character_id = st.next_id("CHAR")
    fields.update(
        character_id=character_id, world_id=world["world_id"],
        original_id=pc.alternate_of if pc.alternate_of in known_ids else None, status="alive",
        canon_status=DRAFT, created_by_story=ctx.story_id, first_story=ctx.story_id, world_locked=False,
        image_location=ctx.rel(ctx.library / "characters" / character_id), images={},
        voice_reference=None, applied_notes=[n["note_id"] for n in ctx.notes("cast", character_id)],
        # Identity: one seed for every picture of this character; locked when its designs are approved.
        identity={"seed": stable_seed(character_id) % 2**31, "locked": False},
    )
    return st.insert_character(fields)


def _reject_cast(ctx: StoryContext) -> None:
    ctx.store.delete_drafts(ctx.story_id, "characters")


def cast_has_new(ctx: StoryContext) -> bool:
    return bool(ctx.has("cast.json") and ctx.read_raw("cast.json").get("created"))


def stage_bible(ctx: StoryContext) -> None:
    """The fixed facts of this story in one plain document (no LLM)."""
    cast = ctx.cast()
    chars = [c for c in (ctx.store.character(m["character_id"]) for m in cast) if c]
    roles = {m["character_id"]: m["role"] for m in cast}
    text = kbctx.story_bible(ctx.mode, ctx.world(), ctx.read_raw("plan.json"), chars, roles)
    ctx.write_text("story_bible.md", text)


def stage_scene_list(ctx: StoryContext) -> None:
    s = ctx.settings.story
    cast_ids = [m["character_id"] for m in ctx.cast()]
    allowed = set(cast_ids)
    locations = [l["name"] for l in ctx.world().get("key_locations", [])]

    def validate(sl: SceneList) -> list[str]:
        p = []
        if not s.min_scenes <= len(sl.scenes) <= s.max_scenes:
            p.append(f"scenes: write between {s.min_scenes} and {s.max_scenes} scenes, not {len(sl.scenes)}")
        used: set[str] = set()
        for i, sc in enumerate(sl.scenes, start=1):
            if sc.scene_id != f"SCENE_{i:03d}":
                p.append(f"scene {i}: scene_id must be SCENE_{i:03d}")
            bad = [c for c in sc.character_ids if c not in allowed]
            if bad:
                p.append(f"{sc.scene_id}: unknown character IDs {bad}; use only {sorted(allowed)}")
            if not sc.beat.strip() or not sc.ends_with.strip():
                p.append(f"{sc.scene_id}: give its beat and what it ends_with")
            used.update(sc.character_ids)
        missing = [c for c in cast_ids if c not in used]
        if missing:
            p.append(f"characters {missing} are in the plan but in no scene; give each one a scene")
        return p

    messages = ctx.prompts.render(
        "scene_list", bible=ctx.read_text("story_bible.md"), cast=_cast_text(ctx),
        locations=", ".join(locations) or "(any)", min_scenes=s.min_scenes, max_scenes=s.max_scenes,
        target_seconds=s.target_seconds,
        revision=ctx.revision("scene_list", previous=ctx.store.previous_artifact(ctx.story_id, "scene_list.json")),
    )
    ctx.write_json("scene_list.json", ctx.llm.structured(SceneList, messages, validate=validate))


def _previous_text(item, scene: Scene | None, names: dict[str, str]) -> str:
    if item is None:
        return "This is the first scene."
    text = f"{item.scene_id} {item.title}: {item.summary}\nIt ended with: {item.ends_with}"
    if scene and scene.dialogues:
        last = scene.dialogues[-3:]
        text += "\nIts last lines:\n" + "\n".join(
            f"  {names.get(d.character_id, d.character_id)}: \"{d.text}\"" for d in last)
    return text


def stage_screenplay(ctx: StoryContext) -> None:
    world = ctx.world()
    plan = ctx.read_json("plan.json", Plan)
    outline = ctx.read_json("scene_list.json", SceneList)
    allowed = {m["character_id"] for m in ctx.cast()}
    names = ctx.names()
    max_lines = ctx.settings.story.max_dialogue_lines_per_scene
    rules = kbctx.rules_text(ctx.store, world)
    bible = ctx.read_text("story_bible.md")

    scenes: list[Scene] = []
    for n, item in enumerate(outline.scenes):
        prev_item = outline.scenes[n - 1] if n else None
        next_item = outline.scenes[n + 1] if n + 1 < len(outline.scenes) else None
        prose_name, json_name = f"scenes/{item.scene_id}.md", f"scenes/{item.scene_id}.json"
        if not ctx.has(prose_name):
            messages = ctx.prompts.render(
                "scene_prose", bible=bible, rules=rules, outline=item.model_dump_json(indent=2),
                previous=_previous_text(prev_item, scenes[-1] if scenes else None, names),
                next=(f"{next_item.scene_id} {next_item.title}: {next_item.summary}" if next_item
                      else "This is the last scene: it must resolve the conflict."),
                max_lines=max_lines,
                revision=ctx.revision("screenplay", item.scene_id,
                                      previous=ctx.store.previous_artifact(ctx.story_id, prose_name)),
            )
            ctx.write_text(prose_name, ctx.llm.chat(messages) + "\n")

        if ctx.has(json_name):
            scene = ctx.read_json(json_name, Scene)
        else:
            def validate(sc: Scene, _item=item) -> list[str]:
                p = []
                if sc.scene_id != _item.scene_id:
                    p.append(f"scene_id must be {_item.scene_id}")
                bad = [c for c in sc.character_ids if c not in allowed]
                if bad:
                    p.append(f"character_ids {bad} are not in the cast {sorted(allowed)}")
                missing = [c for c in _item.character_ids if c not in sc.character_ids]
                if missing:
                    p.append(f"the outline puts {missing} in this scene; list them in character_ids")
                for d in sc.dialogues:
                    if d.character_id != NARRATOR and d.character_id not in sc.character_ids:
                        p.append(f"speaker {d.character_id} must be in character_ids or be {NARRATOR}")
                    if not d.text.strip():
                        p.append("every dialogue line needs text")
                if len(sc.dialogues) > max_lines:
                    p.append(f"at most {max_lines} dialogue lines, not {len(sc.dialogues)}")
                return p

            messages = ctx.prompts.render(
                "scene_extract", scene_id=item.scene_id, prose=ctx.read_text(prose_name), cast=_cast_text(ctx),
                max_lines=max_lines, location=item.location, time_of_day=item.time_of_day,
            )
            scene = ctx.llm.structured(Scene, messages, validate=validate)
            # The outline is the source of truth for where and when.
            scene = scene.model_copy(update={"location": item.location, "time_of_day": item.time_of_day})
            ctx.write_json(json_name, scene)
        scenes.append(scene)

    sp = Screenplay(story_id=ctx.story_id, title=plan.title, world_id=world["world_id"], scenes=scenes)
    ctx.write_json("screenplay.json", sp)
    ctx.write_text("script.md", kbctx.script_text(sp, names, outline))


def screenplay_text(sp: Screenplay, names: dict[str, str] | None = None) -> str:
    return kbctx.script_text(sp, names or {})


def stage_continuity(ctx: StoryContext) -> None:
    world = ctx.world()
    sp = ctx.read_json("screenplay.json", Screenplay)
    cast = ctx.cast()
    findings = checker.check(ctx.settings, ctx.store, sp, world, cast, story_id=ctx.story_id)

    guidance = [r["description"] for r in ctx.store.reference("rules") if r.get("rule_type") == "guidance"]
    guidance += world.get("rules", [])
    if ctx.mode == "realistic":
        guidance.append("Realistic mode: every event needs a believable cause; report coincidences, "
                        "impossible actions, characters acting against their personality, or timeline gaps.")
    if guidance:
        ids = [m["character_id"] for m in cast]
        notes = ctx.llm.structured(
            SoftNotes,
            ctx.prompts.render(
                "continuity_soft", guidance="\n".join(f"- {g}" for g in guidance),
                bible=ctx.read_text("story_bible.md"),
                events=kbctx.events_text(ctx.store, world["world_id"], ids, ctx.settings.story.max_context_events),
                screenplay=ctx.read_text("script.md"),
            ),
        )
        findings += [ContinuityFinding(level="warning", check="llm_review", scene_id=n.scene_id, message=n.note)
                     for n in notes.notes]
    ctx.write_json("continuity_report.json", ContinuityReport(passed=checker.passed(findings), findings=findings))


# ---- storyboard (LLM, before any GPU work) ------------------------------------------

def estimate_seconds(settings: Settings, text: str) -> float:
    sc = settings.shots
    return round(max(1.2, len(text.split()) / sc.words_per_second) + sc.line_padding, 2)


def stage_shot_plan(ctx: StoryContext) -> None:
    """Split every scene into shots. Line lengths are estimates here; `shots` fits them to the real audio.
    Planned now, so the whole storyboard is reviewed with the script and the GPU never waits for the LLM."""
    sp = ctx.read_json("screenplay.json", Screenplay)
    cfg = ctx.settings.shots
    names = ctx.names()
    out: list[SceneShots] = []
    previous = ctx.store.previous_artifact(ctx.story_id, "shot_plan.json") or {}
    prev_by_scene = {s["scene_id"]: s for s in previous.get("scenes", [])} if isinstance(previous, dict) else {}
    for scene in sp.scenes:
        n = len(scene.dialogues)

        def validate(dl: ShotDraftList, _chars=frozenset(scene.character_ids), _n=n) -> list[str]:
            p = []
            if not 1 <= len(dl.shots) <= cfg.max_shots_per_scene:
                p.append(f"use between 1 and {cfg.max_shots_per_scene} shots, not {len(dl.shots)}")
            used: list[int] = []
            for k, s in enumerate(dl.shots, start=1):
                if s.character_id and s.character_id not in _chars:
                    p.append(f"shot {k}: character_id must be one of {sorted(_chars)} or empty")
                used += s.line_indexes
            if sorted(used) != list(range(_n)):
                p.append(f"every line index 0..{_n - 1} must appear exactly once across shots; got {used}")
            elif used != sorted(used):
                p.append("line indexes must stay in order across shots")
            return p

        lines_text = "\n".join(
            f"{i}: {d.character_id} ({names.get(d.character_id, 'narrator')}), "
            f"{estimate_seconds(ctx.settings, d.text)}s, {d.text}" for i, d in enumerate(scene.dialogues)
        ) or "(no dialogue)"
        scene_text = (f"Location: {scene.location}, {scene.time_of_day}\nAction: {scene.action}\n"
                      f"Environment: {scene.environment}\nProps: {', '.join(scene.props)}\n"
                      f"Camera: {scene.camera_notes}\nMood: {scene.mood}")
        drafts = ctx.llm.structured(ShotDraftList, ctx.prompts.render(
            "shot_plan", scene_id=scene.scene_id, max_shots=cfg.max_shots_per_scene, scene=scene_text,
            characters=", ".join(scene.character_ids) or "(none)", lines=lines_text,
            min_seconds=cfg.min_seconds, max_seconds=cfg.max_seconds,
            revision=ctx.revision("shot_plan", scene.scene_id, previous=prev_by_scene.get(scene.scene_id)),
        ), validate=validate)
        out.append(SceneShots(scene_id=scene.scene_id, shots=drafts.shots))
    ctx.write_json("shot_plan.json", ShotBoard(scenes=out))


def json_dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
