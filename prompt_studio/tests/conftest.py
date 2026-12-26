from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pstudio.config import AppConfig, Settings
from pstudio.design import Studio
from pstudio.models import (
    CastOut, CastPick, CharacterOut, EpisodeSummary, Music, NamedText, OutlineOut, PlaceOut, PlacesOut, ScriptOut,
    ShotsOut, Voice, WorldOut,
)
from pstudio.prompts import PromptLibrary
from pstudio.store import Store
from pstudio.web.server import create_app

ROOT = Path(__file__).resolve().parents[1]
IDS = re.compile(r"\b([a-f0-9]{8}): ")


def _place_names(user: str) -> list[str]:
    m = re.search(r"with these exact names: (.+)", user)
    return [x.strip() for x in m.group(1).split(",")] if m else ["Glass Harbour", "Ember Market"]


class FakeLLM:
    """Returns canned designs, and records every prompt so tests can check what was sent."""

    name = "Fake AI"

    def __init__(self):
        self.calls: list[tuple[str, list[dict]]] = []

    def check(self) -> str:
        return "fake OK"

    def structured(self, messages, model):
        self.calls.append((model.__name__, messages))
        user = messages[-1]["content"]
        ids = list(dict.fromkeys(IDS.findall(user)))
        if model is WorldOut:
            return WorldOut(name="Lumen Reach", logline="Islands lit by captured stars.", overview="Para one.\nPara two.",
                            rules=["Starlight is currency."], factions=[NamedText(name="Lamplighters", description="keep the light")],
                            species=[NamedText(name="Humans", description="sailors")], look="Painterly, warm rim light",
                            palette="amber, teal, ink")
        if model is PlacesOut:
            return PlacesOut(places=[PlaceOut(name=n, kind="harbour", description=f"{n} desc.", mood="busy, bright",
                                              visual=f"{n} stone piers, glowing lanterns") for n in _place_names(user)])
        if model is OutlineOut:
            n = int(re.search(r"exactly (\d+) episodes", user).group(1))
            return OutlineOut(title="The Last Lantern", logline="A girl steals a star.", synopsis="Synopsis.", themes=["greed"],
                              episodes=[EpisodeSummary(number=i, title=f"Ep {i}", summary=f"Summary {i}.") for i in range(1, n + 1)])
        if model is CastOut:
            return CastOut(cast=[CastPick(character_id="", name="Mira", role="protagonist", description="a thief", why="lead"),
                                 CastPick(character_id="", name="Oren", role="mentor", description="old keeper", why="guide")])
        if model is CharacterOut:
            return CharacterOut(species="Humans", age="17", summary="Design reason.", appearance="Oval face, green eyes, short black hair",
                                personality="bold", history="orphan", mannerisms="quick hands", expressions=["smirk", "wide-eyed"],
                                outfits=[NamedText(name="Everyday", description="patched blue coat"),
                                         NamedText(name="Heist", description="black wrap and soft boots")],
                                voice=Voice(gender="female", age="teen", pitch="mid", pace="fast", accent="coastal",
                                            texture="husky", description="Cheeky and quick.", sample_line="Finders keepers."))
        if model is ScriptOut:
            from pstudio.models import CastInScene, Line, SceneOut
            return ScriptOut(scenes=[
                SceneOut(place_name="Glass Harbour", time_of_day="night", characters=[CastInScene(character_id=i, outfit="Heist") for i in ids],
                         action="Mira sneaks onto the pier.", lines=[Line(speaker_id=ids[0], emotion="whisper", text="Quiet now."),
                                                                      Line(speaker_id=ids[-1], text="Who goes there?")]),
                SceneOut(place_name="Sunken Vault", time_of_day="dawn", characters=[CastInScene(character_id="nobody99", outfit="")],
                         action="Empty vault.", lines=[]),
            ])
        if model is ShotsOut:
            from pstudio.models import ShotOut
            return ShotsOut(shots=[
                ShotOut(framing="wide", camera_move="slow push in", composition="The pier at night", character_ids=ids,
                        motion="lanterns sway", duration=40, line_indexes=[0, 1, 7]),
                ShotOut(framing="medium", camera_move="static", composition="Mira crouches", character_ids=["zzz"],
                        motion="she looks up", duration=4, line_indexes=[]),
            ], music=Music(genre="orchestral", mood="tense", instruments="strings", tempo="slow", ambience="waves"))
        raise AssertionError(f"unexpected model {model}")


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(root=ROOT, app=AppConfig(data=str(tmp_path)))


@pytest.fixture
def fake() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def studio(settings, fake) -> Studio:
    return Studio(settings=settings, store=Store(settings.data_dir), llm=fake, prompts=PromptLibrary(settings.prompts_dir))


@pytest.fixture
def client(settings, fake) -> TestClient:
    return TestClient(create_app(settings, llm=fake, sync_jobs=True))
