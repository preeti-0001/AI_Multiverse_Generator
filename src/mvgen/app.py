"""Wires settings, database, LLM client and GPU guard together."""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import db
from .comfyui.client import ComfyClient
from .comfyui.workflows import WorkflowLibrary
from .config import Settings, load_settings
from .gpu import GpuGuard
from .llm.ollama import OllamaClient
from .llm.prompts import PromptLibrary
from .story.stages import StoryContext


@dataclass
class App:
    settings: Settings
    conn: sqlite3.Connection
    llm: OllamaClient
    prompts: PromptLibrary
    guard: GpuGuard
    comfy: ComfyClient
    workflows: WorkflowLibrary

    def story(self, story_id: str) -> StoryContext:
        return StoryContext(
            self.settings, self.conn, self.llm, self.prompts, self.guard, story_id,
            comfy=self.comfy, workflows=self.workflows,
        )


def setup_logging(settings: Settings, verbose: bool = False) -> None:
    log_dir = settings.path("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_dir / "mvgen.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


def build(root: Path | None = None, llm: OllamaClient | None = None, comfy: ComfyClient | None = None) -> App:
    settings = load_settings(root)
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    client = llm or OllamaClient(settings.llm)
    return App(
        settings=settings,
        conn=conn,
        llm=client,
        prompts=PromptLibrary(settings.path("prompts")),
        guard=GpuGuard(settings, client),
        comfy=comfy or ComfyClient(settings.comfyui),
        workflows=WorkflowLibrary(settings.path_of(settings.comfyui.workflows)),
    )
