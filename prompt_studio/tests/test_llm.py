from __future__ import annotations

import json

from pstudio.llm import OllamaLLM
from pstudio.models import NamedText


class _Resp:
    status_code = 200

    def __init__(self, lines):
        self.lines = lines

    def iter_lines(self):
        return iter(self.lines)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Session:
    def __init__(self, replies):
        self.replies, self.payloads = list(replies), []

    def post(self, url, json=None, **kw):
        self.payloads.append(json)
        text = self.replies.pop(0)
        half = len(text) // 2
        return _Resp([_chunk(text[:half]), b"", _chunk(text[half:], done=True)])


def _chunk(text, done=False):
    return json.dumps({"message": {"content": text}, "done": done, "eval_count": 10, "eval_duration": 10**9}).encode()


def test_ollama_streams_and_retries_on_bad_json(settings):
    sess = _Session(['{"name": "A"}', '{"name": "A", "description": "d"}'])
    out = OllamaLLM(settings, session=sess).structured([{"role": "user", "content": "hi"}], NamedText)
    assert out == NamedText(name="A", description="d")
    first = sess.payloads[0]
    assert first["stream"] is True and first["think"] is False and first["format"]["title"] == "NamedText"
    assert "That reply has problems" in sess.payloads[1]["messages"][-1]["content"]
