"""The text AI: Ollama (local, free) or Claude (API). Both answer `structured(messages, Model)`.

Messages are [{"role": "system"|"user"|"assistant", "content": str}, ...] as PromptLibrary renders them.
"""
from __future__ import annotations

import copy
import json
import logging
import re
from typing import Any, Protocol, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from .config import Settings

log = logging.getLogger("pstudio.llm")
T = TypeVar("T", bound=BaseModel)
Message = dict[str, str]
_THINK = re.compile(r"<think>.*?</think>", re.S)


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    name: str

    def structured(self, messages: list[Message], model: type[T]) -> T: ...

    def check(self) -> str: ...


def _problems(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:10]]


def _parse(raw: str, model: type[T]) -> T:
    raw = _THINK.sub("", raw).strip()
    if raw.startswith("```"):
        raw = raw.strip("`").removeprefix("json").strip()
    return model.model_validate_json(raw)


# ------------------------------------------------------------------- Ollama
class OllamaLLM:
    def __init__(self, s: Settings, session: requests.Session | None = None):
        self.cfg = s.ollama
        self.http = session or requests.Session()
        self.name = f"Ollama · {self.cfg.model}"

    @property
    def url(self) -> str:
        return self.cfg.base_url.rstrip("/")

    def check(self) -> str:
        try:
            r = self.http.get(f"{self.url}/api/tags", timeout=5)
            r.raise_for_status()
        except requests.RequestException as exc:
            raise LLMError(f"Ollama is not reachable at {self.url}: {exc}. Start it with `ollama serve`.") from exc
        names = [m.get("name", "") for m in r.json().get("models", [])]
        if self.cfg.model not in names:
            raise LLMError(f"model {self.cfg.model} is not pulled. Run: ollama pull {self.cfg.model}")
        return f"Ollama OK, model {self.cfg.model}"

    def _chat(self, messages: list[Message], schema: dict) -> str:
        """Streams the reply: the timeout is the longest wait between tokens, so a slow model
        (on the CPU when the GPU is busy) never times out as long as it keeps writing."""
        payload: dict[str, Any] = {
            "model": self.cfg.model, "messages": messages, "stream": True, "format": schema,
            "options": {"num_ctx": self.cfg.num_ctx, "num_predict": self.cfg.num_predict,
                        "temperature": self.cfg.temperature},
        }
        if self.cfg.send_think_flag:
            payload["think"] = False
        if self.cfg.keep_alive:
            payload["keep_alive"] = self.cfg.keep_alive
        parts: list[str] = []
        try:
            with self.http.post(f"{self.url}/api/chat", json=payload, stream=True,
                                timeout=(10, self.cfg.timeout)) as r:
                if r.status_code >= 400:
                    raise LLMError(f"Ollama returned {r.status_code}: {r.text[:400]}")
                for line in r.iter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise LLMError(f"Ollama error: {chunk['error']}")
                    parts.append(chunk.get("message", {}).get("content", ""))
                    if chunk.get("done"):
                        n, ns = chunk.get("eval_count", 0), chunk.get("eval_duration", 0)
                        log.info("Ollama wrote %s tokens at %.1f tok/s", n, n / (ns / 1e9) if ns else 0)
                        if chunk.get("done_reason") == "length":
                            log.warning("reply hit num_predict (%s) and was cut off", self.cfg.num_predict)
                        break
        except requests.RequestException as exc:
            raise LLMError(f"request to Ollama failed: {exc}") from exc
        return "".join(parts)

    def structured(self, messages: list[Message], model: type[T]) -> T:
        schema = model.model_json_schema()
        convo = list(messages)
        # Ollama's docs recommend also putting the schema in the prompt.
        convo[-1] = {**convo[-1], "content": convo[-1]["content"]
                     + "\n\nReply with JSON only, matching this schema:\n" + json.dumps(schema)}
        raw = ""
        for attempt in (1, 2):
            raw = self._chat(convo, schema)
            try:
                return _parse(raw, model)
            except ValidationError as exc:
                problems = _problems(exc)
                log.info("Ollama attempt %s gave invalid %s: %s", attempt, model.__name__, problems)
                convo = convo + [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": "That reply has problems:\n- " + "\n- ".join(problems)
                     + "\nReturn the corrected JSON only."},
                ]
        raise LLMError(f"Ollama gave no valid {model.__name__} after 2 tries. Last reply: {raw[:300]}")


# ------------------------------------------------------------------- Claude
def strict_schema(model: type[BaseModel]) -> dict:
    """Pydantic's JSON schema made to fit structured outputs: every object closed and every
    property required; `default` keywords removed."""
    schema = copy.deepcopy(model.model_json_schema())

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("default", None)
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return schema


class ClaudeLLM:
    FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(self, s: Settings, client: Any = None):
        self.cfg = s.claude
        if client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise LLMError('the Claude option needs the anthropic package: pip install -e ".[claude]"') from exc
            client = anthropic.Anthropic()  # ANTHROPIC_API_KEY, or an `ant auth login` profile
        self.client = client
        self.name = f"Claude · {self.cfg.model}"

    def check(self) -> str:
        self.structured([{"role": "user", "content": "Say OK."}], _Ping)
        return f"Claude OK, model {self.cfg.model}"

    def _create(self, system: str, convo: list[Message], schema: dict) -> str:
        import anthropic

        kwargs: dict[str, Any] = dict(
            model=self.cfg.model,
            max_tokens=self.cfg.max_tokens,
            messages=convo,
            output_config={"effort": self.cfg.effort, "format": {"type": "json_schema", "schema": schema}},
            # On a safety decline, the API re-runs the request on a fallback model it picks.
            betas=[self.FALLBACK_BETA],
            fallbacks="default",
        )
        if system:
            kwargs["system"] = system
        try:
            resp = self.client.beta.messages.create(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise LLMError("Claude: no valid credentials. Run `ant auth login` or set ANTHROPIC_API_KEY.") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Claude: rate limited, try again in a minute.") from exc
        except anthropic.BadRequestError as exc:
            raise LLMError(f"Claude rejected the request: {exc.message}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Claude API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Claude: network error, check the internet connection.") from exc
        if resp.stop_reason == "refusal":
            raise LLMError("Claude declined this request. Rephrase the brief and try again.")
        if resp.stop_reason == "max_tokens":
            raise LLMError("Claude's reply was cut off: raise claude.max_tokens in config.yaml.")
        return next((b.text for b in resp.content if b.type == "text"), "")

    def structured(self, messages: list[Message], model: type[T]) -> T:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        convo = [m for m in messages if m["role"] != "system"]
        schema = strict_schema(model)
        raw = ""
        for _attempt in (1, 2):
            raw = self._create(system, convo, schema)
            try:
                return _parse(raw, model)
            except ValidationError as exc:
                convo = convo + [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": "That reply has problems:\n- " + "\n- ".join(_problems(exc))
                     + "\nReturn the corrected JSON only."},
                ]
        raise LLMError(f"Claude gave no valid {model.__name__}. Last reply: {raw[:300]}")


class _Ping(BaseModel):
    reply: str


def make_llm(s: Settings) -> LLM:
    return ClaudeLLM(s) if s.provider == "claude" else OllamaLLM(s)
