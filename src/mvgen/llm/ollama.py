"""Ollama client: streamed free text, and schema-constrained structured output.

Structured calls send the Pydantic model's JSON schema in `format`, so Ollama
constrains decoding to it, then validate the reply with Pydantic. On failure the
error is sent back once and the model gets another try.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from ..config import LLMConfig

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
Message = dict[str, str]
# Extra checks beyond the schema. Return a list of problems; empty means OK.
Validator = Callable[[Any], list[str]]

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


class LLMError(RuntimeError):
    pass


class PromptTooLong(LLMError):
    pass


class StructuredOutputError(LLMError):
    def __init__(self, message: str, raw: str):
        super().__init__(message)
        self.raw = raw


class OllamaClient:
    def __init__(self, cfg: LLMConfig, session: requests.Session | None = None):
        self.cfg = cfg
        self.http = session or requests.Session()

    # ---- helpers -------------------------------------------------------
    @property
    def _url(self) -> str:
        return self.cfg.base_url.rstrip("/")

    def estimate_tokens(self, messages: list[Message]) -> int:
        chars = sum(len(m.get("content", "")) for m in messages)
        return int(chars / self.cfg.chars_per_token) + 8 * len(messages)

    def _check_size(self, messages: list[Message]) -> None:
        budget = self.cfg.num_ctx - self.cfg.num_predict
        est = self.estimate_tokens(messages)
        if est > budget:
            # Ollama would silently drop the start of the prompt (usually the rules).
            raise PromptTooLong(
                f"prompt is ~{est} tokens but only {budget} fit (num_ctx {self.cfg.num_ctx} "
                f"minus num_predict {self.cfg.num_predict}). Trim the context or raise num_ctx."
            )

    def _payload(self, messages: list[Message], temperature: float, fmt: Any, stream: bool) -> dict:
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": messages,
            "stream": stream,
            "options": {
                "num_ctx": self.cfg.num_ctx,
                "num_predict": self.cfg.num_predict,
                "temperature": temperature,
            },
        }
        if fmt is not None:
            payload["format"] = fmt
        if self.cfg.send_think_flag:
            payload["think"] = False
        return payload

    # ---- server --------------------------------------------------------
    def ping(self) -> list[str]:
        """Names of installed models. Raises LLMError if Ollama is unreachable."""
        try:
            r = self.http.get(f"{self._url}/api/tags", timeout=self.cfg.connect_timeout)
            r.raise_for_status()
        except requests.RequestException as exc:
            raise LLMError(f"Ollama not reachable at {self._url}: {exc}") from exc
        return [m.get("name", "") for m in r.json().get("models", [])]

    def unload(self) -> None:
        """Free the GPU: ask Ollama to unload the model now."""
        try:
            self.http.post(
                f"{self._url}/api/generate",
                json={"model": self.cfg.model, "keep_alive": 0},
                timeout=self.cfg.connect_timeout,
            )
        except requests.RequestException as exc:
            log.warning("could not unload Ollama model: %s", exc)

    # ---- calls ---------------------------------------------------------
    def chat(
        self,
        messages: list[Message],
        *,
        temperature: float | None = None,
        fmt: Any = None,
        stream: bool = True,
    ) -> str:
        self._check_size(messages)
        temp = self.cfg.creative_temperature if temperature is None else temperature
        payload = self._payload(messages, temp, fmt, stream)
        timeout = (self.cfg.connect_timeout, self.cfg.read_timeout)
        try:
            r = self.http.post(f"{self._url}/api/chat", json=payload, stream=stream, timeout=timeout)
            if r.status_code >= 400:
                raise LLMError(f"Ollama returned {r.status_code}: {r.text[:500]}")
            if not stream:
                text = r.json().get("message", {}).get("content", "")
            else:
                parts = []
                for line in r.iter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise LLMError(f"Ollama error: {chunk['error']}")
                    parts.append(chunk.get("message", {}).get("content", ""))
                    if chunk.get("done"):
                        if chunk.get("done_reason") == "length":
                            log.warning("reply hit num_predict (%s) and was cut off", self.cfg.num_predict)
                        break
                text = "".join(parts)
        except requests.RequestException as exc:
            raise LLMError(f"request to Ollama failed: {exc}") from exc
        return _THINK_RE.sub("", text).strip()

    def structured(
        self,
        model: type[T],
        messages: list[Message],
        *,
        validate: Validator | None = None,
        temperature: float | None = None,
    ) -> T:
        schema = model.model_json_schema()
        temp = self.cfg.structured_temperature if temperature is None else temperature
        # Ollama's docs recommend also putting the schema in the prompt.
        convo = list(messages)
        convo[-1] = {
            **convo[-1],
            "content": convo[-1]["content"]
            + "\n\nReply with JSON only, matching this schema:\n"
            + json.dumps(schema, ensure_ascii=False),
        }
        attempts = self.cfg.structured_retries + 1
        raw = ""
        for attempt in range(1, attempts + 1):
            raw = self.chat(convo, temperature=temp, fmt=schema, stream=True)
            problems: list[str]
            try:
                parsed = model.model_validate_json(raw)
                problems = validate(parsed) if validate else []
            except ValidationError as exc:
                parsed = None
                problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:10]]
            if not problems:
                return parsed  # type: ignore[return-value]
            log.info("structured output attempt %s/%s failed: %s", attempt, attempts, problems)
            convo = convo + [
                {"role": "assistant", "content": raw},
                {
                    "role": "user",
                    "content": "That reply has problems:\n- "
                    + "\n- ".join(problems)
                    + "\nReturn the corrected JSON only.",
                },
            ]
        raise StructuredOutputError(
            f"{model.__name__}: no valid reply after {attempts} attempts: {problems}", raw
        )
