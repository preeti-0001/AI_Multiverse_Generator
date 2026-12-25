"""Story steps: outline -> cast -> setting -> episodes; reuse of characters and places; linked characters."""
import pytest

from mvgen.studio import stories
from mvgen.studio.stories import StepError

from .conftest import FakeLLM, ready_world, story_at_episodes


def test_full_story_setup_creates_characters_places_and_episodes(make_app):
    a = make_app()
    wid = ready_world(a)
    sid = story_at_episodes(a, wid, episodes=3)
    s = a.store.story(sid)
    assert s["step"] == "episodes" and set(s["approvals"]) == {"outline", "cast", "setting"}
    assert s["title"] == "The Wrong Delivery" and len(s["outline"]["episodes"]) == 3
    chars = [a.store.character(m["character_id"]) for m in s["cast"]]
    assert [c["name"] for c in chars] == ["Mira Vale", "Kito"]
    assert [o["outfit_id"] for o in chars[0]["wardrobe"]] == ["O1", "O2"]
    assert chars[0]["identity"]["seed"] and not chars[0]["identity"]["locked"]
    places = [a.store.place(p) for p in s["setting"]["places"]]
    assert "Ferry Dock" in [p["name"] for p in places]
    assert len(a.store.find("relics", {"world_id": wid})) == 1
    eps = a.store.episodes(sid)
    assert [e["n"] for e in eps] == [1, 2, 3] and eps[0]["status"] == "planned"


def test_steps_must_go_in_order_and_need_content(make_app):
    a = make_app()
    wid = ready_world(a)
    sid = stories.create(a, wid, "an idea", 2, 3)
    with pytest.raises(StepError):
        stories.approve(a, sid, "outline")  # nothing written yet
    with pytest.raises(StepError):
        stories.create(a, wid, "  ", 2, 3)
    stories.write_outline(a, sid)
    stories.approve(a, sid, "outline")
    stories.add_member(a, sid, "new", name="Nobody")  # no design yet
    with pytest.raises(StepError, match="still need a character design"):
        stories.approve(a, sid, "cast")


def test_second_story_reuses_characters_and_places(make_app):
    a = make_app()
    wid = ready_world(a)
    sid1 = story_at_episodes(a, wid)
    a.llm.new_chars = ["Mira Vale", "Oren"]
    sid2 = story_at_episodes(a, wid, idea="Mira returns to the canals")
    cast1 = {m["character_id"] for m in a.store.story(sid1)["cast"]}
    cast2 = [m["character_id"] for m in a.store.story(sid2)["cast"]]
    assert cast2[0] in cast1  # an existing character is offered and reused
    names = [c["name"] for c in a.store.characters(wid)]
    assert len(names) == len(set(names))  # never the same person twice
    places = a.store.find("places", {"world_id": wid})
    assert len([p for p in places if p["name"] == "Ferry Dock"]) == 1
    prompt = next(t for m, t in reversed(a.llm.prompts) if m == "StoryOutline")
    assert "The Wrong Delivery" in prompt  # the other story is in memory


def test_transmigrated_character_keeps_face_and_links_both_ways(make_app):
    a = make_app()
    w1 = ready_world(a)
    sid1 = story_at_episodes(a, w1)
    src = a.store.story(sid1)["cast"][0]["character_id"]
    w2 = ready_world(a)
    sid2 = stories.create(a, w2, "A stranger arrives", 2, 3)
    stories.write_outline(a, sid2)
    stories.approve(a, sid2, "outline")
    stories.propose_cast(a, sid2)
    i = stories.add_member(a, sid2, "linked", character_id=src, link_kind="transmigrated")
    stories.design_new_members(a, sid2, only=i)
    prompt = a.llm.prompts[-1][1]
    assert "transmigrated" in prompt and "remember everything" in prompt
    with pytest.raises(StepError):
        stories.add_member(a, sid2, "linked", character_id=src, link_kind="teleported")
    stories.approve(a, sid2, "cast")
    new_id = a.store.story(sid2)["cast"][-1]["character_id"]
    new = a.store.character(new_id)
    assert new["world_id"] == w2 and new["linked_from"]["character_id"] == src
    assert new["appearance"] == a.store.character(src)["appearance"]
    assert a.store.character(src)["linked_to"][0]["character_id"] == new_id


def test_editing_the_cast_and_setting_proposals(make_app):
    a = make_app()
    wid = ready_world(a)
    sid = stories.create(a, wid, "idea", 2, 3)
    stories.write_outline(a, sid)
    stories.approve(a, sid, "outline")
    stories.propose_cast(a, sid)
    stories.save_cast(a, sid, [{"role": "hero", "sheet": {"name": "Mira Bell", "appearance": "tall"}}, {"role": None}])
    m = a.store.story(sid)["cast_proposal"][0]
    assert m["name"] == "Mira Bell" and m["role"] == "hero" and m["sheet"]["voice"]
    stories.remove_member(a, sid, 1)
    stories.approve(a, sid, "cast")
    stories.propose_setting(a, sid)
    stories.add_setting_item(a, sid, "place", name="Bell Tower", region="Northmarch", kind="tower")
    with pytest.raises(StepError):
        stories.add_setting_item(a, sid, "place", name="")
    stories.approve(a, sid, "setting")
    names = [a.store.place(p)["name"] for p in a.store.story(sid)["setting"]["places"]]
    assert "Bell Tower" in names and a.store.find_by_name("places", wid, "Bell Tower")["region"] == "Northmarch"


def test_dead_characters_are_not_offered(make_app):
    a = make_app(llm=FakeLLM())
    wid = ready_world(a)
    sid = story_at_episodes(a, wid)
    dead = a.store.story(sid)["cast"][0]["character_id"]
    a.store.update_character(dead, {"status": "dead"})
    s2 = stories.create(a, wid, "after the funeral", 2, 3)
    stories.write_outline(a, s2)
    stories.propose_cast(a, s2)
    assert dead not in {m.get("character_id") for m in a.store.story(s2)["cast_proposal"]}
