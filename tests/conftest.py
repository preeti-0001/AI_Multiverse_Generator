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
from mvgen.embed import Embedder
from mvgen.store import Store
from mvgen.story.models import DialogueLine, ShotDraft, ShotDraftList, SoftNotes, StoryEvent
from mvgen.studio.models import (
    Appearance,
    Calendar,
    CastPick,
    CastProposal,
    CharacterSheet,
    EpisodeOutline,
    EpisodeRecap,
    EpisodeSummary,
    Faction,
    OutfitDraft,
    Planet,
    PlaceDraft,
    PlacePick,
    Region,
    RelicPick,
    SceneOutline,
    SceneWriting,
    SettingProposal,
    SolarSystem,
    Species,
    Star,
    StoryOutline,
    SuggestedEpisode,
    WorldCore,
    WorldCosmos,
    WorldGeography,
)

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("MVGEN_ROOT", raising=False)
    for env in ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "OLLAMA_CONTEXT", "COMFYUI_BASE_URL", "MONGODB_DATABASE",
                "MVGEN_NPU", "EMBED_MODEL"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("MVGEN_NPU", "false")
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
    return st


def _between(text: str, start: str, end: str) -> str:
    if start not in text:
        return ""
    part = text.split(start, 1)[1]
    return part.split(end, 1)[0] if end in part else part


class FakeLLM:
    """Stands in for OllamaClient. Replies are built from what the prompt contains."""

    def __init__(self, new_chars=("Mira Vale", "Kito"), events=None, speaker_override=None):
        self.calls: list[str] = []
        self.prompts: list[tuple[str, str]] = []
        self.unloaded = 0
        self.cache_salt = ""
        self.cache_hits = 0
        self.new_chars = list(new_chars)
        self.events = events or []
        self.speaker_override = speaker_override

    def unload(self):
        self.unloaded += 1

    def ping(self):
        return ["qwen3:4b"]

    def chat(self, messages, **kw):
        self.calls.append("chat")
        return "prose"

    def structured(self, model, messages, *, validate=None, temperature=None):
        text = messages[-1]["content"]
        self.calls.append(model.__name__)
        self.prompts.append((model.__name__, text))
        obj = self._make(model, text)
        if validate:
            problems = validate(obj)
            assert not problems, problems
        return obj

    def _make(self, model, text):
        if model is WorldCore:
            return WorldCore(
                name_options=["Lumen", "Aster", "Veil"], summary="A rain-soaked land of lantern canals.",
                rules=["Memories fade if spoken aloud", "Nobody crosses the Grey Sea", "Lanterns never go out",
                       "Guilds rule trade"],
                calendar=Calendar(name="Years after the Founding", current_year=412, description="Two rainy seasons"),
                main_species=Species(name="Humans", description="People", appearance="ordinary people",
                                     culture="Canal guilds"), other_species=[])
        if model is WorldCosmos:
            return WorldCosmos(
                solar_system=SolarSystem(name="Halo", stars=[Star(name="Ember", description="small orange star")],
                                         description="One star"),
                planets=[Planet(name="Lumen", description="ocean world", is_home_world=True, moons=["Pip"]),
                         Planet(name="Grey", description="dead rock", is_home_world=False, moons=[])])
        if model is WorldGeography:
            regions = [Region(name=n, kind="kingdom", terrain=t, description=f"{n} land", ruler="", x=x, y=y)
                       for n, t, x, y in (("Northmarch", "mountains", 30, 20), ("Canal Reach", "coast", 60, 45),
                                          ("Greenhold", "forest", 25, 70), ("Dunewatch", "desert", 80, 75))]
            places = [PlaceDraft(name=n, kind=k, region=r, description=f"{n} is busy", visual=f"{n} at dusk",
                                 x=x, y=y)
                      for n, k, r, x, y in (("Canal Market", "city", "Canal Reach", 62, 47),
                                            ("Old Lighthouse", "ruin", "Canal Reach", 66, 40),
                                            ("Frost Keep", "castle", "Northmarch", 31, 22),
                                            ("Moss Temple", "temple", "Greenhold", 27, 72))]
            return WorldGeography(regions=regions, factions=[Faction(name="Lamp Guild", description="keepers",
                                                                     goal="keep the lights", region="Canal Reach")],
                                  places=places)
        if model is StoryOutline:
            n = int(re.search(r"exactly (\d+) episodes", text).group(1))
            return StoryOutline(title="The Wrong Delivery", logline="A courier delivers to a dead man.",
                                synopsis="Mira finds a package.", tone="tense, hopeful", beginning="A package.",
                                middle="A grave.", ending="A map.",
                                episodes=[EpisodeSummary(title=f"Part {i}", summary=f"Things happen {i}.")
                                          for i in range(1, n + 1)])
        if model is CastProposal:
            listing = _between(text, "with their exact ID):", "Rules:")
            existing = re.findall(r"- (CHAR_\d+) (.+?):", listing)
            members = [CastPick(character_id=cid, name=name.split(" (")[0], role="protagonist", description="",
                                why="known") for cid, name in existing[:1]]
            names = {m.name for m in members}
            for n in self.new_chars:
                if n not in names and len(members) < 3:
                    members.append(CastPick(character_id="", name=n, role="supporting", description=f"{n}, a courier",
                                            why="needed"))
            return CastProposal(members=members)
        if model is CharacterSheet:
            name = re.search(r'Design the character "(.+?)"', text).group(1)
            return CharacterSheet(
                name=name, role="supporting", species="Humans", gender="female", age=24,
                appearance="oval face, dark brown almond eyes, short straight black hair, freckles across the nose, "
                           "light olive skin, slim build",
                personality="curious", voice="young woman, quick, bright", history="Grew up on the canals",
                outfits=[OutfitDraft(name="raincoat", description="yellow raincoat and boots"),
                         OutfitDraft(name="guild uniform", description="dark blue guild uniform")])
        if model is SettingProposal:
            listing = _between(text, "whenever they fit):", "Existing artifacts")
            existing = re.findall(r"- (PLACE_\d+) (.+?) \(", listing)
            region = re.search(r"Regions: (.+?) \(", text).group(1)
            places = [PlacePick(place_id=pid, name=n, kind="", region="", description="", visual="", why="fits")
                      for pid, n in existing[:2]]
            places.append(PlacePick(place_id="", name="Ferry Dock", kind="harbour", region=region,
                                    description="Where ferries leave", visual="wooden piers in fog", why="new"))
            return SettingProposal(places=places, relics=[RelicPick(relic_id="", name="Sealed Package",
                                                                    description="a parcel for a dead man",
                                                                    visual="brown paper, wax seal", owner="")])
        if issubclass(model, EpisodeOutline):
            lo = int(re.search(r"Between (\d+) and (\d+) scenes", text).group(1))
            places = re.findall(r"- (PLACE_\d+) ", _between(text, "Places this story uses:", "Important objects"))
            cast = re.findall(r"- (CHAR_\d+) ", _between(text, "Cast (with their outfits):", "Places this story"))
            scenes = []
            for i in range(lo):
                chars = [Appearance(character_id=c, outfit_id="O1", new_outfit_name="", new_outfit_description="")
                         for c in cast[:2]]
                if i == lo - 1:  # the last scene needs a disguise
                    chars[0] = Appearance(character_id=cast[0], outfit_id="", new_outfit_name="disguise",
                                          new_outfit_description="a hooded grey cloak")
                scenes.append(SceneOutline(place_id=places[i % len(places)], time_of_day="night", characters=chars,
                                           summary=f"Scene {i + 1} happens.", ends_with="They hold the package."))
            return model(title="The Package", summary="Mira gets a package.", scenes=scenes)
        if model is SceneWriting:
            present = re.findall(r"- (CHAR_\d+) ", _between(text, "Who is in the scene:", "What happens"))
            speaker = self.speaker_override or present[0]
            return SceneWriting(action="Rain falls on the canal.", mood="tense", camera_notes="wide", music="slow piano",
                                dialogues=[DialogueLine(character_id=speaker, text="Is anyone here?", emotion="nervous",
                                                        on_screen=True),
                                           DialogueLine(character_id="NARRATOR", text="Nobody answered.", emotion="calm",
                                                        on_screen=False)])
        if model is SoftNotes:
            return SoftNotes(notes=[])
        if model is ShotDraftList:
            n = len(re.findall(r"(?m)^\d+: ", text))
            chars = re.search(r"Characters in this scene: (.+)", text)
            char = chars.group(1).split(",")[0].strip() if chars else ""
            return ShotDraftList(shots=[
                ShotDraft(shot_type="establishing", character_id="", camera_move="slow push in",
                          visual_description="A rainy canal", motion="rain falls", line_indexes=[], duration_seconds=2.0,
                          key_moment=False),
                ShotDraft(shot_type="medium", character_id=char if char.startswith("CHAR_") else "", camera_move="static",
                          visual_description="Mira waits", motion="she turns her head", line_indexes=list(range(n)),
                          duration_seconds=2.0, key_moment=True),
            ])
        if model is EpisodeRecap:
            return EpisodeRecap(recap="Mira took the package to the lighthouse.",
                                events=[StoryEvent(**e) for e in self.events])
        if model is SuggestedEpisode:
            return SuggestedEpisode(title="The Return", summary="Mira goes back.")
        raise AssertionError(f"unexpected model {model}")


class FakeEmbedder(Embedder):
    """Deterministic bag-of-words vectors: similar words, similar vectors. No Ollama needed."""

    def __init__(self, settings, store, down: bool = False):
        super().__init__(settings, store)
        self._down = down

    def vector(self, text, query=False):
        if not self.available:
            return None
        v = [0.0] * 64
        for word in re.findall(r"[a-z]+", text.lower()):
            v[zlib.crc32(word.encode()) % 64] += 1.0
        return v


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
def make_app(project, store, settings):
    def _make(llm=None, comfy=None, embedder=None):
        a = build(project, llm=llm or FakeLLM(), comfy=comfy or FakeComfy(), store=store,
                  embedder=embedder or FakeEmbedder(settings, store))
        a.settings.export.width, a.settings.export.height, a.settings.export.preset = 320, 180, "ultrafast"
        return a

    return _make


# ---- flow helpers ----------------------------------------------------------------------------

BASICS = {"art_style": "photoreal", "magic": "none", "tech": "1800s", "idea": "lantern canals"}


def ready_world(a, basics=None) -> str:
    """A saved world with its suggested regions and places."""
    from mvgen.studio import worlds

    wid = worlds.create_draft(a, dict(basics or BASICS))
    worlds.suggest(a, wid)
    w = a.store.world(wid)
    worlds.save(a, wid, {"places": w["draft_places"]}, finalize=True)
    return wid


def story_at_episodes(a, world_id: str, idea="A courier and a package", episodes=2) -> str:
    from mvgen.studio import stories

    sid = stories.create(a, world_id, idea, episodes, 3)
    stories.write_outline(a, sid)
    stories.approve(a, sid, "outline")
    stories.propose_cast(a, sid)
    stories.approve(a, sid, "cast")
    stories.propose_setting(a, sid)
    stories.approve(a, sid, "setting")
    return sid
