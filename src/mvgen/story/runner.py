"""Runs stages in order with resume, caching and approval gates.

A stage is skipped when it finished before, its outputs still exist, and its
input hash is unchanged. The input hash covers the stage's code version, its
prompt templates, LLM and story settings, and the current content of every
upstream output. So editing plan.json by hand re-runs everything after the plan,
and editing a prompt template re-runs the stages that use it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
import shutil
from dataclasses import dataclass
from pathlib import Path

from .. import db
from ..ids import next_id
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


# ---- story lifecycle ---------------------------------------------------

def create_story(ctx_factory, seed: int | None = None) -> str:
    """Create the story record and folder. `ctx_factory(story_id)` returns a StoryContext."""
    probe: StoryContext = ctx_factory("")
    conn = probe.conn
    with db.transaction(conn):
        story_id = next_id(conn, "STORY")
        conn.execute(
            "INSERT INTO stories(story_id, status, created_at) VALUES (?, 'created', ?)",
            (story_id, db.now()),
        )
    ctx = ctx_factory(story_id)
    ctx.dir.mkdir(parents=True, exist_ok=True)
    ctx.write_json(
        "story.json",
        {"story_id": story_id, "seed": seed if seed is not None else random.SystemRandom().randrange(2**31), "created_at": db.now()},
    )
    return story_id


# ---- hashing -----------------------------------------------------------

def _hash_path(h, path: Path) -> None:
    if path.is_dir():
        for p in sorted(path.rglob("*")):
            if p.is_file() and not p.name.endswith(".tmp"):
                h.update(str(p.relative_to(path)).encode())
                h.update(p.read_bytes())
    elif path.exists():
        h.update(path.read_bytes())


def input_hash(ctx: StoryContext, stage: Stage) -> str:
    h = hashlib.sha256()
    h.update(f"{stage.name}:{stage.version}".encode())
    if stage.name == "selection":
        _hash_path(h, ctx.dir / "story.json")
    for dep in stage.deps:
        for out in STAGES[STAGE_INDEX[dep]].outputs:
            h.update(out.encode())
            _hash_path(h, ctx.dir / out)
    for p in stage.prompts:
        h.update(ctx.prompts.digest(p).encode())
    if stage.uses_llm:
        llm = ctx.settings.llm
        h.update(json.dumps([llm.model, llm.creative_temperature, llm.structured_temperature]).encode())
    if stage.extra_hash:
        h.update(json.dumps(stage.extra_hash(ctx), sort_keys=True, default=str).encode())
    h.update(ctx.settings.story.model_dump_json().encode())
    return h.hexdigest()


# ---- stage bookkeeping -------------------------------------------------

def _row(ctx: StoryContext, stage: str):
    return ctx.conn.execute(
        "SELECT * FROM stage_runs WHERE story_id = ? AND stage = ?", (ctx.story_id, stage)
    ).fetchone()


def _outputs_exist(ctx: StoryContext, stage: Stage) -> bool:
    return all((ctx.dir / o).exists() for o in stage.outputs)


def _clear_outputs(ctx: StoryContext, stage: Stage) -> None:
    for o in stage.outputs:
        p = ctx.dir / o
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()


def _mark(ctx: StoryContext, stage: Stage, status: str, h: str, error: str | None = None) -> None:
    c = ctx.conn
    if status == "running":
        c.execute(
            "INSERT INTO stage_runs(story_id, stage, status, input_hash, outputs, attempts, started_at) "
            "VALUES (?, ?, 'running', ?, ?, 1, ?) "
            "ON CONFLICT(story_id, stage) DO UPDATE SET status='running', input_hash=excluded.input_hash, "
            "attempts=stage_runs.attempts+1, started_at=excluded.started_at, error=NULL, finished_at=NULL",
            (ctx.story_id, stage.name, h, json.dumps(stage.outputs), db.now()),
        )
    else:
        c.execute(
            "UPDATE stage_runs SET status=?, error=?, finished_at=? WHERE story_id=? AND stage=?",
            (status, error, db.now(), ctx.story_id, stage.name),
        )
    c.commit()


# ---- approvals ---------------------------------------------------------

def _approvals(ctx: StoryContext) -> dict:
    p = ctx.dir / "approvals.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _gate_hash(ctx: StoryContext, stage: Stage) -> str:
    h = hashlib.sha256()
    for o in stage.outputs:
        _hash_path(h, ctx.dir / o)
    row = _row(ctx, stage.name)
    h.update((row["input_hash"] if row else "").encode())
    return h.hexdigest()


def is_approved(ctx: StoryContext, stage: Stage) -> bool:
    if not stage.gate or not getattr(ctx.settings.approvals, stage.gate, True):
        return True
    entry = _approvals(ctx).get(stage.gate)
    return bool(entry) and entry.get("hash") == _gate_hash(ctx, stage)


def approve(ctx: StoryContext, force: bool = False) -> str:
    """Approve the gate the story is waiting at. Returns the gate name."""
    for stage in STAGES:
        if not stage.gate:
            continue
        row = _row(ctx, stage.name)
        if not row or row["status"] != "done":
            raise ApprovalRefused(f"stage '{stage.name}' has not finished; run the story first")
        if is_approved(ctx, stage):
            continue
        if stage.name == "continuity":
            report = ctx.read_json("continuity_report.json", ContinuityReport)
            if not report.passed and not force:
                errors = [f.message for f in report.findings if f.level == "error"]
                raise ApprovalRefused(
                    "continuity check has errors; fix them or approve with --force:\n- " + "\n- ".join(errors)
                )
        approvals = _approvals(ctx)
        approvals[stage.gate] = {"approved_at": db.now(), "hash": _gate_hash(ctx, stage), "forced": force}
        ctx.write_json("approvals.json", approvals)
        ctx.conn.execute(
            "UPDATE stories SET status = ?, approved_at = ? WHERE story_id = ?",
            (f"{stage.gate}_approved", db.now(), ctx.story_id),
        )
        ctx.conn.commit()
        return stage.gate
    raise ApprovalRefused("nothing is waiting for approval")


# ---- run / reject ------------------------------------------------------

def run(ctx: StoryContext, until: str | None = None) -> RunResult:
    if not (ctx.dir / "story.json").exists():
        raise FileNotFoundError(f"no story folder for {ctx.story_id} at {ctx.dir}")
    result = RunResult(ran=[], skipped=[])
    for stage in STAGES:
        h = input_hash(ctx, stage)
        row = _row(ctx, stage.name)
        up_to_date = row and row["status"] == "done" and row["input_hash"] == h and _outputs_exist(ctx, stage)
        if up_to_date:
            result.skipped.append(stage.name)
        else:
            if row and row["input_hash"] != h:
                # Inputs changed: old outputs (including partial scene files) are stale.
                _clear_outputs(ctx, stage)
            if stage.uses_llm:
                ctx.guard.for_llm()
            if stage.uses_comfy:
                ctx.guard.for_comfyui()
            log.info("[%s] running %s", ctx.story_id, stage.name)
            _mark(ctx, stage, "running", h)
            try:
                stage.fn(ctx)
            except Exception as exc:  # recorded, then re-raised for the CLI
                _mark(ctx, stage, "failed", h, error=f"{type(exc).__name__}: {exc}")
                raise StageFailed(stage.name, exc) from exc
            _mark(ctx, stage, "done", h)
            result.ran.append(stage.name)

        if stage.gate and not is_approved(ctx, stage):
            result.waiting_gate = stage.gate
            ctx.conn.execute(
                "UPDATE stories SET status = ? WHERE story_id = ?", (f"waiting_{stage.gate}", ctx.story_id)
            )
            ctx.conn.commit()
            return result
        if until and stage.name == until:
            return result
    result.finished = True
    return result


def reject(ctx: StoryContext, stage_name: str) -> list[str]:
    """Clear a stage and everything after it so the next run redoes them."""
    if stage_name not in STAGE_INDEX:
        raise KeyError(f"unknown stage '{stage_name}'; stages are {', '.join(STAGE_INDEX)}")
    cleared = []
    approvals = _approvals(ctx)
    for stage in STAGES[STAGE_INDEX[stage_name]:]:
        _clear_outputs(ctx, stage)
        ctx.conn.execute(
            "DELETE FROM stage_runs WHERE story_id = ? AND stage = ?", (ctx.story_id, stage.name)
        )
        if stage.gate:
            approvals.pop(stage.gate, None)
        cleared.append(stage.name)
    ctx.write_json("approvals.json", approvals)
    ctx.conn.commit()
    return cleared


def status(ctx: StoryContext) -> list[dict]:
    rows = {
        r["stage"]: r
        for r in ctx.conn.execute("SELECT * FROM stage_runs WHERE story_id = ?", (ctx.story_id,))
    }
    out = []
    for stage in STAGES:
        r = rows.get(stage.name)
        state = r["status"] if r else "pending"
        if r and state == "done" and r["input_hash"] != input_hash(ctx, stage):
            state = "stale"
        out.append(
            {
                "stage": stage.name,
                "status": state,
                "attempts": r["attempts"] if r else 0,
                "error": r["error"] if r else None,
                "gate": stage.gate,
                "approved": is_approved(ctx, stage) if stage.gate and r and state == "done" else None,
            }
        )
    return out
