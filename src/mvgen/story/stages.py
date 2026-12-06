"""Phase 1 stages: selection -> premise -> plan -> scene list -> screenplay -> continuity.

Each stage reads earlier outputs from the story folder and writes its own. The
runner decides whether a stage needs to run; stages only do the work.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from ..config import Settings
from ..continuity import checker
from ..gpu import GpuGuard
from ..llm.ollama import OllamaClient
from ..llm.prompts import PromptLibrary
from . import context as kbctx
from .models import (
    ContinuityFinding,
    ContinuityReport,
    Plan,
    Scene,
    SceneList,
    Screenplay,
    Selection,
    SoftNotes,
)
from .selection import select

NEW_PREFIX = "NEW_"
NARRATOR = "NARRATOR"


@dataclass
class StoryContext:
    settings: Settings
    conn: sqlite3.Connection
    llm: OllamaClient
    prompts: PromptLibrary
    guard: GpuGuard
    story_id: str

    @property
    def dir(self) -> Path:
        return self.settings.story_dir(self.story_id)

    def read_json(self, name: str, model: type[BaseModel]):
        return model.model_validate_json((self.dir / name).read_text(encoding="utf-8"))

    def read_raw(self, name: str) -> dict:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def write_json(self, name: str, obj: BaseModel | dict) -> None:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = obj.model_dump(mode="json") if isinstance(obj, BaseModel) else obj
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def read_text(self, name: str) -> str:
        return (self.dir / name).read_text(encoding="utf-8")

    def write_text(self, name: str, text: str) -> None:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)


@dataclass
class Stage:
    name: str
    fn: Callable[[StoryContext], None]
    outputs: list[str]
    deps: list[str] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    uses_llm: bool = False
    gate: str | None = None  # approval gate that follows this stage
    version: int = 1  # bump when the stage's code changes in a way that should re-run it


# ---- helpers -----------------------------------------------------------

def _plan_cast_text(plan: Plan) -> str:
    return "\n".join(f"- {c.character_id} {c.name} ({c.role}): {c.description}" for c in plan.characters)


def _plan_ids(plan: Plan) -> set[str]:
    return {c.character_id for c in plan.characters}


def _plan_summary(plan: Plan) -> str:
    tps = "; ".join(plan.turning_points)
    return (
        f"Title: {plan.title}\nLogline: {plan.logline}\nConflict: {plan.main_conflict}\n"
        f"Setting: {plan.setting}\nBeginning: {plan.beginning}\nTurning points: {tps}\n"
        f"Climax: {plan.climax}\nEnding: {plan.ending}"
    )


def _world_cast(ctx: StoryContext, sel: Selection) -> list[sqlite3.Row]:
    return kbctx.world_characters(ctx.settings, ctx.conn, sel.world_id)


# ---- stages ------------------------------------------------------------

def stage_selection(ctx: StoryContext) -> None:
    story = ctx.read_raw("story.json")
    sel = select(ctx.settings, ctx.conn, seed=int(story["seed"]))
    ctx.write_json("selection.json", sel)
    ctx.conn.execute(
        "UPDATE stories SET world_id = ?, genre_id = ?, theme_id = ?, format_id = ? WHERE story_id = ?",
        (sel.world_id, sel.genre_id, sel.theme_id, sel.format_id, ctx.story_id),
    )
    ctx.conn.commit()


def stage_premise(ctx: StoryContext) -> None:
    sel = ctx.read_json("selection.json", Selection)
    cast = _world_cast(ctx, sel)
    ids = [c["character_id"] for c in cast]
    messages = ctx.prompts.render(
        "premise",
        selection=kbctx.selection_text(ctx.conn, sel),
        start_idea=kbctx.start_idea_text(ctx.conn, sel),
        cast=kbctx.cast_text(cast),
        rules=kbctx.rules_text(kbctx.relevant_rules(ctx.settings, ctx.conn, sel.world_id, ids)),
        events=kbctx.events_text(ctx.settings, ctx.conn, sel.world_id, ids),
        target_seconds=ctx.settings.story.target_seconds,
        max_characters=ctx.settings.story.max_characters,
    )
    ctx.write_text("premise.md", ctx.llm.chat(messages) + "\n")


def stage_plan(ctx: StoryContext) -> None:
    sel = ctx.read_json("selection.json", Selection)
    cast = _world_cast(ctx, sel)
    known = {r["character_id"] for r in ctx.conn.execute("SELECT character_id FROM characters")}
    limit = ctx.settings.story.max_characters
    ids = [c["character_id"] for c in cast]

    def validate(plan: Plan) -> list[str]:
        problems = []
        if not 1 <= len(plan.characters) <= limit:
            problems.append(f"characters: use between 1 and {limit} characters, not {len(plan.characters)}")
        for c in plan.characters:
            if c.character_id and c.character_id not in known:
                problems.append(
                    f"character_id '{c.character_id}' does not exist; use an ID from the cast list "
                    f"or an empty string for a new character"
                )
            if not c.character_id and not c.description.strip():
                problems.append(f"new character '{c.name}' needs a description")
        if not plan.turning_points:
            problems.append("turning_points: give at least one")
        return problems

    messages = ctx.prompts.render(
        "plan",
        selection=kbctx.selection_text(ctx.conn, sel),
        premise=ctx.read_text("premise.md"),
        planner=kbctx.planner_text(ctx.conn),
        cast=kbctx.cast_text(cast),
        rules=kbctx.rules_text(kbctx.relevant_rules(ctx.settings, ctx.conn, sel.world_id, ids)),
        max_characters=limit,
    )
    plan = ctx.llm.structured(Plan, messages, validate=validate)

    # Provisional IDs for new characters; real IDs are assigned when the story is approved.
    n = 0
    for c in plan.characters:
        if not c.character_id:
            n += 1
            c.character_id = f"{NEW_PREFIX}{n:02d}"
    ctx.write_json("plan.json", plan)
    ctx.conn.execute("UPDATE stories SET title = ? WHERE story_id = ?", (plan.title, ctx.story_id))
    ctx.conn.commit()


def stage_scene_list(ctx: StoryContext) -> None:
    plan = ctx.read_json("plan.json", Plan)
    s = ctx.settings.story
    allowed = _plan_ids(plan)

    def validate(sl: SceneList) -> list[str]:
        problems = []
        if not s.min_scenes <= len(sl.scenes) <= s.max_scenes:
            problems.append(f"scenes: write between {s.min_scenes} and {s.max_scenes} scenes, not {len(sl.scenes)}")
        for i, sc in enumerate(sl.scenes, start=1):
            expected = f"SCENE_{i:03d}"
            if sc.scene_id != expected:
                problems.append(f"scene {i}: scene_id must be {expected}")
            bad = [c for c in sc.character_ids if c not in allowed]
            if bad:
                problems.append(f"{sc.scene_id}: unknown character IDs {bad}; use only {sorted(allowed)}")
        return problems

    messages = ctx.prompts.render(
        "scene_list",
        plan=_plan_summary(plan),
        cast=_plan_cast_text(plan),
        min_scenes=s.min_scenes,
        max_scenes=s.max_scenes,
        target_seconds=s.target_seconds,
    )
    ctx.write_json("scene_list.json", ctx.llm.structured(SceneList, messages, validate=validate))


def stage_screenplay(ctx: StoryContext) -> None:
    sel = ctx.read_json("selection.json", Selection)
    plan = ctx.read_json("plan.json", Plan)
    outline = ctx.read_json("scene_list.json", SceneList)
    allowed = _plan_ids(plan)
    max_lines = ctx.settings.story.max_dialogue_lines_per_scene
    rules = kbctx.rules_text(kbctx.relevant_rules(ctx.settings, ctx.conn, sel.world_id, sorted(allowed)))

    scenes: list[Scene] = []
    previous = "This is the first scene."
    for item in outline.scenes:
        prose_name = f"scenes/{item.scene_id}.md"
        json_name = f"scenes/{item.scene_id}.json"

        # Partial resume inside the stage: reuse scenes already written in this run.
        if not (ctx.dir / prose_name).exists():
            messages = ctx.prompts.render(
                "scene_prose",
                plan=_plan_summary(plan),
                cast=_plan_cast_text(plan),
                rules=rules,
                outline=item.model_dump_json(indent=2),
                previous=previous,
                max_lines=max_lines,
            )
            ctx.write_text(prose_name, ctx.llm.chat(messages) + "\n")

        if (ctx.dir / json_name).exists():
            scene = ctx.read_json(json_name, Scene)
        else:
            def validate(sc: Scene, _id=item.scene_id) -> list[str]:
                problems = []
                if sc.scene_id != _id:
                    problems.append(f"scene_id must be {_id}")
                bad = [c for c in sc.character_ids if c not in allowed]
                if bad:
                    problems.append(f"character_ids {bad} are not in the cast {sorted(allowed)}")
                for d in sc.dialogues:
                    if d.character_id != NARRATOR and d.character_id not in sc.character_ids:
                        problems.append(
                            f"speaker {d.character_id} must be in character_ids or be {NARRATOR}"
                        )
                if len(sc.dialogues) > max_lines:
                    problems.append(f"at most {max_lines} dialogue lines, not {len(sc.dialogues)}")
                return problems

            messages = ctx.prompts.render(
                "scene_extract",
                scene_id=item.scene_id,
                prose=ctx.read_text(prose_name),
                cast=_plan_cast_text(plan),
                max_lines=max_lines,
            )
            scene = ctx.llm.structured(Scene, messages, validate=validate)
            ctx.write_json(json_name, scene)
        scenes.append(scene)
        previous = f"{item.scene_id} {item.title}: {item.summary}"

    screenplay = Screenplay(story_id=ctx.story_id, title=plan.title, world_id=sel.world_id, scenes=scenes)
    ctx.write_json("screenplay.json", screenplay)


def _screenplay_text(sp: Screenplay) -> str:
    out = []
    for sc in sp.scenes:
        out.append(f"{sc.scene_id} at {sc.location}, {sc.time_of_day}. Characters: {', '.join(sc.character_ids)}")
        out.append(f"Action: {sc.action}")
        for d in sc.dialogues:
            out.append(f"  {d.character_id} ({d.emotion}): {d.text}")
    return "\n".join(out)


def stage_continuity(ctx: StoryContext) -> None:
    sel = ctx.read_json("selection.json", Selection)
    plan = ctx.read_json("plan.json", Plan)
    sp = ctx.read_json("screenplay.json", Screenplay)
    new_ids = {c.character_id for c in plan.characters if c.character_id.startswith(NEW_PREFIX)}

    findings = checker.check(ctx.settings, ctx.conn, sp, plan, new_ids)

    ids = sorted(_plan_ids(plan))
    rules = kbctx.relevant_rules(ctx.settings, ctx.conn, sel.world_id, ids)
    _, guidance = checker.split_rules(ctx.settings, rules)
    if guidance:
        messages = ctx.prompts.render(
            "continuity_soft",
            guidance=kbctx.rules_text(guidance),
            cast=kbctx.cast_text(_world_cast(ctx, sel)),
            events=kbctx.events_text(ctx.settings, ctx.conn, sel.world_id, ids),
            screenplay=_screenplay_text(sp),
        )
        notes = ctx.llm.structured(SoftNotes, messages)
        for n in notes.notes:
            findings.append(
                ContinuityFinding(level="warning", check="llm_review", scene_id=n.scene_id, message=n.note)
            )

    ctx.write_json("continuity_report.json", ContinuityReport(passed=checker.passed(findings), findings=findings))


STAGES: list[Stage] = [
    Stage("selection", stage_selection, ["selection.json"]),
    Stage("premise", stage_premise, ["premise.md"], deps=["selection"], prompts=["premise"], uses_llm=True),
    Stage("plan", stage_plan, ["plan.json"], deps=["selection", "premise"], prompts=["plan"], uses_llm=True),
    Stage("scene_list", stage_scene_list, ["scene_list.json"], deps=["plan"], prompts=["scene_list"], uses_llm=True),
    Stage(
        "screenplay",
        stage_screenplay,
        ["screenplay.json", "scenes"],
        deps=["selection", "plan", "scene_list"],
        prompts=["scene_prose", "scene_extract"],
        uses_llm=True,
    ),
    Stage(
        "continuity",
        stage_continuity,
        ["continuity_report.json"],
        deps=["selection", "plan", "screenplay"],
        prompts=["continuity_soft"],
        uses_llm=True,
        gate="screenplay",
    ),
]

STAGE_INDEX = {s.name: i for i, s in enumerate(STAGES)}
