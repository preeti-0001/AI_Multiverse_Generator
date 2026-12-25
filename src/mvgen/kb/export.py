"""Write collections and story artifacts to readable JSON/Markdown files (backup or review)."""
from __future__ import annotations

import json
from pathlib import Path

from ..store import Store

KB_COLLECTIONS = ("worlds", "characters", "events", "genres", "themes", "start_ideas", "story_planner", "rules")


def export_kb(store: Store, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for coll in KB_COLLECTIONS:
        docs = [{k: v for k, v in d.items() if k != "_id"} for d in store.db[coll].find({})]
        p = out_dir / f"{coll}.json"
        p.write_text(json.dumps(docs, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        written.append(p)
    return written


def export_story(store: Store, story_id: str, out_dir: Path) -> list[Path]:
    written = []
    for name in store.artifact_names(story_id):
        content = store.get_artifact(story_id, name)
        p = out_dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            p.write_text(content, encoding="utf-8")
        else:
            p.write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")
        written.append(p)
    return written
