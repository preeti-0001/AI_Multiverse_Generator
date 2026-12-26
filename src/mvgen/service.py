"""One service layer for the web portal and the CLI: queries, quick actions, and background jobs.

Everything slow (AI writing, images, rendering) runs as a job in a single worker thread, because
there is one GPU. Jobs report progress text that the pages show while they poll. Each job's time
is written to the `logs` collection for the Logs page.

Quick mode (per story): each step is approved as soon as it is written, and the chain continues
through the first episode's script and render; everything stays editable afterwards.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .app import App
from .store import Busy, now
from .story import review, runner
from .story.pipeline import STAGES
from .studio import episodes, images, stories, voices, worlds

log = logging.getLogger(__name__)

Progress = Callable[[str], None]


class Cancelled(Exception):
    """Raised from a job's progress callback once the job has been asked to stop."""


class Studio:
    def __init__(self, app: App):
        self.app = app
        self.store = app.store
        self.settings = app.settings
        self._pool: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()
        stale = self.store.fail_stale_jobs()
        if stale:
            log.info("marked %s unfinished job(s) from an earlier run as failed", stale)

    # ---- jobs -----------------------------------------------------------------------------
    def submit(self, kind: str, target: str, label: str, fn: Callable[[Progress], Any]) -> str:
        if any(j["kind"] == kind for j in self.store.active_jobs(target)):
            raise Busy(f"'{label}' is already queued or running")
        job_id = self.store.create_job(kind, target, label)
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mvgen-job")
        self._pool.submit(self._run, job_id, kind, target, label, fn)
        return job_id

    def cancel(self, job_id: str) -> str:
        """Cancel a queued job, or ask a running one to stop at its next step (see Store.cancel_job)."""
        return self.store.cancel_job(job_id)

    def _run(self, job_id: str, kind: str, target: str, label: str, fn: Callable[[Progress], Any]) -> None:
        st = self.store
        if not st.start_job(job_id):  # cancelled while it waited in the queue
            return
        t0 = time.monotonic()
        hits0 = getattr(self.app.llm, "cache_hits", 0)

        def progress(text: str) -> None:
            if st.cancel_requested(job_id):
                raise Cancelled("stopped from the web page")
            st.update_job(job_id, {"progress": text})

        try:
            result = fn(progress)
            secs = time.monotonic() - t0
            st.update_job(job_id, {"status": "done", "seconds": round(secs, 1), "progress": "",
                                   "result": result if isinstance(result, (str, int, float, dict, list)) else None})
            st.log("job", label, secs, target, ok=True, job=kind,
                   cache_hits=getattr(self.app.llm, "cache_hits", 0) - hits0)
        except Exception as exc:  # report every failure on the page instead of losing it in a thread
            secs = time.monotonic() - t0
            if st.cancel_requested(job_id):  # stopped on request (a stage may have wrapped Cancelled)
                st.update_job(job_id, {"status": "cancelled", "error": "stopped before it finished",
                                       "progress": "", "seconds": round(secs, 1)})
                st.log("job", label, secs, target, ok=False, job=kind, error="cancelled")
                return
            if not isinstance(exc, (stories.StepError, runner.StageFailed, Busy)):
                log.exception("job %s (%s) failed", job_id, label)
            msg = str(exc) if isinstance(exc, (stories.StepError, runner.StageFailed)) else f"{type(exc).__name__}: {exc}"
            st.update_job(job_id, {"status": "failed", "error": msg, "seconds": round(secs, 1)})
            st.log("job", label, secs, target, ok=False, job=kind, error=msg[:300])

    def shutdown(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)

    def wait(self, timeout: float = 120) -> None:
        """Block until no job is queued or running (tests and the CLI)."""
        deadline = time.time() + timeout
        while self.store.active_jobs():
            if time.time() > deadline:
                raise TimeoutError("jobs did not finish")
            time.sleep(0.05)

    # ---- worlds ------------------------------------------------------------------------------
    def new_world(self, basics: dict) -> str:
        wid = worlds.create_draft(self.app, basics)
        self.suggest_world(wid)
        return wid

    def suggest_world(self, world_id: str, sections: list[str] | None = None, note: str = "") -> str:
        what = ", ".join(sections) if sections else "details"
        return self.submit("suggest", world_id, f"Suggest world {what}",
                           lambda p: worlds.suggest(self.app, world_id, sections, note, progress=p))

    def save_world(self, world_id: str, data: dict, finalize: bool = False) -> None:
        was_ready = (self.store.world(world_id) or {}).get("status") == "ready"
        new_places = worlds.save(self.app, world_id, data, finalize)
        if was_ready:
            worlds.index_world(self.app, world_id)
        if finalize and not was_ready:
            self.draw_world(world_id, new_places)

    def draw_world(self, world_id: str, place_ids: list[str] | None = None, force: bool = False) -> str:
        def fn(p: Progress) -> None:
            p("Drawing the world's style image…")
            images.world_style(self.app, world_id, force=force)
            ids = place_ids if place_ids is not None else [x["place_id"] for x in self.store.find("places", {"world_id": world_id})]
            images.places(self.app, ids, force=force, progress=p)
        return self.submit("draw", world_id, "Draw world images", fn)

    def draw_place(self, place_id: str) -> str:
        place = self.store.place(place_id)
        return self.submit("draw", place["world_id"], f"Draw {place['name']}",
                           lambda p: images.places(self.app, [place_id], force=True, progress=p))

    def draw_character(self, character_id: str, force: bool = False) -> str:
        c = self.store.character(character_id)

        def fn(p: Progress) -> None:
            if force:
                images.drop_character(self.app, character_id)
                images.new_seeds(self.app, character_id)
            p(f"Drawing {c['name']}…")
            images.character(self.app, character_id)
            p(f"Drawing {c['name']}'s outfits…")
            images.outfits(self.app, character_id)
        return self.submit("draw", character_id, f"Draw {c['name']}", fn)

    def redraw_character_image(self, character_id: str, target: str, note: str = "", new_seed: bool = True) -> str:
        """Redraw one picture of a character: its face, full body, or one outfit (see images.redraw)."""
        c = self.store.character(character_id)
        what = {"portrait_face": "face", "front": "full body"}.get(target, f"outfit {target}")

        def fn(p: Progress) -> None:
            p(f"Redrawing {c['name']}'s {what}…")
            images.redraw(self.app, character_id, target, note, new_seed)
        return self.submit("draw", character_id, f"Redraw {c['name']}'s {what}", fn)

    def design_voice(self, character_id: str, description: str = "", new_seed: bool = False) -> str:
        """Design a character's voice from a description (see voices.design)."""
        c = self.store.character(character_id)

        def fn(p: Progress) -> None:
            p(f"Designing {c['name']}'s voice…")
            voices.design(self.app, character_id, description, new_seed)
        return self.submit("voice", character_id, f"Design {c['name']}'s voice", fn)

    def preview_voice(self, character_id: str, text: str) -> str:
        """Speak one line in a character's voice, to listen to it (see voices.preview)."""
        c = self.store.character(character_id)

        def fn(p: Progress) -> None:
            p(f"Speaking a line as {c['name']}…")
            voices.preview(self.app, character_id, text)
        return self.submit("voice", character_id, f"Hear {c['name']}'s voice", fn)

    # ---- stories -------------------------------------------------------------------------------
    def new_story(self, world_id: str, idea: str, episodes_n: int, minutes: float, quick: bool) -> str:
        sid = stories.create(self.app, world_id, idea, episodes_n, minutes, quick)
        self.write_outline(sid)
        return sid

    def _quick(self, story_id: str) -> bool:
        return bool((self.store.story(story_id) or {}).get("quick"))

    def write_outline(self, story_id: str, note: str = "") -> str:
        def fn(p: Progress) -> None:
            p("Writing the outline…")
            stories.write_outline(self.app, story_id, note)
            if self._quick(story_id):
                self._quick_chain(story_id, "outline", p)
        return self.submit("outline", story_id, "Write story outline", fn)

    def propose_cast(self, story_id: str, note: str = "") -> str:
        def fn(p: Progress) -> None:
            stories.propose_cast(self.app, story_id, note, progress=p)
            if self._quick(story_id):
                self._quick_chain(story_id, "cast", p)
        return self.submit("cast", story_id, "Choose the cast", fn)

    def design_member(self, story_id: str, index: int, note: str = "") -> str:
        return self.submit("design", story_id, "Design a character",
                           lambda p: stories.design_new_members(self.app, story_id, only=index, note=note, progress=p))

    def propose_setting(self, story_id: str, note: str = "") -> str:
        def fn(p: Progress) -> None:
            stories.propose_setting(self.app, story_id, note, progress=p)
            if self._quick(story_id):
                self._quick_chain(story_id, "setting", p)
        return self.submit("setting", story_id, "Choose places and artifacts", fn)

    def approve_step(self, story_id: str, step: str) -> None:
        """Approve a story step and start the next one in the background."""
        stories.approve(self.app, story_id, step)
        s = self.store.story(story_id)
        if step == "outline":
            self.propose_cast(story_id)
        elif step == "cast":
            self.propose_setting(story_id)
            self._draw_cast(story_id, s)
        elif step == "setting":
            self._draw_setting(story_id, s)

    def delete_story(self, story_id: str, forget: bool = False) -> str:
        """Delete a story (see stories.delete). Returns its world ID."""
        return stories.delete(self.app, story_id, forget)

    def rewrite_story(self, story_id: str, step: str, note: str = "") -> list[str]:
        """Rewrite the cast (redesign its characters in place, see redesign_cast) or throw away the places
        and artifacts and choose them anew (see stories.rewrite). Returns the removed episode IDs."""
        if step == "cast":
            self.redesign_cast(story_id, note)
            return []
        removed = stories.rewrite(self.app, story_id, step)
        self.propose_setting(story_id, note)
        return removed

    def redesign_cast(self, story_id: str, note: str = "") -> str:
        """Design the story's own characters again and redraw them; the setting, the episodes and
        everyone else stay (see stories.redesign_cast)."""
        s = self.store.story(story_id) or {}
        if not (s.get("approvals") or {}).get("cast"):
            raise stories.StepError("approve the cast first")
        ids, _ = stories.cast_to_redesign(self.app, s)
        if not ids:
            raise stories.StepError("this story has no characters of its own to redesign; open a character to change it")
        stories.ensure_idle(self.app, [story_id, *ids, *(e["episode_id"] for e in self.store.episodes(story_id))])

        def fn(p: Progress) -> None:
            for cid in stories.redesign_cast(self.app, story_id, note, progress=p):
                c = self.store.character(cid)
                p(f"Drawing {c['name']}…")
                images.character(self.app, cid)
                images.outfits(self.app, cid)
        return self.submit("redesign", story_id, "Redesign the cast", fn)

    def _draw_cast(self, story_id: str, s: dict) -> None:
        ids = [m["character_id"] for m in s.get("cast") or []]

        def fn(p: Progress) -> None:
            for cid in ids:
                c = self.store.character(cid)
                p(f"Drawing {c['name']}…")
                images.character(self.app, cid)
                images.outfits(self.app, cid)
        self.submit("draw", story_id, "Draw the cast", fn)

    def _draw_setting(self, story_id: str, s: dict) -> None:
        ids = (s.get("setting") or {}).get("places", [])
        self.submit("draw_places", story_id, "Draw the places", lambda p: images.places(self.app, ids, progress=p))

    def _quick_chain(self, story_id: str, step: str, p: Progress) -> None:
        """Quick mode: approve this step and do the next ones in the same job."""
        order = ["outline", "cast", "setting"]
        for st in order[order.index(step):]:
            if st == "cast" and not (self.store.story(story_id) or {}).get("cast_proposal"):
                stories.propose_cast(self.app, story_id, progress=p)
            if st == "setting" and not (self.store.story(story_id) or {}).get("setting_proposal"):
                stories.propose_setting(self.app, story_id, progress=p)
            p(f"Quick mode: accepting the {st}…")
            stories.approve(self.app, story_id, st)
        first = next(iter(self.store.episodes(story_id)), None)
        if first:
            episodes.write_script(self.app, first["episode_id"], progress=p)
            episodes.approve_script(self.app, first["episode_id"], force=True)
            self.render(first["episode_id"])

    # ---- episodes --------------------------------------------------------------------------------
    def write_script(self, episode_id: str, note: str = "", scene: int | None = None) -> str:
        ep = self.store.episode(episode_id)
        label = f"Rewrite scene {scene + 1}" if scene is not None else f"Write the script of episode {ep['n']}"

        def fn(p: Progress) -> None:
            episodes.write_script(self.app, episode_id, note, scene, progress=p)
            if scene is None and self._quick(ep["story_id"]):
                episodes.approve_script(self.app, episode_id, force=True)
                self.render(episode_id)
        return self.submit("script", episode_id, label, fn)

    def approve_script(self, episode_id: str, force: bool = False) -> str:
        episodes.approve_script(self.app, episode_id, force)
        return self.render(episode_id)

    def add_episode(self, story_id: str, title: str = "", summary: str = "", wish: str = "") -> str | None:
        if title.strip() and summary.strip():
            episodes.add_episode(self.app, story_id, title, summary)
            return None
        return self.submit("add_episode", story_id, "Suggest the next episode",
                           lambda p: episodes.add_episode(self.app, story_id, title, summary, wish))

    def render(self, episode_id: str) -> str:
        ep = self.store.episode(episode_id)

        def fn(p: Progress) -> dict:
            try:
                res = runner.run(self.app.story(episode_id), progress=p)
            except Cancelled:  # stopped between stages: don't leave the page saying "rendering"
                self.store.update_episode(episode_id, {"status": "stopped", "stage": ""})
                raise
            return {"ran": res.ran, "waiting_gate": res.waiting_gate, "finished": res.finished}
        return self.submit("render", episode_id, f"Render episode {ep['n']}: {ep['title']}", fn)

    def approve_gate(self, episode_id: str, comment: str = "") -> str:
        gate = runner.approve(self.app.story(episode_id), comment=comment)
        self.render(episode_id)
        return gate

    def revise(self, episode_id: str, note: str, stage: str, target: str = "") -> dict:
        return review.revise(self.app.story(episode_id), note, stage, target)

    def reject(self, episode_id: str, stage: str) -> list[str]:
        return runner.reject(self.app.story(episode_id), stage)

    def render_status(self, episode_id: str) -> dict:
        ctx = self.app.story(episode_id)
        return {"stages": runner.status(ctx), "packet": review.packet(ctx), "notes": self.store.notes(episode_id)}


def stage_names() -> list[str]:
    return [s.name for s in STAGES]
