"""MongoDB: the canonical store for the multiverse and every story's text artifacts.

Images, audio and video stay on disk; documents hold their folder/file paths.

Collections
  worlds          one document per world (design, species, rules, image paths)
  characters      one document per character (profile, outfits, voice, image paths)
  genres, themes, start_ideas, story_planner, rules   reference data from the seed file
  events          continuity ledger
  stories         one document per story (status, selection, ids)
  artifacts       every story JSON/Markdown (plan.json, screenplay.json, ...), one per name
  artifact_history  earlier versions of artifacts (kept on overwrite and delete; used for revisions)
  notes           reviewer notes: standing instructions for a stage, optionally for one item
  items           per-item fingerprints of incremental media stages (keyframes, clips, audio)
  llm_cache       replies keyed by the exact prompt, so unchanged prompts never call Ollama twice
  leases          one runner per story and one GPU user at a time (CLI and web share them)
  jobs            background runs started from the web interface
  stage_runs      pipeline bookkeeping
  counters        ID sequences

Worlds and characters created by a story start as `canon_status: "draft"`, owned by
that story. They become `canon` when the story's episode is approved.

A character's look is locked (`identity.locked`) once its design images are approved:
from then on its appearance and images cannot change without `unlock_character`.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, PyMongoError

from .config import MongoConfig

DRAFT, CANON = "draft", "canon"

# Fields that define how a character looks. Locked once the design images are approved.
IDENTITY_FIELDS = ("name", "species", "appearance", "birth_year", "images", "identity")


class StoreError(RuntimeError):
    pass


class IdentityLocked(StoreError):
    pass


class Busy(StoreError):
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
        d.events.create_index("character_id")
        d.stories.create_index("world_id")
        d.artifact_history.create_index([("story_id", ASCENDING), ("name", ASCENDING), ("saved_at", DESCENDING)])
        d.notes.create_index([("story_id", ASCENDING), ("stage", ASCENDING)])
        d.items.create_index([("story_id", ASCENDING), ("stage", ASCENDING), ("key", ASCENDING)], unique=True)
        d.llm_cache.create_index("key", unique=True)
        d.jobs.create_index([("story_id", ASCENDING), ("job_id", DESCENDING)])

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

    def update_character(self, character_id: str, fields: dict, *, unlocked: bool = False) -> None:
        """Refuses to change a locked character's look unless `unlocked` (see unlock_character)."""
        if not unlocked:
            touched = [k for k in fields if k.split(".")[0] in IDENTITY_FIELDS]
            if touched:
                doc = self.db.characters.find_one({"character_id": character_id}, {"identity": 1})
                if doc and (doc.get("identity") or {}).get("locked"):
                    raise IdentityLocked(
                        f"{character_id}'s look is locked (fields {touched}); unlock it first: mvgen kb unlock {character_id}")
        self.db.characters.update_one({"character_id": character_id}, {"$set": {**fields, "updated_at": now()}})

    def lock_character(self, character_id: str, refs: dict[str, str], hashes: dict[str, str]) -> None:
        """Freeze the character's look: the face/body reference images every later picture must follow."""
        self.db.characters.update_one({"character_id": character_id}, {"$set": {
            "identity.locked": True, "identity.locked_at": now(), "identity.refs": refs,
            "identity.image_hashes": hashes, "updated_at": now()}})

    def unlock_character(self, character_id: str) -> None:
        self.db.characters.update_one({"character_id": character_id},
                                      {"$set": {"identity.locked": False, "updated_at": now()}})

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

    def stories(self, world_id: str | None = None) -> list[dict]:
        q = {"world_id": world_id} if world_id else {}
        return [_clean(d) for d in self.db.stories.find(q).sort("story_id", ASCENDING)]

    def stories_with_character(self, character_id: str) -> list[str]:
        docs = self.db.artifacts.find({"name": "cast.json", "content.members.character_id": character_id},
                                      {"story_id": 1})
        return sorted({d["story_id"] for d in docs})

    def recent_values(self, field: str, window: int) -> list[str]:
        docs = self.db.stories.find({field: {"$exists": True, "$ne": None}}).sort("story_id", DESCENDING).limit(window)
        return [d[field] for d in docs]

    # ---- artifacts --------------------------------------------------------------
    def put_artifact(self, story_id: str, name: str, content: Any, *, by: str = "pipeline") -> str:
        kind = "text" if isinstance(content, str) else "json"
        h = content_hash(content)
        old = self.db.artifacts.find_one({"story_id": story_id, "name": name})
        if old and old.get("hash") == h:
            return h
        if old:
            self._archive(old)
        self.db.artifacts.update_one(
            {"story_id": story_id, "name": name},
            {"$set": {"content": content, "kind": kind, "hash": h, "updated_at": now(), "by": by}},
            upsert=True,
        )
        return h

    def _archive(self, doc: dict) -> None:
        doc = {k: v for k, v in doc.items() if k != "_id"}
        self.db.artifact_history.insert_one({**doc, "saved_at": now(), "seq": time.time_ns()})

    def previous_artifact(self, story_id: str, name: str) -> Any:
        """The most recent earlier version of an artifact, or None."""
        doc = self.db.artifact_history.find_one({"story_id": story_id, "name": name}, sort=[("seq", DESCENDING)])
        return doc["content"] if doc else None

    def artifact_versions(self, story_id: str, name: str, limit: int = 20) -> list[dict]:
        cur = self.db.artifact_history.find({"story_id": story_id, "name": name}, {"content": 0}).sort("seq", DESCENDING)
        return [_clean(d) for d in cur.limit(limit)]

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

    def delete_artifacts(self, story_id: str, name: str, *, keep_history: bool = True) -> None:
        """Delete an artifact (or every one under 'folder/'). By default the old content goes to history,
        where a revision can read it; keep_history=False also forgets earlier versions."""
        if name.endswith("/"):
            q = {"story_id": story_id, "name": {"$regex": "^" + re.escape(name)}}
        else:
            q = {"story_id": story_id, "name": name}
        if keep_history:
            for doc in self.db.artifacts.find(q):
                self._archive(doc)
        else:
            self.db.artifact_history.delete_many(q)
        self.db.artifacts.delete_many(q)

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

    # ---- reviewer notes ------------------------------------------------------------
    def add_note(self, story_id: str, *, gate: str, stage: str, note: str, target: str = "") -> dict:
        doc = {"note_id": self.next_id("NOTE", 5), "story_id": story_id, "gate": gate, "stage": stage,
               "target": target, "note": note.strip(), "created_at": now()}
        self.db.notes.insert_one(dict(doc))
        return doc

    def notes(self, story_id: str, stage: str | None = None) -> list[dict]:
        q: dict = {"story_id": story_id}
        if stage:
            q["stage"] = stage
        return [_clean(d) for d in self.db.notes.find(q).sort("note_id", ASCENDING)]

    def delete_notes(self, story_id: str, stage: str) -> int:
        return self.db.notes.delete_many({"story_id": story_id, "stage": stage}).deleted_count

    # ---- incremental items --------------------------------------------------------
    def item_fp(self, story_id: str, stage: str, key: str) -> str | None:
        doc = self.db.items.find_one({"story_id": story_id, "stage": stage, "key": key})
        return doc["fp"] if doc else None

    def set_item(self, story_id: str, stage: str, key: str, fp: str) -> None:
        self.db.items.update_one({"story_id": story_id, "stage": stage, "key": key},
                                 {"$set": {"fp": fp, "updated_at": now()}}, upsert=True)

    def clear_items(self, story_id: str, stage: str) -> None:
        self.db.items.delete_many({"story_id": story_id, "stage": stage})

    # ---- LLM reply cache ------------------------------------------------------------
    def cache_get(self, key: str) -> str | None:
        doc = self.db.llm_cache.find_one({"key": key}, {"reply": 1})
        return doc["reply"] if doc else None

    def cache_put(self, key: str, reply: str) -> None:
        self.db.llm_cache.update_one({"key": key}, {"$set": {"reply": reply, "created_at": now()}}, upsert=True)

    def generation(self, story_id: str, stage: str) -> int:
        doc = self.db.stories.find_one({"story_id": story_id}, {"generations": 1}) or {}
        return int((doc.get("generations") or {}).get(stage, 0))

    def bump_generation(self, story_id: str, stage: str) -> None:
        """A rejected stage gets a new generation, so its prompts miss the cache and give fresh writing."""
        self.db.stories.update_one({"story_id": story_id}, {"$inc": {f"generations.{stage}": 1}})

    # ---- leases ------------------------------------------------------------------------
    @contextmanager
    def lease(self, name: str, owner: str, ttl: float = 90):
        """Exclusive lock shared by every process using this database. A background heartbeat keeps
        it alive; if the holder crashes, the lease expires after `ttl` seconds."""
        def grab() -> bool:
            t = time.time()
            try:
                self.db.leases.insert_one({"_id": name, "owner": owner, "expires": t + ttl})
                return True
            except DuplicateKeyError:
                return self.db.leases.find_one_and_update(
                    {"_id": name, "$or": [{"expires": {"$lt": t}}, {"owner": owner}]},
                    {"$set": {"owner": owner, "expires": t + ttl}}) is not None

        if not grab():
            holder = self.db.leases.find_one({"_id": name}) or {}
            raise Busy(f"'{name}' is in use by {holder.get('owner', 'another run')}")
        stop = threading.Event()

        def beat() -> None:
            while not stop.wait(ttl / 3):
                self.db.leases.update_one({"_id": name, "owner": owner}, {"$set": {"expires": time.time() + ttl}})

        thread = threading.Thread(target=beat, name=f"lease-{name}", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            self.db.leases.delete_one({"_id": name, "owner": owner})

    def lease_holder(self, name: str) -> str | None:
        doc = self.db.leases.find_one({"_id": name})
        return doc["owner"] if doc and doc.get("expires", 0) > time.time() else None

    # ---- jobs (web) -------------------------------------------------------------------
    def create_job(self, story_id: str, kind: str) -> str:
        job_id = self.next_id("JOB", 5)
        self.db.jobs.insert_one({"job_id": job_id, "story_id": story_id, "kind": kind, "status": "queued",
                                 "created_at": now()})
        return job_id

    def update_job(self, job_id: str, fields: dict) -> None:
        self.db.jobs.update_one({"job_id": job_id}, {"$set": {**fields, "updated_at": now()}})

    def jobs(self, story_id: str | None = None, limit: int = 20) -> list[dict]:
        q = {"story_id": story_id} if story_id else {}
        return [_clean(d) for d in self.db.jobs.find(q).sort("job_id", DESCENDING).limit(limit)]

    def active_job(self, story_id: str) -> dict | None:
        return _clean(self.db.jobs.find_one({"story_id": story_id, "status": {"$in": ["queued", "running"]}}))
