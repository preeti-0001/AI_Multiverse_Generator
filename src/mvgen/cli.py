"""Command line: `mvgen ...` or `python main.py ...`."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

from .app import build, setup_logging
from .comfyui.check import check_comfy
from .comfyui.client import ComfyUnavailable
from .kb import export as kb_export_mod
from .kb import seed as kb_seed
from .llm.ollama import LLMError
from .media import ffmpeg
from .store import StoreError
from .story import runner
from .story.models import ContinuityReport

app = typer.Typer(help="AI Multiverse Video Generator", no_args_is_help=True)
kb_app = typer.Typer(help="Knowledge base in MongoDB: seed, list, export", no_args_is_help=True)
story_app = typer.Typer(help="Stories: create, run, approve", no_args_is_help=True)
app.add_typer(kb_app, name="kb")
app.add_typer(story_app, name="story")

ROOT_OPT = typer.Option(None, "--root", help="Project folder (default: MVGEN_ROOT or nearest folder with config/)")


def _app(root):
    try:
        a = build(root)
        a.store.ping()
        return a
    except StoreError as exc:
        typer.echo(f"{exc}\nStart MongoDB (see docs/COMFYUI_SETUP.md) or set MONGODB_URI in .env.")
        raise typer.Exit(1) from None


@app.command()
def init(root: Path | None = ROOT_OPT) -> None:
    """Create folders, MongoDB indexes, and load the seed genres/themes/ideas/rules."""
    a = _app(root)
    for key in ("library", "stories", "logs", "exports"):
        a.settings.path(key).mkdir(parents=True, exist_ok=True)
    counts = kb_seed.seed(a.store)
    typer.echo(f"Project ready at {a.settings.root}")
    typer.echo(f"MongoDB: {a.settings.mongo.uri} / {a.settings.mongo.database}")
    typer.echo("Seeded: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    typer.echo("No worlds or characters yet: the first story creates them. Next: mvgen doctor")


@app.command()
def doctor(root: Path | None = ROOT_OPT) -> None:
    """Check MongoDB, Ollama, FFmpeg and ComfyUI (nodes and model files)."""
    a = build(root)
    typer.echo(f"Root: {a.settings.root}")
    try:
        typer.echo(f"MongoDB: {a.store.ping()} at {a.settings.mongo.uri}, database '{a.settings.mongo.database}'"
                   + ("" if kb_seed.is_seeded(a.store) else " (not seeded yet: run mvgen init)"))
    except StoreError as exc:
        typer.echo(f"MongoDB: {exc}")
    try:
        models = a.llm.ping()
        ok = a.settings.llm.model in models
        typer.echo(f"Ollama: {a.settings.llm.model} " + ("installed" if ok else f"NOT installed. Run: ollama pull {a.settings.llm.model}"))
    except LLMError as exc:
        typer.echo(f"Ollama: {exc}")
    try:
        typer.echo(f"FFmpeg: {ffmpeg.check(a.settings.export)}")
    except ffmpeg.FFmpegError as exc:
        typer.echo(f"FFmpeg: {exc}")
    try:
        stats = a.comfy.health()
        dev = (stats.get("devices") or [{}])[0]
        typer.echo(f"ComfyUI: reachable ({dev.get('name', '?')}, {dev.get('vram_total', 0) / 2**30:.1f} GB)")
        problems = check_comfy(a.settings, a.comfy, a.workflows)
        if problems:
            typer.echo("ComfyUI is missing things the workflows need:")
            for p in problems:
                typer.echo(f"  - {p}")
        else:
            typer.echo("ComfyUI: all workflow nodes and model files found")
    except ComfyUnavailable as exc:
        typer.echo(f"ComfyUI: {exc}")


# ---- knowledge base ------------------------------------------------------------------

@kb_app.command("seed")
def kb_seed_cmd(root: Path | None = ROOT_OPT, force: bool = typer.Option(False, help="Overwrite seed rows")) -> None:
    """Load genres, themes, ideas, planner steps and global rules."""
    a = _app(root)
    counts = kb_seed.seed(a.store, force=force)
    typer.echo("Seeded: " + ", ".join(f"{k} {v}" for k, v in counts.items()))


@kb_app.command("worlds")
def kb_worlds(root: Path | None = ROOT_OPT) -> None:
    """List worlds (canon and draft)."""
    a = _app(root)
    for w in a.store.db.worlds.find({}).sort("world_id", 1):
        typer.echo(f"{w['world_id']}  {w.get('canon_status', ''):<6} {w['name']:<28} {w.get('image_location', '')}")


@kb_app.command("characters")
def kb_characters(root: Path | None = ROOT_OPT, world: str | None = None) -> None:
    """List characters."""
    a = _app(root)
    q = {"world_id": world} if world else {}
    for c in a.store.db.characters.find(q).sort("character_id", 1):
        typer.echo(f"{c['character_id']}  {c.get('canon_status', ''):<6} {c['world_id']:<11} {c['name']:<24} "
                   f"{c.get('status', ''):<6} {c.get('image_location', '')}")


@kb_app.command("show")
def kb_show(item_id: str, root: Path | None = ROOT_OPT) -> None:
    """Show one world or character as JSON."""
    a = _app(root)
    doc = a.store.world(item_id) or a.store.character(item_id)
    if not doc:
        typer.echo(f"{item_id} not found")
        raise typer.Exit(1)
    typer.echo(json.dumps(doc, indent=2, ensure_ascii=False, default=str))


@kb_app.command("export")
def kb_export(root: Path | None = ROOT_OPT) -> None:
    """Write every knowledge-base collection to data/exports/kb/*.json."""
    a = _app(root)
    for p in kb_export_mod.export_kb(a.store, a.settings.path("exports") / "kb"):
        typer.echo(f"wrote {p}")


# ---- stories ---------------------------------------------------------------------------

def _report_run(a, story_id: str, result: runner.RunResult) -> None:
    if result.ran:
        typer.echo(f"Ran: {', '.join(result.ran)}")
    if result.skipped:
        typer.echo(f"Up to date: {', '.join(result.skipped)}")
    ctx = a.story(story_id)
    gate = result.waiting_gate
    if gate == "screenplay":
        w = ctx.read_raw("world.json")
        typer.echo(f"\nWorld: {w['world_id']} {w['world']['name']}" + (" (new)" if w["created"] else ""))
        for m in ctx.cast():
            typer.echo(f"Character: {m['character_id']} {m['name']}" + (" (new)" if m["is_new"] else ""))
        report = ctx.read_json("continuity_report.json", ContinuityReport)
        typer.echo(f"\nContinuity: {'PASSED' if report.passed else 'FAILED'}")
        for f in report.findings:
            typer.echo(f"  [{f.level}]{' ' + f.scene_id if f.scene_id else ''} {f.check}: {f.message}")
        typer.echo(f"Read it with: mvgen story export {story_id}")
    elif gate == "designs":
        wd = ctx.read_raw("world_design.json")
        typer.echo(f"\nWorld images: {a.settings.path_of(wd['folder'])}")
        for cid, info in ctx.read_raw("character_design.json").items():
            typer.echo(f"Character {cid}: {a.settings.path_of(info['folder'])}")
        typer.echo("To redo an image, delete it and run again before approving.")
    elif gate == "episode":
        report = ctx.read_raw("final_report.json")
        typer.echo(f"\nEpisode: {a.settings.path_of(report['episode'])}")
        typer.echo(f"{report['actual_seconds']}s, {report['shots']} shots ({report['video_shots']} video, "
                   f"{report['still_shots']} still), {report['dialogue_lines']} spoken lines, {report['music_cues']} music cues")
        for p in report["problems"]:
            typer.echo(f"  ! {p}")
        typer.echo("Approving makes this story's new world and characters canon.")
    if gate:
        typer.echo(f"\nWaiting for approval of '{gate}'. Then: mvgen story approve {story_id} && mvgen story run {story_id}")
        typer.echo(f"Or redo from a stage: mvgen story reject {story_id} --stage <stage>")
    elif result.finished:
        typer.echo(f"\nPublished. Episode: {ctx.dir / 'final' / 'episode.mp4'}")


def _run(a, story_id: str, until: str | None) -> None:
    try:
        result = runner.run(a.story(story_id), until=until)
    except runner.StageFailed as exc:
        typer.echo(str(exc))
        typer.echo(f"Fix the cause and run again: mvgen story run {story_id}")
        raise typer.Exit(1) from None
    _report_run(a, story_id, result)


@story_app.command("new")
def story_new(root: Path | None = ROOT_OPT, seed: int | None = typer.Option(None),
              until: str | None = typer.Option(None, help="Stop after this stage"), verbose: bool = False) -> None:
    """Create a story and run it up to the first approval gate."""
    a = _app(root)
    setup_logging(a.settings, verbose)
    if not kb_seed.is_seeded(a.store):
        typer.echo("Run mvgen init first.")
        raise typer.Exit(1)
    story_id = runner.create_story(a.story, seed=seed)
    typer.echo(f"Created {story_id}")
    _run(a, story_id, until)


@story_app.command("run")
def story_run(story_id: str, root: Path | None = ROOT_OPT,
              until: str | None = typer.Option(None, help="Stop after this stage"), verbose: bool = False) -> None:
    """Resume a story from its last completed stage."""
    a = _app(root)
    setup_logging(a.settings, verbose)
    _run(a, story_id, until)


@story_app.command("status")
def story_status(story_id: str, root: Path | None = ROOT_OPT) -> None:
    """Show each stage's state."""
    a = _app(root)
    for r in runner.status(a.story(story_id)):
        gate = f"  gate '{r['gate']}': " + ("approved" if r["approved"] else "not approved") if r["gate"] else ""
        err = f"  error: {r['error']}" if r["error"] else ""
        typer.echo(f"{r['stage']:<17} {r['status']:<8} attempts {r['attempts']}{gate}{err}")


@story_app.command("approve")
def story_approve(story_id: str, root: Path | None = ROOT_OPT,
                  force: bool = typer.Option(False, help="Approve even if the continuity check has errors")) -> None:
    """Approve the gate the story is waiting at."""
    a = _app(root)
    try:
        gate = runner.approve(a.story(story_id), force=force)
    except runner.ApprovalRefused as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    typer.echo(f"Approved '{gate}' for {story_id}. Continue with: mvgen story run {story_id}")


@story_app.command("reject")
def story_reject(story_id: str, stage: str = typer.Option(..., help="First stage to redo"),
                 root: Path | None = ROOT_OPT) -> None:
    """Clear a stage and everything after it (draft worlds/characters made by those stages are deleted)."""
    a = _app(root)
    try:
        cleared = runner.reject(a.story(story_id), stage)
    except (KeyError, runner.ApprovalRefused) as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    typer.echo(f"Cleared: {', '.join(cleared)}. Run again with: mvgen story run {story_id}")


@story_app.command("list")
def story_list(root: Path | None = ROOT_OPT) -> None:
    """List stories."""
    a = _app(root)
    for s in a.store.stories():
        typer.echo(f"{s['story_id']}  {s.get('status', ''):<22} {s.get('world_id') or '-':<11} {s.get('title') or ''}")


@story_app.command("export")
def story_export(story_id: str, root: Path | None = ROOT_OPT) -> None:
    """Write the story's JSON and Markdown from MongoDB to data/exports/<STORY_ID>/ to read them."""
    a = _app(root)
    out = a.settings.path("exports") / story_id
    for p in kb_export_mod.export_story(a.store, story_id, out):
        typer.echo(f"wrote {p}")


@story_app.command("show")
def story_show(story_id: str, name: str, root: Path | None = ROOT_OPT) -> None:
    """Print one artifact, e.g. plan.json or premise.md."""
    a = _app(root)
    content = a.store.get_artifact(story_id, name)
    typer.echo(content if isinstance(content, str) else json.dumps(content, indent=2, ensure_ascii=False))


@story_app.command("put")
def story_put(story_id: str, name: str, file: Path, root: Path | None = ROOT_OPT) -> None:
    """Replace an artifact with an edited file; stages after it re-run on the next `story run`."""
    a = _app(root)
    text = file.read_text(encoding="utf-8")
    a.store.put_artifact(story_id, name, json.loads(text) if name.endswith(".json") else text)
    typer.echo(f"Saved {name}. Run: mvgen story run {story_id}")


if __name__ == "__main__":
    sys.exit(app())
