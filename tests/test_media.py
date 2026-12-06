"""Story to episode with fake ComfyUI and real FFmpeg."""
import shutil

import pytest

from mvgen.media import ffmpeg
from mvgen.story import runner
from mvgen.story.models import ClipManifest, FinalReport, ShotPlan

from conftest import FakeComfy

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")


def _to_episode(app):
    sid = runner.create_story(app.story, seed=7)
    ctx = app.story(sid)
    assert runner.run(ctx).waiting_gate == "screenplay"
    runner.approve(ctx)
    assert runner.run(ctx).waiting_gate == "designs"
    runner.approve(ctx)
    res = runner.run(ctx)
    assert res.ran == ["keyframes", "clips", "assemble"]
    assert res.waiting_gate == "episode"
    return ctx


def test_story_to_episode(make_app):
    comfy = FakeComfy()
    app = make_app(comfy=comfy)
    ctx = _to_episode(app)
    plan = ShotPlan.model_validate_json((ctx.dir / "shots.json").read_text(encoding="utf-8"))
    assert len(plan.shots) == 4  # 2 scenes x 2 shots
    assert all((ctx.dir / "assets" / "keyframes" / f"{s.shot_id}.png").exists() for s in plan.shots)

    report = FinalReport.model_validate_json((ctx.dir / "final_report.json").read_text(encoding="utf-8"))
    assert report.problems == []
    assert abs(report.actual_seconds - plan.total_seconds) < 0.5
    assert report.video_shots == 4  # 3 s shots fit a ~2 s clip slowed down at most 2x
    streams = ffmpeg.probe_streams(app.settings.export, ctx.dir / "final" / "episode.mp4")
    kinds = sorted(s["codec_type"] for s in streams)
    assert kinds == ["audio", "subtitle", "video"]
    video = next(s for s in streams if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1280, 720)
    assert "Hello?" in (ctx.dir / "final" / "subtitles.srt").read_text(encoding="utf-8")

    # Shots with a character used IP-Adapter with that character's uploaded reference
    ip_jobs = [j for j in comfy.jobs if "IPAdapter" in j]
    assert len(ip_jobs) == 2
    assert runner.approve(ctx) == "episode"
    assert runner.run(ctx).finished


def test_video_failure_falls_back_to_stills(make_app):
    app = make_app(comfy=FakeComfy(fail_video=True))
    ctx = _to_episode(app)
    clips = ClipManifest.model_validate_json((ctx.dir / "clips.json").read_text(encoding="utf-8"))
    assert all(c.mode == "still" and "OutOfMemory" in c.note for c in clips.clips)
    report = FinalReport.model_validate_json((ctx.dir / "final_report.json").read_text(encoding="utf-8"))
    assert report.still_shots == 4
    assert any("stills were used" in p for p in report.problems)
    assert (ctx.dir / "final" / "episode.mp4").exists()


def test_video_disabled_needs_no_video_jobs(make_app, project):
    settings_path = project / "config" / "settings.yaml"
    settings_path.write_text(
        settings_path.read_text(encoding="utf-8").replace("  enabled: true ", "  enabled: false "), encoding="utf-8"
    )
    comfy = FakeComfy()
    app = make_app(comfy=comfy)
    ctx = _to_episode(app)
    assert not any("Wan22ImageToVideoLatent" in j for j in comfy.jobs)
    assert (ctx.dir / "final" / "episode.mp4").exists()


def test_changing_export_settings_reassembles_only(make_app, project):
    app = make_app()
    ctx = _to_episode(app)
    app.settings.export.crf = 28
    res = runner.run(ctx)
    assert res.ran == ["assemble"]


def test_burned_subtitles(make_app):
    app = make_app()
    app.settings.export.subtitles = "burn"
    ctx = _to_episode(app)
    kinds = sorted(s["codec_type"] for s in ffmpeg.probe_streams(app.settings.export, ctx.dir / "final" / "episode.mp4"))
    assert kinds == ["audio", "video"]
