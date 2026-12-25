"""Review protocol, revisions, identity locks, realism and the incremental media stages."""
import pytest

from mvgen.store import IdentityLocked
from mvgen.story import review, runner

from .conftest import FakeComfy, FakeLLM
from .test_pipeline import run_to_gate


def _prompts(llm, model):
    return [text for name, text in llm.prompts if name == model]


def test_world_note_revises_the_draft_in_place(make_app):
    llm = FakeLLM()
    a = make_app(llm=llm)
    sid = runner.create_story(a.story, seed=21)
    ctx = run_to_gate(a, sid, "world")
    world_id = ctx.read_raw("world.json")["world_id"]
    guide = review.packet(ctx)
    assert guide.gate == "world" and guide.guide.checklist

    res = review.revise(ctx, "Set it in a colder era")
    assert res["redo_from"] == "world"
    assert runner.run(ctx).waiting_gate == "world"
    w = a.store.world(world_id)
    assert w["era"] == "Revised Era" and w["canon_status"] == "draft"
    assert a.store.db.worlds.count_documents({}) == 1  # same world, same ID
    assert "Set it in a colder era" in _prompts(llm, "WorldDesign")[-1]
    assert "Previous version" in _prompts(llm, "WorldDesign")[-1]
    # applied once: a plain re-run does not revise again
    n = len(_prompts(llm, "WorldDesign"))
    runner.run(ctx)
    assert len(_prompts(llm, "WorldDesign")) == n


def test_cast_note_changes_only_that_character(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=22)
    ctx = run_to_gate(a, sid, "cast")
    cast = ctx.cast()
    target, other = cast[1]["character_id"], cast[0]["character_id"]
    before_other = a.store.character(other)
    review.revise(ctx, "Make them twenty years older", target=target)
    assert runner.run(ctx).waiting_gate == "cast"
    assert [m["character_id"] for m in ctx.cast()] == [m["character_id"] for m in cast]  # same IDs
    assert a.store.character(target)["birth_year"] == 370
    assert a.store.character(other)["birth_year"] == before_other["birth_year"]
    assert a.store.db.characters.count_documents({}) == 2


def test_scene_note_reaches_only_that_scene(make_app):
    llm = FakeLLM()
    a = make_app(llm=llm)
    sid = runner.create_story(a.story, seed=23)
    ctx = run_to_gate(a, sid, "screenplay")
    with pytest.raises(review.ReviewError):
        review.revise(ctx, "   ")
    review.revise(ctx, "End on a quiet moment", stage="screenplay", target="SCENE_002")
    llm.prompts.clear()
    assert runner.run(ctx).waiting_gate == "screenplay"
    prose = [t for name, t in llm.prompts if name == "chat"]
    assert len(prose) == 2
    assert "End on a quiet moment" not in prose[0] and "End on a quiet moment" in prose[1]
    assert "Previous version" in prose[1]
    # the second scene starts from the first scene's real ending
    assert "It ended with: Mira holds the package." in prose[1]


def test_story_bible_and_script_are_consistent(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=24)
    ctx = run_to_gate(a, sid, "screenplay")
    bible = ctx.read_text("story_bible.md")
    script = ctx.read_text("script.md")
    for m in ctx.cast():
        assert f"{m['character_id']} = {m['name']}" in bible
    assert "Realistic mode" in bible and "age 22" in bible  # year 412, born 390
    assert "SCENE 1 [SCENE_001] CANAL MARKET - NIGHT" in script
    assert "BEAT: beginning" in script and "ENDS WITH:" in script
    assert 'L1 CHAR_0001 (Mira Vale) [nervous, on screen]: "(whispers) Hello? Is anyone here?"' in script
    board = ctx.read_raw("shot_plan.json")
    assert [s["scene_id"] for s in board["scenes"]] == ["SCENE_001", "SCENE_002"]


def test_approving_designs_locks_faces_and_keyframes_follow_them(make_app):
    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    sid = runner.create_story(a.story, seed=25)
    ctx = run_to_gate(a, sid, "designs")
    cid = ctx.cast()[0]["character_id"]
    assert not a.store.character(cid)["identity"]["locked"]
    with pytest.raises(review.ReviewError):  # a world image note is fine, a stage that has not run is not
        review.revise(ctx, "darker", stage="keyframes", target="SCENE_001_SHOT_01")
    assert runner.approve(ctx) == "designs"
    doc = a.store.character(cid)
    assert doc["identity"]["locked"] and set(doc["identity"]["refs"]) == {"front", "portrait_face"}
    with pytest.raises(IdentityLocked):
        a.store.update_character(cid, {"appearance": "someone else"})
    a.store.update_character(cid, {"status": "injured"})  # other fields stay editable
    with pytest.raises(review.ReviewError, match="locked"):
        review.revise(ctx, "new face", stage="character_design", target=cid)

    comfy.uploads.clear()
    run_to_gate(a, sid, "episode")
    shots = ctx.read_raw("shots.json")["shots"]
    shot = next(s for s in shots if s["character_id"] == cid)
    graph = next(g for g in comfy.graphs if any(
        n["class_type"] == "SaveImage" and shot["shot_id"] in str(n["inputs"].get("filename_prefix")) for n in g.values()))
    positive = next(n["inputs"]["text"] for n in graph.values()
                    if n["class_type"] == "CLIPTextEncode" and "photorealistic" in n["inputs"]["text"])
    assert doc["appearance"] in positive  # the fixed look text is in every picture of them
    assert any(n["class_type"] == "IPAdapter" for n in graph.values())


def test_episode_note_redraws_one_shot_only(make_app):
    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    sid = runner.create_story(a.story, seed=26)
    ctx = run_to_gate(a, sid, "episode")
    shots = ctx.read_raw("shots.json")["shots"]
    target = shots[1]["shot_id"]
    before = len(comfy.graphs)
    review.revise(ctx, "rain on the window", stage="keyframes", target=target)
    assert runner.run(ctx).waiting_gate == "episode"
    new = comfy.graphs[before:]
    images = [g for g in new if any(n["class_type"] == "EmptyLatentImage" for n in g.values())]
    assert len(images) == 1 and "rain on the window" in str(images[0])
    videos = [g for g in new if any(n["class_type"] == "Wan22ImageToVideoLatent" for n in g.values())]
    assert len(videos) == (1 if shots[1]["mode"] == "video" else 0)  # only that shot's clip follows its picture
    audio = [g for g in new if any(n["class_type"] == "SaveAudio" for n in g.values())]
    assert audio == []  # voices and music are untouched


def test_reject_gives_fresh_writing_and_keeps_world_choice_away(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=27)
    ctx = run_to_gate(a, sid, "screenplay")
    gen = a.store.generation(sid, "screenplay")
    runner.reject(ctx, "screenplay")
    assert a.store.generation(sid, "screenplay") == gen + 1
    assert not ctx.has("screenplay.json") and a.store.previous_artifact(sid, "screenplay.json") is None


def test_stylized_mode_skips_photoreal_prompt(make_app):
    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    a.settings.story.mode = "stylized"
    sid = runner.create_story(a.story, seed=28)
    run_to_gate(a, sid, "designs")
    texts = [n["inputs"]["text"] for g in comfy.graphs for n in g.values() if n["class_type"] == "CLIPTextEncode"]
    assert texts and not any("photorealistic cinematic" in t for t in texts)


def test_realistic_mode_flags_magic(make_app):
    a = make_app(llm=FakeLLM(action="Mira casts a spell on the lock."))
    sid = runner.create_story(a.story, seed=29)
    ctx = run_to_gate(a, sid, "world")
    review.edit_world(ctx, ctx.read_raw("world.json")["world_id"], {"magic": "none"})
    assert ctx.world()["magic"] == "none"  # the story's snapshot follows the edit
    ctx = run_to_gate(a, sid, "screenplay")
    report = ctx.read_raw("continuity_report.json")
    assert any(f["check"] == "realism" for f in report["findings"])


def test_edit_validates_against_schema(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=30)
    ctx = run_to_gate(a, sid, "screenplay")
    with pytest.raises(review.ReviewError):
        review.edit_artifact(ctx, "plan.json", '{"title": 3}')
    plan = ctx.read_raw("plan.json")
    plan["climax"] = "Mira chooses to keep the map."
    review.edit_artifact(ctx, "plan.json", plan)
    assert a.store.artifact_versions(sid, "plan.json")  # the old version is kept
    assert "bible" in runner.run(ctx).ran


def _faceid_graphs(comfy):
    return [g for g in comfy.graphs if any(n["class_type"] == "IPAdapterFaceID" for n in g.values())]


def test_faceid_matches_faces_to_the_face_portrait(make_app):
    from mvgen.story.media import file_sha

    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    sid = runner.create_story(a.story, seed=31)
    ctx = run_to_gate(a, sid, "designs")
    cid = ctx.cast()[0]["character_id"]
    face = a.settings.path_of(a.store.character(cid)["images"]["portrait_face"])
    face_upload = f"mvgen_{file_sha(face)}.png"
    # the anchors (front, face portrait) come before FaceID; every later view uses it
    design = _faceid_graphs(comfy)
    assert len(design) == 2 * 7  # side, full-body portrait, 5 outfits, per character
    runner.approve(ctx)
    before = len(comfy.graphs)
    run_to_gate(a, sid, "episode")
    shots = [s for s in ctx.read_raw("shots.json")["shots"] if s["character_id"] == cid]
    keyframes = _faceid_graphs(type("C", (), {"graphs": comfy.graphs[before:]}))
    assert len(keyframes) >= len(shots) > 0
    g = keyframes[0]
    nodes = {n["_meta"]["title"]: n for n in g.values()}
    assert nodes["Face Image"]["inputs"]["image"] == face_upload
    assert nodes["Face Adapter"]["inputs"]["weight"] == a.settings.image.faceid_weight
    assert nodes["FaceID Loader"]["inputs"]["preset"] == "FACEID PLUS V2"
    # the sampler runs on the FaceID-adapted model
    face_id = next(k for k, n in g.items() if n["_meta"]["title"] == "Face Adapter")
    assert nodes["Sampler"]["inputs"]["model"] == [face_id, 0]


def test_faceid_can_be_turned_off(make_app):
    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    a.settings.image.use_faceid = False
    sid = runner.create_story(a.story, seed=32)
    run_to_gate(a, sid, "episode")
    assert _faceid_graphs(comfy) == []
    assert any(n["class_type"] == "IPAdapter" for g in comfy.graphs for n in g.values())


def test_faceid_is_not_used_for_publishable_output(make_app):
    comfy = FakeComfy()
    a = make_app(comfy=comfy)
    a.settings.publishable = True  # FaceID's models are non-commercial
    sid = runner.create_story(a.story, seed=33)
    run_to_gate(a, sid, "designs")
    assert _faceid_graphs(comfy) == []
