"""MongoDB: the canonical store for worlds, stories, episodes and the render pipeline's files.

Images, audio and video stay on disk; documents hold their paths (relative to the project root).

Collections
  worlds        one per world: basics (style, magic, tech), design, regions for the map, images
  places        places in a world (reused by every story there), each with one reference image
  relics        artifacts (important objects) in a world
  characters    one per character: profile, wardrobe (outfits with images), identity, voice, links
  stories       one per story: idea, outline, episode plan, cast, setting, step, approvals
  episodes      one per episode: script (scenes), continuity, status, recap
  events        continuity ledger (deaths, travel, reveals, ...)
  jobs          background jobs started from the web portal
  logs          timing records (jobs, stages, LLM calls) for the Logs page
  artifacts     render-pipeline files per episode (screenplay.json, shots.json, ...)
  artifact_history, notes, items, stage_runs, llm_cache, leases, counters, meta   bookkeeping

Each world, place, relic, character, story and episode can hold an `embedding` (vector memory,
see mvgen.embed) next to `embed_hash`, the hash of the text it was made from.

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

# collection -> (id field, id prefix)
ENTITIES = {
    "worlds": ("world_id", "WORLD"), "places": ("place_id", "PLACE"), "relics": ("relic_id", "ART"),
    "characters": ("character_id", "CHAR"), "stories": ("story_id", "STORY"), "episodes": ("episode_id", "EP"),
}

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
        for coll, (key, _) in ENTITIES.items():
            d[coll].create_index(key, unique=True)
        for coll in ("places", "relics", "characters", "stories"):
            d[coll].create_index([("world_id", ASCENDING), ("name_key", ASCENDING)])
        d.episodes.create_index([("story_id", ASCENDING), ("n", ASCENDING)])
        d.artifacts.create_index([("story_id", ASCENDING), ("name", ASCENDING)], unique=True)
        d.stage_runs.create_index([("story_id", ASCENDING), ("stage", ASCENDING)], unique=True)
        d.events.create_index([("world_id", ASCENDING), ("seq", ASCENDING)])
        d.events.create_index("character_id")
        d.artifact_history.create_index([("story_id", ASCENDING), ("name", ASCENDING), ("saved_at", DESCENDING)])
        d.notes.create_index([("story_id", ASCENDING), ("stage", ASCENDING)])
        d.items.create_index([("story_id", ASCENDING), ("stage", ASCENDING), ("key", ASCENDING)], unique=True)
        d.llm_cache.create_index("key", unique=True)
        d.jobs.create_index("job_id", unique=True)
        d.jobs.create_index([("target", ASCENDING), ("job_id", DESCENDING)])
        d.logs.create_index([("at", DESCENDING)])

    # ---- ids ------------------------------------------------------------------
    def next_id(self, prefix: str, width: int = 4) -> str:
        doc = self.db.counters.find_one_and_update(
            {"_id": prefix.upper()}, {"$inc": {"value": 1}}, upsert=True, return_document=ReturnDocument.AFTER
        )
        return f"{prefix.upper()}_{doc['value']:0{width}d}"

    # ---- entities (worlds, places, relics, characters, stories, episodes) -----------------
    def insert(self, coll: str, doc: dict) -> dict:
        key, prefix = ENTITIES[coll]
        doc = dict(doc)
        doc.setdefault(key, self.next_id(prefix))
        if "name" in doc:
            doc["name_key"] = name_key(doc["name"])
        doc.setdefault("created_at", now())
        doc["updated_at"] = now()
        self.db[coll].insert_one(dict(doc))
        return _clean(doc)

    def get(self, coll: str, id_: str) -> dict | None:
        key, _ = ENTITIES[coll]
        return _clean(self.db[coll].find_one({key: id_}, {"embedding": 0}))

    def update(self, coll: str, id_: str, fields: dict, unset: list[str] | None = None) -> None:
        key, _ = ENTITIES[coll]
        fields = dict(fields)
        if "name" in fields:
            fields["name_key"] = name_key(fields["name"])
        op: dict = {"$set": {**fields, "updated_at": now()}}
        if unset:
            op["$unset"] = {k: "" for k in unset}
        self.db[coll].update_one({key: id_}, op)

    def delete(self, coll: str, id_: str) -> None:
        key, _ = ENTITIES[coll]
        self.db[coll].delete_one({key: id_})

    def find(self, coll: str, query: dict | None = None, sort: str | None = None, limit: int = 0,
             with_vectors: bool = False) -> list[dict]:
        key, _ = ENTITIES[coll]
        cur = self.db[coll].find(query or {}, None if with_vectors else {"embedding": 0})
        cur = cur.sort(sort or key, ASCENDING)
        if limit:
            cur = cur.limit(limit)
        return [_clean(d) for d in cur]

    def find_by_name(self, coll: str, world_id: str, name: str) -> dict | None:
        return _clean(self.db[coll].find_one({"world_id": world_id, "name_key": name_key(name)}, {"embedding": 0}))

    def set_vector(self, coll: str, id_: str, vector: list[float], text_hash: str) -> None:
        key, _ = ENTITIES[coll]
        self.db[coll].update_one({key: id_}, {"$set": {"embedding": vector, "embed_hash": text_hash}})

    def embed_hash(self, coll: str, id_: str) -> str | None:
        key, _ = ENTITIES[coll]
        doc = self.db[coll].find_one({key: id_}, {"embed_hash": 1})
        return (doc or {}).get("embed_hash")

    # shortcuts used across the code
    def world(self, world_id: str) -> dict | None:
        return self.get("worlds", world_id)

    def worlds(self) -> list[dict]:
        return self.find("worlds")

    def update_world(self, world_id: str, fields: dict) -> None:
        self.update("worlds", world_id, fields)

    def character(self, character_id: str) -> dict | None:
        return self.get("characters", character_id)

    def characters(self, world_id: str | None = None) -> list[dict]:
        return self.find("characters", {"world_id": world_id} if world_id else {})

    def place(self, place_id: str) -> dict | None:
        return self.get("places", place_id)

    def story(self, story_id: str) -> dict | None:
        return self.get("stories", story_id)

    def update_story(self, story_id: str, fields: dict) -> None:
        self.update("stories", story_id, fields)

    def stories(self, world_id: str | None = None) -> list[dict]:
        return self.find("stories", {"world_id": world_id} if world_id else {})

    def episode(self, episode_id: str) -> dict | None:
        return self.get("episodes", episode_id)

    def episodes(self, story_id: str) -> list[dict]:
        return self.find("episodes", {"story_id": story_id}, sort="n")

    def update_episode(self, episode_id: str, fields: dict) -> None:
        self.update("episodes", episode_id, fields)

    def update_character(self, character_id: str, fields: dict, *, unlocked: bool = False) -> None:
        """Refuses to change a locked character's look unless `unlocked` (see unlock_character)."""
        if not unlocked:
            touched = [k for k in fields if k.split(".")[0] in IDENTITY_FIELDS]
            if touched:
                doc = self.db.characters.find_one({"character_id": character_id}, {"identity": 1})
                if doc and (doc.get("identity") or {}).get("locked"):
                    raise IdentityLocked(
                        f"{character_id}'s look is locked (fields {touched}); unlock it first")
        self.update("characters", character_id, fields)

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
        doc = self.db.meta.find_one({"_id": f"gen:{story_id}"}) or {}
        return int(doc.get(stage, 0))

    def bump_generation(self, story_id: str, stage: str) -> None:
        """A rejected stage (or a 'write again') gets a new generation, so its prompts miss the cache."""
        self.db.meta.update_one({"_id": f"gen:{story_id}"}, {"$inc": {stage: 1}}, upsert=True)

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

    # ---- jobs and logs ------------------------------------------------------------------
    def create_job(self, kind: str, target: str, label: str = "") -> str:
        job_id = self.next_id("JOB", 5)
        self.db.jobs.insert_one({"job_id": job_id, "kind": kind, "target": target, "label": label or kind,
                                 "status": "queued", "progress": "", "created_at": now()})
        return job_id

    def update_job(self, job_id: str, fields: dict) -> None:
        self.db.jobs.update_one({"job_id": job_id}, {"$set": {**fields, "updated_at": now()}})

    def job(self, job_id: str) -> dict | None:
        return _clean(self.db.jobs.find_one({"job_id": job_id}))

    def jobs(self, target: str | None = None, limit: int = 20, finished: bool = False) -> list[dict]:
        q: dict = {"target": target} if target else {}
        if finished:
            q["status"] = {"$nin": ["queued", "running"]}
        return [_clean(d) for d in self.db.jobs.find(q).sort("job_id", DESCENDING).limit(limit)]

    def active_jobs(self, target: str | None = None) -> list[dict]:
        q: dict = {"status": {"$in": ["queued", "running"]}}
        if target:
            q["target"] = target
        return [_clean(d) for d in self.db.jobs.find(q).sort("job_id", ASCENDING)]

    def active_job(self, target: str) -> dict | None:
        jobs = self.active_jobs(target)
        return jobs[0] if jobs else None

    def start_job(self, job_id: str) -> bool:
        """Claim a queued job for the worker; False when it was cancelled while it waited."""
        res = self.db.jobs.update_one({"job_id": job_id, "status": "queued"},
                                      {"$set": {"status": "running", "started_at": now(), "updated_at": now()}})
        return res.modified_count == 1

    def cancel_job(self, job_id: str) -> str:
        """Cancel a queued job, or ask a running one to stop at its next step.
        Returns 'removed' (taken out of the queue), 'stopping', or the status of a job that is already over."""
        res = self.db.jobs.update_one({"job_id": job_id, "status": "queued"},
                                      {"$set": {"status": "cancelled", "error": "cancelled before it started",
                                                "updated_at": now()}})
        if res.modified_count:
            return "removed"
        res = self.db.jobs.update_one({"job_id": job_id, "status": "running"},
                                      {"$set": {"cancel_requested": True, "updated_at": now()}})
        if res.matched_count:
            return "stopping"
        job = self.job(job_id)
        if not job:
            raise KeyError(f"job {job_id} not found")
        return job["status"]

    def cancel_requested(self, job_id: str) -> bool:
        return bool(self.db.jobs.find_one({"job_id": job_id, "cancel_requested": True}, {"_id": 1}))

    def delete_job(self, job_id: str) -> None:
        """Remove a finished, failed or cancelled job from the list (cancel an active one first)."""
        job = self.job(job_id)
        if not job:
            raise KeyError(f"job {job_id} not found")
        if job["status"] in ("queued", "running"):
            raise ValueError("this job is still active: cancel it first")
        self.db.jobs.delete_one({"job_id": job_id, "status": {"$nin": ["queued", "running"]}})

    def fail_stale_jobs(self) -> int:
        """Jobs left 'running' or 'queued' by a server that stopped: they will never finish."""
        res = self.db.jobs.update_many({"status": {"$in": ["queued", "running"]}},
                                       {"$set": {"status": "failed", "error": "the server stopped before it finished"}})
        return res.modified_count

    def log(self, kind: str, label: str, seconds: float, target: str = "", **extra: Any) -> None:
        self.db.logs.insert_one({"at": now(), "kind": kind, "label": label, "seconds": round(seconds, 2),
                                 "target": target, **extra})

    def logs(self, limit: int = 200, kind: str | None = None) -> list[dict]:
        q = {"kind": kind} if kind else {}
        return [_clean(d) for d in self.db.logs.find(q).sort("at", DESCENDING).limit(limit)]
