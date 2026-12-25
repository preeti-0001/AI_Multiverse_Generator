"""Command line (minimal; the web portal is the main interface): `mvgen ...` or `python main.py ...`."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import typer

from .app import build, setup_logging
from .comfyui.check import check_comfy
from .comfyui.client import ComfyUnavailable
from .llm.ollama import LLMError
from .media import ffmpeg
from .npu import detect_npu
from .store import Busy, StoreError
from .story import runner

app = typer.Typer(help="AI Multiverse Generator", no_args_is_help=True)
episode_app = typer.Typer(help="Render episodes from the command line", no_args_is_help=True)
app.add_typer(episode_app, name="episode")

ROOT_OPT = typer.Option(None, "--root", help="Project folder (default: MVGEN_ROOT or nearest folder with config/)")
EXPORT_COLLECTIONS = ("worlds", "places", "relics", "characters", "stories", "episodes", "events")


@app.callback()
def main(profile: str | None = typer.Option(None, "--profile", help="Settings profile, e.g. draft or final")) -> None:
    """Local world, story and episode studio."""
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
    """Create folders and MongoDB indexes."""
    a = _app(root)
    for key in ("library", "stories", "logs", "exports"):
        a.settings.path(key).mkdir(parents=True, exist_ok=True)
    typer.echo(f"Project ready at {a.settings.root}")
    typer.echo(f"MongoDB: {a.settings.mongo.uri} / {a.settings.mongo.database}")
    typer.echo("Next: mvgen doctor, then mvgen web")


@app.command()
def doctor(root: Path | None = ROOT_OPT) -> None:
    """Check MongoDB, the LLM (Ollama or Lemonade on the NPU), embeddings, FFmpeg and ComfyUI."""
    a = build(root)
    typer.echo(f"Root: {a.settings.root}")
    try:
        typer.echo(f"MongoDB: {a.store.ping()} at {a.settings.mongo.uri}, database '{a.settings.mongo.database}'")
    except StoreError as exc:
        typer.echo(f"MongoDB: {exc}")
    dev = detect_npu()
    typer.echo(f"NPU: {dev.name if dev else 'none found'}")
    typer.echo(f"LLM backend: {a.llm_note}")
    models: list[str] = []
    try:
        models = a.llm.ping()
        if getattr(a.llm, "backend", "ollama") == "ollama":
            ok = a.settings.llm.model in models
            typer.echo(f"Ollama: {a.settings.llm.model} " + ("installed" if ok else f"NOT installed. Run: ollama pull {a.settings.llm.model}"))
        else:
            typer.echo(f"Lemonade: {a.llm.model} ready on the NPU (Ollama not used; ComfyUI keeps the GPU)")
    except LLMError as exc:
        typer.echo(f"LLM: {exc}")
    em = a.settings.embed
    if not em.enabled:
        typer.echo("Vector memory: off (embed.enabled is false)")
    elif a.embedder and a.embedder.vector("test") is not None:
        typer.echo(f"Vector memory: {em.model} ready" + (" (CPU)" if em.on_cpu else ""))
    else:
        typer.echo(f"Vector memory: {em.model} not available. Run: ollama pull {em.model}")
    try:
        typer.echo(f"FFmpeg: {ffmpeg.check(a.settings.export)}")
    except ffmpeg.FFmpegError as exc:
        typer.echo(f"FFmpeg: {exc}")
    try:
        stats = a.comfy.health()
        gpu = (stats.get("devices") or [{}])[0]
        typer.echo(f"ComfyUI: reachable ({gpu.get('name', '?')}, {gpu.get('vram_total', 0) / 2**30:.1f} GB)")
        problems = check_comfy(a.settings, a.comfy, a.workflows)
        if problems:
            typer.echo("ComfyUI is missing things the workflows need:")
            for p in problems:
                typer.echo(f"  - {p}")
        else:
            typer.echo("ComfyUI: all workflow nodes and model files found")
    except ComfyUnavailable as exc:
        typer.echo(f"ComfyUI: {exc}")


@app.command()
def web(root: Path | None = ROOT_OPT, host: str | None = None, port: int | None = None,
        verbose: bool = False) -> None:
    """Open the studio: create worlds, write stories, render episodes."""
    import uvicorn

    from .web.server import create_app

    a = _app(root)
    setup_logging(a.settings, verbose)
    h, p = host or a.settings.web.host, port or a.settings.web.port
    typer.echo(f"Multiverse Studio: http://{h}:{p}")
    uvicorn.run(create_app(a), host=h, port=p, log_level="warning")


@app.command()
def unlock(character_id: str, root: Path | None = ROOT_OPT) -> None:
    """Allow a character's face to change again (their next pictures will show a different face)."""
    a = _app(root)
    if not a.store.character(character_id):
        typer.echo(f"{character_id} not found")
        raise typer.Exit(1)
    a.store.unlock_character(character_id)
    typer.echo(f"{character_id} unlocked.")


@app.command()
def export(root: Path | None = ROOT_OPT) -> None:
    """Write worlds, places, characters, stories and episodes to data/exports/*.json (backup)."""
    a = _app(root)
    out = a.settings.path("exports")
    out.mkdir(parents=True, exist_ok=True)
    for coll in EXPORT_COLLECTIONS:
        docs = [{k: v for k, v in d.items() if k not in ("_id", "embedding")} for d in a.store.db[coll].find({})]
        p = out / f"{coll}.json"
        p.write_text(json.dumps(docs, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        typer.echo(f"wrote {p} ({len(docs)})")


@app.command()
def reindex(root: Path | None = ROOT_OPT) -> None:
    """Embed every world, place, artifact, character, story and episode (vector memory)."""
    from .studio.worlds import index_world

    a = _app(root)
    n = sum(index_world(a, w["world_id"]) for w in a.store.worlds())
    n += a.embedder.index_many("episodes", a.store.find("episodes")) if a.embedder else 0
    typer.echo(f"embedded {n} item(s)" + ("" if a.embedder and a.embedder.available else
                                          f" — embeddings unavailable; run: ollama pull {a.settings.embed.model}"))


@episode_app.command("run")
def episode_run(episode_id: str, root: Path | None = ROOT_OPT, verbose: bool = False) -> None:
    """Render an episode whose script is approved, up to its next review gate."""
    a = _app(root)
    setup_logging(a.settings, verbose)
    try:
        res = runner.run(a.story(episode_id), progress=lambda t: typer.echo(f"  {t}"))
    except (runner.StageFailed, Busy, KeyError) as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    if res.waiting_gate:
        typer.echo(f"Waiting for review of '{res.waiting_gate}'. Open the episode in the web portal, "
                   f"or: mvgen episode approve {episode_id}")
    elif res.finished:
        typer.echo("Published.")


@episode_app.command("approve")
def episode_approve(episode_id: str, root: Path | None = ROOT_OPT) -> None:
    """Approve the gate an episode is waiting at."""
    a = _app(root)
    try:
        gate = runner.approve(a.story(episode_id))
    except runner.ApprovalRefused as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    typer.echo(f"Approved {gate}. Continue: mvgen episode run {episode_id}")


@episode_app.command("status")
def episode_status(episode_id: str, root: Path | None = ROOT_OPT) -> None:
    """Show each render stage of an episode."""
    a = _app(root)
    for r in runner.status(a.story(episode_id)):
        gate = f"  [{r['gate']}: {'approved' if r['approved'] else 'waiting'}]" if r["gate"] else ""
        typer.echo(f"{r['stage']:<16} {r['status']:<8}{gate}" + (f"  {r['error']}" if r["error"] else ""))


if __name__ == "__main__":
    sys.exit(app())
