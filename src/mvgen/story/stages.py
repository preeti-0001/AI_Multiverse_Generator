"""Episode render stages that write text: import (approved script -> screenplay) and the storyboard.

Every JSON/Markdown output is an artifact in MongoDB keyed by the episode ID. The runner decides
whether a stage needs to run; stages only do the work.

Reviewer notes for a stage reach its prompt as a "revision" block with the previous version, and
re-running the stage applies them.
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ..config import Settings
from ..gpu import GpuGuard
from ..llm.ollama import OllamaClient
from ..llm.prompts import PromptLibrary
from ..store import Store
from . import context as kbctx
from .models import Scene, SceneShots, Screenplay, ShotBoard, ShotDraft, ShotDraftList

if TYPE_CHECKING:
    from ..comfyui.client import ComfyClient
    from ..comfyui.workflows import WorkflowLibrary

log = logging.getLogger(__name__)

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
    world_mode: str = "stylized"              # realistic or stylized: the world's mode
    embedder: Any = None
    app: Any = None                           # the App, for stages that use the studio helpers

    @property
    def dir(self) -> Path:
        """Folder for this story's images, audio and video."""
        return self.settings.story_dir(self.story_id)

    @property
    def library(self) -> Path:
        return self.settings.path("library")

    @property
    def mode(self) -> str:
        return self.world_mode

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

    def episode(self) -> dict:
        return self.store.episode(self.story_id) or {}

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

def stable_seed(key: str) -> int:
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)


def _cast_text(ctx: StoryContext) -> str:
    return "\n".join(
        f"- {m['character_id']} {m['name']} ({m['role']}, {m['species']}): {m['visual']}" for m in ctx.cast()
    )


# ---- import: the approved episode script becomes the pipeline's screenplay ---------------

def import_inputs(ctx: StoryContext) -> Any:
    """Everything import reads, so editing the script, a place or a character re-runs it."""
    ep = ctx.episode()
    script = ep.get("script") or {}
    ids = {a["character_id"] for sc in script.get("scenes", []) for a in sc.get("characters", [])}
    places = {sc.get("place_id") for sc in script.get("scenes", [])}
    chars = [ctx.store.character(c) or {} for c in sorted(ids)]
    return [ep.get("title"), script,
            [{k: c.get(k) for k in ("name", "role", "species", "appearance", "voice", "wardrobe")} for c in chars],
            [{k: (ctx.store.place(p) or {}).get(k) for k in ("name", "visual", "images")} for p in sorted(places)]]


def stage_import(ctx: StoryContext) -> None:
    ep = ctx.episode()
    if not ep or not (ep.get("script") or {}).get("scenes"):
        raise ValueError(f"{ctx.story_id} has no approved script")
    story = ctx.store.story(ep["story_id"]) or {}
    world = ctx.store.world(ep["world_id"])
    roles = {m["character_id"]: m.get("role", "") for m in story.get("cast") or []}
    relics = [r["name"] for r in ctx.store.find("relics", {"relic_id": {"$in": (story.get("setting") or {}).get("relics", [])}})]
    scenes, cast_ids, ends = [], [], {}
    for i, sc in enumerate(ep["script"]["scenes"], start=1):
        place = ctx.store.place(sc.get("place_id", "")) or {}
        ids = [a["character_id"] for a in sc.get("characters", [])]
        cast_ids += [c for c in ids if c not in cast_ids]
        scene_id = f"SCENE_{i:03d}"
        ends[scene_id] = sc.get("ends_with", "")
        scenes.append(Scene(
            scene_id=scene_id, place_id=sc.get("place_id", ""), location=place.get("name", "somewhere"),
            time_of_day=sc.get("time_of_day", ""), character_ids=ids, action=sc.get("action", ""),
            dialogues=sc.get("dialogues", []), environment=place.get("visual") or place.get("description", ""),
            props=relics, camera_notes=sc.get("camera_notes", ""), mood=sc.get("mood", ""), sound="",
            music=sc.get("music", ""), outfits={a["character_id"]: a.get("outfit_id", "") for a in sc.get("characters", [])},
        ))
    members = []
    for cid in cast_ids:
        c = ctx.store.character(cid)
        if not c:
            raise ValueError(f"the script uses {cid}, which does not exist")
        members.append({"character_id": cid, "name": c["name"], "role": roles.get(cid) or c.get("role", ""),
                        "species": c.get("species", ""), "visual": c.get("appearance", ""), "voice": c.get("voice", ""),
                        "is_new": False})
    sp = Screenplay(story_id=ctx.story_id, title=ep.get("title", ""), world_id=world["world_id"], scenes=scenes)
    ctx.write_json("world.json", {"world_id": world["world_id"], "created": False, "world": world})
    ctx.write_json("cast.json", {"world_id": world["world_id"], "members": members, "created": []})
    ctx.write_json("screenplay.json", sp)
    ctx.write_text("script.md", kbctx.script_text(sp, {m["character_id"]: m["name"] for m in members}, ends))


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
            if not dl.shots:  # too many is fixed afterwards by merging neighbours (fit_shot_count)
                p.append("use at least 1 shot")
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
        shots = fit_shot_count(drafts.shots, cfg.max_shots_per_scene)
        if len(shots) < len(drafts.shots):
            log.info("%s: merged %s shots into %s", scene.scene_id, len(drafts.shots), len(shots))
        out.append(SceneShots(scene_id=scene.scene_id, shots=shots))
    ctx.write_json("shot_plan.json", ShotBoard(scenes=out))


def fit_shot_count(shots: list[ShotDraft], limit: int) -> list[ShotDraft]:
    """Merge neighbouring shots until there are at most `limit`. The pair merged is the shortest, preferring
    two shots of the same character, and the opening establishing shot is kept on its own while possible.
    Durations are estimates anyway: the `shots` stage stretches each shot to fit its recorded lines."""
    shots = list(shots)
    limit = max(1, limit)
    while len(shots) > limit:
        start = 1 if len(shots) > 2 else 0
        i = min(range(start, len(shots) - 1), key=lambda j: (
            shots[j].character_id != shots[j + 1].character_id,
            shots[j].duration_seconds + shots[j + 1].duration_seconds))
        a, b = shots[i], shots[i + 1]
        shots[i:i + 2] = [a.model_copy(update={
            "line_indexes": a.line_indexes + b.line_indexes,
            "duration_seconds": a.duration_seconds + b.duration_seconds,
            "key_moment": a.key_moment or b.key_moment,
            "character_id": a.character_id or b.character_id,
        })]
    return shots


def json_dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
