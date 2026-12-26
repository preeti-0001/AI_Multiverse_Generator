"""Episodes: script (outline + scenes), continuity, approval, render with gates, publish to memory."""
import pytest

from mvgen.story import runner
from mvgen.story.models import ShotPlan
from mvgen.studio import episodes
from mvgen.studio.stories import StepError

from .conftest import FakeLLM, ready_world, story_at_episodes


def _episode(a, **kw):
    wid = ready_world(a)
    sid = story_at_episodes(a, wid, **kw)
    return sid, a.store.episodes(sid)[0]["episode_id"]


def test_script_uses_story_places_outfits_and_adds_new_outfits(make_app):
    a = make_app()
    sid, eid = _episode(a)
    episodes.write_script(a, eid)
    ep = a.store.episode(eid)
    s = a.store.story(sid)
    scenes = ep["script"]["scenes"]
    lo, hi = episodes.scene_count(a, 3)
    assert lo <= len(scenes) <= hi and ep["status"] == "script_ready"
    assert all(sc["place_id"] in s["setting"]["places"] for sc in scenes)
    assert all(sc["dialogues"] and sc["action"] for sc in scenes)
    first = scenes[-1]["characters"][0]
    mira = a.store.character(first["character_id"])
    disguise = next(o for o in mira["wardrobe"] if o["outfit_id"] == first["outfit_id"])
    assert disguise["name"] == "disguise" and disguise["image"] is None  # a new outfit, drawn at render
    assert ep["continuity"]["passed"]
    assert any(f["check"] == "outfit_change" for f in ep["continuity"]["findings"])
    second_scene_prompt = [t for m, t in a.llm.prompts if m == "SceneWriting"][1]
    assert "Is anyone here?" in second_scene_prompt  # each scene starts from the previous one's last lines


def test_continuity_catches_wrong_speakers_and_dead_characters(make_app):
    a = make_app()
    sid, eid = _episode(a)
    episodes.write_script(a, eid)
    sc = a.store.episode(eid)["script"]["scenes"][0]
    episodes.save_scene(a, eid, 0, {"dialogues": sc["dialogues"] + [
        {"character_id": "CHAR_9999", "text": "Hi", "emotion": "calm", "on_screen": True}]})
    rep = a.store.episode(eid)["continuity"]
    assert not rep["passed"] and any(f["check"] == "speaker" for f in rep["findings"])
    with pytest.raises(StepError, match="continuity"):
        episodes.approve_script(a, eid)
    episodes.approve_script(a, eid, force=True)
    assert a.store.episode(eid)["status"] == "script_approved"
    a.store.update_character(sc["characters"][0]["character_id"], {"status": "dead"})
    assert any(f["check"] == "character_dead" for f in episodes.check(a, eid)["findings"])


def test_rewriting_one_scene_keeps_the_others(make_app):
    a = make_app()
    sid, eid = _episode(a)
    episodes.write_script(a, eid)
    before = a.store.episode(eid)["script"]["scenes"]
    episodes.write_script(a, eid, note="more rain", scene=1)
    after = a.store.episode(eid)["script"]["scenes"]
    assert len(before) == len(after) and before[0] == after[0]
    assert "more rain" in [t for m, t in a.llm.prompts if m == "SceneWriting"][-1]
    episodes.move_scene(a, eid, 0, "down")
    assert a.store.episode(eid)["script"]["scenes"][1]["summary"] == before[0]["summary"]


def test_render_stops_at_gates_and_publishes_into_memory(make_app):
    a = make_app(llm=FakeLLM(events=[{"character_id": "", "kind": "reveal", "detail": "The lighthouse is lit."}]))
    sid, eid = _episode(a)
    episodes.write_script(a, eid)
    episodes.approve_script(a, eid)
    ctx = a.story(eid)
    assert ctx.mode == "realistic"
    res = runner.run(ctx)
    assert res.waiting_gate == "images" and a.store.episode(eid)["status"] == "waiting_images"
    designs = ctx.read_raw("designs.json")
    for cid, info in designs["characters"].items():
        assert info["images"]["front"] and all(info["outfits"].values()) is not None
    for pid, rel in designs["places"].items():
        assert a.settings.path_of(rel).exists()
    plan = ctx.read_json("shots.json", ShotPlan)
    videos = [s for s in plan.shots if s.mode == "video"]
    assert videos and len(videos) <= max(1, round(len(plan.shots) * a.settings.video.key_shot_ratio))
    assert all(s.key_moment for s in videos) and all(s.place_id for s in plan.shots)
    assert all(s.outfit for s in plan.shots if s.character_id)
    runner.approve(ctx)
    assert all(a.store.character(m["character_id"])["identity"]["locked"] for m in ctx.cast())
    res = runner.run(ctx)
    assert res.waiting_gate == "video"
    runner.approve(ctx)
    res = runner.run(ctx)
    assert res.finished
    ep = a.store.episode(eid)
    assert ep["status"] == "published" and ep["recap"] and a.settings.path_of(ep["video"]).exists()
    assert a.store.events(world_id=ep["world_id"])[0]["detail"] == "The lighthouse is lit."
    assert a.store.embed_hash("episodes", eid)
    logs = a.store.logs(kind="stage")
    assert {r["label"] for r in logs} >= {"import", "keyframes", "assemble", "publish"}
    # the next episode remembers this one
    nxt = a.store.episodes(sid)[1]["episode_id"]
    episodes.write_script(a, nxt)
    assert "Mira took the package" in next(t for m, t in reversed(a.llm.prompts) if m == "EpisodeOutline")


def test_quick_stories_skip_render_gates(make_app):
    a = make_app()
    sid, eid = _episode(a)
    a.store.update_story(sid, {"quick": True})
    episodes.write_script(a, eid)
    episodes.approve_script(a, eid)
    assert runner.run(a.story(eid)).finished


def test_keyframes_follow_place_and_outfit_images(make_app):
    a = make_app()
    sid, eid = _episode(a)
    episodes.write_script(a, eid)
    episodes.approve_script(a, eid)
    runner.run(a.story(eid))
    ctx = a.story(eid)
    plan = ctx.read_json("shots.json", ShotPlan)
    shot = next(s for s in plan.shots if s.character_id)
    place_img = a.store.place(shot.place_id)["images"]["main"]
    outfit = next(o for o in a.store.character(shot.character_id)["wardrobe"] if o["outfit_id"] == shot.outfit)
    from mvgen.story.media import file_sha
    uploads = set(a.comfy.uploads)
    assert f"mvgen_{file_sha(a.settings.path_of(place_img))}.png" in uploads
    assert f"mvgen_{file_sha(a.settings.path_of(outfit['image']))}.png" in uploads


def test_add_episode_by_hand_or_by_suggestion(make_app):
    a = make_app()
    sid, _ = _episode(a)
    episodes.add_episode(a, sid, "Finale", "Everything ends.")
    episodes.add_episode(a, sid, wish="a calm one")
    eps = a.store.episodes(sid)
    assert [e["title"] for e in eps[-2:]] == ["Finale", "The Return"] and eps[-1]["n"] == len(eps)
    assert len(a.store.story(sid)["outline"]["episodes"]) == len(eps)


def test_failed_script_puts_the_status_back(make_app, monkeypatch):
    a = make_app()
    sid, eid = _episode(a)
    before = a.store.episode(eid)["status"]

    def boom(*args, **kw):
        raise RuntimeError("the model gave up")

    monkeypatch.setattr(a.llm, "structured", boom)
    with pytest.raises(RuntimeError):
        episodes.write_script(a, eid)
    assert a.store.episode(eid)["status"] == before  # not stuck at "scripting"
    a.store.update_episode(eid, {"status": "scripting"})  # stuck from an older failed run
    with pytest.raises(RuntimeError):
        episodes.write_script(a, eid)
    assert a.store.episode(eid)["status"] == "planned"


def test_too_many_shots_are_merged_not_failed():
    from mvgen.story.models import ShotDraft
    from mvgen.story.stages import fit_shot_count

    def shot(char, lines, secs):
        return ShotDraft(shot_type="medium", character_id=char, camera_move="static", visual_description="x",
                         motion="y", line_indexes=lines, duration_seconds=secs)

    shots = [shot("", [], 2), shot("A", [0], 3), shot("B", [1], 2), shot("B", [2], 2),
             shot("A", [3], 3), shot("A", [4], 3), shot("B", [5], 4)]
    out = fit_shot_count(shots, 6)
    assert len(out) == 6
    assert out[0].line_indexes == []                       # establishing shot kept alone
    assert [i for s in out for i in s.line_indexes] == list(range(6))
    assert out[2].character_id == "B" and out[2].line_indexes == [1, 2]   # same character merged first
    assert len(fit_shot_count(shots, 2)) == 2 and fit_shot_count(shots, 2)[0].line_indexes == []
