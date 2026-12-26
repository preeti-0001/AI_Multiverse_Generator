"""Prompt Studio web app: FastAPI + Jinja + htmx.

Pages read the world from the store and build prompt packs on the fly. Anything that calls the AI
runs as a background job; the page polls the job panel and reloads when the job ends.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import design as D
from .. import export, packs
from ..config import Settings, load_settings
from ..jobs import JobRunner
from ..llm import LLM, LLMError, make_llm
from ..models import CastEntry, Character, CharacterOut, Episode, Line, NamedText, Place, Project, Story, Voice
from ..prompts import PromptLibrary
from ..store import Store, StoreError

HERE = Path(__file__).parent

STYLES = ["Anime (2D cel shading)", "3D animated film (Pixar-like)", "Painterly fantasy illustration",
          "Realistic cinematic", "Comic book ink and colour", "Watercolour storybook", "Pixel art", "Claymation"]
GENRES = ["Fantasy", "Science fiction", "Cyberpunk", "Steampunk", "Post-apocalyptic", "Mythology", "Mystery",
          "Slice of life", "Horror", "Romance", "Adventure", "Wuxia / xianxia"]
LEVELS = ["none", "low", "medium", "high"]
TECH = ["stone age", "bronze age", "medieval", "renaissance", "industrial", "modern", "near future", "far future"]


class _BrokenLLM:
    """Stands in when the configured AI can't start, so the app still opens and says why."""

    def __init__(self, error: Exception):
        self.error, self.name = error, "AI unavailable"

    def structured(self, messages, model):
        raise LLMError(str(self.error))

    def check(self) -> str:
        raise LLMError(str(self.error))


def _lines(text: str) -> list[str]:
    return [x.strip(" -•\t") for x in (text or "").splitlines() if x.strip(" -•\t")]


def _named(text: str) -> list[NamedText]:
    out = []
    for row in _lines(text):
        name, _, desc = row.partition(":")
        out.append(NamedText(name=name.strip(), description=desc.strip()))
    return out


def _named_text(items: list[NamedText]) -> str:
    return "\n".join(f"{x.name}: {x.description}" for x in items)


def create_app(settings: Settings | None = None, llm: LLM | None = None, sync_jobs: bool = False) -> FastAPI:
    s = settings or load_settings()
    store = Store(s.data_dir)
    if llm is None:
        try:
            llm = make_llm(s)
        except LLMError as exc:
            llm = _BrokenLLM(exc)
    studio = D.Studio(settings=s, store=store, llm=llm, prompts=PromptLibrary(s.prompts_dir))
    jobs = JobRunner(sync=sync_jobs)
    aspect = s.app.aspect
    max_bytes = s.app.max_upload_mb * 1024 * 1024

    app = FastAPI(title="Prompt Studio")
    app.state.studio, app.state.jobs = studio, jobs
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    tpl = Jinja2Templates(directory=HERE / "templates")
    tpl.env.globals.update(packs=packs, aspect=aspect, llm_name=llm.name, provider=s.provider)
    tpl.env.filters["named_text"] = _named_text

    def page(request: Request, name: str, **ctx) -> HTMLResponse:
        ctx.setdefault("msg", request.query_params.get("msg", ""))
        ctx.setdefault("err", request.query_params.get("err", ""))
        return tpl.TemplateResponse(request, name, ctx)

    def go(url: str, msg: str = "", err: str = "") -> RedirectResponse:
        if msg or err:
            url += ("&" if "?" in url else "?") + ("msg=" + quote(msg) if msg else "err=" + quote(err))
        return RedirectResponse(url, status_code=303)

    def back(request: Request, fallback: str) -> str:
        ref = request.headers.get("referer", "")
        path = urlparse(ref).path if ref else ""
        return path if path.startswith("/w/") else fallback

    def job(pid: str, label: str, url: str, fn) -> RedirectResponse:
        j = jobs.submit(label, pid, fn)
        if j.status == "error":
            return go(url, err=f"{label} failed: {j.error}")
        return go(url, msg=f"{label}: done") if j.status == "done" else go(url)

    @app.exception_handler(KeyError)
    async def not_found(request: Request, exc: KeyError):
        return PlainTextResponse(f"Not found: {exc}", status_code=404)

    @app.exception_handler(StoreError)
    async def bad_request(request: Request, exc: StoreError):
        return PlainTextResponse(str(exc), status_code=400)

    # ------------------------------------------------------------ home & world
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return page(request, "home.html", worlds=store.list(), styles=STYLES, genres=GENRES, levels=LEVELS, tech=TECH)

    @app.post("/worlds")
    def create_world(title: str = Form(""), style: str = Form(...), genre: str = Form(...), magic: str = Form("medium"),
                     tech: str = Form("medieval"), idea: str = Form("")):
        p = Project(title=title.strip(), style=style, genre=genre, magic=magic, tech=tech, idea=idea.strip())
        store.save(p)
        return job(p.id, "Design world and places", f"/w/{p.id}", lambda: D.design_world(studio, p.id))

    @app.get("/w/{pid}", response_class=HTMLResponse)
    def world(request: Request, pid: str):
        return page(request, "world.html", p=store.get(pid))

    @app.post("/w/{pid}/design")
    def world_design(pid: str, note: str = Form("")):
        return job(pid, "Re-design world", f"/w/{pid}", lambda: D.design_world(studio, pid, note))

    @app.post("/w/{pid}/edit")
    def world_edit(pid: str, name: str = Form(""), logline: str = Form(""), overview: str = Form(""), rules: str = Form(""),
                   factions: str = Form(""), species: str = Form(""), look: str = Form(""), palette: str = Form("")):
        with store.edit(pid) as p:
            w = p.world
            w.name, w.logline, w.overview, w.look, w.palette = name.strip(), logline.strip(), overview.strip(), look.strip(), palette.strip()
            w.rules, w.factions, w.species = _lines(rules), _named(factions), _named(species)
        return go(f"/w/{pid}", msg="World saved")

    @app.post("/w/{pid}/delete")
    def world_delete(pid: str):
        store.delete(pid)
        return go("/", msg="World deleted")

    # ------------------------------------------------------------ places
    @app.post("/w/{pid}/places/suggest")
    def places_suggest(pid: str, count: int = Form(4), note: str = Form("")):
        count = max(1, min(10, count))
        return job(pid, f"Suggest {count} places", f"/w/{pid}#places", lambda: D.suggest_places(studio, pid, count, note))

    @app.post("/w/{pid}/places/add")
    def place_add(pid: str, name: str = Form(...), kind: str = Form(""), description: str = Form(""), mood: str = Form(""),
                  visual: str = Form("")):
        with store.edit(pid) as p:
            pl = Place(name=name.strip(), kind=kind.strip(), description=description.strip(), mood=mood.strip(), visual=visual.strip())
            p.places.append(pl)
        return go(f"/w/{pid}/p/{pl.id}", msg="Place added")

    @app.get("/w/{pid}/p/{plid}", response_class=HTMLResponse)
    def place(request: Request, pid: str, plid: str):
        p = store.get(pid)
        pl = p.place(plid)
        if pl is None:
            raise KeyError(plid)
        return page(request, "place.html", p=p, pl=pl)

    @app.post("/w/{pid}/p/{plid}/edit")
    def place_edit(pid: str, plid: str, name: str = Form(...), kind: str = Form(""), description: str = Form(""),
                   mood: str = Form(""), visual: str = Form("")):
        with store.edit(pid) as p:
            pl = p.place(plid)
            if pl is None:
                raise KeyError(plid)
            pl.name, pl.kind, pl.description, pl.mood, pl.visual = name.strip(), kind.strip(), description.strip(), mood.strip(), visual.strip()
        return go(f"/w/{pid}/p/{plid}", msg="Place saved")

    @app.post("/w/{pid}/p/{plid}/delete")
    def place_delete(pid: str, plid: str):
        with store.edit(pid) as p:
            p.places = [x for x in p.places if x.id != plid]
        return go(f"/w/{pid}#places", msg="Place deleted")

    # ------------------------------------------------------------ characters
    @app.post("/w/{pid}/characters/add")
    def character_add(pid: str, name: str = Form(...), role: str = Form(""), brief: str = Form(""), design: str = Form("")):
        with store.edit(pid) as p:
            c = Character(name=name.strip(), role=role.strip(), brief=brief.strip())
            p.characters.append(c)
        if design:
            return job(pid, f"Design {c.name}", f"/w/{pid}/c/{c.id}", lambda: D.design_character(studio, pid, c.id))
        return go(f"/w/{pid}/c/{c.id}", msg="Character added")

    @app.get("/w/{pid}/c/{cid}", response_class=HTMLResponse)
    def character(request: Request, pid: str, cid: str):
        p = store.get(pid)
        c = p.character(cid)
        if c is None:
            raise KeyError(cid)
        stories = [(st, e) for st in p.stories for e in st.cast if e.character_id == cid]
        return page(request, "character.html", p=p, c=c, stories=stories)

    @app.post("/w/{pid}/c/{cid}/design")
    def character_design(pid: str, cid: str, note: str = Form("")):
        return job(pid, "Design character", f"/w/{pid}/c/{cid}", lambda: D.design_character(studio, pid, cid, note))

    @app.post("/w/{pid}/c/{cid}/edit")
    def character_edit(pid: str, cid: str, name: str = Form(...), role: str = Form(""), brief: str = Form(""),
                       species: str = Form(""), age: str = Form(""), summary: str = Form(""), appearance: str = Form(""),
                       personality: str = Form(""), history: str = Form(""), mannerisms: str = Form(""),
                       expressions: str = Form(""), outfits: str = Form(""), v_gender: str = Form(""), v_age: str = Form(""),
                       v_pitch: str = Form(""), v_pace: str = Form(""), v_accent: str = Form(""), v_texture: str = Form(""),
                       v_description: str = Form(""), v_sample: str = Form("")):
        with store.edit(pid) as p:
            c = p.character(cid)
            if c is None:
                raise KeyError(cid)
            c.name, c.role, c.brief = name.strip(), role.strip(), brief.strip()
            if c.design is not None or appearance.strip():
                c.design = CharacterOut(
                    species=species.strip(), age=age.strip(), summary=summary.strip(), appearance=appearance.strip(),
                    personality=personality.strip(), history=history.strip(), mannerisms=mannerisms.strip(),
                    expressions=_lines(expressions), outfits=_named(outfits),
                    voice=Voice(gender=v_gender.strip(), age=v_age.strip(), pitch=v_pitch.strip(), pace=v_pace.strip(),
                                accent=v_accent.strip(), texture=v_texture.strip(), description=v_description.strip(),
                                sample_line=v_sample.strip()))
        return go(f"/w/{pid}/c/{cid}", msg="Character saved")

    @app.post("/w/{pid}/c/{cid}/delete")
    def character_delete(pid: str, cid: str):
        with store.edit(pid) as p:
            p.characters = [x for x in p.characters if x.id != cid]
            for st in p.stories:
                st.cast = [e for e in st.cast if e.character_id != cid]
        return go(f"/w/{pid}#characters", msg="Character deleted")

    # ------------------------------------------------------------ stories
    @app.post("/w/{pid}/stories")
    def story_create(pid: str, idea: str = Form(...), title: str = Form(""), episodes: int = Form(3)):
        with store.edit(pid) as p:
            st = Story(title=title.strip(), idea=idea.strip(), episodes_wanted=max(1, min(12, episodes)))
            p.stories.append(st)
        return job(pid, "Outline story", f"/w/{pid}/s/{st.id}", lambda: D.outline_story(studio, pid, st.id))

    @app.get("/w/{pid}/s/{sid}", response_class=HTMLResponse)
    def story(request: Request, pid: str, sid: str):
        p = store.get(pid)
        st = D.story_or_404(p, sid)
        cast = [p.character(e.character_id) for e in st.cast]
        designed = bool(cast) and all(c is not None and c.design is not None for c in cast)
        return page(request, "story.html", p=p, st=st, cast_designed=designed)

    @app.post("/w/{pid}/s/{sid}/outline")
    def story_outline(pid: str, sid: str, note: str = Form(""), episodes: int = Form(0)):
        if episodes:
            with store.edit(pid) as p:
                D.story_or_404(p, sid).episodes_wanted = max(1, min(12, episodes))
        return job(pid, "Outline story", f"/w/{pid}/s/{sid}", lambda: D.outline_story(studio, pid, sid, note))

    @app.post("/w/{pid}/s/{sid}/cast")
    def story_cast(pid: str, sid: str, note: str = Form("")):
        return job(pid, "Choose cast", f"/w/{pid}/s/{sid}#cast", lambda: D.cast_story(studio, pid, sid, note))

    @app.post("/w/{pid}/s/{sid}/design-cast")
    def story_design_cast(pid: str, sid: str):
        return job(pid, "Design every cast member", f"/w/{pid}/s/{sid}#cast", lambda: D.design_cast(studio, pid, sid))

    @app.post("/w/{pid}/s/{sid}/edit")
    def story_edit(pid: str, sid: str, title: str = Form(""), logline: str = Form(""), synopsis: str = Form(""), idea: str = Form("")):
        with store.edit(pid) as p:
            st = D.story_or_404(p, sid)
            st.title, st.logline, st.synopsis, st.idea = title.strip(), logline.strip(), synopsis.strip(), idea.strip()
        return go(f"/w/{pid}/s/{sid}", msg="Story saved")

    @app.post("/w/{pid}/s/{sid}/cast/add")
    def story_cast_add(pid: str, sid: str, character_id: str = Form(...), role: str = Form("")):
        with store.edit(pid) as p:
            st = D.story_or_404(p, sid)
            if p.character(character_id) and all(e.character_id != character_id for e in st.cast):
                st.cast.append(CastEntry(character_id=character_id, role=role.strip()))
        return go(f"/w/{pid}/s/{sid}#cast")

    @app.post("/w/{pid}/s/{sid}/cast/{cid}/remove")
    def story_cast_remove(pid: str, sid: str, cid: str):
        with store.edit(pid) as p:
            st = D.story_or_404(p, sid)
            st.cast = [e for e in st.cast if e.character_id != cid]
        return go(f"/w/{pid}/s/{sid}#cast")

    @app.post("/w/{pid}/s/{sid}/episodes/add")
    def episode_add(pid: str, sid: str, title: str = Form(""), summary: str = Form("")):
        with store.edit(pid) as p:
            st = D.story_or_404(p, sid)
            n = max((e.number for e in st.episodes), default=0) + 1
            ep = Episode(number=n, title=title.strip() or f"Episode {n}", summary=summary.strip())
            st.episodes.append(ep)
        return go(f"/w/{pid}/s/{sid}/e/{ep.id}", msg="Episode added")

    @app.post("/w/{pid}/s/{sid}/delete")
    def story_delete(pid: str, sid: str):
        with store.edit(pid) as p:
            p.stories = [x for x in p.stories if x.id != sid]
        return go(f"/w/{pid}#stories", msg="Story deleted")

    # ------------------------------------------------------------ episodes
    @app.get("/w/{pid}/s/{sid}/e/{eid}", response_class=HTMLResponse)
    def episode(request: Request, pid: str, sid: str, eid: str):
        p = store.get(pid)
        return page(request, "episode.html", p=p, st=D.story_or_404(p, sid), ep=D.episode_or_404(p, sid, eid))

    @app.get("/w/{pid}/s/{sid}/e/{eid}/storyboard", response_class=HTMLResponse)
    def storyboard(request: Request, pid: str, sid: str, eid: str):
        p = store.get(pid)
        ep = D.episode_or_404(p, sid, eid)
        shots = [sh for sc in ep.scenes for sh in sc.shots]
        counts = {
            "scenes": len(ep.scenes), "shots": len(shots), "seconds": sum(sh.duration for sh in shots),
            "stills": sum("still" in sh.uploads for sh in shots), "clips": sum("clip" in sh.uploads for sh in shots),
            "lines": sum(len(sc.lines) for sc in ep.scenes),
            "voiced": sum(f"line_{i}" in sc.uploads for sc in ep.scenes for i in range(len(sc.lines))),
            "music": sum("music" in sc.uploads for sc in ep.scenes),
        }
        return page(request, "storyboard.html", p=p, st=D.story_or_404(p, sid), ep=ep, c=counts)

    @app.post("/w/{pid}/s/{sid}/e/{eid}/edit")
    def episode_edit(pid: str, sid: str, eid: str, title: str = Form(""), summary: str = Form("")):
        with store.edit(pid) as p:
            ep = D.episode_or_404(p, sid, eid)
            ep.title, ep.summary = title.strip(), summary.strip()
        return go(f"/w/{pid}/s/{sid}/e/{eid}", msg="Episode saved")

    @app.post("/w/{pid}/s/{sid}/e/{eid}/script")
    def episode_script(pid: str, sid: str, eid: str, scenes: int = Form(4), note: str = Form("")):
        scenes = max(1, min(12, scenes))
        return job(pid, "Write script", f"/w/{pid}/s/{sid}/e/{eid}", lambda: D.write_script(studio, pid, sid, eid, scenes, note))

    @app.post("/w/{pid}/s/{sid}/e/{eid}/shots")
    def episode_shots(pid: str, sid: str, eid: str, scene_id: str = Form(""), note: str = Form("")):
        label = "Plan shots for the scene" if scene_id else "Plan shots for every scene"
        url = f"/w/{pid}/s/{sid}/e/{eid}" + (f"#scene-{scene_id}" if scene_id else "")
        return job(pid, label, url, lambda: D.plan_shots(studio, pid, sid, eid, scene_id, note))

    @app.post("/w/{pid}/s/{sid}/e/{eid}/scene/{scid}/edit")
    def scene_edit(pid: str, sid: str, eid: str, scid: str, place_name: str = Form(""), time_of_day: str = Form(""),
                   action: str = Form(""), lines: str = Form("")):
        with store.edit(pid) as p:
            sc = next((x for x in D.episode_or_404(p, sid, eid).scenes if x.id == scid), None)
            if sc is None:
                raise KeyError(scid)
            by_name = {c.name.strip().lower(): c.id for c in p.characters}
            parsed = []
            for row in _lines(lines):
                # "Name (emotion): text"  or  "Name: text"
                who, _, text = row.partition(":")
                emotion = ""
                if "(" in who and who.rstrip().endswith(")"):
                    who, _, emotion = who.rstrip()[:-1].partition("(")
                who = who.strip()
                parsed.append(Line(speaker_id=by_name.get(who.lower(), who), emotion=emotion.strip(), text=text.strip()))
            sc.time_of_day, sc.action, sc.lines = time_of_day.strip(), action.strip(), parsed
            if place_name.strip() and place_name.strip() != sc.place_name:
                sc.place_name = place_name.strip()
                pl = p.place_named(sc.place_name)
                sc.place_id = pl.id if pl else ""
        return go(f"/w/{pid}/s/{sid}/e/{eid}#scene-{scid}", msg="Scene saved")

    @app.post("/w/{pid}/s/{sid}/e/{eid}/shot/{shid}/edit")
    def shot_edit(pid: str, sid: str, eid: str, shid: str, framing: str = Form(""), camera_move: str = Form(""),
                  composition: str = Form(""), motion: str = Form(""), duration: int = Form(5)):
        with store.edit(pid) as p:
            sh = p.entity(shid)
            if sh is None:
                raise KeyError(shid)
            sh.framing, sh.camera_move, sh.composition, sh.motion = framing.strip(), camera_move.strip(), composition.strip(), motion.strip()
            sh.duration = max(1, min(30, duration))
        return go(f"/w/{pid}/s/{sid}/e/{eid}#shot-{shid}", msg="Shot saved")

    # ------------------------------------------------------------ uploads & files
    @app.post("/w/{pid}/upload/{eid}/{slot}")
    async def upload(request: Request, pid: str, eid: str, slot: str, file: UploadFile = File(...)):
        url = back(request, f"/w/{pid}")
        data = await file.read(max_bytes + 1)
        if len(data) > max_bytes:
            return go(url, err=f"File is over {s.app.max_upload_mb} MB")
        if not data:
            return go(url, err="Empty file")
        if slot == "gif" and Path(file.filename or "").suffix.lower() not in packs.GIF_EXT:
            return go(url, err="The loop slot takes a .gif, .mp4 or .webm file")
        try:
            store.add_upload(pid, eid, slot, file.filename or "upload", data)
        except StoreError as exc:
            return go(url, err=str(exc))
        return go(url, msg="Uploaded")

    @app.post("/w/{pid}/upload/{eid}/{slot}/delete")
    def upload_delete(request: Request, pid: str, eid: str, slot: str):
        store.remove_upload(pid, eid, slot)
        return go(back(request, f"/w/{pid}"), msg="Upload removed")

    @app.get("/files/{pid}/{rel:path}")
    def files(pid: str, rel: str):
        path = store.file_path(pid, rel)
        if path is None:
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(path)

    # ------------------------------------------------------------ export & jobs
    @app.get("/w/{pid}/export.md")
    def export_md(pid: str):
        p = store.get(pid)
        name = export._slug(p.display_name)
        return Response(export.to_markdown(p, aspect), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.md"'})

    @app.get("/w/{pid}/export.zip")
    def export_zip(pid: str):
        name, data = export.to_zip(store, store.get(pid), aspect)
        return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/w/{pid}/jobs", response_class=HTMLResponse)
    def jobs_panel(request: Request, pid: str, had: int = 0):
        active = jobs.active(pid)
        recent = [j for j in reversed(jobs.for_project(pid)) if j.status in ("done", "error")][:3]
        resp = page(request, "_jobs.html", pid=pid, active=active, recent=recent)
        if had and not active:
            resp.headers["HX-Refresh"] = "true"  # a job just finished: show its result
        return resp

    @app.get("/check", response_class=PlainTextResponse)
    def check():
        try:
            return llm.check()
        except LLMError as exc:
            return PlainTextResponse(str(exc), status_code=503)

    return app
