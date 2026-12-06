"""Prompt templates in prompts/*.md using $name placeholders.

A template may start with a system part and a user part separated by a line
containing only `---user---`.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from string import Template

SPLIT = "---user---"


class PromptLibrary:
    def __init__(self, folder: Path):
        self.folder = folder

    def path(self, name: str) -> Path:
        return self.folder / f"{name}.md"

    def text(self, name: str) -> str:
        p = self.path(name)
        if not p.exists():
            raise FileNotFoundError(f"prompt template not found: {p}")
        return p.read_text(encoding="utf-8")

    def digest(self, name: str) -> str:
        return hashlib.sha256(self.text(name).encode("utf-8")).hexdigest()

    def render(self, name: str, **values: object) -> list[dict[str, str]]:
        raw = self.text(name)
        if SPLIT in raw:
            system, user = raw.split(SPLIT, 1)
        else:
            system, user = "", raw
        sub = {k: str(v) for k, v in values.items()}
        messages = []
        if system.strip():
            messages.append({"role": "system", "content": Template(system).substitute(sub).strip()})
        messages.append({"role": "user", "content": Template(user).substitute(sub).strip()})
        return messages
