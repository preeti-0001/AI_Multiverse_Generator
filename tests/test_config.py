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
