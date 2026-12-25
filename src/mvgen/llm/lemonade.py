"""Lemonade Server client: story writing on an AMD Ryzen AI NPU through its OpenAI-compatible API.

Same interface, cache, prompt-size check and structured-output retries as OllamaClient;
only the HTTP call differs. The model runs on the NPU (or NPU + integrated graphics),
not on the discrete GPU, so `uses_gpu` is False and GpuGuard stops swapping the GPU
between the LLM and ComfyUI: ComfyUI keeps its models loaded for the whole run.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import requests

from ..config import LLMConfig, NPUConfig
from .ollama import LLMError, Message, OllamaClient, ReplyCache

log = logging.getLogger(__name__)

# Lemonade "recipe" values whose models run on the NPU. flm (FastFlowLM) and ryzenai-llm are
# current releases; oga-npu and oga-hybrid are older ones.
NPU_RECIPES = {"flm", "ryzenai-llm", "oga-npu", "oga-hybrid"}
NPU_NAME_HINTS = ("-npu", "-hybrid", "-flm")

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def is_npu_model(entry: dict) -> bool:
    recipe = str(entry.get("recipe", "")).lower()
    if recipe:
        return recipe in NPU_RECIPES
    name = str(entry.get("id", "")).lower()
    return name.endswith(NPU_NAME_HINTS)


class LemonadeClient(OllamaClient):
    backend = "lemonade-npu"
    uses_gpu = False

    def __init__(self, cfg: LLMConfig, npu: NPUConfig, base_url: str, model: str,
                 session: requests.Session | None = None, cache: ReplyCache | None = None):
        super().__init__(cfg, session=session, cache=cache)
        self.npu = npu
        self.base_url = base_url.rstrip("/")
        self._model = model

    @property
    def model(self) -> str:
        return self._model

    @property
    def _url(self) -> str:
        return self.base_url

    # ---- server --------------------------------------------------------
    def list_models(self, timeout: float | None = None) -> list[dict]:
        try:
            r = self.http.get(f"{self._url}/models", timeout=timeout or self.cfg.connect_timeout)
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as exc:
            raise LLMError(f"Lemonade not reachable at {self._url}: {exc}") from exc
        return [m for m in data.get("data", []) if isinstance(m, dict)]

    def ping(self) -> list[str]:
        return [m.get("id", "") for m in self.list_models()]

    def unload(self) -> None:
        # Not called by GpuGuard (uses_gpu is False); here for completeness.
        try:
            self.http.post(f"{self._url}/unload", json={"model_name": self.model}, timeout=self.cfg.connect_timeout)
        except requests.RequestException as exc:
            log.warning("could not unload Lemonade model: %s", exc)

    # ---- calls ---------------------------------------------------------
    def _request(self, messages: list[Message], temp: float, fmt: Any, stream: bool) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "temperature": temp,
            "max_tokens": self.cfg.num_predict,
        }
        if fmt is not None and self.npu.json_mode:
            payload["response_format"] = {"type": "json_object"}
        timeout = (self.cfg.connect_timeout, self.cfg.read_timeout)
        try:
            r = self.http.post(f"{self._url}/chat/completions", json=payload, stream=stream, timeout=timeout)
            if r.status_code >= 400:
                raise LLMError(f"Lemonade returned {r.status_code}: {r.text[:500]}")
            if not stream:
                choice = (r.json().get("choices") or [{}])[0]
                text = choice.get("message", {}).get("content") or ""
                self._warn_if_cut(choice.get("finish_reason"))
            else:
                text = self._read_stream(r)
        except requests.RequestException as exc:
            raise LLMError(f"request to Lemonade failed: {exc}") from exc
        if fmt is not None:
            m = _FENCE_RE.match(text)
            if m:
                text = m.group(1)
        return text

    def _read_stream(self, r: requests.Response) -> str:
        parts: list[str] = []
        for line in r.iter_lines():
            if not line:
                continue
            line = line.decode("utf-8") if isinstance(line, bytes) else line
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            chunk = json.loads(data)
            if "error" in chunk:
                raise LLMError(f"Lemonade error: {chunk['error']}")
            choice = (chunk.get("choices") or [{}])[0]
            parts.append((choice.get("delta") or {}).get("content") or "")
            if choice.get("finish_reason"):
                self._warn_if_cut(choice["finish_reason"])
        return "".join(parts)

    def _warn_if_cut(self, reason: str | None) -> None:
        if reason == "length":
            log.warning("reply hit max_tokens (%s) and was cut off", self.cfg.num_predict)
