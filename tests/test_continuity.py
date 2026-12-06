from mvgen.continuity import checker
from mvgen.story.models import DialogueLine, Plan, PlanCharacter, Scene, Screenplay


def _plan(*ids):
    return Plan(
        title="t", logline="l", main_conflict="c", setting="s",
        characters=[PlanCharacter(character_id=i, name=i, role="r", description="d") for i in ids],
        beginning="b", turning_points=["tp"], climax="c", ending="e", connections=[],
    )


def _scene(ids, action="Nothing odd.", speaker=None):
    return Scene(
        scene_id="SCENE_001", location="x", time_of_day="night", character_ids=ids, action=action,
        dialogues=[DialogueLine(character_id=speaker or ids[0], text="hi", emotion="calm", on_screen=True)],
        environment="e", props=[], camera_notes="c", mood="m", sound="s",
    )


def _sp(world, *scenes):
    return Screenplay(story_id="STORY_0001", title="t", world_id=world, scenes=list(scenes))


def _errors(findings):
    return [f for f in findings if f.level == "error"]


def test_clean_story_passes(settings, imported):
    f = checker.check(settings, imported, _sp("WORLD_001", _scene(["CHAR_0001"])), _plan("CHAR_0001"), set())
    assert checker.passed(f), f


def test_dead_character_is_error(settings, imported):
    f = checker.check(settings, imported, _sp("WORLD_001", _scene(["CHAR_0003"])), _plan("CHAR_0003"), set())
    assert any(x.check == "character_dead" for x in _errors(f))


def test_world_forbidden_term(settings, imported):
    sp = _sp("WORLD_002", _scene(["CHAR_0002"], action="She flips on the electricity."))
    f = checker.check(settings, imported, sp, _plan("CHAR_0002"), set())
    assert any("electricity" in x.message for x in _errors(f))


def test_cross_world_needs_crossing(settings, imported):
    sp = _sp("WORLD_002", _scene(["CHAR_0001"]))
    f = checker.check(settings, imported, sp, _plan("CHAR_0001"), set())
    assert any("crossing" in x.message for x in _errors(f))
    imported.execute(
        "INSERT INTO events(story_id, world_id, character_id, kind, detail) "
        "VALUES ('STORY_0000', 'WORLD_002', 'CHAR_0001', 'travel', 'crossed over')"
    )
    f = checker.check(settings, imported, sp, _plan("CHAR_0001"), set())
    assert checker.passed(f), f


def test_unknown_character_and_wrong_speaker(settings, imported):
    sp = _sp("WORLD_001", _scene(["CHAR_0099"], speaker="CHAR_0001"))
    f = checker.check(settings, imported, sp, _plan("CHAR_0001"), set())
    checks = {x.check for x in _errors(f)}
    assert {"character_exists", "dialogue_speaker"} <= checks


def test_new_characters_are_info(settings, imported):
    sp = _sp("WORLD_001", _scene(["CHAR_0001", "NEW_01"]))
    f = checker.check(settings, imported, sp, _plan("CHAR_0001", "NEW_01"), {"NEW_01"})
    assert checker.passed(f)
    assert any(x.level == "info" and "NEW_01" in x.message for x in f)


def test_character_limit(settings, imported):
    sp = _sp("WORLD_001", _scene(["CHAR_0001", "NEW_01", "NEW_02"]))
    f = checker.check(settings, imported, sp, _plan("CHAR_0001", "NEW_01", "NEW_02"), {"NEW_01", "NEW_02"})
    assert any(x.check == "milestone_limits" for x in _errors(f))
