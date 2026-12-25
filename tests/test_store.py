import pytest



def test_ids_count_up(store):
    assert store.next_id("WORLD") == "WORLD_0001"
    assert store.next_id("WORLD") == "WORLD_0002"
    assert store.next_id("CHAR") == "CHAR_0001"


def test_entities_round_trip_and_find_by_name(store):
    w = store.insert("worlds", {"name": "Lumen", "status": "draft"})
    assert w["world_id"] == "WORLD_0001" and store.world("WORLD_0001")["name"] == "Lumen"
    p = store.insert("places", {"world_id": "WORLD_0001", "name": "Canal Market"})
    assert store.find_by_name("places", "WORLD_0001", "canal  market!")["place_id"] == p["place_id"]
    assert store.find_by_name("places", "WORLD_0002", "Canal Market") is None
    store.set_vector("places", p["place_id"], [1.0, 2.0], "h")
    assert "embedding" not in store.place(p["place_id"]) and store.embed_hash("places", p["place_id"]) == "h"
    store.update("worlds", "WORLD_0001", {"status": "ready"}, unset=["name"])
    assert store.world("WORLD_0001")["status"] == "ready" and "name" not in store.world("WORLD_0001")


def test_locked_characters_refuse_look_changes(store):
    from mvgen.store import IdentityLocked

    store.insert("characters", {"world_id": "W", "name": "Mira", "appearance": "a"})
    store.lock_character("CHAR_0001", {"front": "x"}, {})
    with pytest.raises(IdentityLocked):
        store.update_character("CHAR_0001", {"appearance": "b"})
    store.update_character("CHAR_0001", {"personality": "kind"})  # not part of the look
    store.unlock_character("CHAR_0001")
    store.update_character("CHAR_0001", {"appearance": "b"})


def test_jobs_and_logs(store):
    j = store.create_job("outline", "STORY_0001", "Write outline")
    assert store.active_job("STORY_0001")["job_id"] == j
    assert store.fail_stale_jobs() == 1 and store.job(j)["status"] == "failed"
    store.log("stage", "keyframes", 12.345, "EP_0001", ok=True)
    assert store.logs()[0]["seconds"] == 12.35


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
    sid = "EP_0001"
    store.put_artifact(sid, "plan.json", {"v": 1})
    store.put_artifact(sid, "plan.json", {"v": 1})  # unchanged: no new version
    store.put_artifact(sid, "plan.json", {"v": 2})
    assert store.previous_artifact(sid, "plan.json") == {"v": 1}
    assert len(store.artifact_versions(sid, "plan.json")) == 1
    store.delete_artifacts(sid, "plan.json")
    assert store.previous_artifact(sid, "plan.json") == {"v": 2}
    n = store.add_note(sid, gate="cast", stage="cast", note="older", target="CHAR_0001")
    assert n["note_id"] == "NOTE_00001" and store.notes(sid, "cast")[0]["note"] == "older"
