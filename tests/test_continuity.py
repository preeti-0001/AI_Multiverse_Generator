"""Hard continuity checks against the MongoDB store (seeded reference data, no LLM)."""
import pytest

from mvgen.continuity import checker
from mvgen.store import CANON
from mvgen.story.models import DialogueLine, Scene, Screenplay

LUMEN = {"world_id": "WORLD_0001", "name": "Lumen", "forbidden_terms": ["electricity"]}


@pytest.fixture
def canon(store):
    for cid, name, world, extra in [
        ("CHAR_0001", "Mira Vale", "WORLD_0001", {}),
        ("CHAR_0002", "Kito", "WORLD_0002", {}),
        ("CHAR_0003", "Old Bram", "WORLD_0001", {"status": "dead"}),
        ("CHAR_0004", "Warden", "WORLD_0002", {"world_locked": True}),
    ]:
        store.insert_character({"character_id": cid, "name": name, "world_id": world, "status": "alive",
                                "canon_status": CANON, **extra})
    return store


def _cast(*ids, new=()):
    return [{"character_id": i, "name": i, "is_new": i in new} for i in ids]


def _scene(ids, action="Nothing odd.", speaker=None, scene_id="SCENE_001"):
    return Scene(
        scene_id=scene_id, location="x", time_of_day="night", character_ids=ids, action=action,
        dialogues=[DialogueLine(character_id=speaker or ids[0], text="hi", emotion="calm", on_screen=True)],
        environment="e", props=[], camera_notes="c", mood="m", sound="s",
    )


def _sp(*scenes, world="WORLD_0001"):
    return Screenplay(story_id="STORY_0001", title="t", world_id=world, scenes=list(scenes))


def _check(settings, store, sp, cast, world=LUMEN):
    return checker.check(settings, store, sp, world, cast, story_id="STORY_0001")


def _error_checks(findings):
    return {f.check for f in findings if f.level == "error"}


def test_clean_story_passes(settings, canon):
    f = _check(settings, canon, _sp(_scene(["CHAR_0001"])), _cast("CHAR_0001"))
    assert checker.passed(f), f


def test_dead_character_by_status_is_error(settings, canon):
    f = _check(settings, canon, _sp(_scene(["CHAR_0003"])), _cast("CHAR_0003"))
    assert "character_dead" in _error_checks(f)


def test_dead_character_by_event_is_error(settings, canon):
    canon.add_event({"story_id": "STORY_0000", "world_id": "WORLD_0001", "seq": 1, "character_id": "CHAR_0001",
                     "kind": "death", "detail": "Fell from the lighthouse"})
    f = _check(settings, canon, _sp(_scene(["CHAR_0001"])), _cast("CHAR_0001"))
    assert "character_dead" in _error_checks(f)


def test_world_forbidden_term(settings, canon):
    sp = _sp(_scene(["CHAR_0001"], action="She flips on the Electricity."))
    f = _check(settings, canon, sp, _cast("CHAR_0001"))
    assert any(x.check == "world_forbids" and "electricity" in x.message for x in f)


def test_cross_world_needs_crossing_event(settings, canon):
    sp = _sp(_scene(["CHAR_0002"]))
    f = _check(settings, canon, sp, _cast("CHAR_0002"))
    assert "requires_crossing" in _error_checks(f)  # the seeded rules include requires_crossing
    canon.add_event({"story_id": "STORY_0000", "world_id": "WORLD_0001", "seq": 1, "character_id": "CHAR_0002",
                     "kind": "travel", "detail": "crossed over"})
    f = _check(settings, canon, sp, _cast("CHAR_0002"))
    assert checker.passed(f), f


def test_world_locked_character_never_leaves(settings, canon):
    f = _check(settings, canon, _sp(_scene(["CHAR_0004"])), _cast("CHAR_0004"))
    assert "character_world_locked" in _error_checks(f)


def test_unknown_character_and_wrong_speaker(settings, canon):
    sp = _sp(_scene(["CHAR_0099"], speaker="CHAR_0001"))
    f = _check(settings, canon, sp, _cast("CHAR_0001"))
    assert {"character_exists", "dialogue_speaker"} <= _error_checks(f)


def test_new_characters_are_info(settings, canon):
    canon.insert_character({"character_id": "CHAR_0005", "name": "Pell", "world_id": "WORLD_0001",
                            "status": "alive", "canon_status": "draft", "created_by_story": "STORY_0001"})
    sp = _sp(_scene(["CHAR_0001", "CHAR_0005"]))
    f = _check(settings, canon, sp, _cast("CHAR_0001", "CHAR_0005", new={"CHAR_0005"}))
    assert checker.passed(f), f
    assert any(x.level == "info" and x.check == "new_character" and "CHAR_0005" in x.message for x in f)


def test_milestone_limits(settings, canon):
    settings.story.max_characters = 1
    settings.story.max_scenes = 1
    sp = _sp(_scene(["CHAR_0001"]), _scene(["CHAR_0001", "CHAR_0099"], scene_id="SCENE_002"))
    f = _check(settings, canon, sp, _cast("CHAR_0001", "CHAR_0099"))
    limits = [x for x in f if x.check == "milestone_limits" and x.level == "error"]
    assert len(limits) == 2  # too many scenes and too many characters


def test_duplicate_scene_ids(settings, canon):
    sp = _sp(_scene(["CHAR_0001"]), _scene(["CHAR_0001"]))
    f = _check(settings, canon, sp, _cast("CHAR_0001"))
    assert "scene_order" in _error_checks(f)
