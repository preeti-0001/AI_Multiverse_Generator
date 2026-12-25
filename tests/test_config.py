from mvgen.config import load_settings


def test_env_overrides_yaml(project, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3:8b")
    monkeypatch.setenv("OLLAMA_CONTEXT", "32768")
    s = load_settings(project)
    assert s.llm.model == "qwen3:8b"
    assert s.llm.num_ctx == 32768


def test_paths_resolve_under_root(project):
    s = load_settings(project)
    assert s.path("library") == project / "assets_library"
    assert s.story_dir("STORY_0001") == project / "stories" / "STORY_0001"
    assert s.mongo.uri.startswith("mongomock://")  # MONGODB_URI from the environment wins
    assert s.mongo.database == "multiverse"


def test_dotenv_file_is_read(project, monkeypatch):
    (project / ".env").write_text("COMFYUI_BASE_URL=http://127.0.0.1:9999\n", encoding="utf-8")
    monkeypatch.delenv("COMFYUI_BASE_URL", raising=False)
    s = load_settings(project)
    assert s.comfyui.base_url == "http://127.0.0.1:9999"


def test_profiles_override_settings(project):
    from mvgen.config import load_settings

    base = load_settings(project)
    assert base.video.enabled and base.approvals.images and base.episode.default_minutes == 3
    assert base.video.run_steps == base.video.steps and not base.video.fast
    draft = load_settings(project, profile="draft")
    assert draft.profile == "draft" and not draft.video.enabled and draft.image.steps == 16
    assert draft.image.checkpoint == base.image.checkpoint  # untouched values stay
    import pytest
    with pytest.raises(ValueError, match="unknown profile"):
        load_settings(project, profile="nope")
