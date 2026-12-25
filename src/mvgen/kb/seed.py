"""Reference data (genres, themes, ideas, planner, global rules) from the built-in seed file.

Worlds and characters are never seeded: stories create them.
"""
from __future__ import annotations

import json
from importlib import resources

from ..store import Store, now

SEED_COLLECTIONS = ("genres", "themes", "start_ideas", "story_planner", "rules")


def load_seed() -> dict:
    return json.loads(resources.files("mvgen.seed").joinpath("seed.json").read_text(encoding="utf-8"))


def seed(store: Store, force: bool = False) -> dict[str, int]:
    """Insert seed rows that are missing. With force, replace rows with the same ID."""
    data = load_seed()
    counts = {}
    for coll in SEED_COLLECTIONS:
        n = 0
        for row in data.get(coll, []):
            exists = store.db[coll].find_one({"id": row["id"]})
            if exists and not force:
                continue
            store.db[coll].replace_one({"id": row["id"]}, {**row, "source": "seed", "updated_at": now()}, upsert=True)
            n += 1
        counts[coll] = n
    store.db.meta.update_one({"_id": "seed"}, {"$set": {"seeded_at": now()}}, upsert=True)
    return counts


def is_seeded(store: Store) -> bool:
    return store.db.meta.find_one({"_id": "seed"}) is not None
