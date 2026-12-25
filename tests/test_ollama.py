import json

import pytest
from pydantic import BaseModel

from mvgen.config import LLMConfig
from mvgen.llm.ollama import OllamaClient, PromptTooLong, StructuredOutputError


class Thing(BaseModel):
    name: str
    count: int


class FakeResponse:
    def __init__(self, content: str):
        self.status_code = 200
        self.text = ""
        self._lines = [
            json.dumps({"message": {"content": content[: len(content) // 2]}, "done": False}).encode(),
            json.dumps({"message": {"content": content[len(content) // 2 :]}, "done": True}).encode(),
        ]

    def iter_lines(self):
        return iter(self._lines)

    def json(self):
        return {"message": {"content": "".join(json.loads(l)["message"]["content"] for l in self._lines)}}


class FakeSession:
    def __init__(self, replies):
        self.replies = list(replies)
        self.payloads = []

    def post(self, url, json=None, **kw):
        self.payloads.append(json)
        return FakeResponse(self.replies.pop(0))


def test_structured_sends_schema_and_no_thinking():
    s = FakeSession(['{"name": "a", "count": 2}'])
    out = OllamaClient(LLMConfig(), session=s).structured(Thing, [{"role": "user", "content": "go"}])
    assert out == Thing(name="a", count=2)
    p = s.payloads[0]
    assert p["format"]["properties"]["count"]["type"] == "integer"
    assert p["think"] is False
    assert p["options"]["temperature"] == LLMConfig().structured_temperature


def test_structured_retries_with_error_then_succeeds():
    s = FakeSession(['{"name": "a", "count": "lots"}', '{"name": "a", "count": 3}'])
    out = OllamaClient(LLMConfig(), session=s).structured(Thing, [{"role": "user", "content": "go"}])
    assert out.count == 3
    retry_msgs = s.payloads[1]["messages"]
    assert retry_msgs[-1]["role"] == "user" and "count" in retry_msgs[-1]["content"]


def test_custom_validator_drives_retry_and_gives_up():
    s = FakeSession(['{"name": "a", "count": 9}'] * 2)
    client = OllamaClient(LLMConfig(structured_retries=1), session=s)
    with pytest.raises(StructuredOutputError):
        client.structured(Thing, [{"role": "user", "content": "go"}], validate=lambda t: ["too many"] if t.count > 5 else [])
    assert len(s.payloads) == 2


def test_think_blocks_are_stripped():
    s = FakeSession(['<think>hmm</think>{"name": "a", "count": 1}'])
    out = OllamaClient(LLMConfig(), session=s).structured(Thing, [{"role": "user", "content": "go"}])
    assert out.name == "a"


def test_prompt_too_long_is_refused_not_truncated():
    client = OllamaClient(LLMConfig(num_ctx=1000, num_predict=500), session=FakeSession([]))
    with pytest.raises(PromptTooLong):
        client.chat([{"role": "user", "content": "x" * 5000}])


class MemoryCache:
    def __init__(self):
        self.data = {}

    def cache_get(self, key):
        return self.data.get(key)

    def cache_put(self, key, reply):
        self.data[key] = reply


def test_identical_prompts_are_answered_from_the_cache():
    session = FakeSession(['{"name": "a", "count": 1}', "prose", '{"name": "b", "count": 2}'])
    c = OllamaClient(LLMConfig(), session=session, cache=MemoryCache())
    msgs = [{"role": "user", "content": "make a thing"}]
    assert c.structured(Thing, msgs).name == "a"
    assert c.structured(Thing, msgs).name == "a"
    assert c.chat([{"role": "user", "content": "write"}]) == "prose"
    assert c.chat([{"role": "user", "content": "write"}]) == "prose"
    assert len(session.payloads) == 2 and c.cache_hits == 2
    assert session.payloads[0]["keep_alive"] == "30m"
    c.cache_salt = "plan:1"  # a rejected stage gets fresh writing
    assert c.structured(Thing, msgs).name == "b"


def test_cache_can_be_turned_off():
    session = FakeSession(["one", "two"])
    c = OllamaClient(LLMConfig(cache=False), session=session, cache=MemoryCache())
    assert c.chat([{"role": "user", "content": "x"}]) == "one"
    assert c.chat([{"role": "user", "content": "x"}]) == "two"
