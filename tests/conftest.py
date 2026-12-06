from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from mvgen import db
from mvgen.app import build
from mvgen.config import load_settings
from mvgen.kb import store
from mvgen.story.models import (
    DialogueLine,
    Plan,
    PlanCharacter,
    Scene,
    SceneList,
    SceneOutline,
    SoftNotes,
)

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("MVGEN_ROOT", raising=False)
    for env in ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "OLLAMA_CONTEXT", "COMFYUI_BASE_URL"):
        monkeypatch.delenv(env, raising=False)
    shutil.copytree(REPO / "config", tmp_path / "config")
    shutil.copytree(REPO / "prompts", tmp_path / "prompts")
    kb = tmp_path / "data" / "knowledge_base"
    kb.mkdir(parents=True)
    for f in (REPO / "examples" / "knowledge_base").glob("*.csv"):
        shutil.copy(f, kb / f.name)
    return tmp_path


@pytest.fixture
def settings(project):
    return load_settings(project)


@pytest.fixture
def imported(settings):
    conn = db.connect(settings.db_path)
    issues = store.import_seed(settings, conn)
    assert not [i for i in issues if i.level == "error"], issues
    return conn


class FakeLLM:
    """Stands in for OllamaClient. Returns canned replies and runs the stage validators."""

    def __init__(self, plan_chars=None, scene_chars=None, dialogue_speaker=None, action="Mira waits in the rain."):
        self.calls: list[str] = []
        self.unloaded = 0
        self.plan_chars = plan_chars or [
            PlanCharacter(character_id="CHAR_0001", name="Mira Vale", role="protagonist", description=""),
            PlanCharacter(character_id="", name="Kito", role="supporting", description="A small courier drone"),
        ]
        self.scene_chars = scene_chars
        self.dialogue_speaker = dialogue_speaker
        self.action = action

    def unload(self):
        self.unloaded += 1

    def chat(self, messages, **kw):
        self.calls.append("chat")
        return "Some prose for the scene."

    def structured(self, model, messages, *, validate=None, temperature=None):
        self.calls.append(model.__name__)
        obj = self._make(model, messages)
        if validate:
            problems = validate(obj)
            assert not problems, problems
        return obj

    def _make(self, model, messages):
        if model is Plan:
            return Plan(
                title="The Wrong Delivery",
                logline="A courier delivers to a dead man.",
                main_conflict="Truth vs safety",
                setting="Lumen City at night",
                characters=[c.model_copy() for c in self.plan_chars],
                beginning="A package arrives.",
                turning_points=["The address is a grave."],
                climax="Mira opens it.",
                ending="A map to another world.",
                connections=["Old Tomas"],
            )
        if model is SceneList:
            ids = self.scene_chars or ["CHAR_0001"]
            return SceneList(
                scenes=[
                    SceneOutline(
                        scene_id=f"SCENE_{i:03d}",
                        title=f"Scene {i}",
                        location="WORLD_001 street",
                        time_of_day="Night",
                        character_ids=ids,
                        summary="Something happens.",
                    )
                    for i in (1, 2)
                ]
            )
        if model is Scene:
            text = messages[-1]["content"]
            scene_id = "SCENE_001" if "scene SCENE_001" in text else "SCENE_002"
            ids = self.scene_chars or ["CHAR_0001"]
            speaker = self.dialogue_speaker or ids[0]
            return Scene(
                scene_id=scene_id,
                location="Street",
                time_of_day="Night",
                character_ids=ids,
                action=self.action,
                dialogues=[DialogueLine(character_id=speaker, text="Hello?", emotion="nervous", on_screen=False)],
                environment="Rainy street",
                props=["Package"],
                camera_notes="Wide shot",
                mood="Melancholic",
                sound="Rain",
            )
        if model is SoftNotes:
            return SoftNotes(notes=[])
        raise AssertionError(f"unexpected model {model}")


@pytest.fixture
def make_app(project, imported):
    def _make(llm=None):
        return build(project, llm=llm or FakeLLM())

    return _make
