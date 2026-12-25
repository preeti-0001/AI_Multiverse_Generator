"""Wires settings, MongoDB, LLM client, ComfyUI client and GPU guard together."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from .comfyui.client import ComfyClient
from .comfyui.workflows import WorkflowLibrary
from .config import Settings, load_settings
from .gpu import GpuGuard
from .llm.ollama import OllamaClient
from .llm.prompts import PromptLibrary
from .store import Store
from .story.stages import StoryContext


@dataclass
class App:
    settings: Settings
    store: Store
    llm: OllamaClient
    prompts: PromptLibrary
    guard: GpuGuard
    comfy: ComfyClient
    workflows: WorkflowLibrary

    def story(self, story_id: str) -> StoryContext:
        return StoryContext(self.settings, self.store, self.llm, self.prompts, self.guard, story_id,
                            comfy=self.comfy, workflows=self.workflows)


def setup_logging(settings: Settings, verbose: bool = False) -> None:
    log_dir = settings.path("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_dir / "mvgen.log", encoding="utf-8"), logging.StreamHandler()],
    )
    for noisy in ("urllib3", "httpx", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build(root: Path | None = None, llm: OllamaClient | None = None, comfy: ComfyClient | None = None,
          store: Store | None = None, profile: str | None = None) -> App:
    settings = load_settings(root, profile=profile)
    st = store or Store.connect(settings.mongo)
    st.ensure_indexes()
    client = llm or OllamaClient(settings.llm, cache=st)
    return App(
        settings=settings, store=st, llm=client, prompts=PromptLibrary(settings.path("prompts")),
        guard=GpuGuard(settings, client), comfy=comfy or ComfyClient(settings.comfyui),
        workflows=WorkflowLibrary(settings.path_of(settings.comfyui.workflows)),
    )
