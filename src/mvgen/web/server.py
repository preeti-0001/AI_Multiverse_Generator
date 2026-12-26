"""Web portal: worlds, stories and episodes as readable pages and forms (FastAPI + Jinja + htmx).

Every slow action is a background job (mvgen.service.Studio); the page shows a live job panel that
htmx polls, and reloads itself when the jobs it was waiting for are done.

Media files are served only from the asset library and the stories folder.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..app import App
from ..service import Studio, stage_names
from ..store import Busy, IdentityLocked
from ..story import review, runner
from ..studio import episodes, mapsvg, presets, stories, voices, worlds
from ..studio.stories import StepError

log = logging.getLogger(__name__)
HERE = Path(__file__).parent

ACTION_ERRORS = (StepError, review.ReviewError, runner.ApprovalRefused, Busy, IdentityLocked, KeyError, ValueError,
                 RuntimeError)


# ---- form helpers -----------------------------------------------------------------------------

def rows(form, prefix: str, fields: tuple[str, ...]) -> list[dict]:
    """Rows named prefix-<i>-<field>. A row is kept when its 'keep' box is ticked, or when it is a
    blank 'new' row that was filled in."""
    found: dict[int, dict] = {}
    for key, value in form.multi_items():
        parts = key.split("-", 2)
        if len(parts) == 3 and parts[0] == prefix and parts[1].isdigit():
            found.setdefault(int(parts[1]), {})[parts[2]] = value.strip() if isinstance(value, str) else value
    out = []
    for i in sorted(found):
        r = found[i]
        filled = any(r.get(f) for f in fields)
        if r.get("keep") or (r.get("new") and filled):
            out.append({f: r.get(f, "") for f in fields})
    return out


def obj(form, prefix: str, fields: tuple[str, ...]) -> dict:
    return {f: (form.get(f"{prefix}-{f}") or "").strip() for f in fields}


def to_int(v: Any, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def world_form(form) -> dict:
    """The world editor form as world fields."""
    cal = obj(form, "calendar", ("name", "current_year", "description"))
    cal["current_year"] = to_int(cal["current_year"])
    planets = rows(form, "planets", ("name", "description", "moons", "home"))
    for p in planets:
        p["moons"] = [m.strip() for m in p["moons"].split(",") if m.strip()]
        p["is_home_world"] = p.pop("home") == "1"
    regions = rows(form, "regions", ("name", "kind", "terrain", "description", "ruler", "x", "y"))
    for r in regions:
        r["x"], r["y"] = to_int(r["x"], 50), to_int(r["y"], 50)
    places = rows(form, "places", ("name", "kind", "region", "description", "visual", "x", "y"))
    for p in places:
        p["x"], p["y"] = to_int(p["x"], 50), to_int(p["y"], 50)
    data = {
        "name": (form.get("name") or "").strip() or (form.get("name_choice") or "").strip(),
        "summary": (form.get("summary") or "").strip(),
        "rules": [r["text"] for r in rows(form, "rules", ("text",))],
        "calendar": cal,
        "factions": rows(form, "factions", ("name", "description", "goal", "region")),
        "solar_system": {**obj(form, "sun", ("name", "description")),
                         "stars": rows(form, "stars", ("name", "description"))},
        "planets": planets,
        "main_species": obj(form, "species", ("name", "description", "appearance", "culture")),
        "other_species": rows(form, "others", ("name", "description", "appearance", "culture")),
        "regions": regions,
    }
    if form.get("has_places"):
        data["places"] = places
    if form.get("art_style"):
        data["basics"] = {k: (form.get(k) or "").strip() for k in
                          ("art_style", "art_style_note", "magic", "magic_note", "tech", "tech_second", "tech_note")}
    return data


def sheet_form(form, i: int) -> dict:
    sheet = obj(form, f"m{i}", ("name", "role", "species", "gender", "age", "appearance", "personality", "voice",
                                "history"))
    sheet["age"] = to_int(sheet["age"], 30)
    sheet["outfits"] = rows(form, f"m{i}o", ("name", "description"))
    return sheet


def create_app(a: App) -> FastAPI:
    studio = Studio(a)
    settings = a.settings
    store = a.store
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

    def present(rel: str | None) -> bool:
        return bool(rel) and settings.path_of(rel).exists()

    def fmt_seconds(s: Any) -> str:
        try:
            s = float(s)
        except (TypeError, ValueError):
            return ""
        if s < 60:
            return f"{s:.0f}s"
        if s < 3600:
            return f"{s // 60:.0f}m {s % 60:02.0f}s"
        return f"{s // 3600:.0f}h {(s % 3600) // 60:02.0f}m"

    templates.env.filters["media"] = media
    templates.env.filters["dur"] = fmt_seconds
    templates.env.tests["present"] = present
    templates.env.globals.update(
        presets=presets, terrains=worlds.TERRAINS, link_kinds=stories.LINK_KINDS, profile=settings.profile,
        stage_names=stage_names(), llm_note=a.llm_note,
    )

    def page(request: Request, name: str, **ctx: Any) -> HTMLResponse:
        ctx.setdefault("msg", request.query_params.get("msg"))
        ctx.setdefault("err", request.query_params.get("err"))
        return templates.TemplateResponse(request, name, ctx)

    def back(url: str, msg: str = "", err: str = "") -> RedirectResponse:
        sep = "&" if "?" in url else "?"
        if msg:
            url += f"{sep}msg={quote(msg)}"
        elif err:
            url += f"{sep}err={quote(err)}"
        return RedirectResponse(url, status_code=303)

    def voice_ready(c: dict) -> bool:
        return present((c.get("voice_reference") or {}).get("path"))

    def need(doc: dict | None, what: str) -> dict:
        if not doc:
            raise HTTPException(404, f"{what} not found")
        return doc

    # ---- jobs panel (polled by htmx) ---------------------------------------------------------
    @web.get("/jobs/panel", response_class=HTMLResponse)
    def jobs_panel(request: Request, targets: str = "", had: int = 0):
        ids = [t for t in targets.split(",") if t]
        active = [j for t in ids for j in store.active_jobs(t)] if ids else store.active_jobs()
        failed = []
        if ids:
            for t in ids:
                last = store.jobs(t, limit=1)
                if last and last[0]["status"] == "failed" and not active:
                    failed.append(last[0])
        cur = urlsplit(request.headers.get("HX-Current-URL", ""))
        here = (cur.path or "/") + (f"?{cur.query}" if cur.query else "")
        resp = templates.TemplateResponse(request, "_jobs.html", {"jobs": active, "failed": failed,
                                                                   "targets": targets, "here": here})
        if had and not active:
            resp.headers["HX-Refresh"] = "true"
        return resp

    # ---- jobs page: the queue, with cancel and delete ------------------------------------------
    def back_to(form, default: str = "/jobs") -> str:
        nxt = str(form.get("next") or "")
        return nxt if nxt.startswith("/") and not nxt.startswith("//") else default

    @web.get("/jobs", response_class=HTMLResponse)
    def jobs_page(request: Request):
        return page(request, "jobs.html", active=store.active_jobs(), history=store.jobs(limit=50, finished=True),
                    no_jobs_panel=True)

    @web.post("/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str, request: Request):
        url = back_to(await request.form())
        try:
            state = studio.cancel(job_id)
        except KeyError as exc:
            return back(url, err=str(exc))
        msgs = {"removed": "Job removed from the queue.",
                "stopping": "Stopping the job: it ends at its next step."}
        return back(url, msg=msgs.get(state, f"That job is already {state}."))

    @web.post("/jobs/{job_id}/delete")
    async def delete_job(job_id: str, request: Request):
        url = back_to(await request.form())
        try:
            store.delete_job(job_id)
        except (KeyError, ValueError) as exc:
            return back(url, err=str(exc))
        return back(url, msg="Job deleted.")

    @web.post("/jobs/clear")
    async def clear_jobs(request: Request):
        n = store.db.jobs.delete_many({"status": {"$nin": ["queued", "running"]}}).deleted_count
        return back("/jobs", msg=f"Deleted {n} finished job(s).")

    # ---- worlds ---------------------------------------------------------------------------
    @web.get("/", response_class=HTMLResponse)
    def index(request: Request):
        ws = store.worlds()
        for w in ws:
            w["n_stories"] = store.db.stories.count_documents({"world_id": w["world_id"]})
            w["n_characters"] = store.db.characters.count_documents({"world_id": w["world_id"]})
            w["n_places"] = store.db.places.count_documents({"world_id": w["world_id"]})
        return page(request, "index.html", worlds=ws, recent=store.jobs(limit=6))

    @web.get("/worlds/new", response_class=HTMLResponse)
    def world_new(request: Request):
        return page(request, "world_new.html")

    @web.post("/worlds/new")
    async def world_create(request: Request):
        form = await request.form()
        basics = {k: (form.get(k) or "").strip() for k in
                  ("idea", "name", "art_style", "art_style_note", "magic", "magic_note", "tech", "tech_second",
                   "tech_note")}
        if basics["art_style"] not in presets.ART_STYLE_INDEX or basics["magic"] not in presets.MAGIC_INDEX \
                or basics["tech"] not in presets.TECH_INDEX:
            return back("/worlds/new", err="Choose an art style, a magic level and a technology level.")
        wid = studio.new_world(basics)
        return back(f"/worlds/{wid}/setup")

    @web.get("/worlds/{world_id}/setup", response_class=HTMLResponse)
    def world_setup(request: Request, world_id: str):
        w = need(store.world(world_id), "world")
        places = w.get("draft_places") or store.find("places", {"world_id": world_id})
        return page(request, "world_setup.html", w=w, jobs=store.active_jobs(world_id), targets=world_id,
                    map_svg=mapsvg.render(w, places, link="#") if w.get("regions") else "")

    @web.post("/worlds/{world_id}/setup")
    async def world_setup_post(request: Request, world_id: str):
        w = need(store.world(world_id), "world")
        form = await request.form()
        action = form.get("action", "save")
        try:
            studio.save_world(world_id, world_form(form), finalize=(action == "finalize"))
            if action.startswith("suggest:"):
                section = action.split(":", 1)[1]
                studio.suggest_world(world_id, [section] if section in worlds.SECTIONS else None,
                                     note=(form.get(f"note-{section}") or form.get("note") or "").strip())
                return back(f"/worlds/{world_id}/setup", msg="Asking the AI again…")
        except ACTION_ERRORS as exc:
            return back(f"/worlds/{world_id}/setup", err=str(exc))
        if action == "finalize" or w.get("status") == "ready":
            return back(f"/worlds/{world_id}", msg="World saved." + (" Its pictures are being drawn."
                                                                       if w.get("status") != "ready" else ""))
        return back(f"/worlds/{world_id}/setup", msg="Saved.")

    @web.get("/worlds/{world_id}", response_class=HTMLResponse)
    def world_page(request: Request, world_id: str, tab: str = "map"):
        w = need(store.world(world_id), "world")
        if w.get("status") != "ready":
            return RedirectResponse(f"/worlds/{world_id}/setup", status_code=303)
        places = store.find("places", {"world_id": world_id})
        chars = store.characters(world_id)
        sts = store.stories(world_id)
        for s in sts:
            s["episodes"] = store.episodes(s["story_id"])
        return page(request, "world.html", w=w, tab=tab, places=places, characters=chars, stories=sts,
                    relics=store.find("relics", {"world_id": world_id}),
                    map_svg=mapsvg.render(w, places), events=store.events(world_id=world_id, limit=100),
                    targets=world_id)

    @web.post("/worlds/{world_id}/draw")
    def world_draw(world_id: str):
        try:
            studio.draw_world(world_id, force=True)
        except ACTION_ERRORS as exc:
            return back(f"/worlds/{world_id}", err=str(exc))
        return back(f"/worlds/{world_id}?tab=places", msg="Redrawing the style image and every place…")

    @web.post("/worlds/{world_id}/places")
    async def place_add(request: Request, world_id: str):
        form = await request.form()
        data = obj(form, "p", ("name", "kind", "region", "description", "visual"))
        if not data["name"]:
            return back(f"/worlds/{world_id}?tab=places", err="Give the place a name.")
        doc = worlds.add_place(a, world_id, data)
        try:
            studio.draw_place(doc["place_id"])
        except ACTION_ERRORS:
            pass
        return back(f"/places/{doc['place_id']}", msg="Place added; its picture is being drawn.")

    @web.post("/worlds/{world_id}/relics")
    async def relic_add(request: Request, world_id: str):
        form = await request.form()
        data = obj(form, "r", ("name", "description", "visual"))
        if not data["name"]:
            return back(f"/worlds/{world_id}?tab=places", err="Give the artifact a name.")
        worlds.add_relic(a, world_id, data)
        return back(f"/worlds/{world_id}?tab=places", msg="Artifact added.")

    # ---- places and characters ---------------------------------------------------------------
    @web.get("/places/{place_id}", response_class=HTMLResponse)
    def place_page(request: Request, place_id: str):
        p = need(store.place(place_id), "place")
        w = store.world(p["world_id"])
        used = [e for e in store.find("episodes", {"world_id": p["world_id"]})
                if any(sc.get("place_id") == place_id for sc in (e.get("script") or {}).get("scenes", []))]
        return page(request, "place.html", p=p, w=w, used=used, targets=p["world_id"],
                    map_svg=mapsvg.render(w, store.find("places", {"world_id": w["world_id"]}), highlight={place_id}))

    @web.post("/places/{place_id}")
    async def place_edit(request: Request, place_id: str):
        p = need(store.place(place_id), "place")
        form = await request.form()
        if form.get("action") == "draw":
            try:
                studio.draw_place(place_id)
            except ACTION_ERRORS as exc:
                return back(f"/places/{place_id}", err=str(exc))
            return back(f"/places/{place_id}", msg="Redrawing…")
        data = obj(form, "p", ("name", "kind", "region", "description", "visual"))
        data["x"], data["y"] = to_int(form.get("p-x"), p.get("x", 50)), to_int(form.get("p-y"), p.get("y", 50))
        store.update("places", place_id, data)
        if a.embedder:
            a.embedder.index("places", store.find("places", {"place_id": place_id})[0])
        return back(f"/places/{place_id}", msg="Saved. Redraw the picture if its look changed.")

    @web.get("/characters/{character_id}", response_class=HTMLResponse)
    def character_page(request: Request, character_id: str):
        c = need(store.character(character_id), "character")
        w = store.world(c["world_id"])
        appears = [s for s in store.stories(c["world_id"]) if any(m["character_id"] == character_id
                                                                   for m in s.get("cast") or [])]
        links = []
        if c.get("linked_from"):
            links.append(("from", store.character(c["linked_from"]["character_id"]), c["linked_from"]["kind"]))
        for l in c.get("linked_to") or []:
            links.append(("to", store.character(l["character_id"]), l["kind"]))
        return page(request, "character.html", c=c, w=w, appears=appears, links=links, targets=character_id,
                    events=store.events(character_ids=[character_id], limit=50),
                    settings_tts=settings.audio.tts_enabled)

    @web.post("/characters/{character_id}")
    async def character_edit(request: Request, character_id: str):
        c = need(store.character(character_id), "character")
        form = await request.form()
        action = form.get("action", "save")
        try:
            if action == "draw":
                studio.draw_character(character_id, force=bool(form.get("force")))
                return back(f"/characters/{character_id}", msg="Drawing…")
            if action == "redraw":
                target = (form.get("target") or "").strip()
                outfit_ids = {o["outfit_id"] for o in c.get("wardrobe") or []}
                if target not in ("portrait_face", "front") and target not in outfit_ids:
                    raise ValueError("choose a picture to redraw")
                if target in ("portrait_face", "front") and (c.get("identity") or {}).get("locked"):
                    raise ValueError(f"{c['name']}'s face is locked; unlock it to redraw the face or full body")
                desc = (form.get("description") or "").strip()
                if target in outfit_ids and desc:
                    wardrobe = c.get("wardrobe") or []
                    for o in wardrobe:
                        if o["outfit_id"] == target:
                            o["description"] = desc
                    store.update("characters", character_id, {"wardrobe": wardrobe})
                studio.redraw_character_image(character_id, target, note=form.get("note") or "",
                                              new_seed=not form.get("same_seed"))
                return back(f"/characters/{character_id}", msg="Redrawing that picture…")
            if action == "unlock":
                store.unlock_character(character_id)
                return back(f"/characters/{character_id}", msg="Unlocked: the next drawing will show a new face.")
            if action == "voice-design":
                studio.design_voice(character_id, form.get("voice-description") or "",
                                    new_seed=bool(form.get("voice-new")))
                return back(f"/characters/{character_id}", msg="Designing the voice…")
            if action == "voice-upload":
                f = form.get("voice-file")
                if f is None or isinstance(f, str) or not f.filename:
                    raise ValueError("choose an audio file to upload")
                voices.upload(a, character_id, f.filename, await f.read(), form.get("voice-transcript") or "")
                return back(f"/characters/{character_id}", msg="Voice uploaded.")
            if action == "voice-preview":
                if not voice_ready(c):
                    raise ValueError(f"{c['name']} has no voice yet; design or upload one first")
                if not (form.get("voice-line") or "").strip():
                    raise ValueError("type a line to hear")
                studio.preview_voice(character_id, form.get("voice-line") or "")
                return back(f"/characters/{character_id}", msg="Speaking the line…")
            if action == "outfit":
                name, desc = (form.get("o-name") or "").strip(), (form.get("o-description") or "").strip()
                if not desc:
                    raise ValueError("describe the outfit")
                episodes.add_outfit(a, character_id, name or "outfit", desc)
                studio.draw_character(character_id)
                return back(f"/characters/{character_id}", msg="Outfit added; its picture is being drawn.")
            data = obj(form, "c", ("name", "role", "species", "gender", "appearance", "personality", "voice", "history"))
            data["age"] = to_int(form.get("c-age"), c.get("age") or 30)
            wardrobe = c.get("wardrobe") or []
            for o in wardrobe:
                o["name"] = (form.get(f"o-{o['outfit_id']}-name") or o["name"]).strip()
                o["description"] = (form.get(f"o-{o['outfit_id']}-description") or o["description"]).strip()
            data["wardrobe"] = wardrobe
            store.update_character(character_id, data)
            if a.embedder:
                a.embedder.index("characters", store.find("characters", {"character_id": character_id})[0])
        except ACTION_ERRORS as exc:
            return back(f"/characters/{character_id}", err=str(exc))
        return back(f"/characters/{character_id}", msg="Saved.")

    # ---- stories ------------------------------------------------------------------------------
    @web.get("/worlds/{world_id}/stories/new", response_class=HTMLResponse)
    def story_new(request: Request, world_id: str):
        w = need(store.world(world_id), "world")
        return page(request, "story_new.html", w=w)

    @web.post("/worlds/{world_id}/stories/new")
    async def story_create(request: Request, world_id: str):
        form = await request.form()
        try:
            sid = studio.new_story(world_id, form.get("idea", ""), to_int(form.get("episodes"), 4),
                                   float(form.get("minutes") or 3), bool(form.get("quick")))
        except ACTION_ERRORS as exc:
            return back(f"/worlds/{world_id}/stories/new", err=str(exc))
        return back(f"/stories/{sid}")

    @web.get("/stories/{story_id}", response_class=HTMLResponse)
    def story_page(request: Request, story_id: str, step: str = ""):
        s = need(store.story(story_id), "story")
        w = store.world(s["world_id"])
        step = step if step in stories.STEPS else s.get("step", "outline")
        cast = [dict(store.character(m["character_id"]) or {}, story_role=m.get("role", "")) for m in s.get("cast") or []]
        for m in s.get("cast_proposal") or []:
            if m.get("character_id"):
                m["doc"] = store.character(m["character_id"])
            if m.get("linked_from"):
                m["source"] = store.character(m["linked_from"]["character_id"])
        prop = s.get("setting_proposal") or {"places": [], "relics": []}
        for p in prop.get("places", []):
            if p.get("place_id"):
                p["doc"] = store.place(p["place_id"])
        setting = s.get("setting") or {}
        chosen = [store.place(pid) for pid in setting.get("places", [])]
        used_ids = {m.get("character_id") for m in s.get("cast_proposal") or []}
        world_chars = [c for c in store.characters(s["world_id"]) if c["character_id"] not in used_ids]
        other_chars = [c for c in store.characters() if c["world_id"] != s["world_id"]]
        for c in other_chars:
            c["world_name"] = (store.world(c["world_id"]) or {}).get("name", "")
        chosen_ids = {p.get("place_id") for p in prop.get("places", [])}
        own_ids, kept = stories.cast_to_redesign(a, s) if s.get("cast") else ([], [])
        return page(request, "story.html", s=s, w=w, step=step, cast=cast, prop=prop,
                    redesign_names=[c["name"] for c in cast if c.get("character_id") in own_ids], redesign_kept=kept,
                    chosen_places=[p for p in chosen if p],
                    relics=store.find("relics", {"relic_id": {"$in": setting.get("relics", [])}}),
                    world_chars=world_chars, other_chars=other_chars,
                    world_places=[p for p in store.find("places", {"world_id": s["world_id"]})
                                  if p["place_id"] not in chosen_ids],
                    world_relics=store.find("relics", {"world_id": s["world_id"]}),
                    episodes=store.episodes(story_id), targets=story_id,
                    map_svg=mapsvg.render(w, [p for p in chosen if p]) if chosen else "")

    @web.post("/stories/{story_id}/delete")
    async def story_delete(request: Request, story_id: str):
        s = need(store.story(story_id), "story")
        form = await request.form()
        try:
            wid = studio.delete_story(story_id, forget=bool(form.get("forget")))
        except ACTION_ERRORS as exc:
            return back(f"/stories/{story_id}", err=str(exc))
        return back(f"/worlds/{wid}?tab=stories", msg=f"Deleted the story “{s.get('title') or 'untitled'}”.")

    @web.post("/stories/{story_id}/rewrite")
    async def story_rewrite(request: Request, story_id: str):
        need(store.story(story_id), "story")
        form = await request.form()
        step = form.get("step", "")
        try:
            removed = studio.rewrite_story(story_id, step, form.get("note", ""))
        except ACTION_ERRORS as exc:
            return back(f"/stories/{story_id}?step={step}", err=str(exc))
        if step == "cast":
            msg = "Redesigning the cast… The places, artifacts and episodes stay as they are."
        else:
            msg = "Rewriting the places and artifacts…" + (f" {len(removed)} episode(s) removed." if removed else "")
        return back(f"/stories/{story_id}?step={step}", msg=msg)

    @web.post("/stories/{story_id}/outline")
    async def story_outline(request: Request, story_id: str):
        form = await request.form()
        action = form.get("action", "save")
        url = f"/stories/{story_id}?step=outline"
        try:
            outline = obj(form, "o", ("title", "logline", "tone", "synopsis", "beginning", "middle", "ending"))
            outline["episodes"] = rows(form, "ep", ("title", "summary"))
            if form.get("o-title") is not None:
                stories.save_outline(a, story_id, outline)
            if action == "rewrite":
                studio.write_outline(story_id, form.get("note", ""))
                return back(url, msg="Rewriting the outline…")
            if action == "approve":
                studio.approve_step(story_id, "outline")
                return back(f"/stories/{story_id}?step=cast", msg="Outline approved. Choosing the cast…")
        except ACTION_ERRORS as exc:
            return back(url, err=str(exc))
        return back(url, msg="Saved.")

    @web.post("/stories/{story_id}/cast")
    async def story_cast(request: Request, story_id: str):
        s = need(store.story(story_id), "story")
        form = await request.form()
        action = form.get("action", "save")
        url = f"/stories/{story_id}?step=cast"
        try:
            members = s.get("cast_proposal") or []
            edits = [{"role": form.get(f"m{i}-role"), "sheet": sheet_form(form, i) if m["kind"] != "existing"
                      and form.get(f"m{i}-name") is not None else None} for i, m in enumerate(members)]
            stories.save_cast(a, story_id, edits)
            if action == "rechoose":
                studio.propose_cast(story_id, form.get("note", ""))
                return back(url, msg="Choosing the cast again…")
            if action.startswith("redesign:"):
                i = int(action.split(":")[1])
                studio.design_member(story_id, i, form.get(f"m{i}-note", ""))
                return back(url, msg="Redesigning…")
            if action.startswith("remove:"):
                stories.remove_member(a, story_id, int(action.split(":")[1]))
                return back(url, msg="Removed.")
            if action == "add_existing":
                stories.add_member(a, story_id, "existing", character_id=form.get("add-character", ""),
                                   role=form.get("add-role", ""))
                return back(url, msg="Added.")
            if action == "add_linked":
                i = stories.add_member(a, story_id, "linked", character_id=form.get("link-character", ""),
                                       name=form.get("link-name", ""), role=form.get("link-role", ""),
                                       link_kind=form.get("link-kind", ""))
                studio.design_member(story_id, i)
                return back(url, msg="Designing the linked character…")
            if action == "add_new":
                i = stories.add_member(a, story_id, "new", name=form.get("new-name", ""),
                                       role=form.get("new-role", ""), description=form.get("new-description", ""))
                studio.design_member(story_id, i)
                return back(url, msg="Designing the new character…")
            if action == "approve":
                studio.approve_step(story_id, "cast")
                return back(f"/stories/{story_id}?step=setting",
                            msg="Cast approved. Drawing the characters and choosing places…")
        except ACTION_ERRORS as exc:
            return back(url, err=str(exc))
        return back(url, msg="Saved.")

    @web.post("/stories/{story_id}/setting")
    async def story_setting(request: Request, story_id: str):
        s = need(store.story(story_id), "story")
        form = await request.form()
        action = form.get("action", "save")
        url = f"/stories/{story_id}?step=setting"
        try:
            prop = s.get("setting_proposal") or {"places": [], "relics": []}
            for i, p in enumerate(prop.get("places", [])):
                if p["kind"] == "new" and form.get(f"p{i}-name") is not None:
                    p.update(obj(form, f"p{i}", ("name", "kind", "region", "description", "visual")))
            for i, r in enumerate(prop.get("relics", [])):
                if r["kind"] == "new" and form.get(f"r{i}-name") is not None:
                    r.update(obj(form, f"r{i}", ("name", "description", "visual", "owner")))
            stories.save_setting(a, story_id, prop)
            if action == "rechoose":
                studio.propose_setting(story_id, form.get("note", ""))
                return back(url, msg="Choosing again…")
            if action.startswith("remove_place:"):
                stories.remove_setting_item(a, story_id, "place", int(action.split(":")[1]))
            elif action.startswith("remove_relic:"):
                stories.remove_setting_item(a, story_id, "relic", int(action.split(":")[1]))
            elif action == "add_place":
                stories.add_setting_item(a, story_id, "place", form.get("add-place", ""))
            elif action == "new_place":
                stories.add_setting_item(a, story_id, "place", **obj(form, "np", ("name", "kind", "region",
                                                                                  "description", "visual")))
            elif action == "add_relic":
                stories.add_setting_item(a, story_id, "relic", form.get("add-relic", ""))
            elif action == "new_relic":
                stories.add_setting_item(a, story_id, "relic", **obj(form, "nr", ("name", "description", "visual",
                                                                                  "owner")))
            elif action == "approve":
                studio.approve_step(story_id, "setting")
                return back(f"/stories/{story_id}?step=episodes", msg="Setting approved. The episodes are ready to write.")
        except ACTION_ERRORS as exc:
            return back(url, err=str(exc))
        return back(url, msg="Saved.")

    @web.post("/stories/{story_id}/episodes")
    async def story_add_episode(request: Request, story_id: str):
        form = await request.form()
        try:
            job = studio.add_episode(story_id, form.get("title", ""), form.get("summary", ""), form.get("wish", ""))
        except ACTION_ERRORS as exc:
            return back(f"/stories/{story_id}?step=episodes", err=str(exc))
        return back(f"/stories/{story_id}?step=episodes", msg="Suggesting the next episode…" if job else "Episode added.")

    @web.post("/stories/{story_id}/quick")
    async def story_quick(request: Request, story_id: str):
        form = await request.form()
        store.update_story(story_id, {"quick": bool(form.get("quick"))})
        return back(f"/stories/{story_id}", msg="Quick mode " + ("on." if form.get("quick") else "off."))

    # ---- episodes -----------------------------------------------------------------------------
    @web.get("/episodes/{episode_id}", response_class=HTMLResponse)
    def episode_page(request: Request, episode_id: str):
        ep = need(store.episode(episode_id), "episode")
        s = store.story(ep["story_id"])
        w = store.world(ep["world_id"])
        ids = {x["character_id"] for sc in (ep.get("script") or {}).get("scenes", []) for x in sc.get("characters", [])}
        ids |= {m["character_id"] for m in s.get("cast") or []}
        chars = {cid: store.character(cid) for cid in ids}
        pids = set((s.get("setting") or {}).get("places", [])) | {sc.get("place_id") for sc in
                                                                  (ep.get("script") or {}).get("scenes", [])}
        places = {pid: store.place(pid) for pid in pids if pid}
        render = studio.render_status(episode_id) if store.stage_run(episode_id, "import") else None
        # The spinner shows only while a script job is queued or running: a status left at "scripting"
        # by a job that failed must not hide the "Write the script" button.
        writing = any(j["kind"] == "script" for j in store.active_jobs(episode_id))
        return page(request, "episode.html", ep=ep, s=s, w=w, writing=writing,
                    chars={k: v for k, v in chars.items() if v},
                    places={k: v for k, v in places.items() if v}, render=render, targets=episode_id,
                    siblings=store.episodes(ep["story_id"]))

    @web.post("/episodes/{episode_id}/script")
    async def episode_script(request: Request, episode_id: str):
        form = await request.form()
        action = form.get("action", "write")
        url = f"/episodes/{episode_id}"
        try:
            if action == "write":
                studio.write_script(episode_id, form.get("note", ""))
                return back(url, msg="Writing the script…")
            if action in ("approve", "approve_force"):
                studio.approve_script(episode_id, force=action == "approve_force")
                return back(url, msg="Script approved. Rendering…")
            if action == "meta":
                store.update_episode(episode_id, {"title": form.get("title", ""), "summary": form.get("summary", ""),
                                                  "minutes": max(2.0, min(5.0, float(form.get("minutes") or 3)))})
                return back(url, msg="Saved.")
        except ACTION_ERRORS as exc:
            return back(url, err=str(exc))
        return back(url)

    @web.post("/episodes/{episode_id}/scenes/{index}")
    async def episode_scene(request: Request, episode_id: str, index: int):
        form = await request.form()
        action = form.get("action", "save")
        url = f"/episodes/{episode_id}#scene-{index}"
        try:
            if action in ("up", "down", "delete"):
                episodes.move_scene(a, episode_id, index, action)
                return back(f"/episodes/{episode_id}", msg="Done.")
            if action == "rewrite":
                studio.write_script(episode_id, form.get("note", ""), scene=index)
                return back(url, msg=f"Rewriting scene {index + 1}…")
            chars = []
            for k in range(to_int(form.get("n_chars"), 0) + 1):
                cid = form.get(f"c{k}-id")
                if cid and form.get(f"c{k}-keep"):
                    chars.append({"character_id": cid, "outfit_id": form.get(f"c{k}-outfit", "")})
            lines = rows(form, "l", ("character_id", "text", "emotion", "on_screen"))
            for ln in lines:
                ln["on_screen"] = ln["on_screen"] == "1"
                ln["emotion"] = ln["emotion"] or "neutral"
            episodes.save_scene(a, episode_id, index, {
                "place_id": form.get("place_id", ""), "time_of_day": form.get("time_of_day", ""), "characters": chars,
                "summary": form.get("summary", ""), "action": form.get("scene_action", ""), "dialogues": lines,
                "mood": form.get("mood", ""), "music": form.get("music", ""), "ends_with": form.get("ends_with", ""),
            })
        except ACTION_ERRORS as exc:
            return back(url, err=str(exc))
        return back(url, msg="Scene saved.")

    @web.post("/episodes/{episode_id}/render")
    async def episode_render(request: Request, episode_id: str):
        form = await request.form()
        action = form.get("action", "run")
        url = f"/episodes/{episode_id}#render"
        try:
            if action == "run":
                studio.render(episode_id)
                return back(url, msg="Rendering…")
            if action == "approve":
                gate = studio.approve_gate(episode_id, form.get("comment", ""))
                return back(url, msg=f"{gate.capitalize()} approved; rendering continues.")
            if action == "revise":
                studio.revise(episode_id, form.get("note", ""), form.get("stage", "keyframes"), form.get("target", ""))
                studio.render(episode_id)
                return back(url, msg="Note saved; re-rendering just what it touches.")
            if action == "reject":
                studio.reject(episode_id, form.get("stage", ""))
                return back(url, msg="Cleared; render again to make it fresh.")
        except ACTION_ERRORS as exc:
            return back(url, err=str(exc))
        return back(url)

    # ---- logs ---------------------------------------------------------------------------------
    @web.get("/logs", response_class=HTMLResponse)
    def logs_page(request: Request, kind: str = ""):
        rows_ = store.logs(300, kind or None)
        totals: dict[str, dict] = {}
        for r in rows_:
            t = totals.setdefault(r["label"], {"n": 0, "seconds": 0.0, "failed": 0})
            t["n"] += 1
            t["seconds"] += r.get("seconds", 0)
            t["failed"] += 0 if r.get("ok", True) else 1
        top = sorted(totals.items(), key=lambda kv: kv[1]["seconds"], reverse=True)[:12]
        return page(request, "logs.html", logs=rows_, top=top, kind=kind, jobs=store.jobs(limit=30),
                    cache=store.db.llm_cache.estimated_document_count(),
                    embed_ok=bool(a.embedder and a.embedder.available))

    # ---- files and API ------------------------------------------------------------------------
    @web.get("/files/{rel:path}")
    def files(rel: str):
        path = settings.path_of(rel).resolve()
        if not any(path.is_relative_to(r) for r in allowed_roots) or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path)

    @web.get("/api/worlds")
    def api_worlds():
        return store.worlds()

    @web.get("/api/worlds/{world_id}")
    def api_world(world_id: str):
        w = store.world(world_id)
        if not w:
            return JSONResponse({"error": "not found"}, 404)
        return {"world": w, "places": store.find("places", {"world_id": world_id}),
                "characters": store.characters(world_id), "stories": store.stories(world_id)}

    @web.get("/api/stories/{story_id}")
    def api_story(story_id: str):
        s = store.story(story_id)
        return {"story": s, "episodes": store.episodes(story_id)} if s else JSONResponse({"error": "not found"}, 404)

    @web.get("/api/episodes/{episode_id}")
    def api_episode(episode_id: str):
        ep = store.episode(episode_id)
        return ep or JSONResponse({"error": "not found"}, 404)

    @web.get("/api/jobs")
    def api_jobs():
        return store.jobs(limit=50)

    @web.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    web.state.studio = studio
    return web

