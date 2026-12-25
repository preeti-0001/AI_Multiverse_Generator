import pytest

from mvgen.kb import seed as kb_seed
from mvgen.store import CANON, DRAFT


def test_seed_is_idempotent(store):
    assert kb_seed.is_seeded(store)
    again = kb_seed.seed(store)
    assert set(again.values()) == {0}
    genres = store.reference("genres")
    assert any(g["kind"] == "genre" for g in genres) and any(g["kind"] == "format" for g in genres)
    assert store.db.worlds.count_documents({}) == 0  # worlds and characters are never seeded
    assert store.db.characters.count_documents({}) == 0


def test_ids_count_up(store):
    assert store.next_id("WORLD") == "WORLD_0001"
    assert store.next_id("world") == "WORLD_0002"
    assert store.next_id("CHAR") == "CHAR_0001"


def test_world_exists_check_by_id_or_name_and_draft_visibility(store):
    store.insert_world({"world_id": "WORLD_0001", "name": "Lumen City", "canon_status": DRAFT,
                        "created_by_story": "STORY_0001"})
    assert store.find_world(name="lumen  city!", story_id="STORY_0001")["world_id"] == "WORLD_0001"
    assert store.find_world(world_id="WORLD_0001", story_id="STORY_0001")
    # another story cannot see this story's draft
    assert store.find_world(name="Lumen City", story_id="STORY_0002") is None
    assert store.worlds() == []
    assert store.promote_drafts("STORY_0001") == (1, 0)
    assert store.world("WORLD_0001")["canon_status"] == CANON
    assert store.find_world(name="Lumen City", story_id="STORY_0002")


def test_character_exists_check_is_per_world(store):
    store.insert_character({"character_id": "CHAR_0001", "name": "Mira Vale", "world_id": "WORLD_0001",
                            "canon_status": CANON})
    assert store.find_character(name="Mira Vale", world_id="WORLD_0001")["character_id"] == "CHAR_0001"
    assert store.find_character(name="Mira Vale", world_id="WORLD_0002") is None
    assert store.find_character(character_id="CHAR_0001")


def test_delete_drafts_keeps_canon(store):
    store.insert_character({"character_id": "CHAR_0001", "name": "A", "world_id": "W", "canon_status": CANON,
                            "created_by_story": "S"})
    store.insert_character({"character_id": "CHAR_0002", "name": "B", "world_id": "W", "canon_status": DRAFT,
                            "created_by_story": "S"})
    assert store.delete_drafts("S", "characters") == 1
    assert store.character("CHAR_0001") and not store.character("CHAR_0002")


def test_artifacts_round_trip_and_folders(store):
    h1 = store.put_artifact("S", "plan.json", {"title": "x"})
    store.put_artifact("S", "premise.md", "hello")
    store.put_artifact("S", "scenes/SCENE_001.json", {"a": 1})
    store.put_artifact("S", "scenes/SCENE_002.json", {"a": 2})
    assert store.get_artifact("S", "plan.json") == {"title": "x"}
    assert store.get_artifact("S", "premise.md") == "hello"
    assert [n for n, _ in store.artifact_hashes("S", "scenes/")] == ["scenes/SCENE_001.json", "scenes/SCENE_002.json"]
    assert store.put_artifact("S", "plan.json", {"title": "y"}) != h1
    store.delete_artifacts("S", "scenes/")
    assert store.artifact_names("S") == ["plan.json", "premise.md"]


def test_lease_is_exclusive_and_released(store):
    from mvgen.store import Busy

    with store.lease("pipeline", "one"):
        assert store.lease_holder("pipeline") == "one"
        with pytest.raises(Busy):
            with store.lease("pipeline", "two"):
                pass
    with store.lease("pipeline", "two"):
        pass
    assert store.lease_holder("pipeline") is None


def test_artifact_history_and_notes(store):
    sid = store.create_story(1)
    store.put_artifact(sid, "plan.json", {"v": 1})
    store.put_artifact(sid, "plan.json", {"v": 1})  # unchanged: no new version
    store.put_artifact(sid, "plan.json", {"v": 2})
    assert store.previous_artifact(sid, "plan.json") == {"v": 1}
    assert len(store.artifact_versions(sid, "plan.json")) == 1
    store.delete_artifacts(sid, "plan.json")
    assert store.previous_artifact(sid, "plan.json") == {"v": 2}
    n = store.add_note(sid, gate="cast", stage="cast", note="older", target="CHAR_0001")
    assert n["note_id"] == "NOTE_00001" and store.notes(sid, "cast")[0]["note"] == "older"
