"""Prompt templates in prompts/*.md with $name placeholders.

A template starts with a system part, then a line `---user---`, then the user part.
"""
from __future__ import annotations

from pathlib import Path
from string import Template

SPLIT = "---user---"


class PromptLibrary:
    def __init__(self, folder: Path):
        self.folder = folder

    def render(self, template: str, /, **values: object) -> list[dict[str, str]]:
        raw = (self.folder / f"{template}.md").read_text(encoding="utf-8")
        system, user = raw.split(SPLIT, 1) if SPLIT in raw else ("", raw)
        sub = {k: str(v) for k, v in values.items()}
        messages = []
        if system.strip():
            messages.append({"role": "system", "content": Template(system).substitute(sub).strip()})
        messages.append({"role": "user", "content": Template(user).substitute(sub).strip()})
        return messages
