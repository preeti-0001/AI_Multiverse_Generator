import json

import pytest
import requests
from pydantic import BaseModel

from mvgen import npu
from mvgen.config import LLMConfig, NPUConfig, load_settings
from mvgen.gpu import GpuGuard
from mvgen.llm.lemonade import LemonadeClient, is_npu_model
from mvgen.llm.ollama import OllamaClient
from mvgen.npu import NpuDevice, choose_llm, match_npu

XDNA2 = NpuDevice("xdna2", "AMD XDNA 2 NPU")
XDNA1 = NpuDevice("xdna1", "AMD XDNA NPU")


class Thing(BaseModel):
    name: str
    count: int


class Resp:
    def __init__(self, status=200, data=None, lines=None):
        self.status_code, self._data, self._lines, self.text = status, data, lines or [], ""

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_lines(self):
        return iter(self._lines)


def sse(*pieces, finish="stop"):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}".encode() for p in pieces]
    lines.append(f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': finish}]})}".encode())
    lines.append(b"data: [DONE]")
    return Resp(lines=lines)


class Session:
    """models: url -> list of model entries (missing url = server down). replies: chat replies in order."""

    def __init__(self, models=None, replies=()):
        self.models = models or {}
        self.replies = list(replies)
        self.gets, self.posts = [], []

    def get(self, url, **kw):
        self.gets.append(url)
        base = url.rsplit("/models", 1)[0]
        if base not in self.models:
            raise requests.ConnectionError("refused")
        return Resp(data={"object": "list", "data": self.models[base]})

    def post(self, url, json=None, **kw):
        self.posts.append((url, json))
        return self.replies.pop(0) if self.replies else Resp()


CUR = "http://localhost:13305/v1"
OLD = "http://localhost:8000/api/v1"


@pytest.fixture
def settings(project, monkeypatch):
    monkeypatch.delenv("MVGEN_NPU", raising=False)  # conftest turns the NPU off for other tests
    return load_settings(project)


def test_match_npu_by_pci_id():
    assert match_npu([("1022", "1502")]).generation == "xdna1"
    assert match_npu([("1022", "17f0")]).lemonade_supported
    assert match_npu([("10de", "28a0"), ("1022", "15b9")]) is None


def test_is_npu_model_by_recipe_or_name():
    assert is_npu_model({"id": "qwen3:4b", "recipe": "flm"})
    assert is_npu_model({"id": "Qwen3-4B-RyzenAI", "recipe": "ryzenai-llm"})
    assert not is_npu_model({"id": "Qwen3-4B-Hybrid", "recipe": "llamacpp"})  # recipe wins over the name
    assert is_npu_model({"id": "Llama-3.2-3B-Instruct-Hybrid"})
    assert not is_npu_model({"id": "Qwen3-0.6B-GGUF"})


def test_no_npu_uses_ollama_without_probing(settings, monkeypatch):
    monkeypatch.setattr(npu, "detect_npu", lambda: None)
    s = Session()
    client, note = choose_llm(settings, session=s)
    assert type(client) is OllamaClient and "no NPU" in note and s.gets == []


def test_xdna1_is_reported_but_not_used(settings, monkeypatch):
    monkeypatch.setattr(npu, "detect_npu", lambda: XDNA1)
    s = Session(models={CUR: [{"id": "m", "recipe": "flm"}]})
    client, note = choose_llm(settings, session=s)
    assert type(client) is OllamaClient and "XDNA 2" in note and s.gets == []


def test_supported_npu_with_lemonade_uses_npu_model(settings, monkeypatch):
    monkeypatch.setattr(npu, "detect_npu", lambda: XDNA2)
    s = Session(models={CUR: [{"id": "Qwen3-0.6B-GGUF", "recipe": "llamacpp"}, {"id": "qwen3:4b", "recipe": "flm"}]})
    client, note = choose_llm(settings, session=s)
    assert isinstance(client, LemonadeClient) and client.model == "qwen3:4b" and note.startswith("NPU")
    assert client.uses_gpu is False


def test_falls_back_to_older_url_then_to_ollama(settings, monkeypatch):
    monkeypatch.setattr(npu, "detect_npu", lambda: XDNA2)
    client, _ = choose_llm(settings, session=Session(models={OLD: [{"id": "Phi-3-Mini-Hybrid", "recipe": "oga-hybrid"}]}))
    assert isinstance(client, LemonadeClient) and client.base_url == OLD
    client, note = choose_llm(settings, session=Session())  # Lemonade not running
    assert type(client) is OllamaClient and "not running" in note
    client, note = choose_llm(settings, session=Session(models={CUR: [{"id": "x-GGUF", "recipe": "llamacpp"}]}))
    assert type(client) is OllamaClient and "no NPU models" in note


def test_configured_model_must_exist(settings, monkeypatch):
    monkeypatch.setattr(npu, "detect_npu", lambda: XDNA2)
    settings.npu.model = "wanted"
    client, note = choose_llm(settings, session=Session(models={CUR: [{"id": "other", "recipe": "flm"}]}))
    assert type(client) is OllamaClient and "wanted" in note


def test_enabled_false_and_true(settings, monkeypatch):
    monkeypatch.setattr(npu, "detect_npu", lambda: XDNA2)
    settings.npu.enabled = False
    s = Session(models={CUR: [{"id": "m", "recipe": "flm"}]})
    assert type(choose_llm(settings, session=s)[0]) is OllamaClient and s.gets == []
    settings.npu.enabled = True
    monkeypatch.setattr(npu, "detect_npu", lambda: None)  # true skips the hardware check
    assert isinstance(choose_llm(settings, session=s)[0], LemonadeClient)


def test_env_switch(project, monkeypatch):
    monkeypatch.setenv("MVGEN_NPU", "false")
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://box:9000/v1")
    s = load_settings(project)
    assert s.npu.enabled is False and s.npu.server_urls == ["http://box:9000/v1"]
    monkeypatch.setenv("MVGEN_NPU", "auto")
    assert load_settings(project).npu.enabled == "auto"


def lemonade(replies, **npu_kw):
    s = Session(replies=replies)
    return LemonadeClient(LLMConfig(), NPUConfig(**npu_kw), CUR, "qwen3:4b", session=s), s


def test_lemonade_streams_chat():
    c, s = lemonade([sse("Once upon ", "a time.")])
    assert c.chat([{"role": "user", "content": "go"}]) == "Once upon a time."
    url, payload = s.posts[0]
    assert url == f"{CUR}/chat/completions" and payload["model"] == "qwen3:4b"
    assert payload["max_tokens"] == LLMConfig().num_predict and "response_format" not in payload


def test_lemonade_structured_json_mode_fences_and_retry():
    c, s = lemonade([sse('```json\n{"name": "a", "count": "x"}\n```'), sse('{"name": "a", "count": 3}')])
    out = c.structured(Thing, [{"role": "user", "content": "go"}])
    assert out == Thing(name="a", count=3)
    assert s.posts[0][1]["response_format"] == {"type": "json_object"}
    assert "schema" in s.posts[0][1]["messages"][-1]["content"]
    c, s = lemonade([sse('{"name": "b", "count": 1}')], json_mode=False)
    assert c.structured(Thing, [{"role": "user", "content": "go"}]).name == "b"
    assert "response_format" not in s.posts[0][1]


def test_guard_never_swaps_when_llm_is_on_the_npu(settings):
    c, s = lemonade([])
    guard = GpuGuard(settings, c, session=s)
    guard.for_comfyui()
    guard.for_llm()
    guard.for_comfyui()
    assert s.posts == []  # no Ollama unload, no ComfyUI /free
