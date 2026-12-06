"""Command line: `mvgen ...` or `python main.py ...`."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer

from . import db
from .app import build, setup_logging
from .config import load_settings
from .kb import store
from .kb.checks import has_errors
from .comfyui.check import check_comfy
from .comfyui.client import ComfyUnavailable
from .llm.ollama import LLMError
from .media import ffmpeg
from .story import runner
from .story.models import ContinuityReport

app = typer.Typer(help="AI Multiverse Video Generator", no_args_is_help=True)
kb_app = typer.Typer(help="Knowledge base: check, import, export", no_args_is_help=True)
story_app = typer.Typer(help="Stories: create, run, approve", no_args_is_help=True)
app.add_typer(kb_app, name="kb")
app.add_typer(story_app, name="story")

ROOT_OPT = typer.Option(None, "--root", help="Project folder (default: MVGEN_ROOT or nearest folder with config/)")


def _print_issues(issues) -> None:
    for i in issues:
        typer.echo(str(i))


@app.command()
def init(root: Optional[Path] = ROOT_OPT) -> None:
    """Create folders and the database."""
    settings = load_settings(root)
    for key in ("knowledge_base", "exports", "stories", "logs"):
        settings.path(key).mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    typer.echo(f"Project ready at {settings.root}")
    typer.echo(f"Database: {settings.db_path}")
    typer.echo(f"Put your seven CSVs in {settings.path('knowledge_base')}, then run: mvgen kb check")


@app.command()
def doctor(root: Optional[Path] = ROOT_OPT) -> None:
    """Check Ollama, the model and the settings."""
    a = build(root)
    typer.echo(f"Root: {a.settings.root}")
    try:
        models = a.llm.ping()
        typer.echo(f"Ollama: reachable at {a.settings.llm.base_url}")
        if a.settings.llm.model in models:
            typer.echo(f"Model: {a.settings.llm.model} installed")
        else:
            typer.echo(f"Model: {a.settings.llm.model} NOT installed. Run: ollama pull {a.settings.llm.model}")
    except LLMError as exc:
        typer.echo(f"Ollama: {exc}")
    try:
        typer.echo(f"FFmpeg: {ffmpeg.check(a.settings.export)}")
    except ffmpeg.FFmpegError as exc:
        typer.echo(f"FFmpeg: {exc}")
    try:
        stats = a.comfy.health()
        devices = stats.get("devices") or [{}]
        vram = devices[0].get("vram_total", 0) / 2**30
        typer.echo(f"ComfyUI: reachable at {a.settings.comfyui.base_url} ({devices[0].get('name', '?')}, {vram:.1f} GB)")
        problems = check_comfy(a.settings, a.comfy, a.workflows)
        if problems:
            typer.echo("ComfyUI is missing things the workflows need:")
            for p in problems:
                typer.echo(f"  - {p}")
        else:
            typer.echo("ComfyUI: all workflow nodes and model files found")
    except ComfyUnavailable as exc:
        typer.echo(f"ComfyUI: {exc}")
    if a.settings.publishable:
        typer.echo("publishable: true -> non-commercial models will be refused")


@kb_app.command("check")
def kb_check(root: Optional[Path] = ROOT_OPT) -> None:
    """Validate the CSVs without importing."""
    settings = load_settings(root)
    tables, issues = store.check(settings)
    for name, t in tables.items():
        if not t.error:
            typer.echo(f"{name}: {len(t.rows)} rows from {t.path.name if t.path else '?'}")
    _print_issues(issues)
    if has_errors(issues):
        typer.echo("Knowledge base has errors.")
        raise typer.Exit(1) from None
    typer.echo("Knowledge base OK.")


@kb_app.command("import")
def kb_import(
    root: Optional[Path] = ROOT_OPT,
    force: bool = typer.Option(False, help="Replace previously imported seed rows"),
) -> None:
    """Validate the CSVs and load them into SQLite."""
    settings = load_settings(root)
    conn = db.connect(settings.db_path)
    try:
        issues = store.import_seed(settings, conn, force=force)
    except store.ImportRefused as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    _print_issues(issues)
    if has_errors(issues):
        typer.echo("Not imported: fix the errors above.")
        raise typer.Exit(1) from None
    n = conn.execute("SELECT COUNT(*) FROM kb_records").fetchone()[0]
    typer.echo(f"Imported {n} rows into {settings.db_path}")


@kb_app.command("export")
def kb_export(root: Optional[Path] = ROOT_OPT) -> None:
    """Write the canonical tables to data/exports/*.csv."""
    settings = load_settings(root)
    conn = db.connect(settings.db_path)
    for p in store.export(settings, conn):
        typer.echo(f"wrote {p}")


def _report_run(a, story_id: str, result: runner.RunResult) -> None:
    if result.ran:
        typer.echo(f"Ran: {', '.join(result.ran)}")
    if result.skipped:
        typer.echo(f"Up to date: {', '.join(result.skipped)}")
    if result.waiting_gate:
        ctx = a.story(story_id)
        if result.waiting_gate == "screenplay":
            report = ctx.read_json("continuity_report.json", ContinuityReport)
            typer.echo(f"\nContinuity: {'PASSED' if report.passed else 'FAILED'}")
            for f in report.findings:
                where = f" {f.scene_id}" if f.scene_id else ""
                typer.echo(f"  [{f.level}]{where} {f.check}: {f.message}")
        elif result.waiting_gate == "designs":
            typer.echo(f"\nCharacter references: {ctx.dir / 'assets' / 'characters'}")
            typer.echo(f"Shot plan: {ctx.dir / 'shots.json'}")
            typer.echo("To redo a character's look, delete its reference.png and run again before approving.")
        elif result.waiting_gate == "episode":
            report = json.loads((ctx.dir / "final_report.json").read_text(encoding="utf-8"))
            typer.echo(f"\nEpisode: {ctx.dir / report['episode']}")
            typer.echo(
                f"{report['actual_seconds']}s, {report['shots']} shots "
                f"({report['video_shots']} video, {report['still_shots']} still)"
            )
            for p in report["problems"]:
                typer.echo(f"  ! {p}")
        typer.echo(f"\nWaiting for approval of '{result.waiting_gate}'. Review {ctx.dir}, then:")
        typer.echo(f"  mvgen story approve {story_id}")
        typer.echo(f"  or: mvgen story reject {story_id} --stage <stage>")
    elif result.finished:
        typer.echo(f"\nDone. Episode: {a.story(story_id).dir / 'final' / 'episode.mp4'}")


def _run(a, story_id: str, until: Optional[str]) -> None:
    try:
        result = runner.run(a.story(story_id), until=until)
    except runner.StageFailed as exc:
        typer.echo(str(exc))
        typer.echo(f"Fix the cause and run again: mvgen story run {story_id}")
        raise typer.Exit(1) from None
    _report_run(a, story_id, result)


@story_app.command("new")
def story_new(
    root: Optional[Path] = ROOT_OPT,
    seed: Optional[int] = typer.Option(None, help="Seed for world/genre/theme selection"),
    until: Optional[str] = typer.Option(None, help="Stop after this stage"),
    verbose: bool = False,
) -> None:
    """Create a story and run it up to the first approval gate."""
    a = build(root)
    setup_logging(a.settings, verbose)
    if db.get_meta(a.conn, "seed_imported_at") is None:
        typer.echo("Import the knowledge base first: mvgen kb import")
        raise typer.Exit(1) from None
    story_id = runner.create_story(a.story, seed=seed)
    typer.echo(f"Created {story_id}")
    _run(a, story_id, until)


@story_app.command("run")
def story_run(
    story_id: str,
    root: Optional[Path] = ROOT_OPT,
    until: Optional[str] = typer.Option(None, help="Stop after this stage"),
    verbose: bool = False,
) -> None:
    """Resume a story from its last completed stage."""
    a = build(root)
    setup_logging(a.settings, verbose)
    _run(a, story_id, until)


@story_app.command("status")
def story_status(story_id: str, root: Optional[Path] = ROOT_OPT, as_json: bool = typer.Option(False, "--json")) -> None:
    """Show each stage's state."""
    a = build(root)
    rows = runner.status(a.story(story_id))
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    for r in rows:
        gate = ""
        if r["gate"]:
            gate = f"  gate '{r['gate']}': " + ("approved" if r["approved"] else "not approved")
        err = f"  error: {r['error']}" if r["error"] else ""
        typer.echo(f"{r['stage']:<12} {r['status']:<8} attempts {r['attempts']}{gate}{err}")


@story_app.command("approve")
def story_approve(
    story_id: str,
    root: Optional[Path] = ROOT_OPT,
    force: bool = typer.Option(False, help="Approve even if the continuity check has errors"),
) -> None:
    """Approve the gate the story is waiting at."""
    a = build(root)
    try:
        gate = runner.approve(a.story(story_id), force=force)
    except runner.ApprovalRefused as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    typer.echo(f"Approved '{gate}' for {story_id}. Continue with: mvgen story run {story_id}")


@story_app.command("reject")
def story_reject(
    story_id: str,
    stage: str = typer.Option(..., help="First stage to redo"),
    root: Optional[Path] = ROOT_OPT,
) -> None:
    """Clear a stage and everything after it."""
    a = build(root)
    try:
        cleared = runner.reject(a.story(story_id), stage)
    except KeyError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    typer.echo(f"Cleared: {', '.join(cleared)}. Run again with: mvgen story run {story_id}")


@story_app.command("list")
def story_list(root: Optional[Path] = ROOT_OPT) -> None:
    """List stories."""
    a = build(root)
    for r in a.conn.execute("SELECT * FROM stories ORDER BY created_at"):
        typer.echo(f"{r['story_id']}  {r['status']:<22} {r['world_id'] or '-':<10} {r['title'] or ''}")


if __name__ == "__main__":
    sys.exit(app())
