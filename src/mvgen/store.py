"""MongoDB: the canonical store for the multiverse and every story's text artifacts.

Images, audio and video stay on disk; documents hold their folder/file paths.

Collections
  worlds          one document per world (design, species, rules, image paths)
  characters      one document per character (profile, outfits, voice, image paths)
  genres, themes, start_ideas, story_planner, rules   reference data from the seed file
  events          continuity ledger
  stories         one document per story (status, selection, ids)
  artifacts       every story JSON/Markdown (plan.json, screenplay.json, ...), one per name
  stage_runs      pipeline bookkeeping
  counters        ID sequences

Worlds and characters created by a story start as `canon_status: "draft"`, owned by
that story. They become `canon` when the story's episode is approved.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import PyMongoError

from .config import MongoConfig

DRAFT, CANON = "draft", "canon"


class StoreError(RuntimeError):
    pass


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def name_key(name: str) -> str:
    """Case-, space- and punctuation-insensitive key for matching names."""
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def content_hash(content: Any) -> str:
    raw = content if isinstance(content, str) else json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean(doc: dict | None) -> dict | None:
    if doc is not None:
        doc.pop("_id", None)
    return doc


_MOCK_CLIENTS: dict = {}


class Store:
    def __init__(self, db: Database):
        self.db = db

    # ---- setup --------------------------------------------------------------
    @classmethod
    def connect(cls, cfg: MongoConfig) -> Store:
        if cfg.uri.startswith("mongomock://"):
            import mongomock  # test / offline use only: one shared in-memory server per process

            client = _MOCK_CLIENTS.setdefault(cfg.uri, mongomock.MongoClient())
        else:
            client = MongoClient(cfg.uri, serverSelectionTimeoutMS=5000, tz_aware=False)
        return cls(client[cfg.database])

    def ping(self) -> str:
        try:
            info = self.db.client.server_info()
        except PyMongoError as exc:
            raise StoreError(f"MongoDB not reachable: {exc}") from exc
        return str(info.get("version", "?"))

    def ensure_indexes(self) -> None:
        d = self.db
        d.worlds.create_index("world_id", unique=True)
        d.worlds.create_index("name_key")
        d.characters.create_index("character_id", unique=True)
        d.characters.create_index([("world_id", ASCENDING), ("name_key", ASCENDING)])
        for coll, key in (("genres", "id"), ("themes", "id"), ("start_ideas", "id"),
                          ("story_planner", "id"), ("rules", "id")):
            d[coll].create_index(key, unique=True)
        d.stories.create_index("story_id", unique=True)
        d.artifacts.create_index([("story_id", ASCENDING), ("name", ASCENDING)], unique=True)
        d.stage_runs.create_index([("story_id", ASCENDING), ("stage", ASCENDING)], unique=True)
        d.events.create_index([("world_id", ASCENDING), ("seq", ASCENDING)])

    # ---- ids ------------------------------------------------------------------
    def next_id(self, prefix: str, width: int = 4) -> str:
        doc = self.db.counters.find_one_and_update(
            {"_id": prefix.upper()}, {"$inc": {"value": 1}}, upsert=True, return_document=ReturnDocument.AFTER
        )
        return f"{prefix.upper()}_{doc['value']:0{width}d}"

    # ---- reference data ---------------------------------------------------
    def reference(self, coll: str) -> list[dict]:
        return [_clean(d) for d in self.db[coll].find({}).sort("id", ASCENDING)]

    def reference_one(self, coll: str, id_: str) -> dict | None:
        return _clean(self.db[coll].find_one({"id": id_}))

    # ---- worlds ---------------------------------------------------------------
    @staticmethod
    def _visible(story_id: str | None) -> dict:
        if story_id:
            return {"$or": [{"canon_status": CANON}, {"created_by_story": story_id}]}
        return {"canon_status": CANON}

    def worlds(self, story_id: str | None = None) -> list[dict]:
        return [_clean(d) for d in self.db.worlds.find(self._visible(story_id)).sort("world_id", ASCENDING)]

    def world(self, world_id: str) -> dict | None:
        return _clean(self.db.worlds.find_one({"world_id": world_id}))

    def find_world(self, *, world_id: str = "", name: str = "", story_id: str | None = None) -> dict | None:
        """Existence check by ID, then by name."""
        if world_id:
            w = self.db.worlds.find_one({"world_id": world_id, **self._visible(story_id)})
            if w:
                return _clean(w)
        if name:
            return _clean(self.db.worlds.find_one({"name_key": name_key(name), **self._visible(story_id)}))
        return None

    def insert_world(self, doc: dict) -> dict:
        doc = {**doc, "name_key": name_key(doc["name"]), "created_at": now(), "updated_at": now()}
        self.db.worlds.insert_one(dict(doc))
        return _clean(doc)

    def update_world(self, world_id: str, fields: dict) -> None:
        self.db.worlds.update_one({"world_id": world_id}, {"$set": {**fields, "updated_at": now()}})

    # ---- characters -------------------------------------------------------------
    def characters(self, *, world_id: str | None = None, story_id: str | None = None, limit: int = 0) -> list[dict]:
        q: dict = dict(self._visible(story_id))
        if world_id:
            q = {"$and": [q, {"world_id": world_id}]}
        cur = self.db.characters.find(q).sort("character_id", ASCENDING)
        if limit:
            cur = cur.limit(limit)
        return [_clean(d) for d in cur]

    def character(self, character_id: str) -> dict | None:
        return _clean(self.db.characters.find_one({"character_id": character_id}))

    def find_character(
        self, *, character_id: str = "", name: str = "", world_id: str = "", story_id: str | None = None
    ) -> dict | None:
        """Existence check by ID, then by name inside the world."""
        vis = self._visible(story_id)
        if character_id:
            c = self.db.characters.find_one({"$and": [vis, {"character_id": character_id}]})
            if c:
                return _clean(c)
        if name:
            q: dict = {"name_key": name_key(name)}
            if world_id:
                q["world_id"] = world_id
            return _clean(self.db.characters.find_one({"$and": [vis, q]}))
        return None

    def insert_character(self, doc: dict) -> dict:
        doc = {**doc, "name_key": name_key(doc["name"]), "created_at": now(), "updated_at": now()}
        self.db.characters.insert_one(dict(doc))
        return _clean(doc)

    def update_character(self, character_id: str, fields: dict) -> None:
        self.db.characters.update_one({"character_id": character_id}, {"$set": {**fields, "updated_at": now()}})

    # ---- events -----------------------------------------------------------------
    def events(self, *, world_id: str = "", character_ids: list[str] | None = None, limit: int = 30) -> list[dict]:
        ors: list[dict] = []
        if world_id:
            ors.append({"world_id": world_id})
        if character_ids:
            ors.append({"character_id": {"$in": character_ids}})
        q = {"$or": ors} if ors else {}
        docs = list(self.db.events.find(q).sort([("seq", DESCENDING), ("created_at", DESCENDING)]).limit(limit))
        return [_clean(d) for d in reversed(docs)]

    def add_event(self, event: dict) -> None:
        self.db.events.insert_one({**event, "created_at": now()})

    # ---- stories ----------------------------------------------------------------
    def create_story(self, seed: int) -> str:
        story_id = self.next_id("STORY")
        self.db.stories.insert_one({"story_id": story_id, "seed": seed, "status": "created", "created_at": now()})
        return story_id

    def story(self, story_id: str) -> dict | None:
        return _clean(self.db.stories.find_one({"story_id": story_id}))

    def update_story(self, story_id: str, fields: dict) -> None:
        self.db.stories.update_one({"story_id": story_id}, {"$set": {**fields, "updated_at": now()}})

    def stories(self) -> list[dict]:
        return [_clean(d) for d in self.db.stories.find({}).sort("created_at", ASCENDING)]

    def recent_values(self, field: str, window: int) -> list[str]:
        docs = self.db.stories.find({field: {"$exists": True, "$ne": None}}).sort("created_at", DESCENDING).limit(window)
        return [d[field] for d in docs]

    # ---- artifacts --------------------------------------------------------------
    def put_artifact(self, story_id: str, name: str, content: Any) -> str:
        kind = "text" if isinstance(content, str) else "json"
        h = content_hash(content)
        self.db.artifacts.update_one(
            {"story_id": story_id, "name": name},
            {"$set": {"content": content, "kind": kind, "hash": h, "updated_at": now()}},
            upsert=True,
        )
        return h

    def get_artifact(self, story_id: str, name: str) -> Any:
        doc = self.db.artifacts.find_one({"story_id": story_id, "name": name})
        if doc is None:
            raise KeyError(f"{story_id} has no artifact '{name}'")
        return doc["content"]

    def has_artifact(self, story_id: str, name: str) -> bool:
        return self.db.artifacts.count_documents({"story_id": story_id, "name": name}, limit=1) > 0

    def artifact_hashes(self, story_id: str, name: str) -> list[tuple[str, str]]:
        """(name, hash) for one artifact, or for every artifact under a 'folder/' prefix."""
        if name.endswith("/"):
            q = {"story_id": story_id, "name": {"$regex": "^" + re.escape(name)}}
        else:
            q = {"story_id": story_id, "name": name}
        return sorted((d["name"], d["hash"]) for d in self.db.artifacts.find(q, {"name": 1, "hash": 1}))

    def delete_artifacts(self, story_id: str, name: str) -> None:
        if name.endswith("/"):
            self.db.artifacts.delete_many({"story_id": story_id, "name": {"$regex": "^" + re.escape(name)}})
        else:
            self.db.artifacts.delete_many({"story_id": story_id, "name": name})

    def artifact_names(self, story_id: str) -> list[str]:
        return sorted(d["name"] for d in self.db.artifacts.find({"story_id": story_id}, {"name": 1}))

    # ---- stage runs -------------------------------------------------------------
    def stage_run(self, story_id: str, stage: str) -> dict | None:
        return _clean(self.db.stage_runs.find_one({"story_id": story_id, "stage": stage}))

    def mark_stage(self, story_id: str, stage: str, status: str, input_hash: str = "", error: str | None = None) -> None:
        if status == "running":
            self.db.stage_runs.update_one(
                {"story_id": story_id, "stage": stage},
                {"$set": {"status": "running", "input_hash": input_hash, "started_at": now(), "error": None,
                          "finished_at": None}, "$inc": {"attempts": 1}},
                upsert=True,
            )
        else:
            self.db.stage_runs.update_one(
                {"story_id": story_id, "stage": stage},
                {"$set": {"status": status, "error": error, "finished_at": now()}},
            )

    def clear_stage(self, story_id: str, stage: str) -> None:
        self.db.stage_runs.delete_many({"story_id": story_id, "stage": stage})

    # ---- drafts -----------------------------------------------------------------
    def delete_drafts(self, story_id: str, collection: str) -> int:
        res = self.db[collection].delete_many({"created_by_story": story_id, "canon_status": DRAFT})
        return res.deleted_count

    def promote_drafts(self, story_id: str) -> tuple[int, int]:
        w = self.db.worlds.update_many(
            {"created_by_story": story_id, "canon_status": DRAFT}, {"$set": {"canon_status": CANON, "updated_at": now()}}
        )
        c = self.db.characters.update_many(
            {"created_by_story": story_id, "canon_status": DRAFT}, {"$set": {"canon_status": CANON, "updated_at": now()}}
        )
        return w.modified_count, c.modified_count
