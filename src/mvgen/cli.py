"""Command line: `mvgen ...` or `python main.py ...`."""
from __future__ import annotations

import json
import os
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
from .service import Studio
from .store import Busy, StoreError
from .story import review, runner
from .story.pipeline import STAGE_INDEX

app = typer.Typer(help="AI Multiverse Video Generator", no_args_is_help=True)
kb_app = typer.Typer(help="Knowledge base in MongoDB: seed, list, export", no_args_is_help=True)
story_app = typer.Typer(help="Stories: create, run, approve", no_args_is_help=True)
app.add_typer(kb_app, name="kb")
app.add_typer(story_app, name="story")

ROOT_OPT = typer.Option(None, "--root", help="Project folder (default: MVGEN_ROOT or nearest folder with config/)")


@app.callback()
def main(profile: str | None = typer.Option(None, "--profile", help="Settings profile, e.g. draft or final")) -> None:
    """Local multiverse story and episode generator."""
    if profile:
        os.environ["MVGEN_PROFILE"] = profile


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

def _show_packet(a, story_id: str, full: bool = True) -> review.Packet:
    pk = review.packet(a.story(story_id))
    if not pk.gate:
        return pk
    g = pk.guide
    typer.echo(f"\n=== Review {pk.gate}: {g.title} ===")
    typer.echo(g.intro)
    for sec in pk.sections:
        typer.echo(f"\n--- {sec['title']} ---")
        if sec.get("video"):
            typer.echo(f"Video: {a.settings.path_of(sec['video'])}")
        if sec.get("text"):
            text = sec["text"]
            typer.echo(text if full or len(text) < 1500 else text[:1500] + "\n... (mvgen story review to see all)")
        for label, rel in sec.get("images", []):
            typer.echo(f"  {label}: {a.settings.path_of(rel)}")
    typer.echo("\nCheck:")
    for q in g.checklist:
        typer.echo(f"  [ ] {q}")
    typer.echo(f"\nApproving: {g.approve_effect}")
    return pk


def _report_run(a, story_id: str, result: runner.RunResult, show: bool = True) -> None:
    if result.ran:
        typer.echo(f"Ran: {', '.join(result.ran)}")
    if result.skipped:
        typer.echo(f"Up to date: {', '.join(result.skipped)}")
    ctx = a.story(story_id)
    gate = result.waiting_gate
    if gate and show:
        w = ctx.read_raw("world.json")
        typer.echo(f"\nWorld: {w['world_id']} {w['world']['name']}" + (" (new)" if w["created"] else ""))
        if ctx.has("cast.json"):
            for m in ctx.cast():
                typer.echo(f"Character: {m['character_id']} {m['name']}" + (" (new)" if m["is_new"] else ""))
        _show_packet(a, story_id, full=False)
    if gate:
        typer.echo(f"\nWaiting for approval of '{gate}'. Review it: mvgen story review {story_id}")
        typer.echo(f"  approve: mvgen story approve {story_id} && mvgen story run {story_id}")
        typer.echo(f"  change:  mvgen story revise {story_id} --note \"...\" [--stage S --target T], then run again")
        typer.echo(f"  redo:    mvgen story reject {story_id} --stage <stage>")
    elif result.finished:
        typer.echo(f"\nPublished. Episode: {ctx.dir / 'final' / 'episode.mp4'}")


def _run(a, story_id: str, until: str | None, show: bool = True) -> runner.RunResult:
    try:
        result = runner.run(a.story(story_id), until=until)
    except runner.StageFailed as exc:
        typer.echo(str(exc))
        typer.echo(f"Fix the cause and run again: mvgen story run {story_id}")
        raise typer.Exit(1) from None
    except Busy as exc:
        typer.echo(f"{exc}. Only one run uses the GPU at a time; try again when it finishes.")
        raise typer.Exit(1) from None
    _report_run(a, story_id, result, show=show)
    return result


def _interactive_review(a, story_id: str) -> str:
    """Show the gate's packet and ask the reviewer. Returns approve, revise, reject or quit."""
    pk = _show_packet(a, story_id)
    if not pk.gate:
        typer.echo("Nothing is waiting for review.")
        return "quit"
    studio = Studio(a)
    while True:
        choice = typer.prompt("\n[a]pprove, [r]evise with a note, [x] reject a stage, [q]uit", default="a").strip().lower()[:1]
        if choice == "a":
            comment = typer.prompt("Comment (optional)", default="", show_default=False)
            force = False
            try:
                gate = studio.approve(story_id, comment=comment)
            except runner.ApprovalRefused as exc:
                typer.echo(str(exc))
                if not typer.confirm("Approve anyway?", default=False):
                    continue
                gate = studio.approve(story_id, force=True, comment=comment)
                force = True
            typer.echo(f"Approved '{gate}'" + (" (forced)" if force else ""))
            return "approve"
        if choice == "r":
            for i, t in enumerate(pk.targets, start=1):
                typer.echo(f"  {i}. {t['stage']}: {t['label']}")
            pick = typer.prompt("What should change? (number)", default="1")
            try:
                t = pk.targets[int(pick) - 1]
            except (ValueError, IndexError):
                typer.echo("No such item.")
                continue
            note = typer.prompt("Your note (what to change, as an instruction)")
            try:
                res = studio.revise(story_id, note, stage=t["stage"], target=t["target"])
            except (review.ReviewError, runner.ApprovalRefused) as exc:
                typer.echo(str(exc))
                continue
            typer.echo(f"Saved {res['note']['note_id']}. The next run redoes '{res['redo_from']}' and what follows.")
            if not typer.confirm("Add another note?", default=False):
                return "revise"
        elif choice == "x":
            stage = typer.prompt(f"First stage to redo ({', '.join(STAGE_INDEX)})")
            try:
                cleared = studio.reject(story_id, stage)
            except (KeyError, runner.ApprovalRefused) as exc:
                typer.echo(str(exc))
                continue
            typer.echo(f"Cleared: {', '.join(cleared)}")
            return "reject"
        elif choice == "q":
            return "quit"


@story_app.command("new")
def story_new(root: Path | None = ROOT_OPT, seed: int | None = typer.Option(None),
              until: str | None = typer.Option(None, help="Stop after this stage"),
              guided: bool = typer.Option(False, help="Ask for review at every gate until published"),
              verbose: bool = False) -> None:
    """Create a story and run it up to the first approval gate."""
    a = _app(root)
    setup_logging(a.settings, verbose)
    if not kb_seed.is_seeded(a.store):
        typer.echo("Run mvgen init first.")
        raise typer.Exit(1)
    story_id = runner.create_story(a.story, seed=seed)
    typer.echo(f"Created {story_id}")
    if guided:
        _guided(a, story_id)
    else:
        _run(a, story_id, until)


def _guided(a, story_id: str) -> None:
    while True:
        res = _run(a, story_id, None, show=False)
        if res.finished:
            return
        if _interactive_review(a, story_id) == "quit":
            typer.echo(f"Stopped. Continue later with: mvgen story guided {story_id}")
            return


@story_app.command("guided")
def story_guided(story_id: str, root: Path | None = ROOT_OPT, verbose: bool = False) -> None:
    """Run the story and ask for your review at every gate, until it is published."""
    a = _app(root)
    setup_logging(a.settings, verbose)
    _guided(a, story_id)


@story_app.command("review")
def story_review(story_id: str, root: Path | None = ROOT_OPT) -> None:
    """Show what is waiting for review with its checklist, and approve, revise or reject it."""
    a = _app(root)
    _interactive_review(a, story_id)


@story_app.command("revise")
def story_revise(story_id: str, note: str = typer.Option(..., help="What to change, as an instruction"),
                 stage: str | None = typer.Option(None, help="Stage the note is for (default: the waiting gate's)"),
                 target: str = typer.Option("", help="One item: CHAR_0001, SCENE_002, SCENE_001_SHOT_02, CHAR_0001/side"),
                 root: Path | None = ROOT_OPT) -> None:
    """Leave a reviewer note; the next run redoes that stage from its previous version plus the note."""
    a = _app(root)
    try:
        res = Studio(a).revise(story_id, note, stage=stage, target=target)
    except (review.ReviewError, runner.ApprovalRefused) as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    typer.echo(f"Saved {res['note']['note_id']} for '{res['redo_from']}'. Apply it with: mvgen story run {story_id}")


@story_app.command("notes")
def story_notes(story_id: str, root: Path | None = ROOT_OPT) -> None:
    """List reviewer notes."""
    a = _app(root)
    for n in a.store.notes(story_id):
        typer.echo(f"{n['note_id']}  {n['stage']:<16} {n['target'] or '-':<20} {n['note']}")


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
                  force: bool = typer.Option(False, help="Approve even if the continuity check has errors"),
                  comment: str = typer.Option("", help="Saved with the approval")) -> None:
    """Approve the gate the story is waiting at."""
    a = _app(root)
    try:
        gate = runner.approve(a.story(story_id), force=force, comment=comment)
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
    try:
        review.edit_artifact(a.story(story_id), name, text)
    except review.ReviewError as exc:
        typer.echo(f"Not saved: {exc}")
        raise typer.Exit(1) from None
    typer.echo(f"Saved {name}. Run: mvgen story run {story_id}")


@kb_app.command("unlock")
def kb_unlock(character_id: str, root: Path | None = ROOT_OPT) -> None:
    """Allow a character's look to change again (their next design images will show a different face)."""
    a = _app(root)
    if not a.store.character(character_id):
        typer.echo(f"{character_id} not found")
        raise typer.Exit(1)
    a.store.unlock_character(character_id)
    typer.echo(f"{character_id} unlocked. Lock it again by approving its designs.")


@app.command()
def web(root: Path | None = ROOT_OPT, host: str | None = None, port: int | None = None,
        verbose: bool = False) -> None:
    """Open the web interface: browse worlds, characters and stories; review and run stories."""
    import uvicorn

    from .web.server import create_app

    a = _app(root)
    setup_logging(a.settings, verbose)
    h, p = host or a.settings.web.host, port or a.settings.web.port
    typer.echo(f"Web interface: http://{h}:{p}")
    uvicorn.run(create_app(a), host=h, port=p, log_level="warning")


if __name__ == "__main__":
    sys.exit(app())
