import json

import pytest

from mvgen.story import runner
from mvgen.story.models import ContinuityReport, Plan
from mvgen.story.selection import select

from conftest import FakeLLM


def _new(app, seed=1):
    return runner.create_story(app.story, seed=seed)


def test_full_phase1_run_stops_at_gate(make_app):
    app = make_app()
    sid = _new(app)
    res = runner.run(app.story(sid))
    assert res.ran == ["selection", "premise", "plan", "scene_list", "screenplay", "continuity"]
    assert res.waiting_gate == "screenplay"
    d = app.settings.story_dir(sid)
    for f in ("selection.json", "premise.md", "plan.json", "scene_list.json", "screenplay.json",
              "continuity_report.json", "scenes/SCENE_001.md", "scenes/SCENE_002.json"):
        assert (d / f).exists(), f
    plan = Plan.model_validate_json((d / "plan.json").read_text(encoding="utf-8"))
    assert [c.character_id for c in plan.characters] == ["CHAR_0001", "NEW_01"]


def test_rerun_skips_everything(make_app):
    app = make_app()
    sid = _new(app)
    runner.run(app.story(sid))
    llm = FakeLLM()
    app.llm = llm
    res = runner.run(app.story(sid))
    assert res.ran == []
    assert llm.calls == []


def test_editing_plan_reruns_downstream_only(make_app):
    app = make_app()
    sid = _new(app)
    runner.run(app.story(sid))
    path = app.settings.story_dir(sid) / "plan.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["climax"] = "Mira burns the package."
    path.write_text(json.dumps(data), encoding="utf-8")
    res = runner.run(app.story(sid))
    assert res.ran == ["scene_list", "screenplay", "continuity"]


def test_failure_is_recorded_and_resume_reuses_finished_scenes(make_app):
    class FailOnSecondScene(FakeLLM):
        def structured(self, model, messages, **kw):
            if model.__name__ == "Scene" and "scene SCENE_002" in messages[-1]["content"]:
                raise RuntimeError("Ollama crashed")
            return super().structured(model, messages, **kw)

    app = make_app(FailOnSecondScene())
    sid = _new(app)
    with pytest.raises(runner.StageFailed):
        runner.run(app.story(sid))
    rows = {r["stage"]: r for r in runner.status(app.story(sid))}
    assert rows["screenplay"]["status"] == "failed"
    assert "Ollama crashed" in rows["screenplay"]["error"]

    llm = FakeLLM()
    app.llm = llm
    res = runner.run(app.story(sid))
    assert res.ran == ["screenplay", "continuity"]
    # SCENE_001 was reused: only SCENE_002 was extracted again
    assert llm.calls.count("Scene") == 1


def test_approve_then_continue_to_designs_gate(make_app):
    app = make_app()
    sid = _new(app)
    runner.run(app.story(sid))
    assert runner.approve(app.story(sid)) == "screenplay"
    res = runner.run(app.story(sid))
    assert res.ran == ["cast", "timings", "shots", "references"]
    assert res.waiting_gate == "designs"


def test_approval_voided_when_screenplay_changes(make_app):
    app = make_app()
    sid = _new(app)
    runner.run(app.story(sid))
    runner.approve(app.story(sid))
    path = app.settings.story_dir(sid) / "plan.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["ending"] = "Different ending."
    path.write_text(json.dumps(data), encoding="utf-8")
    res = runner.run(app.story(sid))
    assert res.waiting_gate == "screenplay"


def test_approve_refused_on_continuity_errors(make_app):
    app = make_app(FakeLLM(action="Mira uses magic to light the street."))
    # Pick a seed that lands in Lumen City, where magic is forbidden.
    seed = next(s for s in range(100) if select(app.settings, app.conn, seed=s).world_id == "WORLD_001")
    sid = _new(app, seed=seed)
    ctx = app.story(sid)
    runner.run(ctx)
    report = ContinuityReport.model_validate_json((ctx.dir / "continuity_report.json").read_text(encoding="utf-8"))
    assert not report.passed
    assert any("magic" in f.message for f in report.findings if f.level == "error")
    with pytest.raises(runner.ApprovalRefused):
        runner.approve(ctx)
    assert runner.approve(ctx, force=True) == "screenplay"


def test_reject_clears_downstream(make_app):
    app = make_app()
    sid = _new(app)
    ctx = app.story(sid)
    runner.run(ctx)
    cleared = runner.reject(ctx, "scene_list")
    assert cleared[:3] == ["scene_list", "screenplay", "continuity"]
    assert cleared[-1] == "assemble"
    assert not (ctx.dir / "screenplay.json").exists()
    assert (ctx.dir / "plan.json").exists()
    res = runner.run(ctx)
    assert res.ran == ["scene_list", "screenplay", "continuity"]


def test_story_ids_increment(make_app):
    app = make_app()
    assert _new(app) == "STORY_0001"
    assert _new(app) == "STORY_0002"
