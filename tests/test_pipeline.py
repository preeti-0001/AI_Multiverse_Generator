"""End to end with fake Ollama/ComfyUI, in-memory MongoDB and real FFmpeg."""
import json

import pytest

from mvgen.media import ffmpeg
from mvgen.store import CANON, DRAFT
from mvgen.story import runner
from mvgen.story.media import CHARACTER_VIEWS

from .conftest import FakeComfy, FakeLLM

ALL_JSON = ["approvals.json", "cast.json", "clips.json", "continuity_report.json", "final_report.json",
            "kb_changes.json", "line_timings.json", "plan.json", "premise.md", "scene_list.json", "screenplay.json",
            "script.md", "selection.json", "shot_plan.json", "shots.json", "story_bible.md"]
ALL_GATES = ["world", "cast", "screenplay", "designs", "episode"]


def run_to_end(a, story_id):
    ctx = a.story(story_id)
    gates = []
    for _ in range(8):
        res = runner.run(ctx)
        if res.finished:
            return gates
        gates.append(res.waiting_gate)
        runner.approve(ctx)
    raise AssertionError("did not finish")


def test_story_to_published_episode(make_app):
    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    sid = runner.create_story(a.story, seed=7)
    assert run_to_end(a, sid) == ALL_GATES
    st, ctx = a.store, a.story(sid)

    # every story JSON/Markdown is in MongoDB, not on disk
    names = st.artifact_names(sid)
    for n in ALL_JSON:
        assert n in names, n
    assert not list(ctx.dir.rglob("*.json"))

    # a new world was created with three views, species images and a style image, all saved on disk
    world = st.world(ctx.read_raw("world.json")["world_id"])
    assert world["canon_status"] == CANON
    for key in ("view_1_star_system", "view_2_planet", "view_3_surface", "style"):
        assert a.settings.path_of(world["images"][key]).exists(), key
    assert set(world["images"]["species"]) == {"Humans", "Lamp Wisps"}
    for field in ("world_id", "name", "description", "era", "technology", "magic", "rules", "key_locations",
                  "visual_style", "allowed_genres", "weight", "image_location", "star_system", "main_species",
                  "other_species"):
        assert world.get(field) not in (None, "", []), field
    assert a.settings.path_of(world["image_location"]).is_dir()

    # characters: 9 images each, all fields, voice reference
    cast = ctx.cast()
    assert len(cast) == 2 and all(m["is_new"] for m in cast)
    for m in cast:
        c = st.character(m["character_id"])
        assert c["canon_status"] == CANON and c["world_id"] == world["world_id"]
        expected = {k for k, _ in CHARACTER_VIEWS} | {f"outfit_{i}" for i in range(1, 6)}
        assert set(c["images"]) == expected
        folder = a.settings.path_of(c["image_location"])
        assert sorted(p.stem for p in folder.glob("*.png")) == sorted(expected)
        assert (folder / "voice_reference.flac").exists()
        for field in ("character_id", "name", "world_id", "status", "role", "birth_year", "appearance", "clothing",
                      "personality", "voice", "history", "first_story", "timeline_position", "image_location"):
            assert c.get(field) not in (None, ""), field
        assert "original_id" in c and "relationships" in c

    # every picture in the world used its style image; character pictures also used the front image
    def adapters(g):
        return sum(n["class_type"] == "IPAdapter" for n in g.values())

    images = [g for g in comfy.graphs if any(n["class_type"] == "EmptyLatentImage" for n in g.values())]
    plain = [g for g in images if adapters(g) == 0]
    assert len(plain) == 1  # only the first world view, which becomes the style image
    with_character = [g for g in images if adapters(g) == 2]
    assert len(with_character) >= 2 * 8  # 8 non-front views per character, plus character keyframes

    # episode: video + audio, subtitles burned in, srt clean
    report = ctx.read_raw("final_report.json")
    episode = a.settings.path_of(report["episode"])
    kinds = {s["codec_type"] for s in ffmpeg.probe_streams(a.settings.export, episode)}
    assert kinds == {"video", "audio"}  # burned subtitles: no separate subtitle track
    assert report["problems"] == []
    assert report["dialogue_lines"] == 4 and report["music_cues"] == 2
    srt = a.settings.path_of(report["subtitles"]).read_text(encoding="utf-8")
    assert "(whispers)" not in srt and "Mira Vale: Hello? Is anyone here?" in srt
    assert "Nobody answered." in srt and "NARRATOR" not in srt
    timings = ctx.read_raw("line_timings.json")
    assert timings["method"] == "tts" and all(abs(t["seconds"] - 1.0) < 0.1 for t in timings["lines"])
    assert st.story(sid)["status"] == "published"


def test_second_story_reuses_world_and_character(make_app):
    a = make_app()
    first = runner.create_story(a.story, seed=1)
    run_to_end(a, first)
    a.settings.story.new_world_chance = 0.0
    a2 = make_app(llm=FakeLLM(new_chars=("Mira Vale", "Oren")))
    second = runner.create_story(a2.story, seed=2)
    runner.run(a2.story(second))  # the world is canon: no world gate; Oren is new: cast gate
    ctx = a2.story(second)
    assert runner.waiting_gate(ctx) == "cast"
    w = ctx.read_raw("world.json")
    assert not w["created"] and w["world_id"] == a.store.worlds()[0]["world_id"]
    cast = {m["name"]: m for m in ctx.cast()}
    assert not cast["Mira Vale"]["is_new"]
    assert cast["Oren"]["is_new"]
    assert a2.store.db.worlds.count_documents({}) == 1
    assert a2.store.db.characters.count_documents({"name": "Mira Vale"}) == 1


def test_reject_deletes_this_storys_drafts(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=3)
    run_to_gate(a, sid, "screenplay")
    assert a.store.db.worlds.count_documents({"canon_status": DRAFT}) == 1
    assert a.store.db.characters.count_documents({"canon_status": DRAFT}) == 2
    runner.reject(a.story(sid), "world")
    assert a.store.db.worlds.count_documents({}) == 0
    assert a.store.db.characters.count_documents({}) == 0
    runner.run(a.story(sid))
    assert a.store.db.worlds.count_documents({}) == 1


def test_continuity_errors_block_approval(make_app):
    a = make_app(llm=FakeLLM(action="Mira plugs in the electricity."))
    sid = runner.create_story(a.story, seed=4)
    run_to_gate(a, sid, "screenplay")
    report = a.story(sid).read_raw("continuity_report.json")
    assert not report["passed"]
    assert any(f["check"] == "world_forbids" for f in report["findings"])
    with pytest.raises(runner.ApprovalRefused):
        runner.approve(a.story(sid))
    assert runner.approve(a.story(sid), force=True) == "screenplay"


def test_video_failure_falls_back_to_still(make_app):
    a = make_app(comfy=FakeComfy(fail_video=True))
    sid = runner.create_story(a.story, seed=5)
    run_to_end(a, sid)
    report = a.story(sid).read_raw("final_report.json")
    assert report["video_shots"] == 0 and report["still_shots"] == report["shots"]
    assert any("video failed" in p for p in report["problems"])


def test_editing_an_artifact_reruns_later_stages(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=6)
    ctx = run_to_gate(a, sid, "screenplay")
    plan = ctx.read_raw("plan.json")
    plan["title"] = "A Better Title"
    a.store.put_artifact(sid, "plan.json", plan)
    res = runner.run(ctx)
    assert "bible" in res.ran and "scene_list" in res.ran and "plan" not in res.ran
    assert json.dumps(ctx.read_raw("screenplay.json")).count("A Better Title") == 1


def test_dead_character_is_flagged(make_app):
    a = make_app(llm=FakeLLM(events=[{"character_id": "CHAR_0002", "kind": "death", "detail": "Falls"}]))
    first = runner.create_story(a.story, seed=8)
    run_to_end(a, first)
    assert a.store.character("CHAR_0002")["status"] == "dead"
    a.settings.story.new_world_chance = 0.0
    a2 = make_app(llm=FakeLLM(new_chars=("Kito",)))  # Kito is found by name, so the dead canon character is reused
    sid = runner.create_story(a2.story, seed=9)
    run_to_gate(a2, sid, "screenplay")
    report = a2.story(sid).read_raw("continuity_report.json")
    assert any(f["check"] == "character_dead" for f in report["findings"])


def run_to_gate(a, story_id, gate):
    """Run and approve until the story waits at `gate` (left unapproved)."""
    ctx = a.story(story_id)
    for _ in range(8):
        res = runner.run(ctx)
        if res.waiting_gate == gate:
            return ctx
        assert not res.finished, f"finished without reaching {gate}"
        runner.approve(ctx)
    raise AssertionError(f"never reached {gate}")


def test_rerun_skips_finished_stages(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=10)
    first = runner.run(a.story(sid))
    assert first.waiting_gate == "world" and first.ran == ["selection", "world"]
    runner.approve(a.story(sid))
    assert runner.run(a.story(sid)).ran == ["premise", "plan", "cast"]
    runner.approve(a.story(sid))
    third = runner.run(a.story(sid))
    assert third.waiting_gate == "screenplay"
    assert third.ran == ["bible", "scene_list", "screenplay", "continuity", "shot_plan"]
    llm = FakeLLM()
    a.llm = llm
    res = runner.run(a.story(sid))
    assert res.ran == [] and res.waiting_gate == "screenplay"
    assert llm.calls == []


def test_failure_is_recorded_and_resume_reuses_finished_scenes(make_app):
    class FailOnSecondScene(FakeLLM):
        def structured(self, model, messages, **kw):
            if model.__name__ == "Scene" and "scene SCENE_002" in messages[-1]["content"]:
                raise RuntimeError("Ollama crashed")
            return super().structured(model, messages, **kw)

    a = make_app(llm=FailOnSecondScene())
    sid = runner.create_story(a.story, seed=11)
    run_to_gate(a, sid, "cast")
    runner.approve(a.story(sid))
    with pytest.raises(runner.StageFailed):
        runner.run(a.story(sid))
    rows = {r["stage"]: r for r in runner.status(a.story(sid))}
    assert rows["screenplay"]["status"] == "failed"
    assert "Ollama crashed" in rows["screenplay"]["error"]

    llm = FakeLLM()
    a.llm = llm
    res = runner.run(a.story(sid))
    assert res.ran == ["screenplay", "continuity", "shot_plan"]
    assert llm.calls.count("Scene") == 1  # SCENE_001 was reused; only SCENE_002 was extracted again


def test_approval_is_void_when_approved_content_changes(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=12)
    ctx = run_to_gate(a, sid, "screenplay")
    assert runner.approve(ctx) == "screenplay"
    plan = ctx.read_raw("plan.json")
    plan["ending"] = "A different ending."
    a.store.put_artifact(sid, "plan.json", plan)
    assert runner.run(ctx).waiting_gate == "screenplay"


def test_changing_export_settings_reassembles_only(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=13)
    ctx = run_to_gate(a, sid, "episode")
    a.settings.export.crf = 28
    res = runner.run(ctx)
    assert res.ran == ["assemble"] and res.waiting_gate == "episode"


def test_video_disabled_needs_no_video_jobs(make_app):
    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    a.settings.video.enabled = False
    sid = runner.create_story(a.story, seed=14)
    ctx = run_to_gate(a, sid, "episode")
    assert not any(n["class_type"] == "Wan22ImageToVideoLatent" for g in comfy.graphs for n in g.values())
    report = ctx.read_raw("final_report.json")
    assert report["video_shots"] == 0
    assert a.settings.path_of(report["episode"]).exists()


def test_soft_subtitles_are_a_separate_track(make_app):
    a = make_app()
    a.settings.export.subtitles = "soft"
    sid = runner.create_story(a.story, seed=15)
    ctx = run_to_gate(a, sid, "episode")
    episode = a.settings.path_of(ctx.read_raw("final_report.json")["episode"])
    kinds = sorted(s["codec_type"] for s in ffmpeg.probe_streams(a.settings.export, episode))
    assert kinds == ["audio", "subtitle", "video"]
