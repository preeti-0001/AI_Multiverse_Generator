from __future__ import annotations

from pstudio import packs
from pstudio.llm import strict_schema
from pstudio.models import Character, CharacterOut, NamedText, Place, Project, Voice, World


def _project():
    c = Character(name="Mira", design=CharacterOut(
        species="Human", age="17", summary="", appearance="Oval face. Green eyes", personality="", history="",
        mannerisms="", expressions=["smirk"], outfits=[NamedText(name="Coat", description="blue coat")],
        voice=Voice(gender="female", age="teen", pitch="low", description="Dry wit.", sample_line="Hi.")))
    return Project(style="Anime", world=World(name="W", look="Painterly"), characters=[c],
                   places=[Place(name="Pier", kind="harbour", description="d", mood="calm", visual="wet stone")]), c


def test_tags_dedupes_and_splits():
    assert packs.tags("A tall woman. Red hair, green eyes. red hair") == "A tall woman, Red hair, green eyes"


def test_character_packs_carry_identity_and_style():
    p, c = _project()
    ps = {pk.key: pk for pk in packs.character_packs(p, c)}
    assert set(ps) == {"portrait", "turnaround", "expressions", "outfit_0", "voice"}
    portrait = ps["portrait"]
    assert portrait.positive.startswith("Painterly.") and "Oval face. Green eyes" in portrait.positive
    assert "blue coat" in portrait.positive and portrait.slot == "portrait" and portrait.accept == "image"
    sites = dict(portrait.targets)
    mj = sites[packs.IMAGE_SITES["mj"]]
    assert "--ar 3:4" in mj and "--no blurry" in mj
    assert "Negative prompt:" in sites[packs.IMAGE_SITES["tags"]]
    assert "A teen female voice, low pitch" in ps["voice"].positive


def test_place_pack_and_no_design():
    p, _ = _project()
    pk = packs.place_pack(p, p.places[0], "9:16")
    assert "wet stone" in pk.positive and "no people" in pk.positive and pk.aspect == "9:16"
    assert packs.character_packs(p, Character(name="X")) == []
    img, gif = packs.place_packs(p, p.places[0], "9:16")
    assert img.slot == "image" and gif.slot == "gif" and gif.accept == "gif"
    assert "loops seamlessly" in gif.positive and "no people" in gif.positive and "wet stone" in gif.targets[1][1]


def test_strict_schema_closes_every_object():
    s = strict_schema(CharacterOut)
    assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
    voice = s["$defs"]["Voice"]
    assert voice["additionalProperties"] is False and "default" not in voice["properties"]["gender"]


def test_fragments_read_as_one_sentence():
    assert packs.lc("A black silk cloak") == "a black silk cloak"
    assert packs.lc("Kael's old coat") == "Kael's old coat" and packs.lc("AI core") == "AI core"
    p, c = _project()
    c.design.voice = Voice(gender="Male", age="19", pitch="Low and steady", pace="Slow, deliberate", description="Calm.")
    c.design.outfits[0].description = "A lightweight cloak"
    assert packs.voice_text(c).startswith("A 19-year-old male voice, low and steady pitch, slow, deliberate pace")
    assert "wearing a lightweight cloak" in packs.character_packs(p, c)[0].positive
