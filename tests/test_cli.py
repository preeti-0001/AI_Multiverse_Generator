from typer.testing import CliRunner

from mvgen import app as app_mod
from mvgen import cli

from .conftest import FakeComfy, FakeLLM


def test_cli_story_flow(project, monkeypatch):
    real_build = app_mod.build

    def fake_build(root=None, **kw):
        a = real_build(project, llm=FakeLLM(), comfy=FakeComfy())
        a.settings.export.width, a.settings.export.height, a.settings.export.preset = 320, 180, "ultrafast"
        return a

    monkeypatch.setattr(cli, "build", fake_build)
    r = CliRunner()

    def ok(*args):
        res = r.invoke(cli.app, list(args))
        assert res.exit_code == 0, res.output
        return res.output

    assert "Seeded" in ok("init")
    out = ok("doctor")
    assert "MongoDB:" in out and "ComfyUI: reachable" in out
    assert "install ComfyUI-QwenTTS" in out  # missing node pack is named
    assert "ace_step_1.5_turbo_aio.safetensors' not found" in out  # missing model file is named
    out = ok("story", "new", "--seed", "11")
    assert "Created STORY_0001" in out and "Waiting for approval of 'world'" in out and "(new)" in out
    assert "=== Review world" in out and "[ ]" in out  # the checklist is shown
    ok("story", "approve", "STORY_0001")
    out = ok("story", "run", "STORY_0001")
    assert "Waiting for approval of 'cast'" in out and "appearance:" in out
    out = ok("story", "revise", "STORY_0001", "--note", "Make Kito older", "--target", "CHAR_0002")
    assert "Saved NOTE_00001 for 'cast'" in out
    assert "Make Kito older" in ok("story", "notes", "STORY_0001")
    out = ok("story", "run", "STORY_0001")
    assert "Ran: cast" in out and "Waiting for approval of 'cast'" in out
    # interactive review: approve with a comment
    res = r.invoke(cli.app, ["story", "review", "STORY_0001"], input="a\nlooks right\n")
    assert res.exit_code == 0 and "Approved 'cast'" in res.output, res.output
    out = ok("story", "run", "STORY_0001")
    assert "Waiting for approval of 'screenplay'" in out and "TITLE:" in out
    ok("story", "approve", "STORY_0001")
    out = ok("story", "run", "STORY_0001")
    assert "Waiting for approval of 'designs'" in out and "assets_library" in out
    ok("story", "approve", "STORY_0001")
    out = ok("story", "run", "STORY_0001")
    assert "Episode" in out and "lines" in out
    ok("story", "approve", "STORY_0001")
    assert "Published" in ok("story", "run", "STORY_0001")
    assert "canon" in ok("kb", "worlds")
    assert "CHAR_0001" in ok("kb", "characters")
    assert '"visual_style"' in ok("kb", "show", "WORLD_0001")
    assert "published" in ok("story", "list")
    out = ok("story", "export", "STORY_0001")
    assert "plan.json" in out and "premise.md" in out
    assert (project / "data" / "exports" / "STORY_0001" / "screenplay.json").exists()
    ok("kb", "export")
    assert (project / "data" / "exports" / "kb" / "worlds.json").exists()
