"""One owner for the 8 GB GPU: Ollama and ComfyUI never hold models at the same time.

When the LLM runs on the NPU (llm.uses_gpu is False) there is nothing to swap: ComfyUI keeps the GPU.
"""
from __future__ import annotations

import logging

import requests

from .config import Settings
from .llm.ollama import OllamaClient

log = logging.getLogger(__name__)


class GpuGuard:
    def __init__(self, settings: Settings, llm: OllamaClient, session: requests.Session | None = None):
        self.settings = settings
        self.llm = llm
        self.http = session or requests.Session()
        self.owner: str | None = None

    def for_llm(self) -> None:
        if self.owner == "llm" or not getattr(self.llm, "uses_gpu", True):
            return
        if self.settings.gpu.free_comfyui_before_llm:
            url = self.settings.comfyui.base_url.rstrip("/") + "/free"
            try:
                self.http.post(url, json={"unload_models": True, "free_memory": True}, timeout=10)
            except requests.RequestException:
                log.debug("ComfyUI not reachable at %s; nothing to free", url)
        self.owner = "llm"

    def for_comfyui(self) -> None:
        if self.owner == "comfyui":
            return
        if not getattr(self.llm, "uses_gpu", True):
            self.owner = "comfyui"
            return
        if self.settings.gpu.unload_llm_before_comfyui:
            self.llm.unload()
        self.owner = "comfyui"
