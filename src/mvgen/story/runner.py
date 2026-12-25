"""Runs stages in order with resume, caching and approval gates.

A stage is skipped when it finished before, its outputs still exist, and its input
hash is unchanged. The input hash covers the stage's code version, its prompt
templates, settings and workflows, and the current content of every upstream output
(artifacts in MongoDB and media files on disk). So editing plan.json (with
`mvgen story put`) re-runs everything after the plan.
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..store import now
from .models import ContinuityReport
from .pipeline import STAGE_INDEX, STAGES
from .stages import Stage, StoryContext

log = logging.getLogger(__name__)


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


def create_story(ctx_factory, seed: int | None = None) -> str:
    probe: StoryContext = ctx_factory("")
    story_id = probe.store.create_story(seed if seed is not None else random.SystemRandom().randrange(2**31))
    ctx_factory(story_id).dir.mkdir(parents=True, exist_ok=True)
    return story_id


# ---- hashing ------------------------------------------------------------------

def _hash_path(h, path: Path) -> None:
    if path.is_dir():
        for p in sorted(path.rglob("*")):
            if p.is_file() and not p.name.endswith(".tmp"):
                h.update(str(p.relative_to(path)).encode())
                h.update(p.read_bytes())
    elif path.exists():
        h.update(path.read_bytes())


def _hash_outputs(ctx: StoryContext, stage: Stage, h) -> None:
    for name in stage.outputs:
        for n, ah in ctx.store.artifact_hashes(ctx.story_id, name):
            h.update(f"{n}:{ah}".encode())
    for f in stage.files:
        h.update(f.encode())
        _hash_path(h, ctx.dir / f)


def input_hash(ctx: StoryContext, stage: Stage) -> str:
    h = hashlib.sha256()
    h.update(f"{stage.name}:{stage.version}".encode())
    if stage.name == "selection":
        h.update(str(ctx.store.story(ctx.story_id)["seed"]).encode())
    for dep in stage.deps:
        _hash_outputs(ctx, STAGES[STAGE_INDEX[dep]], h)
    for p in stage.prompts:
        h.update(ctx.prompts.digest(p).encode())
    if stage.uses_llm:
        llm = ctx.settings.llm
        h.update(json.dumps([llm.model, llm.creative_temperature, llm.structured_temperature]).encode())
    if stage.extra_hash:
        h.update(json.dumps(stage.extra_hash(ctx), sort_keys=True, default=str).encode())
    h.update(ctx.settings.story.model_dump_json().encode())
    return h.hexdigest()


# ---- bookkeeping ------------------------------------------------------------------

def _outputs_exist(ctx: StoryContext, stage: Stage) -> bool:
    arts = all(ctx.store.artifact_hashes(ctx.story_id, n) for n in stage.outputs)
    return arts and all((ctx.dir / f).exists() for f in stage.files)


def _clear_outputs(ctx: StoryContext, stage: Stage) -> None:
    for name in stage.outputs:
        ctx.store.delete_artifacts(ctx.story_id, name)
    for f in stage.files:
        p = ctx.dir / f
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    if stage.on_clear:
        stage.on_clear(ctx)


# ---- approvals ------------------------------------------------------------------

def _approvals(ctx: StoryContext) -> dict:
    return ctx.read_raw("approvals.json") if ctx.has("approvals.json") else {}


def _gate_hash(ctx: StoryContext, stage: Stage) -> str:
    h = hashlib.sha256()
    _hash_outputs(ctx, stage, h)
    row = ctx.store.stage_run(ctx.story_id, stage.name)
    h.update((row or {}).get("input_hash", "").encode())
    return h.hexdigest()


def is_approved(ctx: StoryContext, stage: Stage) -> bool:
    if not stage.gate or not getattr(ctx.settings.approvals, stage.gate, True):
        return True
    entry = _approvals(ctx).get(stage.gate)
    return bool(entry) and entry.get("hash") == _gate_hash(ctx, stage)


def approve(ctx: StoryContext, force: bool = False) -> str:
    for stage in STAGES:
        if not stage.gate:
            continue
        row = ctx.store.stage_run(ctx.story_id, stage.name)
        if not row or row["status"] != "done":
            raise ApprovalRefused(f"stage '{stage.name}' has not finished; run the story first")
        if is_approved(ctx, stage):
            continue
        if stage.name == "continuity":
            report = ctx.read_json("continuity_report.json", ContinuityReport)
            if not report.passed and not force:
                errors = [f.message for f in report.findings if f.level == "error"]
                raise ApprovalRefused(
                    "continuity check has errors; fix them or approve with --force:\n- " + "\n- ".join(errors))
        approvals = _approvals(ctx)
        approvals[stage.gate] = {"approved_at": now(), "hash": _gate_hash(ctx, stage), "forced": force}
        ctx.write_json("approvals.json", approvals)
        ctx.store.update_story(ctx.story_id, {"status": f"{stage.gate}_approved"})
        return stage.gate
    raise ApprovalRefused("nothing is waiting for approval")


# ---- run / reject ------------------------------------------------------------------

def run(ctx: StoryContext, until: str | None = None) -> RunResult:
    if not ctx.store.story(ctx.story_id):
        raise KeyError(f"no story {ctx.story_id} in the database")
    result = RunResult(ran=[], skipped=[])
    for stage in STAGES:
        h = input_hash(ctx, stage)
        row = ctx.store.stage_run(ctx.story_id, stage.name)
        if row and row["status"] == "done" and row["input_hash"] == h and _outputs_exist(ctx, stage):
            result.skipped.append(stage.name)
        else:
            if row and row["input_hash"] != h:
                _clear_outputs(ctx, stage)  # inputs changed: old outputs are stale
            if stage.uses_llm:
                ctx.guard.for_llm()
            if stage.uses_comfy:
                ctx.guard.for_comfyui()
            log.info("[%s] running %s", ctx.story_id, stage.name)
            ctx.store.mark_stage(ctx.story_id, stage.name, "running", h)
            try:
                stage.fn(ctx)
            except Exception as exc:
                ctx.store.mark_stage(ctx.story_id, stage.name, "failed", h, error=f"{type(exc).__name__}: {exc}")
                raise StageFailed(stage.name, exc) from exc
            ctx.store.mark_stage(ctx.story_id, stage.name, "done", h)
            result.ran.append(stage.name)

        if stage.gate and not is_approved(ctx, stage):
            result.waiting_gate = stage.gate
            ctx.store.update_story(ctx.story_id, {"status": f"waiting_{stage.gate}"})
            return result
        if until and stage.name == until:
            return result
    result.finished = True
    return result


def reject(ctx: StoryContext, stage_name: str) -> list[str]:
    if stage_name not in STAGE_INDEX:
        raise KeyError(f"unknown stage '{stage_name}'; stages are {', '.join(STAGE_INDEX)}")
    if ctx.store.stage_run(ctx.story_id, "publish"):
        raise ApprovalRefused("this story is published; its world and characters are canon")
    cleared = []
    approvals = _approvals(ctx)
    for stage in STAGES[STAGE_INDEX[stage_name]:]:
        _clear_outputs(ctx, stage)
        ctx.store.clear_stage(ctx.story_id, stage.name)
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
        out.append({
            "stage": stage.name, "status": state, "attempts": r.get("attempts", 0) if r else 0,
            "error": r.get("error") if r else None, "gate": stage.gate,
            "approved": is_approved(ctx, stage) if stage.gate and r and state == "done" else None,
        })
    return out
