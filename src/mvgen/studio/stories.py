"""A story in a world: outline -> cast -> setting -> episodes.

Each step writes a proposal into the story document that the creator reads, edits and approves.
Approving the cast creates its new characters; approving the setting creates its new places and
artifacts and the episodes of the outline. Existing characters and places are always offered
first (ranked by vector memory), so the world grows only when a story needs something new.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..store import now
from ..story.stages import stable_seed
from . import brief
from .models import CastProposal, CharacterSheet, SettingProposal, StoryOutline
from .worlds import add_place, add_relic

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)

STEPS = ("outline", "cast", "setting", "episodes")
LINK_KINDS = ("transmigrated", "reincarnated")


class StepError(ValueError):
    pass


def _story(a: App, story_id: str) -> dict:
    s = a.store.story(story_id)
    if not s:
        raise KeyError(f"no story {story_id}")
    return s


def _world(a: App, s: dict) -> dict:
    return a.store.world(s["world_id"])


def _salt(a: App, key: str, step: str, again: bool) -> None:
    if again:
        a.store.bump_generation(key, step)
    a.llm.cache_salt = f"{step}:{a.store.generation(key, step)}"


def create(a: App, world_id: str, idea: str, episodes: int, minutes: float, quick: bool = False) -> str:
    w = a.store.world(world_id)
    if not w or w.get("status") != "ready":
        raise StepError("the world must be saved before stories can be made in it")
    if not idea.strip():
        raise StepError("write a few words about the story")
    doc = a.store.insert("stories", {
        "world_id": world_id, "title": "", "idea": idea.strip(), "episodes_planned": max(1, min(12, int(episodes))),
        "minutes": max(2.0, min(5.0, float(minutes))), "quick": bool(quick), "step": "outline", "approvals": {},
        "outline": None, "cast": [], "cast_proposal": [], "setting": {"places": [], "relics": []},
        "setting_proposal": None,
    })
    return doc["story_id"]


# ---- 1. outline --------------------------------------------------------------------------------

def write_outline(a: App, story_id: str, note: str = "") -> None:
    s = _story(a, story_id)
    w = _world(a, s)
    n = s["episodes_planned"]
    others = [x for x in a.store.stories(w["world_id"]) if x["story_id"] != story_id and x.get("outline")]
    if a.embedder and others:
        ranked = a.embedder.rank("stories", s["idea"], {"world_id": w["world_id"], "story_id": {"$ne": story_id}},
                                 limit=5, keep=lambda d: bool(d.get("outline")))
        others = ranked or others[:5]
    a.guard.for_llm()
    _salt(a, story_id, "outline", bool(s.get("outline")) and not note)

    def validate(o: StoryOutline) -> list[str]:
        return [] if len(o.episodes) == n else [f"episodes: write exactly {n} episodes, not {len(o.episodes)}"]

    out = a.llm.structured(StoryOutline, a.prompts.render(
        "story_outline", world=brief.world_brief(w, full=True), writing_rules=brief.writing_rules(w), idea=s["idea"],
        other_stories=brief.stories_text(others[:5]), episodes=n, minutes=s.get("minutes", 3),
        revision=brief.revision_block(note, s.get("outline") if note else None),
    ), validate=validate, temperature=a.settings.llm.creative_temperature)
    outline = out.model_dump()
    a.store.update_story(story_id, {"outline": outline, "title": outline["title"]})
    if a.embedder:
        a.embedder.index("stories", a.store.find("stories", {"story_id": story_id})[0])


def save_outline(a: App, story_id: str, outline: dict) -> None:
    s = _story(a, story_id)
    merged = {**(s.get("outline") or {}), **outline}
    merged["episodes"] = [e for e in merged.get("episodes") or [] if (e.get("title") or e.get("summary"))]
    a.store.update_story(story_id, {"outline": merged, "title": merged.get("title", ""),
                                    "episodes_planned": max(1, len(merged["episodes"]))})


def approve(a: App, story_id: str, step: str) -> None:
    s = _story(a, story_id)
    if step == "outline":
        if not (s.get("outline") or {}).get("episodes"):
            raise StepError("the outline has no episodes yet")
        nxt = "cast"
    elif step == "cast":
        _create_cast(a, s)
        nxt = "setting"
    elif step == "setting":
        _create_setting(a, s)
        _create_episodes(a, _story(a, story_id))
        nxt = "episodes"
    else:
        raise StepError(f"unknown step {step}")
    approvals = {**(s.get("approvals") or {}), step: now()}
    a.store.update_story(story_id, {"approvals": approvals, "step": nxt})


# ---- 2. cast -------------------------------------------------------------------------------------

def _story_query(s: dict) -> str:
    o = s.get("outline") or {}
    return f"{o.get('title', '')}. {o.get('logline', '')} {o.get('synopsis', s.get('idea', ''))}"


def _ranked_characters(a: App, s: dict) -> list[dict]:
    q = {"world_id": s["world_id"], "status": {"$ne": "dead"}}
    limit = a.settings.episode.context_items
    if a.embedder:
        return a.embedder.rank("characters", _story_query(s), q, limit=limit)
    return a.store.find("characters", q, limit=limit)


def propose_cast(a: App, story_id: str, note: str = "", progress=None) -> None:
    s = _story(a, story_id)
    w = _world(a, s)
    known = {c["character_id"]: c for c in _ranked_characters(a, s)}
    limit = a.settings.episode.max_characters_per_story
    a.guard.for_llm()
    _salt(a, story_id, "cast", bool(s.get("cast_proposal")) and not note)

    def validate(p: CastProposal) -> list[str]:
        probs = []
        if not 1 <= len(p.members) <= limit:
            probs.append(f"members: between 2 and {limit} characters, not {len(p.members)}")
        for m in p.members:
            if m.character_id and m.character_id not in known:
                probs.append(f"character_id '{m.character_id}' is not in the list; use an ID from it or an empty string")
            if not m.character_id and not m.description.strip():
                probs.append(f"new character '{m.name}' needs a description")
        return probs

    if progress:
        progress("Choosing the cast…")
    out = a.llm.structured(CastProposal, a.prompts.render(
        "story_cast", world=brief.world_brief(w), outline=brief.outline_text(s.get("outline") or {}),
        characters=brief.characters_text(list(known.values())), max_characters=limit,
        revision=brief.revision_block(note, [m.get("name") for m in s.get("cast_proposal") or []] if note else None),
    ), validate=validate)
    members = []
    for m in out.members:
        if m.character_id:
            c = known[m.character_id]
            members.append({"kind": "existing", "character_id": c["character_id"], "name": c["name"], "role": m.role,
                            "why": m.why})
        else:
            members.append({"kind": "new", "name": m.name, "role": m.role, "description": m.description, "why": m.why})
    a.store.update_story(story_id, {"cast_proposal": members})
    design_new_members(a, story_id, progress=progress)


def design_new_members(a: App, story_id: str, only: int | None = None, note: str = "", progress=None) -> None:
    """Write a character sheet for every proposed new (or linked) member that has none yet."""
    s = _story(a, story_id)
    w = _world(a, s)
    members = s.get("cast_proposal") or []
    species = [x.get("name", "") for x in [w.get("main_species") or {}] + (w.get("other_species") or [])]
    a.guard.for_llm()
    for i, m in enumerate(members):
        if m["kind"] == "existing" or (only is not None and i != only) or (m.get("sheet") and only is None):
            continue
        if progress:
            progress(f"Designing {m['name']}…")
        link = "This is a new character, not linked to anyone."
        if m.get("linked_from"):
            src = a.store.character(m["linked_from"]["character_id"]) or {}
            src_world = (a.store.world(src.get("world_id", "")) or {}).get("name", "another world")
            kind = m["linked_from"]["kind"]
            link = (f"This character {kind} from {src_world}: they were {src.get('name', '')} ({src.get('species', '')}), "
                    f"personality: {src.get('personality', '')}; history: {src.get('history', '')}. "
                    + ("They arrived in their own body and remember everything; keep their face and core self, "
                       "dress them for this world." if kind == "transmigrated" else
                       "They were reborn here as someone new with faint memories; give them a new body suited to this "
                       "world but keep their core values and some echo of their old self."))
        others = [x.get("name", "") for j, x in enumerate(members) if j != i]
        sheet = a.llm.structured(CharacterSheet, a.prompts.render(
            "character_sheet", character_name=m["name"], role=m.get("role", ""), description=m.get("description", ""),
            link=link, world=brief.world_brief(w), outline=brief.outline_text(s.get("outline") or {}),
            others=", ".join(others) or brief.NONE, species=", ".join(x for x in species if x) or "humans",
            revision=brief.revision_block(note, m.get("sheet") if note else None),
        ), validate=_sheet_problems, temperature=a.settings.llm.creative_temperature)
        data = sheet.model_dump()
        data["name"] = m["name"]
        if m.get("linked_from", {}).get("kind") == "transmigrated":
            src = a.store.character(m["linked_from"]["character_id"]) or {}
            data["appearance"] = src.get("appearance", data["appearance"])  # same body, same face
        m["sheet"] = data
        a.store.update_story(story_id, {"cast_proposal": members})


def _sheet_problems(d: CharacterSheet) -> list[str]:
    p = []
    if not 1 <= len(d.outfits) <= 4:
        p.append("outfits: give 2-3 outfits")
    if len(d.appearance.split()) < 12:
        p.append("appearance: describe face shape, eyes, hair, skin, build and one distinctive mark (12+ words)")
    return p


def add_member(a: App, story_id: str, kind: str, character_id: str = "", name: str = "", role: str = "",
               description: str = "", link_kind: str = "") -> int:
    """Add a member to the proposal. Returns its index (new and linked members still need a sheet)."""
    s = _story(a, story_id)
    members = list(s.get("cast_proposal") or [])
    if kind == "existing":
        c = a.store.character(character_id)
        if not c or c["world_id"] != s["world_id"]:
            raise StepError("pick a character from this world")
        if any(m.get("character_id") == character_id for m in members):
            raise StepError(f"{c['name']} is already in the cast")
        members.append({"kind": "existing", "character_id": character_id, "name": c["name"],
                        "role": role or c.get("role", ""), "why": "added by you"})
    elif kind == "linked":
        src = a.store.character(character_id)
        if not src or src["world_id"] == s["world_id"]:
            raise StepError("pick a character from another world")
        if link_kind not in LINK_KINDS:
            raise StepError(f"choose {' or '.join(LINK_KINDS)}")
        members.append({"kind": "new", "name": name.strip() or src["name"], "role": role or src.get("role", ""),
                        "description": description or f"{src['name']}, {link_kind} into this world",
                        "why": "added by you", "linked_from": {"character_id": src["character_id"],
                                                                "world_id": src["world_id"], "kind": link_kind}})
    else:
        if not name.strip():
            raise StepError("give the new character a name")
        members.append({"kind": "new", "name": name.strip(), "role": role, "description": description,
                        "why": "added by you"})
    a.store.update_story(story_id, {"cast_proposal": members})
    return len(members) - 1


def remove_member(a: App, story_id: str, index: int) -> None:
    s = _story(a, story_id)
    members = list(s.get("cast_proposal") or [])
    if 0 <= index < len(members):
        members.pop(index)
    a.store.update_story(story_id, {"cast_proposal": members})


def save_cast(a: App, story_id: str, members: list[dict]) -> None:
    """The edited proposal (roles, sheets) from the form; same order and length as stored."""
    s = _story(a, story_id)
    stored = list(s.get("cast_proposal") or [])
    for m, edit in zip(stored, members):
        if edit.get("role") is not None:
            m["role"] = edit["role"]
        if m["kind"] != "existing" and edit.get("sheet"):
            m["sheet"] = {**(m.get("sheet") or {}), **edit["sheet"]}
            m["name"] = m["sheet"].get("name") or m["name"]
    a.store.update_story(story_id, {"cast_proposal": stored})


def _create_cast(a: App, s: dict) -> list[str]:
    members = s.get("cast_proposal") or []
    if not members:
        raise StepError("the cast is empty")
    missing = [m["name"] for m in members if m["kind"] != "existing" and not m.get("sheet")]
    if missing:
        raise StepError(f"{', '.join(missing)} still need a character design")
    cast, created = [], []
    for m in members:
        if m["kind"] == "existing" or m.get("character_id"):
            cast.append({"character_id": m["character_id"], "role": m.get("role", "")})
            continue
        sh = m["sheet"]
        wardrobe = [{"outfit_id": f"O{i}", "name": o["name"], "description": o["description"], "image": None}
                    for i, o in enumerate(sh.get("outfits") or [], start=1)]
        doc = a.store.insert("characters", {
            "world_id": s["world_id"], "name": sh["name"], "role": sh.get("role") or m.get("role", ""),
            "species": sh.get("species", ""), "gender": sh.get("gender", ""), "age": sh.get("age"),
            "appearance": sh.get("appearance", ""), "personality": sh.get("personality", ""),
            "voice": sh.get("voice", ""), "history": sh.get("history", ""), "wardrobe": wardrobe,
            "status": "alive", "first_story": s["story_id"], "linked_from": m.get("linked_from"), "images": {},
            "voice_reference": None,
        })
        cid = doc["character_id"]
        a.store.update("characters", cid, {"identity": {"seed": stable_seed(cid) % 2**31, "locked": False}})
        m["character_id"] = cid
        cast.append({"character_id": cid, "role": m.get("role", "")})
        created.append(cid)
        if m.get("linked_from"):  # the original remembers where they went
            src = m["linked_from"]["character_id"]
            links = (a.store.character(src) or {}).get("linked_to") or []
            a.store.update("characters", src, {"linked_to": links + [{"character_id": cid, "world_id": s["world_id"],
                                                                       "kind": m["linked_from"]["kind"]}]})
        if a.embedder:
            a.embedder.index("characters", a.store.find("characters", {"character_id": cid})[0])
    a.store.update_story(s["story_id"], {"cast": cast, "cast_proposal": members})
    return created


# ---- 3. setting ----------------------------------------------------------------------------------

def propose_setting(a: App, story_id: str, note: str = "", progress=None) -> None:
    s = _story(a, story_id)
    w = _world(a, s)
    limit = a.settings.episode.context_items
    q = {"world_id": w["world_id"]}
    places = a.embedder.rank("places", _story_query(s), q, limit=limit) if a.embedder else a.store.find("places", q, limit=limit)
    relics = a.store.find("relics", q, limit=limit)
    known_p = {p["place_id"]: p for p in places}
    known_r = {r["relic_id"]: r for r in relics}
    regions = {r["name"].lower() for r in w.get("regions") or []}
    cast = [a.store.character(m["character_id"]) for m in s.get("cast") or []]
    cast_ids = {c["character_id"] for c in cast if c}
    max_places = max(4, min(8, s.get("episodes_planned", 4) + 3))
    a.guard.for_llm()
    _salt(a, story_id, "setting", bool(s.get("setting_proposal")) and not note)

    def validate(p: SettingProposal) -> list[str]:
        probs = []
        if not 2 <= len(p.places) <= max_places:
            probs.append(f"places: give 3-{max_places} places")
        for pl in p.places:
            if pl.place_id and pl.place_id not in known_p:
                probs.append(f"place_id '{pl.place_id}' is not in the list; use an ID from it or an empty string")
            if not pl.place_id and regions and pl.region.lower() not in regions:
                probs.append(f"new place '{pl.name}': region must be one of {sorted(regions)}")
        for r in p.relics:
            if r.relic_id and r.relic_id not in known_r:
                probs.append(f"relic_id '{r.relic_id}' is not in the list; use an ID from it or an empty string")
            if r.owner and r.owner not in cast_ids:
                probs.append(f"owner '{r.owner}' must be a character ID from the cast or an empty string")
        return probs

    if progress:
        progress("Choosing places and artifacts…")
    out = a.llm.structured(SettingProposal, a.prompts.render(
        "story_setting", world=brief.world_brief(w), outline=brief.outline_text(s.get("outline") or {}),
        cast=brief.characters_text([c for c in cast if c]), places=brief.places_text(places),
        relics=brief.relics_text(relics), max_places=max_places,
        revision=brief.revision_block(note, s.get("setting_proposal") if note else None),
    ), validate=validate)
    proposal = {"places": [], "relics": []}
    for pl in out.places:
        if pl.place_id:
            p = known_p[pl.place_id]
            proposal["places"].append({"kind": "existing", "place_id": p["place_id"], "name": p["name"], "why": pl.why})
        else:
            proposal["places"].append({"kind": "new", **pl.model_dump(exclude={"place_id"})})
    for r in out.relics:
        if r.relic_id:
            proposal["relics"].append({"kind": "existing", "relic_id": r.relic_id, "name": known_r[r.relic_id]["name"]})
        else:
            proposal["relics"].append({"kind": "new", **r.model_dump(exclude={"relic_id"})})
    a.store.update_story(story_id, {"setting_proposal": proposal})


def save_setting(a: App, story_id: str, proposal: dict) -> None:
    a.store.update_story(story_id, {"setting_proposal": proposal})


def add_setting_item(a: App, story_id: str, what: str, item_id: str = "", **fields) -> None:
    s = _story(a, story_id)
    prop = s.get("setting_proposal") or {"places": [], "relics": []}
    key = "places" if what == "place" else "relics"
    if item_id:
        doc = a.store.get(key, item_id)
        if not doc or doc["world_id"] != s["world_id"]:
            raise StepError("pick something from this world")
        idf = "place_id" if key == "places" else "relic_id"
        if any(x.get(idf) == item_id for x in prop[key]):
            raise StepError(f"{doc['name']} is already chosen")
        prop[key].append({"kind": "existing", idf: item_id, "name": doc["name"], "why": "added by you"})
    else:
        if not (fields.get("name") or "").strip():
            raise StepError("give it a name")
        prop[key].append({"kind": "new", **{k: (v or "").strip() for k, v in fields.items()}, "why": "added by you"})
    a.store.update_story(story_id, {"setting_proposal": prop})


def remove_setting_item(a: App, story_id: str, what: str, index: int) -> None:
    s = _story(a, story_id)
    prop = s.get("setting_proposal") or {"places": [], "relics": []}
    key = "places" if what == "place" else "relics"
    if 0 <= index < len(prop[key]):
        prop[key].pop(index)
    a.store.update_story(story_id, {"setting_proposal": prop})


def _create_setting(a: App, s: dict) -> None:
    prop = s.get("setting_proposal") or {}
    if not prop.get("places"):
        raise StepError("choose at least one place")
    places, relics = [], []
    for p in prop["places"]:
        pid = p.get("place_id") or add_place(a, s["world_id"], p, s["story_id"])["place_id"]
        p["place_id"] = pid
        places.append(pid)
    for r in prop.get("relics") or []:
        rid = r.get("relic_id") or add_relic(a, s["world_id"], r, s["story_id"])["relic_id"]
        r["relic_id"] = rid
        relics.append(rid)
    a.store.update_story(s["story_id"], {"setting": {"places": places, "relics": relics}, "setting_proposal": prop})


def _create_episodes(a: App, s: dict) -> list[str]:
    have = {e["n"] for e in a.store.episodes(s["story_id"])}
    made = []
    for n, e in enumerate((s.get("outline") or {}).get("episodes") or [], start=1):
        if n not in have:
            made.append(new_episode(a, s, n, e.get("title", f"Episode {n}"), e.get("summary", "")))
    return made


def new_episode(a: App, s: dict, n: int, title: str, summary: str) -> str:
    doc = a.store.insert("episodes", {
        "story_id": s["story_id"], "world_id": s["world_id"], "n": n, "title": title, "summary": summary,
        "minutes": s.get("minutes", a.settings.episode.default_minutes), "status": "planned", "script": None,
        "continuity": None, "recap": "",
    })
    return doc["episode_id"]
