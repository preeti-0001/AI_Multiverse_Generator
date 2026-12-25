"""One service layer for the CLI and the web interface: queries for the knowledge base and
stories, the story commands (run, approve, revise, edit, reject), and background runs.

Background runs go through a single worker thread (one GPU), and the runner's MongoDB lease
also keeps the CLI and the web from running at the same time.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .app import App
from .store import Busy, now
from .story import review, runner
from .story.pipeline import GATES, STAGES

log = logging.getLogger(__name__)

STATUS_ORDER = ["pending", "running", "failed", "stale", "done"]


class Studio:
    def __init__(self, app: App):
        self.app = app
        self.store = app.store
        self.settings = app.settings
        self._pool: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()

    def ctx(self, story_id: str):
        if not self.store.story(story_id):
            raise KeyError(f"no story {story_id}")
        return self.app.story(story_id)

    # ---- queries --------------------------------------------------------------------
    def worlds_overview(self) -> list[dict]:
        db = self.store.db
        out = []
        for w in db.worlds.find({}, {"_id": 0, "world_id": 1, "name": 1, "description": 1, "canon_status": 1,
                                      "images": 1, "era": 1, "current_year": 1, "mode": 1}).sort("world_id", 1):
            w["characters"] = db.characters.count_documents({"world_id": w["world_id"]})
            w["stories"] = db.stories.count_documents({"world_id": w["world_id"]})
            out.append(w)
        return out

    def world_detail(self, world_id: str) -> dict | None:
        w = self.store.world(world_id)
        if not w:
            return None
        chars = list(self.store.db.characters.find({"world_id": world_id}, {"_id": 0}).sort("character_id", 1))
        return {"world": w, "characters": chars, "stories": self.store.stories(world_id),
                "events": self.store.events(world_id=world_id, limit=200)}

    def character_detail(self, character_id: str) -> dict | None:
        c = self.store.character(character_id)
        if not c:
            return None
        return {"character": c, "world": self.store.world(c["world_id"]),
                "stories": [self.store.story(s) for s in self.store.stories_with_character(character_id)],
                "events": self.store.events(character_ids=[character_id], limit=200)}

    def stories_overview(self) -> list[dict]:
        return list(reversed(self.store.stories()))

    def story_detail(self, story_id: str) -> dict:
        ctx = self.ctx(story_id)
        st = self.store
        names = set(st.artifact_names(story_id))

        def get(name: str) -> Any:
            return ctx.read_raw(name) if name in names else None

        stages = runner.status(ctx)
        return {
            "story": st.story(story_id),
            "stages": stages,
            "packet": review.packet(ctx),
            "notes": st.notes(story_id),
            "artifacts": sorted(names),
            "world": get("world.json"),
            "cast": get("cast.json"),
            "plan": get("plan.json"),
            "script": get("script.md"),
            "bible": get("story_bible.md"),
            "continuity": get("continuity_report.json"),
            "shots": get("shots.json"),
            "final": get("final_report.json"),
            "approvals": get("approvals.json") or {},
            "jobs": st.jobs(story_id, limit=5),
            "active_job": st.active_job(story_id),
            "busy": st.lease_holder(runner.LEASE),
        }

    # ---- commands -------------------------------------------------------------------
    def new_story(self, seed: int | None = None) -> str:
        return runner.create_story(self.app.story, seed=seed)

    def run(self, story_id: str, until: str | None = None) -> runner.RunResult:
        return runner.run(self.ctx(story_id), until=until)

    def approve(self, story_id: str, force: bool = False, comment: str = "") -> str:
        return runner.approve(self.ctx(story_id), force=force, comment=comment)

    def revise(self, story_id: str, note: str, stage: str | None = None, target: str = "") -> dict:
        return review.revise(self.ctx(story_id), note, stage=stage, target=target)

    def reject(self, story_id: str, stage: str) -> list[str]:
        return runner.reject(self.ctx(story_id), stage)

    def edit_artifact(self, story_id: str, name: str, content: Any) -> None:
        review.edit_artifact(self.ctx(story_id), name, content)

    def edit_character(self, story_id: str, character_id: str, fields: dict) -> None:
        review.edit_character(self.ctx(story_id), character_id, fields)

    def edit_world(self, story_id: str, world_id: str, fields: dict) -> None:
        review.edit_world(self.ctx(story_id), world_id, fields)

    def unlock(self, character_id: str) -> None:
        self.store.unlock_character(character_id)

    # ---- background runs (web) ------------------------------------------------------------
    def submit_run(self, story_id: str, until: str | None = None) -> str:
        self.ctx(story_id)
        if self.store.active_job(story_id):
            raise Busy(f"{story_id} already has a run queued or running")
        job_id = self.store.create_job(story_id, "run")
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mvgen-run")
        self._pool.submit(self._job, job_id, story_id, until)
        return job_id

    def _job(self, job_id: str, story_id: str, until: str | None) -> None:
        st = self.store
        st.update_job(job_id, {"status": "running", "started_at": now()})
        try:
            res = self.run(story_id, until)
            st.update_job(job_id, {"status": "done", "ran": res.ran, "waiting_gate": res.waiting_gate,
                                   "finished": res.finished})
        except runner.StageFailed as exc:
            st.update_job(job_id, {"status": "failed", "error": str(exc)})
        except Exception as exc:  # report every failure on the page instead of losing it in a thread
            log.exception("job %s failed", job_id)
            st.update_job(job_id, {"status": "failed", "error": f"{type(exc).__name__}: {exc}"})

    def shutdown(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)


def gate_order() -> list[str]:
    return list(GATES)


def stage_names() -> list[str]:
    return [s.name for s in STAGES]
