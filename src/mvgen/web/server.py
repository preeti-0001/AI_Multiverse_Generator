"""Web interface: browse worlds, characters and stories; review, revise, edit and run stories.

HTML pages for people, and the same data as JSON under /api for scripts. Every action goes
through mvgen.service.Studio, the layer the CLI uses too. Story runs happen in one background
worker (one GPU); pages refresh themselves while a run is going.

Media files are served only from the asset library and the stories folder.
"""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..app import App
from ..service import Studio, stage_names
from ..store import Busy, IdentityLocked
from ..story import review, runner

log = logging.getLogger(__name__)
HERE = Path(__file__).parent

ACTION_ERRORS = (review.ReviewError, runner.ApprovalRefused, Busy, IdentityLocked, KeyError, ValueError)


def create_app(a: App) -> FastAPI:
    studio = Studio(a)
    settings = a.settings
    allowed_roots = [settings.path("library").resolve(), settings.path("stories").resolve()]
    @asynccontextmanager
    async def lifespan(_app):
        yield
        studio.shutdown()

    web = FastAPI(title="Multiverse Studio", docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
    web.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")

    def media(rel: str | None) -> str:
        """URL for a stored relative path, with its modification time so a redrawn image refreshes."""
        if not rel:
            return ""
        path = settings.path_of(rel)
        v = int(path.stat().st_mtime) if path.exists() else 0
        return f"/files/{quote(rel)}?v={v}"

    def exists(rel: str | None) -> bool:
        return bool(rel) and settings.path_of(rel).exists()

    def pretty(obj: Any) -> str:
        return obj if isinstance(obj, str) else json.dumps(obj, indent=2, ensure_ascii=False, default=str)

    templates.env.filters["media"] = media
    templates.env.filters["pretty"] = pretty
    templates.env.tests["present"] = exists
    templates.env.globals["mode"] = settings.story.mode
    templates.env.globals["profile"] = settings.profile

    def page(request: Request, template: str, **ctx) -> HTMLResponse:
        ctx.setdefault("msg", request.query_params.get("msg", ""))
        ctx.setdefault("err", request.query_params.get("err", ""))
        return templates.TemplateResponse(request, template, ctx)

    def back(url: str, msg: str = "", err: str = "") -> RedirectResponse:
        q = f"?msg={quote(msg)}" if msg else f"?err={quote(err)}" if err else ""
        return RedirectResponse(url + q, status_code=303)

    def story_url(sid: str) -> str:
        return f"/stories/{sid}"

    # ---- files ------------------------------------------------------------------------
    @web.get("/files/{rel:path}", include_in_schema=False)
    def files(rel: str):
        path = settings.path_of(rel).resolve()
        if not any(path.is_relative_to(r) for r in allowed_roots) or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path)

    # ---- pages --------------------------------------------------------------------------
    @web.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return page(request, "index.html", worlds=studio.worlds_overview(), stories=studio.stories_overview()[:30],
                    busy=a.store.lease_holder(runner.LEASE))

    @web.get("/worlds/{world_id}", response_class=HTMLResponse)
    def world_page(request: Request, world_id: str):
        d = studio.world_detail(world_id)
        if not d:
            raise HTTPException(404, f"no world {world_id}")
        return page(request, "world.html", **d)

    @web.get("/characters/{character_id}", response_class=HTMLResponse)
    def character_page(request: Request, character_id: str):
        d = studio.character_detail(character_id)
        if not d:
            raise HTTPException(404, f"no character {character_id}")
        return page(request, "character.html", **d)

    @web.get("/stories/{story_id}", response_class=HTMLResponse)
    def story_page(request: Request, story_id: str):
        try:
            d = studio.story_detail(story_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from None
        return page(request, "story.html", stage_list=stage_names(), editable=list(review.EDITABLE), **d)

    @web.get("/stories/{story_id}/edit/{name:path}", response_class=HTMLResponse)
    def edit_page(request: Request, story_id: str, name: str):
        ctx = studio.ctx(story_id)
        if name.startswith("character:"):
            cid = name.split(":", 1)[1]
            doc = a.store.character(cid) or {}
            content = {k: doc.get(k) for k in (*review.CHAR_KEYS, "outfits")}
        elif name == "world":
            doc = ctx.store.world(ctx.read_raw("world.json")["world_id"]) or {}
            content = {k: doc.get(k) for k in review.WORLD_KEYS}
        else:
            content = ctx.read_raw(name) if ctx.has(name) else ""
        return page(request, "edit.html", story_id=story_id, name=name, content=pretty(content),
                    versions=a.store.artifact_versions(story_id, name))

    # ---- actions --------------------------------------------------------------------------
    @web.post("/stories")
    def new_story(seed: str = Form("")):
        try:
            sid = studio.new_story(int(seed) if seed.strip() else None)
            studio.submit_run(sid)
        except ACTION_ERRORS as exc:
            return back("/", err=str(exc))
        return back(story_url(sid), msg="Story created; the first run has started.")

    @web.post("/stories/{story_id}/run")
    def run_story(story_id: str, until: str = Form("")):
        try:
            studio.submit_run(story_id, until or None)
        except ACTION_ERRORS as exc:
            return back(story_url(story_id), err=str(exc))
        return back(story_url(story_id), msg="Run started.")

    @web.post("/stories/{story_id}/approve")
    def approve(story_id: str, comment: str = Form(""), force: str = Form(""), and_run: str = Form("")):
        try:
            gate = studio.approve(story_id, force=bool(force), comment=comment)
            if and_run:
                studio.submit_run(story_id)
        except ACTION_ERRORS as exc:
            return back(story_url(story_id), err=str(exc))
        return back(story_url(story_id), msg=f"Approved {gate}." + (" Run started." if and_run else ""))

    @web.post("/stories/{story_id}/revise")
    def revise(story_id: str, item: str = Form(...), note: str = Form(...), and_run: str = Form("")):
        stage, _, target = item.partition("::")
        try:
            res = studio.revise(story_id, note, stage=stage, target=target)
            if and_run:
                studio.submit_run(story_id)
        except ACTION_ERRORS as exc:
            return back(story_url(story_id), err=str(exc))
        return back(story_url(story_id), msg=f"Note {res['note']['note_id']} saved for {stage}."
                    + (" Run started." if and_run else " Run the story to apply it."))

    @web.post("/stories/{story_id}/reject")
    def reject(story_id: str, stage: str = Form(...)):
        try:
            cleared = studio.reject(story_id, stage)
        except ACTION_ERRORS as exc:
            return back(story_url(story_id), err=str(exc))
        return back(story_url(story_id), msg=f"Cleared {', '.join(cleared)}.")

    @web.post("/stories/{story_id}/edit/{name:path}")
    def save_edit(story_id: str, name: str, content: str = Form(...)):
        try:
            if name.startswith("character:"):
                studio.edit_character(story_id, name.split(":", 1)[1], json.loads(content))
            elif name == "world":
                ctx = studio.ctx(story_id)
                studio.edit_world(story_id, ctx.read_raw("world.json")["world_id"], json.loads(content))
            else:
                studio.edit_artifact(story_id, name, content)
        except json.JSONDecodeError as exc:
            return back(f"/stories/{story_id}/edit/{name}", err=f"not valid JSON: {exc}")
        except ACTION_ERRORS as exc:
            return back(f"/stories/{story_id}/edit/{name}", err=str(exc))
        return back(story_url(story_id), msg=f"Saved {name}. Run the story to update what follows.")

    @web.post("/characters/{character_id}/unlock")
    def unlock(character_id: str):
        studio.unlock(character_id)
        return back(f"/characters/{character_id}", msg="Unlocked: its next design images will show a new face.")

    # ---- JSON API --------------------------------------------------------------------------
    @web.get("/api/worlds")
    def api_worlds():
        return studio.worlds_overview()

    @web.get("/api/worlds/{world_id}")
    def api_world(world_id: str):
        return studio.world_detail(world_id) or JSONResponse({"error": "not found"}, 404)

    @web.get("/api/characters/{character_id}")
    def api_character(character_id: str):
        return studio.character_detail(character_id) or JSONResponse({"error": "not found"}, 404)

    @web.get("/api/stories")
    def api_stories():
        return studio.stories_overview()

    @web.get("/api/stories/{story_id}")
    def api_story(story_id: str):
        try:
            d = studio.story_detail(story_id)
        except KeyError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        pk = d.pop("packet")
        d["review"] = {"gate": pk.gate, "checklist": pk.guide.checklist if pk.guide else [], "targets": pk.targets}
        return d

    @web.get("/api/stories/{story_id}/artifacts/{name:path}")
    def api_artifact(story_id: str, name: str):
        try:
            return {"name": name, "content": a.store.get_artifact(story_id, name)}
        except KeyError as exc:
            return JSONResponse({"error": str(exc)}, 404)

    @web.post("/api/stories/{story_id}/actions/{action}")
    async def api_action(story_id: str, action: str, request: Request):
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        try:
            if action == "run":
                return {"job_id": studio.submit_run(story_id, body.get("until"))}
            if action == "approve":
                return {"approved": studio.approve(story_id, force=bool(body.get("force")), comment=body.get("comment", ""))}
            if action == "revise":
                return studio.revise(story_id, body.get("note", ""), stage=body.get("stage"), target=body.get("target", ""))
            if action == "reject":
                return {"cleared": studio.reject(story_id, body["stage"])}
        except ACTION_ERRORS as exc:
            return JSONResponse({"error": str(exc)}, 400)
        return JSONResponse({"error": f"unknown action {action}"}, 404)

    web.state.studio = studio
    return web
