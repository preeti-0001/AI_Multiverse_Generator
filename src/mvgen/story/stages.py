"""Story stages: selection -> world -> premise -> plan -> cast -> scene list -> screenplay -> continuity.

Every JSON/Markdown output is a story artifact in MongoDB. The runner decides
whether a stage needs to run; stages only do the work.
"""
from __future__ import annotations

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
from ..store import DRAFT, Store
from . import context as kbctx
from .models import (
    CharacterDesign,
    ContinuityFinding,
    ContinuityReport,
    Plan,
    Scene,
    SceneList,
    Screenplay,
    Selection,
    SoftNotes,
    WorldChoice,
    WorldDesign,
)

if TYPE_CHECKING:
    from ..comfyui.client import ComfyClient
    from ..comfyui.workflows import WorkflowLibrary

NARRATOR = "NARRATOR"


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
    version: int = 1
    extra_hash: Callable[[StoryContext], Any] | None = None
    on_clear: Callable[[StoryContext], None] | None = None  # extra cleanup on reject / input change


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


def stage_world(ctx: StoryContext) -> None:
    """Reuse a world if it exists in the database; otherwise design and save a new one (as a draft)."""
    sel = ctx.read_json("selection.json", Selection)
    st = ctx.store
    existing = st.worlds(story_id=ctx.story_id)

    if sel.world_mode == "existing" and sel.world_hint_id:
        world = st.find_world(world_id=sel.world_hint_id, story_id=ctx.story_id)
        if world:
            _save_world(ctx, world, created=False)
            return

    choice = ctx.llm.structured(
        WorldChoice,
        ctx.prompts.render(
            "world_choice", worlds=kbctx.worlds_list(existing), genre_theme=kbctx.genre_theme_text(st, sel),
            idea=kbctx.idea_text(st, sel), mode=sel.world_mode,
        ),
    )
    world = st.find_world(world_id=choice.world_id, name=choice.world_name, story_id=ctx.story_id)
    if world:
        _save_world(ctx, world, created=False)
        return

    genre_ids = [g["id"] for g in st.reference("genres") if g.get("kind") == "genre"]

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
        bad = [t for t in d.forbidden_terms if len(t.split()) > 2]
        if bad:
            p.append(f"forbidden_terms must be single words or short terms, not {bad}")
        return p

    design = ctx.llm.structured(
        WorldDesign,
        ctx.prompts.render(
            "world_design", world_name=choice.world_name, concept=choice.concept,
            genre_theme=kbctx.genre_theme_text(st, sel), idea=kbctx.idea_text(st, sel),
            genres=", ".join(f"{g['id']} {g['name']}" for g in st.reference("genres") if g.get("kind") == "genre"),
            other_worlds=kbctx.worlds_list(existing),
        ),
        validate=validate,
    )
    allowed = [g for g in design.allowed_genres if g in genre_ids]
    if sel.genre_id not in allowed:
        allowed.append(sel.genre_id)
    world_id = st.next_id("WORLD")
    doc = design.model_dump()
    doc.update(
        world_id=world_id, allowed_genres=allowed, weight=1.0, canon_status=DRAFT,
        created_by_story=ctx.story_id, image_location=ctx.rel(ctx.library / "worlds" / world_id),
        images={}, checkpoint=None,
    )
    world = st.insert_world(doc)
    _save_world(ctx, world, created=True)


def _save_world(ctx: StoryContext, world: dict, created: bool) -> None:
    ctx.write_json("world.json", {"world_id": world["world_id"], "created": created, "world": world})
    ctx.store.update_story(ctx.story_id, {"world_id": world["world_id"]})


def _clear_world(ctx: StoryContext) -> None:
    ctx.store.delete_drafts(ctx.story_id, "worlds")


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
        if not plan.turning_points:
            p.append("turning_points: give at least one")
        return p

    messages = ctx.prompts.render(
        "plan", world=kbctx.world_text(world), genre_theme=kbctx.genre_theme_text(ctx.store, sel),
        premise=ctx.read_text("premise.md"), planner=kbctx.planner_text(ctx.store), cast=kbctx.cast_text(chars),
        other_worlds_cast=kbctx.cast_text(others[:8]) if others else "(none)",
        rules=kbctx.rules_text(ctx.store, world), max_characters=limit,
    )
    plan = ctx.llm.structured(Plan, messages, validate=validate)
    ctx.write_json("plan.json", plan)
    ctx.store.update_story(ctx.story_id, {"title": plan.title})


def stage_cast(ctx: StoryContext) -> None:
    """Reuse characters that exist in the database; design and save new ones (as drafts)."""
    plan = ctx.read_json("plan.json", Plan)
    world = ctx.world()
    st = ctx.store
    members, created = [], []
    for pc in plan.characters:
        doc = st.find_character(character_id=pc.character_id, name=pc.name, world_id=world["world_id"],
                                story_id=ctx.story_id)
        if doc is None:
            doc = _design_character(ctx, pc, plan, world)
            created.append(doc["character_id"])
        members.append({
            "character_id": doc["character_id"], "name": doc["name"], "role": pc.role or doc.get("role", ""),
            "species": doc.get("species", ""), "is_new": doc["character_id"] in created,
            "visual": ", ".join(x for x in (doc.get("appearance", ""), doc.get("clothing", "")) if x),
            "voice": doc.get("voice", ""),
        })
    ctx.write_json("cast.json", {"world_id": world["world_id"], "members": members, "created": created})


def _design_character(ctx: StoryContext, pc, plan: Plan, world: dict) -> dict:
    st = ctx.store
    known = st.characters(story_id=ctx.story_id)
    known_ids = {c["character_id"] for c in known}
    species = [world.get("main_species", {}).get("name", "")] + [s["name"] for s in world.get("other_species", [])]
    year = int(world.get("current_year") or 0)

    def validate(d: CharacterDesign) -> list[str]:
        p = []
        if len(d.outfits) != 5:
            p.append(f"outfits: give exactly 5 outfits, not {len(d.outfits)}")
        if year and d.birth_year > year:
            p.append(f"birth_year must be at most the current year {year}")
        return p

    design = ctx.llm.structured(
        CharacterDesign,
        ctx.prompts.render(
            "character_design", world=kbctx.world_text(world), character_name=pc.name, role=pc.role,
            description=pc.description, plan=_plan_summary(plan), species=", ".join(s for s in species if s),
            known=kbctx.cast_text(known[:10]), current_year=year or "unknown",
            alternate=(kbctx.character_line(st.character(pc.alternate_of)) if pc.alternate_of else "(not an alternate)"),
        ),
        validate=validate,
    )
    character_id = st.next_id("CHAR")
    doc = design.model_dump()
    doc["relationships"] = [r for r in doc["relationships"] if r["character_id"] in known_ids]
    doc.update(
        character_id=character_id, world_id=world["world_id"],
        original_id=pc.alternate_of if pc.alternate_of in known_ids else None, status="alive",
        canon_status=DRAFT, created_by_story=ctx.story_id, first_story=ctx.story_id, world_locked=False,
        image_location=ctx.rel(ctx.library / "characters" / character_id), images={},
        voice_reference=None,
    )
    return st.insert_character(doc)


def _clear_cast(ctx: StoryContext) -> None:
    ctx.store.delete_drafts(ctx.story_id, "characters")


def stage_scene_list(ctx: StoryContext) -> None:
    plan = ctx.read_json("plan.json", Plan)
    s = ctx.settings.story
    allowed = {m["character_id"] for m in ctx.cast()}
    locations = [l["name"] for l in ctx.world().get("key_locations", [])]

    def validate(sl: SceneList) -> list[str]:
        p = []
        if not s.min_scenes <= len(sl.scenes) <= s.max_scenes:
            p.append(f"scenes: write between {s.min_scenes} and {s.max_scenes} scenes, not {len(sl.scenes)}")
        for i, sc in enumerate(sl.scenes, start=1):
            if sc.scene_id != f"SCENE_{i:03d}":
                p.append(f"scene {i}: scene_id must be SCENE_{i:03d}")
            bad = [c for c in sc.character_ids if c not in allowed]
            if bad:
                p.append(f"{sc.scene_id}: unknown character IDs {bad}; use only {sorted(allowed)}")
        return p

    messages = ctx.prompts.render(
        "scene_list", plan=_plan_summary(plan), cast=_cast_text(ctx), locations=", ".join(locations) or "(any)",
        min_scenes=s.min_scenes, max_scenes=s.max_scenes, target_seconds=s.target_seconds,
    )
    ctx.write_json("scene_list.json", ctx.llm.structured(SceneList, messages, validate=validate))


def stage_screenplay(ctx: StoryContext) -> None:
    world = ctx.world()
    plan = ctx.read_json("plan.json", Plan)
    outline = ctx.read_json("scene_list.json", SceneList)
    allowed = {m["character_id"] for m in ctx.cast()}
    max_lines = ctx.settings.story.max_dialogue_lines_per_scene
    rules = kbctx.rules_text(ctx.store, world)

    scenes: list[Scene] = []
    previous = "This is the first scene."
    for item in outline.scenes:
        prose_name, json_name = f"scenes/{item.scene_id}.md", f"scenes/{item.scene_id}.json"
        if not ctx.has(prose_name):
            messages = ctx.prompts.render(
                "scene_prose", world=kbctx.world_text(world), plan=_plan_summary(plan), cast=_cast_text(ctx),
                rules=rules, outline=item.model_dump_json(indent=2), previous=previous, max_lines=max_lines,
            )
            ctx.write_text(prose_name, ctx.llm.chat(messages) + "\n")

        if ctx.has(json_name):
            scene = ctx.read_json(json_name, Scene)
        else:
            def validate(sc: Scene, _id=item.scene_id) -> list[str]:
                p = []
                if sc.scene_id != _id:
                    p.append(f"scene_id must be {_id}")
                bad = [c for c in sc.character_ids if c not in allowed]
                if bad:
                    p.append(f"character_ids {bad} are not in the cast {sorted(allowed)}")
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
                max_lines=max_lines,
            )
            scene = ctx.llm.structured(Scene, messages, validate=validate)
            ctx.write_json(json_name, scene)
        scenes.append(scene)
        previous = f"{item.scene_id} {item.title}: {item.summary}"

    ctx.write_json("screenplay.json", Screenplay(story_id=ctx.story_id, title=plan.title,
                                                 world_id=world["world_id"], scenes=scenes))


def screenplay_text(sp: Screenplay) -> str:
    out = []
    for sc in sp.scenes:
        out.append(f"{sc.scene_id} at {sc.location}, {sc.time_of_day}. Characters: {', '.join(sc.character_ids)}")
        out.append(f"Action: {sc.action}")
        out += [f"  {d.character_id} ({d.emotion}): {d.text}" for d in sc.dialogues]
    return "\n".join(out)


def stage_continuity(ctx: StoryContext) -> None:
    world = ctx.world()
    sp = ctx.read_json("screenplay.json", Screenplay)
    cast = ctx.cast()
    findings = checker.check(ctx.settings, ctx.store, sp, world, cast, story_id=ctx.story_id)

    guidance = [r["description"] for r in ctx.store.reference("rules") if r.get("rule_type") == "guidance"]
    guidance += world.get("rules", [])
    if guidance:
        ids = [m["character_id"] for m in cast]
        chars = [ctx.store.character(i) for i in ids]
        notes = ctx.llm.structured(
            SoftNotes,
            ctx.prompts.render(
                "continuity_soft", guidance="\n".join(f"- {g}" for g in guidance),
                cast=kbctx.cast_text([c for c in chars if c]),
                events=kbctx.events_text(ctx.store, world["world_id"], ids, ctx.settings.story.max_context_events),
                screenplay=screenplay_text(sp),
            ),
        )
        findings += [ContinuityFinding(level="warning", check="llm_review", scene_id=n.scene_id, message=n.note)
                     for n in notes.notes]
    ctx.write_json("continuity_report.json", ContinuityReport(passed=checker.passed(findings), findings=findings))


def json_dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
