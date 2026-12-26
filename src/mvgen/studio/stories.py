"""A story in a world: outline -> cast -> setting -> episodes.

Each step writes a proposal into the story document that the creator reads, edits and approves.
Approving the cast creates its new characters; approving the setting creates its new places and
artifacts and the episodes of the outline. Existing characters and places are always offered
first (ranked by vector memory), so the world grows only when a story needs something new.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
from typing import TYPE_CHECKING

from ..store import Busy, now
from ..story.stages import stable_seed
from . import brief, images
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


# ---- rewrite the setting ------------------------------------------------------------------------

def rewrite(a: App, story_id: str, step: str) -> list[str]:
    """Throw away the places and artifacts ("setting") so they can be chosen anew.

    The setting is no longer approved, its draft is cleared, and the episodes (scripts, renders, their
    files and the events they recorded) are removed. The places and artifacts this story added to the
    world are deleted with their pictures, unless another story uses them. Quick mode is turned off so
    nothing is approved behind your back. Returns the removed episode IDs; the caller then asks for a
    fresh proposal. (The cast is never thrown away: see redesign_cast.)"""
    s = _story(a, story_id)
    if step != "setting":
        raise StepError(f"only the places and artifacts can be rewritten this way, not {step!r}")
    if not (s.get("approvals") or {}).get("cast"):
        raise StepError("approve the cast first")
    eps = a.store.episodes(story_id)
    ensure_idle(a, [story_id, *(e["episode_id"] for e in eps)])
    fields: dict = {"step": step, "quick": False, "setting_proposal": None, "setting": {"places": [], "relics": []},
                    "approvals": {k: v for k, v in (s.get("approvals") or {}).items() if k not in ("setting", "episodes")}}
    removed = [e["episode_id"] for e in eps]
    for e in eps:
        drop_episode(a, e["episode_id"])
    forget_made(a, s, characters=False)
    a.store.update_story(story_id, fields)
    return removed


def ensure_idle(a: App, targets: list[str]) -> None:
    busy = [j for t in targets for j in a.store.active_jobs(t)]
    if busy:
        raise Busy(f"wait for '{busy[0].get('label') or busy[0]['kind']}' to finish first")


def _used_elsewhere(a: App, s: dict) -> tuple[set[str], str]:
    """What the world's other stories use: the IDs in their casts, settings, drafts, episode scripts
    and recorded events, and the text of their outlines and episodes (to find names they mention)."""
    sid = s["story_id"]
    used: set[str] = set()
    texts: list[str] = []
    for o in a.store.stories(s["world_id"]):
        if o["story_id"] == sid:
            continue
        used |= {m.get("character_id") for m in (o.get("cast") or []) + (o.get("cast_proposal") or [])}
        used |= {(m.get("linked_from") or {}).get("character_id") for m in o.get("cast_proposal") or []}
        setting, prop = o.get("setting") or {}, o.get("setting_proposal") or {}
        used |= set(setting.get("places") or []) | set(setting.get("relics") or [])
        used |= {x.get("place_id") for x in prop.get("places") or []} | {x.get("relic_id") for x in prop.get("relics") or []}
        texts += [o.get("idea", ""), json.dumps(o.get("outline") or {}, ensure_ascii=False)]
        for e in a.store.episodes(o["story_id"]):
            for sc in (e.get("script") or {}).get("scenes") or []:
                used.add(sc.get("place_id"))
                used |= {x.get("character_id") for x in sc.get("characters") or []}
            texts += [e.get("title", ""), e.get("summary", ""), e.get("recap") or "",
                      json.dumps(e.get("script") or {}, ensure_ascii=False)]
    used |= {d.get("character_id") for d in a.store.db.events.find(
        {"world_id": s["world_id"], "parent_story": {"$ne": sid}}, {"character_id": 1})}
    used.discard(None)
    used.discard("")
    return used, "\n".join(texts)


def _mentioned(name: str, text: str) -> bool:
    name = (name or "").strip()
    return bool(name) and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE) is not None


def forget_made(a: App, s: dict, characters: bool = True) -> dict[str, list[str]]:
    """Delete from the world the characters (if `characters`), places and artifacts that story `s`
    created, unless another story uses or mentions them (by ID or by name). Their pictures and voices
    go too. Returns the deleted IDs."""
    sid = s["story_id"]
    used, text = _used_elsewhere(a, s)
    library = a.settings.path("library")
    gone: dict[str, list[str]] = {"characters": [], "places": [], "relics": []}
    if characters:
        for c in a.store.find("characters", {"world_id": s["world_id"], "first_story": sid}):
            cid = c["character_id"]
            if cid in used or _mentioned(c.get("name"), text) or any((o.get("first_story") != sid) for o in
                                  a.store.find("characters", {"linked_from.character_id": cid})):
                continue
            if c.get("linked_from"):  # the original forgets where they went
                src = a.store.character(c["linked_from"]["character_id"])
                if src:
                    a.store.update("characters", src["character_id"], {"linked_to": [
                        x for x in src.get("linked_to") or [] if x.get("character_id") != cid]})
            a.store.delete("characters", cid)
            shutil.rmtree(library / "characters" / cid, ignore_errors=True)
            shutil.rmtree(a.settings.story_dir(cid), ignore_errors=True)
            gone["characters"].append(cid)
    for coll, key in (("places", "place_id"), ("relics", "relic_id")):
        for d in a.store.find(coll, {"world_id": s["world_id"], "created_by_story": sid}):
            if d[key] in used or _mentioned(d.get("name"), text):
                continue
            a.store.delete(coll, d[key])
            shutil.rmtree(library / coll / d[key], ignore_errors=True)
            gone[coll].append(d[key])
    if gone["characters"]:  # artifacts owned by a deleted character have no owner now
        for r in a.store.find("relics", {"owner": {"$in": gone["characters"]}}):
            a.store.update("relics", r["relic_id"], {"owner": ""})
    log.info("story %s: deleted from the world %s", sid, gone)
    return gone


def delete(a: App, story_id: str, forget: bool = False) -> str:
    """Delete a story with its episodes (scripts, renders, files, recorded events). With `forget`,
    the characters, places and artifacts it added to the world go too, unless another story uses them.
    Returns the world ID."""
    s = _story(a, story_id)
    eps = a.store.episodes(story_id)
    ensure_idle(a, [story_id, *(e["episode_id"] for e in eps)])
    for e in eps:
        drop_episode(a, e["episode_id"])
    if forget:
        forget_made(a, s)
    a.store.db.meta.delete_one({"_id": f"gen:{story_id}"})
    a.store.delete("stories", story_id)
    shutil.rmtree(a.settings.story_dir(story_id), ignore_errors=True)
    log.info("deleted story %s (%s)", story_id, s.get("title") or s.get("idea", "")[:40])
    return s["world_id"]


def drop_episode(a: App, episode_id: str) -> None:
    """Delete an episode with everything made for it."""
    db = a.store.db
    for coll in ("artifacts", "artifact_history", "stage_runs", "notes", "items", "events"):
        db[coll].delete_many({"story_id": episode_id})
    db.meta.delete_one({"_id": f"gen:{episode_id}"})
    a.store.delete("episodes", episode_id)
    shutil.rmtree(a.settings.story_dir(episode_id), ignore_errors=True)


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
    a.guard.for_llm()
    for i, m in enumerate(members):
        if m["kind"] == "existing" or (only is not None and i != only) or (m.get("sheet") and only is None):
            continue
        if progress:
            progress(f"Designing {m['name']}…")
        others = [x.get("name", "") for j, x in enumerate(members) if j != i]
        m["sheet"] = _design_sheet(a, s, w, m, others, note, m.get("sheet") if note else None)
        a.store.update_story(story_id, {"cast_proposal": members})


def _design_sheet(a: App, s: dict, w: dict, m: dict, others: list[str], note: str = "", previous=None) -> dict:
    """Ask the AI for one character sheet (m: name, role, description, linked_from)."""
    species = [x.get("name", "") for x in [w.get("main_species") or {}] + (w.get("other_species") or [])]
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
    sheet = a.llm.structured(CharacterSheet, a.prompts.render(
        "character_sheet", character_name=m["name"], role=m.get("role", ""), description=m.get("description", ""),
        link=link, world=brief.world_brief(w), outline=brief.outline_text(s.get("outline") or {}),
        others=", ".join(others) or brief.NONE, species=", ".join(x for x in species if x) or "humans",
        revision=brief.revision_block(note, previous),
    ), validate=_sheet_problems, temperature=a.settings.llm.creative_temperature)
    data = sheet.model_dump()
    data["name"] = m["name"]
    if (m.get("linked_from") or {}).get("kind") == "transmigrated":
        src = a.store.character(m["linked_from"]["character_id"]) or {}
        data["appearance"] = src.get("appearance", data["appearance"])  # same body, same face
    return data


# ---- redesign an approved cast ---------------------------------------------------------------------

SHEET_FIELDS = ("species", "gender", "age", "appearance", "personality", "voice", "history")


def cast_to_redesign(a: App, s: dict) -> tuple[list[str], list[str]]:
    """The characters of an approved cast that "rewrite cast" may redesign, and why the others are left
    alone: those reused from the world or also cast in another story belong to more than this story."""
    sid = s["story_id"]
    elsewhere: set[str] = set()
    for o in a.store.stories(s["world_id"]):
        if o["story_id"] != sid:
            elsewhere |= {m.get("character_id") for m in (o.get("cast") or []) + (o.get("cast_proposal") or [])}
    ids, kept = [], []
    for entry in s.get("cast") or []:
        c = a.store.character(entry["character_id"])
        if not c:
            continue
        if c.get("first_story") != sid:
            kept.append(f"{c['name']} (an existing character of the world)")
        elif c["character_id"] in elsewhere:
            kept.append(f"{c['name']} (also in another story)")
        else:
            ids.append(c["character_id"])
    return ids, kept


def redesign_cast(a: App, story_id: str, note: str = "", progress=None) -> list[str]:
    """Design again the characters this story created, in place: same IDs, names and roles, so the
    setting, the episodes and their scripts stay as they are; nothing is deleted from the world. Their
    pictures are dropped (the caller draws new ones), and a locked look is unlocked, since the creator
    asked for a new one. Renders redo what the new look touches. Outfit IDs are kept so scripts still
    point at them. A character whose voice is already designed keeps it. Returns the redesigned IDs."""
    s = _story(a, story_id)
    if not (s.get("approvals") or {}).get("cast"):
        raise StepError("approve the cast first")
    ids, _kept = cast_to_redesign(a, s)
    if not ids:
        raise StepError("this story has no characters of its own to redesign; open a character to change it")
    w = _world(a, s)
    members = s.get("cast_proposal") or []
    by_cid = {m.get("character_id"): m for m in members}
    roles = {m["character_id"]: m.get("role", "") for m in s.get("cast") or []}
    names = [(a.store.character(m["character_id"]) or {}).get("name", "") for m in s.get("cast") or []]
    a.guard.for_llm()
    for cid in ids:
        c = a.store.character(cid)
        if progress:
            progress(f"Redesigning {c['name']}…")
        m = by_cid.get(cid) or {}
        member = {"name": c["name"], "role": roles.get(cid) or c.get("role", ""),
                  "description": m.get("description", ""), "linked_from": c.get("linked_from")}
        previous = {**{k: c.get(k) for k in ("name", *SHEET_FIELDS)},
                    "outfits": [{"name": o["name"], "description": o["description"]} for o in c.get("wardrobe") or []]}
        sheet = _design_sheet(a, s, w, member, [n for n in names if n and n != c["name"]], note,
                              previous if note.strip() else None)
        if (c.get("voice_reference") or {}).get("path"):
            sheet["voice"] = c.get("voice", sheet.get("voice", ""))  # the designed voice stays
        old = c.get("wardrobe") or []
        wardrobe = [{"outfit_id": old[i]["outfit_id"] if i < len(old) else f"O{i + 1}", "name": o["name"],
                     "description": o["description"], "image": old[i].get("image") if i < len(old) else None}
                    for i, o in enumerate(sheet.get("outfits") or [])]
        used = {o["outfit_id"] for o in wardrobe}
        wardrobe += [o for o in old if o["outfit_id"] not in used]  # outfits added by scripts stay, redrawn
        a.store.unlock_character(cid)
        a.store.update_character(cid, {**{k: sheet.get(k, c.get(k)) for k in SHEET_FIELDS}, "wardrobe": wardrobe},
                                 unlocked=True)
        images.drop_character(a, cid)
        images.new_seeds(a, cid)
        if a.embedder:
            a.embedder.index("characters", a.store.find("characters", {"character_id": cid})[0])
        if m:
            m["sheet"] = {**sheet, "outfits": [{"name": o["name"], "description": o["description"]} for o in wardrobe]}
            a.store.update_story(story_id, {"cast_proposal": members})
    return ids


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
