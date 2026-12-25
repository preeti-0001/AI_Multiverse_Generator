from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import tempfile
import uuid
import zlib
from pathlib import Path

import pytest

from mvgen.app import build
from mvgen.comfyui.client import ComfyError
from mvgen.config import load_settings
from mvgen.kb import seed as kb_seed
from mvgen.store import Store
from mvgen.story.models import (
    CharacterDesign,
    DialogueLine,
    KeyLocation,
    Outfit,
    Plan,
    PlanCharacter,
    Planet,
    Scene,
    SceneList,
    SceneOutline,
    ShotDraft,
    ShotDraftList,
    SoftNotes,
    Species,
    Star,
    StarSystem,
    StoryEvent,
    StoryEvents,
    WorldChoice,
    WorldDesign,
)

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("MVGEN_ROOT", raising=False)
    for env in ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "OLLAMA_CONTEXT", "COMFYUI_BASE_URL", "MONGODB_DATABASE"):
        monkeypatch.delenv(env, raising=False)
    # every test gets its own in-memory MongoDB
    monkeypatch.setenv("MONGODB_URI", f"mongomock://{uuid.uuid4().hex}")
    shutil.copytree(REPO / "config", tmp_path / "config")
    shutil.copytree(REPO / "prompts", tmp_path / "prompts")
    shutil.copytree(REPO / "workflows", tmp_path / "workflows")
    return tmp_path


@pytest.fixture
def settings(project):
    return load_settings(project)


@pytest.fixture
def store(settings) -> Store:
    st = Store.connect(settings.mongo)
    st.ensure_indexes()
    kb_seed.seed(st)
    return st


def world_design(name="Lumen", forbidden=("electricity",)) -> WorldDesign:
    return WorldDesign(
        name=name, description="A rain-soaked city of lantern canals.", era="Lantern Age", current_year=412,
        calendar="Years after the Founding", technology="Clockwork and oil lamps", magic="Light can hold memories",
        rules=["Memories fade if spoken aloud"], forbidden_terms=list(forbidden),
        key_locations=[KeyLocation(name="Canal Market", description="Floating stalls"),
                       KeyLocation(name="Old Lighthouse", description="Holds the city's memories")],
        visual_style="Photorealistic live-action film, soft rim light, teal and amber colour grade, gentle film grain",
        allowed_genres=["GENRE_001", "GENRE_XXX"],
        star_system=StarSystem(name="Halo", stars=[Star(name="Ember", description="A small orange star")],
                               planets=[Planet(name=name, description="Ocean world", is_home_world=True, moons=["Pip"]),
                                        Planet(name="Grey", description="Dead rock", is_home_world=False, moons=[])],
                               description="One star, two planets"),
        main_species=Species(name="Humans", status="dominant", description="People", appearance="ordinary people",
                             culture="Canal guilds"),
        other_species=[Species(name="Lamp Wisps", status="rumoured", description="Spirits in lamps",
                               appearance="small glowing wisps", culture="none known")],
    )


class FakeLLM:
    """Stands in for OllamaClient. Replies are built from what the prompt contains."""

    def __init__(self, world_name="Lumen", new_chars=("Mira Vale", "Kito"), speaker=None, action="Mira waits in the rain.",
                 events=None, reuse_world=True):
        self.calls: list[str] = []
        self.prompts: list[tuple[str, str]] = []  # (model or "chat", last message) for every call
        self.unloaded = 0
        self.world_name = world_name
        self.new_chars = list(new_chars)
        self.speaker = speaker
        self.action = action
        self.events = events or []
        self.reuse_world = reuse_world

    def unload(self):
        self.unloaded += 1

    def ping(self):
        return ["qwen3:4b-instruct-2507"]

    def chat(self, messages, **kw):
        self.calls.append("chat")
        self.prompts.append(("chat", messages[-1]["content"]))
        return "Some prose for the scene."

    def structured(self, model, messages, *, validate=None, temperature=None):
        self.calls.append(model.__name__)
        self.prompts.append((model.__name__, messages[-1]["content"]))
        obj = self._make(model, messages[-1]["content"])
        if validate:
            problems = validate(obj)
            assert not problems, problems
        return obj

    @staticmethod
    def _cast_ids(text):
        return list(dict.fromkeys(re.findall(r"- (CHAR_\d+) ", text)))

    def _make(self, model, text):
        if model is WorldChoice:
            m = re.search(r"- (WORLD_\d+) (\S+)", text)
            if m and self.reuse_world:
                return WorldChoice(world_id=m.group(1), world_name=m.group(2), concept="")
            return WorldChoice(world_id="", world_name=self.world_name, concept="Lantern canals")
        if model is WorldDesign:
            name = re.search(r'Design the world "(.+?)"', text)
            d = world_design(name.group(1) if name else self.world_name)
            if "Reviewer notes:" in text and "Previous version" in text:
                d.era = "Revised Era"
            return d
        if model is Plan:
            existing = re.findall(r"- (CHAR_\d+) (.+?) \[", text.split("Characters from other worlds")[0])
            chars = [PlanCharacter(character_id=cid, name=name, role="protagonist", description="", alternate_of="")
                     for cid, name in existing[:1]]
            for name in self.new_chars:
                if len(chars) < 2 and name not in [c.name for c in chars]:
                    chars.append(PlanCharacter(character_id="", name=name, role="supporting",
                                               description=f"{name}, a courier", alternate_of=""))
            return Plan(title="The Wrong Delivery", logline="A courier delivers to a dead man.",
                        main_conflict="Truth vs safety", setting="Lumen at night", characters=chars,
                        beginning="A package arrives.", turning_points=["The address is a grave."],
                        climax="Mira opens it.", ending="A map to another world.", connections=[])
        if model is CharacterDesign:
            name = re.search(r"Design the character \"(.+?)\"", text)
            revised = "Previous version" in text
            return CharacterDesign(
                name=name.group(1).strip() if name else "Someone", role="supporting", species="Humans",
                birth_year=370 if revised else 390,
                appearance="oval face, dark brown almond eyes, short straight black hair, freckles across the nose, "
                           "light olive skin, slim build", clothing="yellow raincoat",
                outfits=[Outfit(name=f"Outfit {i}", description=f"outfit number {i}") for i in range(1, 6)],
                personality="curious", voice="young woman, quick, bright", relationships=[], history="Grew up on the canals",
                timeline_position="Just started as a courier",
            )
        if model is SceneList:
            ids = self._cast_ids(text)
            return SceneList(scenes=[SceneOutline(scene_id=f"SCENE_{i:03d}", title=f"Scene {i}", beat=beat,
                                                  location="Canal Market", time_of_day="Night", character_ids=ids,
                                                  summary="Something happens.", ends_with="Mira holds the package.")
                                     for i, beat in ((1, "beginning"), (2, "ending"))])
        if model is Scene:
            scene_id = re.search(r"scene (SCENE_\d+)", text).group(1)
            ids = self._cast_ids(text)
            speaker = self.speaker or ids[0]
            return Scene(scene_id=scene_id, location="Canal Market", time_of_day="Night", character_ids=ids,
                         action=self.action,
                         dialogues=[DialogueLine(character_id=speaker, text="(whispers) Hello? Is anyone here?",
                                                 emotion="nervous", on_screen=True),
                                    DialogueLine(character_id="NARRATOR", text="Nobody answered.", emotion="calm",
                                                 on_screen=False)],
                         environment="Rainy canal", props=["Package"], camera_notes="Wide shot", mood="Melancholic",
                         sound="Rain", music="slow piano and soft strings")
        if model is SoftNotes:
            return SoftNotes(notes=[])
        if model is ShotDraftList:
            n = len(re.findall(r"(?m)^\d+: ", text))
            chars = re.search(r"Characters in this scene: (.+)", text)
            char = chars.group(1).split(",")[0].strip() if chars else ""
            return ShotDraftList(shots=[
                ShotDraft(shot_type="establishing", character_id="", camera_move="slow push in",
                          visual_description="A rainy canal", motion="rain falls", line_indexes=[], duration_seconds=2.0),
                ShotDraft(shot_type="medium", character_id=char if char.startswith("CHAR_") else "", camera_move="static",
                          visual_description="Mira waits", motion="she turns her head", line_indexes=list(range(n)),
                          duration_seconds=2.0),
            ])
        if model is StoryEvents:
            return StoryEvents(events=[StoryEvent(**e) for e in self.events])
        raise AssertionError(f"unexpected model {model}")


def tiny_png(width: int = 64, height: int = 36, rgb=(40, 90, 160)) -> bytes:
    row = b"\x00" + bytes(rgb) * width
    raw = row * height

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


_AUDIO: dict[float, bytes] = {}


def tone_flac(seconds: float) -> bytes:
    if seconds not in _AUDIO:
        with tempfile.TemporaryDirectory() as tmp:  # a file, not a pipe, so the FLAC header has the length
            path = Path(tmp) / "tone.flac"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                            "-ar", "24000", "-ac", "1", str(path)], check=True)
            _AUDIO[seconds] = path.read_bytes()
    return _AUDIO[seconds]


class FakeComfy:
    """Stands in for ComfyClient. Images are tiny PNGs, video jobs return frames, audio jobs return FLAC."""

    def __init__(self, video_frames: int = 6, fail_video: bool = False, line_seconds: float = 1.0):
        self.video_frames = video_frames
        self.fail_video = fail_video
        self.line_seconds = line_seconds
        self.jobs: list[set[str]] = []
        self.graphs: list[dict] = []
        self.uploads: list[str] = []

    def health(self):
        return {"system": {}, "devices": [{"name": "fake", "vram_total": 8 * 2**30}]}

    def free(self):
        pass

    def object_info(self):
        """Every node the shipped workflows use, except the TTS pack, so doctor has something to report."""
        info = {}
        for f in (REPO / "workflows").rglob("*.json"):
            for n in json.loads(f.read_text()).values():
                info[n["class_type"]] = {"input": {"required": {}}}
        info["CheckpointLoaderSimple"] = {"input": {"required": {"ckpt_name": [["sd_xl_base_1.0.safetensors"]]}}}
        for k in [k for k in info if k.startswith("AILab_Qwen3TTS")]:
            del info[k]
        return info

    def upload_image(self, path, name=None):
        assert Path(path).exists()
        self.uploads.append(name or Path(path).name)
        return name or Path(path).name

    def run(self, graph, timeout):
        kinds = {n["class_type"] for n in graph.values()}
        self.jobs.append(kinds)
        self.graphs.append(graph)
        if "Wan22ImageToVideoLatent" in kinds:
            if self.fail_video:
                raise ComfyError("workflow failed: torch.OutOfMemoryError")
            return [{"filename": f"f_{i:05d}.png", "subfolder": "", "type": "output"} for i in range(self.video_frames)]
        if "SaveAudio" in kinds:
            return [{"filename": "a.flac", "subfolder": "", "type": "output", "music": "VAEDecodeAudio" in kinds}]
        return [{"filename": f"img_{len(self.graphs)}.png", "subfolder": "", "type": "output"}]

    def download(self, ref, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if ref["filename"].endswith(".flac"):
            dest.write_bytes(tone_flac(3.0 if ref.get("music") else self.line_seconds))
        else:  # every image job gives a different picture, as a real model would
            n = int(re.sub(r"\D", "", ref["filename"]) or 0)
            dest.write_bytes(tiny_png(rgb=(n % 256, (n // 256) % 256, 90)))
        return dest


@pytest.fixture
def make_app(project, store):
    def _make(llm=None, comfy=None):
        a = build(project, llm=llm or FakeLLM(), comfy=comfy or FakeComfy(), store=store)
        a.settings.export.width, a.settings.export.height, a.settings.export.preset = 320, 180, "ultrafast"
        return a

    return _make
