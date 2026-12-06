from __future__ import annotations

import re
import shutil
import struct
import zlib
from pathlib import Path

import pytest

from mvgen import db
from mvgen.app import build
from mvgen.config import load_settings
from mvgen.kb import store
from mvgen.comfyui.client import ComfyError
from mvgen.story.models import (
    DialogueLine,
    ShotDraft,
    ShotDraftList,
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
    shutil.copytree(REPO / "workflows", tmp_path / "workflows")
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
        if model is ShotDraftList:
            text = messages[-1]["content"]
            n = len(re.findall(r"(?m)^\d+: ", text))
            char = re.search(r"Characters in this scene: (\S+?)[,\n]", text).group(1)
            return ShotDraftList(shots=[
                ShotDraft(shot_type="establishing", character_id="", camera_move="slow push in",
                          visual_description="A rainy street", motion="rain falls", line_indexes=[],
                          duration_seconds=3.0),
                ShotDraft(shot_type="medium", character_id=char, camera_move="static",
                          visual_description="Mira waits", motion="she turns her head",
                          line_indexes=list(range(n)), duration_seconds=3.0),
            ])
        raise AssertionError(f"unexpected model {model}")


def tiny_png(width: int = 64, height: int = 36, rgb=(40, 90, 160)) -> bytes:
    row = b"\x00" + bytes(rgb) * width
    raw = row * height

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class FakeComfy:
    """Stands in for ComfyClient. Images are tiny PNGs; video jobs return a few frames."""

    def __init__(self, video_frames: int = 6, fail_video: bool = False):
        self.video_frames = video_frames
        self.fail_video = fail_video
        self.jobs: list[set[str]] = []
        self.uploads: list[str] = []

    def health(self):
        return {"system": {}}

    def free(self):
        pass

    def upload_image(self, path, name=None):
        assert Path(path).exists()
        self.uploads.append(name or Path(path).name)
        return name or Path(path).name

    def run(self, graph, timeout):
        kinds = {n["class_type"] for n in graph.values()}
        self.jobs.append(kinds)
        if "Wan22ImageToVideoLatent" in kinds:
            if self.fail_video:
                raise ComfyError("workflow failed: torch.OutOfMemoryError")
            return [{"filename": f"f_{i:05d}.png", "subfolder": "", "type": "output"} for i in range(self.video_frames)]
        return [{"filename": "img.png", "subfolder": "", "type": "output"}]

    def download(self, ref, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(tiny_png())
        return dest


@pytest.fixture
def make_app(project, imported):
    def _make(llm=None, comfy=None):
        return build(project, llm=llm or FakeLLM(), comfy=comfy or FakeComfy())

    return _make
