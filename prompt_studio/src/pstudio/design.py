"""The design steps. Each one asks the text AI for one structured answer and writes it into the world.

The LLM call happens outside the store lock (it can take a minute on Ollama); only the final write
is locked, and it re-reads the world first so edits made meanwhile are kept.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .llm import LLM
from .models import (
    CastEntry, CastOut, Character, CharacterOut, Episode, OutlineOut, Place, PlacesOut, Project, Scene, ScriptOut,
    Shot, ShotsOut, World, WorldOut,
)
from .prompts import PromptLibrary
from .store import Store


@dataclass
class Studio:
    settings: Settings
    store: Store
    llm: LLM
    prompts: PromptLibrary


def _none(text: str) -> str:
    return text.strip() or "(none)"


# ---------------------------------------------------------------- context
def world_block(p: Project) -> str:
    w = p.world
    if not w.name:
        return f"World brief: {p.style} {p.genre}. {p.idea}"
    parts = [f"World: {w.name}. {w.logline}", w.overview]
    if w.rules:
        parts.append("Rules:\n" + "\n".join(f"- {r}" for r in w.rules))
    if w.factions:
        parts.append("Factions: " + "; ".join(f"{f.name} ({f.description})" for f in w.factions))
    if w.species:
        parts.append("Species: " + "; ".join(f"{s.name} ({s.description})" for s in w.species))
    return "\n\n".join(x for x in parts if x)


def characters_block(p: Project, ids: list[str] | None = None, outfits: bool = False) -> str:
    rows = []
    for c in p.characters:
        if ids is not None and c.id not in ids:
            continue
        row = f"{c.id}: {c.name}, {c.role or 'character'}. {c.brief}"
        if outfits:
            names = [o.name for o in c.design.outfits] if c.design else []
            row += f" Outfits: {', '.join(names) if names else 'everyday clothes'}."
        rows.append(row)
    return "\n".join(rows) or "(none yet)"


def story_or_404(p: Project, sid: str):
    s = p.story(sid)
    if s is None:
        raise KeyError(f"story {sid}")
    return s


def episode_or_404(p: Project, sid: str, eid: str) -> Episode:
    e = next((e for e in story_or_404(p, sid).episodes if e.id == eid), None)
    if e is None:
        raise KeyError(f"episode {eid}")
    return e


# ---------------------------------------------------------------- world
def design_world(st: Studio, pid: str, note: str = "") -> None:
    p = st.store.get(pid)
    current = p.world.model_dump_json(indent=1) if p.world.name else "(none yet)"
    out = st.llm.structured(st.prompts.render(
        "world", style=p.style, genre=p.genre, magic=p.magic, tech=p.tech, idea=_none(p.idea),
        current=current, note=_none(note)), WorldOut)
    with st.store.edit(pid) as p:
        p.world = World(**out.model_dump())
        needs_places = not p.places
    if needs_places:
        suggest_places(st, pid, 6)


def suggest_places(st: Studio, pid: str, count: int = 4, note: str = "") -> list[str]:
    p = st.store.get(pid)
    existing = "\n".join(f"- {x.name} ({x.kind})" for x in p.places) or "(none)"
    out = st.llm.structured(st.prompts.render(
        "places", count=count, world=world_block(p), existing=existing, note=_none(note)), PlacesOut)
    added = []
    with st.store.edit(pid) as p:
        for po in out.places:
            old = p.place_named(po.name)
            if old:  # describing a place that only had a name
                for k, v in po.model_dump().items():
                    setattr(old, k, v)
                added.append(old.id)
            else:
                place = Place(**po.model_dump())
                p.places.append(place)
                added.append(place.id)
    return added


# ---------------------------------------------------------------- story
def outline_story(st: Studio, pid: str, sid: str, note: str = "") -> None:
    p = st.store.get(pid)
    s = story_or_404(p, sid)
    current = "(none yet)"
    if s.synopsis:
        eps = "\n".join(f"{e.number}. {e.title}: {e.summary}" for e in s.episodes)
        current = f"{s.title}: {s.logline}\n{s.synopsis}\n{eps}"
    out = st.llm.structured(st.prompts.render(
        "outline", episodes=s.episodes_wanted, world=world_block(p), characters=characters_block(p),
        idea=_none(s.idea), current=current, note=_none(note)), OutlineOut)
    with st.store.edit(pid) as p:
        s = story_or_404(p, sid)
        s.title, s.logline, s.synopsis, s.themes = out.title, out.logline, out.synopsis, out.themes
        by_number = {e.number: e for e in s.episodes}
        episodes = []
        for i, es in enumerate(out.episodes[: s.episodes_wanted], start=1):
            ep = by_number.pop(i, None) or Episode(number=i)
            ep.title, ep.summary = es.title, es.summary
            episodes.append(ep)
        # keep episodes beyond the outline only if work was done on them
        episodes += [e for e in by_number.values() if e.scenes]
        s.episodes = sorted(episodes, key=lambda e: e.number)


def cast_story(st: Studio, pid: str, sid: str, note: str = "", max_cast: int = 6) -> None:
    p = st.store.get(pid)
    s = story_or_404(p, sid)
    outline = f"{s.title}: {s.logline}\n{s.synopsis}\n" + "\n".join(f"{e.number}. {e.title}: {e.summary}" for e in s.episodes)
    out = st.llm.structured(st.prompts.render(
        "cast", world=world_block(p), outline=outline, characters=characters_block(p), max=max_cast,
        note=_none(note)), CastOut)
    with st.store.edit(pid) as p:
        s = story_or_404(p, sid)
        cast = []
        for pick in out.cast[:max_cast]:
            c = p.character(pick.character_id.strip()) or next(
                (x for x in p.characters if x.name.strip().lower() == pick.name.strip().lower()), None)
            if c is None:
                c = Character(name=pick.name.strip() or "Unnamed", role=pick.role, brief=pick.description)
                p.characters.append(c)
            elif not c.role:
                c.role = pick.role
            if all(e.character_id != c.id for e in cast):
                cast.append(CastEntry(character_id=c.id, role=pick.role, why=pick.why))
        s.cast = cast


# ---------------------------------------------------------------- character
def design_character(st: Studio, pid: str, cid: str, note: str = "") -> None:
    p = st.store.get(pid)
    c = p.character(cid)
    if c is None:
        raise KeyError(f"character {cid}")
    story_bits = []
    for s in p.stories:
        for e in s.cast:
            if e.character_id == cid:
                story_bits.append(f"{s.title or 'A story'}: {s.logline} Their role: {e.role}. {e.why}")
    others = [x.name for x in p.characters if x.id != cid]
    if others:
        story_bits.append("Other characters: " + ", ".join(others))
    species = ", ".join(x.name for x in p.world.species) or "any"
    out = st.llm.structured(st.prompts.render(
        "character", name=c.name, role=c.role or "character", brief=_none(c.brief), world=world_block(p),
        story=_none("\n".join(story_bits)), current=c.design.model_dump_json(indent=1) if c.design else "(none yet)",
        species=species, note=_none(note)), CharacterOut)
    with st.store.edit(pid) as p:
        c = p.character(cid)
        if c is not None:
            c.design = out


def design_cast(st: Studio, pid: str, sid: str) -> None:
    """Design every cast member that has no design yet."""
    p = st.store.get(pid)
    for e in story_or_404(p, sid).cast:
        c = p.character(e.character_id)
        if c and not c.design:
            design_character(st, pid, c.id)


# ---------------------------------------------------------------- episode
def write_script(st: Studio, pid: str, sid: str, eid: str, scenes: int = 4, note: str = "") -> None:
    p = st.store.get(pid)
    s = story_or_404(p, sid)
    ep = episode_or_404(p, sid, eid)
    cast_ids = [e.character_id for e in s.cast] or [c.id for c in p.characters]
    previous = "\n".join(f"{e.number}. {e.title}: {e.summary}" for e in s.episodes if e.number < ep.number) or "(this is the first)"
    places = "\n".join(f"- {x.name}: {x.description}" for x in p.places) or "(none yet: invent what you need)"
    out = st.llm.structured(st.prompts.render(
        "script", number=ep.number, title=ep.title or f"Episode {ep.number}", scenes=scenes, world=world_block(p),
        story_title=s.title, logline=s.logline, summary=_none(ep.summary), previous=previous, places=places,
        characters=characters_block(p, cast_ids, outfits=True), note=_none(note)), ScriptOut)
    new_places: list[str] = []
    with st.store.edit(pid) as p:
        ep = episode_or_404(p, sid, eid)
        known = {c.id for c in p.characters}
        result = []
        for so in out.scenes:
            place = p.place_named(so.place_name)
            if place is None and so.place_name.strip():
                place = Place(name=so.place_name.strip(), kind="", description=f"Appears in episode {ep.number}.",
                              mood="", visual="")
                p.places.append(place)
                new_places.append(place.name)
            scene = Scene(**so.model_dump(), place_id=place.id if place else "")
            scene.characters = [c for c in scene.characters if c.character_id in known]
            result.append(scene)
        ep.scenes = result
    if new_places:  # give new places a visual description so their prompts are usable
        suggest_places(st, pid, len(new_places), note="Describe exactly these places, with these exact names: "
                       + ", ".join(new_places))


def plan_shots(st: Studio, pid: str, sid: str, eid: str, scene_id: str = "", note: str = "",
               min_shots: int = 2, max_shots: int = 6) -> None:
    p = st.store.get(pid)
    ep = episode_or_404(p, sid, eid)
    for scene in ep.scenes:
        if scene_id and scene.id != scene_id:
            continue
        place = p.place(scene.place_id)
        names = {c.id: c.name for c in p.characters}
        chars = ", ".join(f"{c.character_id}: {names.get(c.character_id, '?')}" for c in scene.characters) or "(none)"
        lines = "\n".join(f"{i}: {names.get(ln.speaker_id, ln.speaker_id)}, {ln.emotion or 'neutral'}, {ln.text}"
                          for i, ln in enumerate(scene.lines)) or "(no dialogue)"
        out = st.llm.structured(st.prompts.render(
            "shots", min=min_shots, max=max_shots,
            place=f"{place.name}: {place.visual or place.description}" if place else scene.place_name,
            time=scene.time_of_day, characters=chars, action=scene.action, lines=lines, note=_none(note)), ShotsOut)
        in_scene = {c.character_id for c in scene.characters}
        shots = []
        for so in out.shots[:max_shots]:
            shot = Shot(**so.model_dump())
            shot.character_ids = [c for c in shot.character_ids if c in in_scene]
            shot.line_indexes = [i for i in shot.line_indexes if 0 <= i < len(scene.lines)]
            shot.duration = max(3, min(10, shot.duration or 5))
            shots.append(shot)
        with st.store.edit(pid) as fresh:
            sc = next((x for x in episode_or_404(fresh, sid, eid).scenes if x.id == scene.id), None)
            if sc is not None:
                sc.shots, sc.music = shots, out.music
