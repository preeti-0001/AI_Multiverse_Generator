from typer.testing import CliRunner

from mvgen import app as app_mod
from mvgen import cli

from .conftest import FakeComfy, FakeEmbedder, FakeLLM, ready_world, story_at_episodes


def test_cli_init_doctor_render_and_export(project, monkeypatch):
    real_build = app_mod.build
    holder = {}

    def fake_build(root=None, **kw):
        if "a" not in holder:
            a = real_build(project, llm=FakeLLM(), comfy=FakeComfy())
            a.embedder = FakeEmbedder(a.settings, a.store)
            a.settings.export.width, a.settings.export.height, a.settings.export.preset = 320, 180, "ultrafast"
            holder["a"] = a
        return holder["a"]

    monkeypatch.setattr(cli, "build", fake_build)
    r = CliRunner()

    def ok(*args):
        res = r.invoke(cli.app, list(args))
        assert res.exit_code == 0, res.output
        return res.output

    assert "Project ready" in ok("init")
    out = ok("doctor")
    assert "MongoDB:" in out and "ComfyUI: reachable" in out and "Vector memory: nomic-embed-text ready" in out
    assert "install ComfyUI-QwenTTS" in out  # missing node pack is named

    a = holder["a"]
    from mvgen.studio import episodes
    sid = story_at_episodes(a, ready_world(a))
    eid = a.store.episodes(sid)[0]["episode_id"]
    episodes.write_script(a, eid)
    episodes.approve_script(a, eid)
    assert "Waiting for review of 'images'" in ok("episode", "run", eid)
    assert "keyframes" in ok("episode", "status", eid)
    assert "Approved images" in ok("episode", "approve", eid)
    assert "wrote" in ok("export") and (project / "data" / "exports" / "worlds.json").exists()
    assert "embedded" in ok("reindex")
