"""Runs an episode's render stages in order with resume, caching and approval gates.

A stage is skipped when it finished before, its outputs still exist, and its input
hash is unchanged. The input hash covers the stage's code version, its prompt
templates, settings and workflows, the reviewer notes left for it, and the current
content of every upstream output (artifacts in MongoDB; media files by size and
modification time). So editing the episode script re-runs everything after `import`,
while a note on one keyframe redraws only that keyframe.

When inputs change, a normal stage's old outputs are cleared (artifacts go to history,
where a revision prompt can read them). An incremental stage keeps its files and
re-makes only the items whose own fingerprint changed.

Only one run at a time uses the pipeline (one GPU): the CLI and the web interface share a
lease in MongoDB.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import shutil
import socket
import threading
from dataclasses import dataclass
from pathlib import Path

from ..store import now
from .pipeline import GATES, REVIEWED, STAGE_INDEX, STAGES
from .stages import Stage, StoryContext

log = logging.getLogger(__name__)

LEASE = "pipeline"


class StageFailed(RuntimeError):
    def __init__(self, stage: str, error: Exception):
        super().__init__(f"stage '{stage}' failed: {error}")
        self.stage = stage
        self.error = error


class ApprovalRefused(RuntimeError):
    pass


@dataclass
class RunResult:
    ran: list[str]
    skipped: list[str]
    waiting_gate: str | None = None
    finished: bool = False


def owner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


# ---- hashing ------------------------------------------------------------------

def _hash_path(h, path: Path) -> None:
    """Media files by name, size and modification time: no need to read gigabytes of video."""
    if path.is_dir():
        for p in sorted(path.rglob("*")):
            if p.is_file() and not p.name.endswith(".tmp"):
                st = p.stat()
                h.update(f"{p.relative_to(path).as_posix()}:{st.st_size}:{st.st_mtime_ns}".encode())
    elif path.exists():
        st = path.stat()
        h.update(f"{st.st_size}:{st.st_mtime_ns}".encode())


def _hash_outputs(ctx: StoryContext, stage: Stage, h) -> None:
    for name in stage.outputs:
        for n, ah in ctx.store.artifact_hashes(ctx.story_id, name):
            h.update(f"{n}:{ah}".encode())
    for f in stage.files:
        h.update(f.encode())
        _hash_path(h, ctx.dir / f)


def input_hash(ctx: StoryContext, stage: Stage) -> str:
    h = hashlib.sha256()
    h.update(f"{stage.name}:{stage.version}:{ctx.mode}".encode())
    for dep in stage.deps:
        _hash_outputs(ctx, STAGES[STAGE_INDEX[dep]], h)
    for p in stage.prompts:
        h.update(ctx.prompts.digest(p).encode())
    if stage.uses_llm:
        llm = ctx.settings.llm
        h.update(json.dumps([llm.model, llm.creative_temperature, llm.structured_temperature]).encode())
        h.update(str(ctx.store.generation(ctx.story_id, stage.name)).encode())
    if stage.extra_hash:
        h.update(json.dumps(stage.extra_hash(ctx), sort_keys=True, default=str).encode())
    notes = ctx.store.notes(ctx.story_id, stage.name)
    if notes:
        h.update(json.dumps([[n["note_id"], n["target"], n["note"]] for n in notes]).encode())
    return h.hexdigest()


# ---- bookkeeping ------------------------------------------------------------------

def _outputs_exist(ctx: StoryContext, stage: Stage) -> bool:
    arts = all(ctx.store.artifact_hashes(ctx.story_id, n) for n in stage.outputs)
    return arts and all((ctx.dir / f).exists() for f in stage.files)


def _clear_outputs(ctx: StoryContext, stage: Stage, *, rejecting: bool) -> None:
    if stage.incremental and not rejecting:
        return  # it reads its previous outputs to decide which items are still good
    for name in stage.outputs:
        ctx.store.delete_artifacts(ctx.story_id, name, keep_history=not rejecting)
    for f in stage.files:
        p = ctx.dir / f
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    if rejecting:
        ctx.store.clear_items(ctx.story_id, stage.name)
        if stage.on_reject:
            stage.on_reject(ctx)


# ---- approvals ------------------------------------------------------------------

def _approvals(ctx: StoryContext) -> dict:
    return ctx.read_raw("approvals.json") if ctx.has("approvals.json") else {}


def _gate_hash(ctx: StoryContext, stage: Stage) -> str:
    """Hash of everything reviewed at this gate (REVIEWED), so an approval holds exactly as long
    as what was approved is unchanged."""
    h = hashlib.sha256()
    for name in REVIEWED.get(stage.gate, [stage.name]):
        _hash_outputs(ctx, STAGES[STAGE_INDEX[name]], h)
    return h.hexdigest()


def quick_mode(ctx: StoryContext) -> bool:
    story = ctx.store.story(ctx.episode().get("story_id", "")) or {}
    return bool(story.get("quick"))


def needs_review(ctx: StoryContext, stage: Stage) -> bool:
    if not stage.gate or not getattr(ctx.settings.approvals, stage.gate, True) or quick_mode(ctx):
        return False
    return stage.gate_when(ctx) if stage.gate_when else True


def is_approved(ctx: StoryContext, stage: Stage) -> bool:
    if not needs_review(ctx, stage):
        return True
    entry = _approvals(ctx).get(stage.gate)
    return bool(entry) and entry.get("hash") == _gate_hash(ctx, stage)


def waiting_gate(ctx: StoryContext) -> str | None:
    """The gate the story is waiting at: its stage is done and not approved."""
    for stage in STAGES:
        if not stage.gate:
            continue
        row = ctx.store.stage_run(ctx.story_id, stage.name)
        if not row or row["status"] != "done":
            return None
        if row["input_hash"] != input_hash(ctx, stage):
            return None  # stale: needs a run before it can be reviewed
        if not is_approved(ctx, stage):
            return stage.gate
    return None


def approve(ctx: StoryContext, force: bool = False, comment: str = "") -> str:
    gate = waiting_gate(ctx)
    if gate is None:
        raise ApprovalRefused("nothing is waiting for approval; render the episode first")
    stage = GATES[gate]
    approvals = _approvals(ctx)
    approvals[gate] = {"approved_at": now(), "hash": _gate_hash(ctx, stage), "forced": force, "comment": comment}
    ctx.write_json("approvals.json", approvals)
    if gate == "images":
        from .media import lock_cast
        locked = lock_cast(ctx)
        if locked:
            log.info("[%s] locked the look of %s", ctx.story_id, ", ".join(locked))
    ctx.store.update_episode(ctx.story_id, {"status": f"{gate}_approved"})
    return gate


# ---- run / reject ------------------------------------------------------------------

def run(ctx: StoryContext, until: str | None = None, progress=None) -> RunResult:
    if not ctx.store.episode(ctx.story_id):
        raise KeyError(f"no episode {ctx.story_id} in the database")
    ctx.dir.mkdir(parents=True, exist_ok=True)
    ctx.progress = progress
    with ctx.store.lease(LEASE, f"{ctx.story_id}@{owner_id()}"):
        return _run(ctx, until)


def _run(ctx: StoryContext, until: str | None) -> RunResult:
    result = RunResult(ran=[], skipped=[])
    for stage in STAGES:
        h = input_hash(ctx, stage)
        row = ctx.store.stage_run(ctx.story_id, stage.name)
        if row and row["status"] == "done" and row["input_hash"] == h and _outputs_exist(ctx, stage):
            result.skipped.append(stage.name)
        else:
            if row and row["input_hash"] != h:
                _clear_outputs(ctx, stage, rejecting=False)  # inputs changed: old outputs are stale
            if stage.uses_llm:
                ctx.guard.for_llm()
                ctx.llm.cache_salt = f"{stage.name}:{ctx.store.generation(ctx.story_id, stage.name)}"
            if stage.uses_comfy:
                ctx.guard.for_comfyui()
            log.info("[%s] running %s", ctx.story_id, stage.name)
            if getattr(ctx, "progress", None):
                ctx.progress(f"{stage.name} ({STAGE_INDEX[stage.name] + 1}/{len(STAGES)})")
            ctx.store.update_episode(ctx.story_id, {"status": "rendering", "stage": stage.name})
            ctx.store.mark_stage(ctx.story_id, stage.name, "running", h)
            hits = getattr(ctx.llm, "cache_hits", 0)
            t0 = time.monotonic()
            try:
                stage.fn(ctx)
            except Exception as exc:
                ctx.store.mark_stage(ctx.story_id, stage.name, "failed", h, error=f"{type(exc).__name__}: {exc}")
                ctx.store.update_episode(ctx.story_id, {"status": "failed", "error": f"{stage.name}: {exc}"})
                ctx.store.log("stage", stage.name, time.monotonic() - t0, ctx.story_id, ok=False, error=str(exc)[:300])
                raise StageFailed(stage.name, exc) from exc
            ctx.store.mark_stage(ctx.story_id, stage.name, "done", h)
            ctx.store.log("stage", stage.name, time.monotonic() - t0, ctx.story_id, ok=True,
                          cache_hits=getattr(ctx.llm, "cache_hits", 0) - hits)
            result.ran.append(stage.name)

        if stage.gate and not is_approved(ctx, stage):
            result.waiting_gate = stage.gate
            ctx.store.update_episode(ctx.story_id, {"status": f"waiting_{stage.gate}", "stage": stage.name})
            return result
        if until and stage.name == until:
            return result
    result.finished = True
    ctx.store.update_episode(ctx.story_id, {"stage": ""})
    return result


def reject(ctx: StoryContext, stage_name: str) -> list[str]:
    """Throw away a stage and everything after it; the next run writes them fresh."""
    if stage_name not in STAGE_INDEX:
        raise KeyError(f"unknown stage '{stage_name}'; stages are {', '.join(STAGE_INDEX)}")
    if ctx.store.stage_run(ctx.story_id, "publish"):
        raise ApprovalRefused("this episode is published")
    cleared = []
    approvals = _approvals(ctx)
    for stage in STAGES[STAGE_INDEX[stage_name]:]:
        _clear_outputs(ctx, stage, rejecting=True)
        ctx.store.clear_stage(ctx.story_id, stage.name)
        if stage.uses_llm:
            ctx.store.bump_generation(ctx.story_id, stage.name)
        if stage.gate:
            approvals.pop(stage.gate, None)
        cleared.append(stage.name)
    ctx.write_json("approvals.json", approvals)
    return cleared


def status(ctx: StoryContext) -> list[dict]:
    out = []
    for stage in STAGES:
        r = ctx.store.stage_run(ctx.story_id, stage.name)
        state = r["status"] if r else "pending"
        if r and state == "done" and r["input_hash"] != input_hash(ctx, stage):
            state = "stale"
        reviewed = needs_review(ctx, stage) if stage.gate and r and state == "done" else None
        out.append({
            "stage": stage.name, "status": state, "attempts": r.get("attempts", 0) if r else 0,
            "error": r.get("error") if r else None, "gate": stage.gate if reviewed is not False else None,
            "approved": is_approved(ctx, stage) if reviewed else None,
            "started_at": r.get("started_at") if r else None, "finished_at": r.get("finished_at") if r else None,
        })
    return out
