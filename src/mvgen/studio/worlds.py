"""Worlds: created from a few choices, filled in by AI suggestions, ticked and edited by the creator.

A world starts as a draft holding the creator's basics (art style, magic, tech level, idea). The AI
suggests its details in three small calls (core, cosmos, geography); each can be asked again, with
a note. The suggestions are written straight into the draft, which is the form the creator edits.
Saving makes the world ready: its places become real `places` documents, everything is embedded
for vector memory, and the style and place images are queued.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ..store import name_key
from . import brief
from .models import WorldCore, WorldCosmos, WorldGeography
from .presets import basics_text, style_text, world_mode

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)

SECTIONS = ("core", "cosmos", "geography")
TERRAINS = ("plains", "forest", "mountains", "desert", "swamp", "tundra", "hills", "coast", "islands", "jungle")


def create_draft(a: App, basics: dict) -> str:
    basics = {k: (v or "").strip() if isinstance(v, str) else v for k, v in basics.items()}
    doc = a.store.insert("worlds", {
        "name": basics.get("name") or "", "status": "draft", "basics": basics,
        "mode": world_mode(basics), "visual_style": style_text(basics), "images": {},
    })
    return doc["world_id"]


def _clamp(v: Any) -> int:
    try:
        return max(4, min(96, int(v)))
    except (TypeError, ValueError):
        return 50


def _draft_text(w: dict) -> str:
    """The draft as the model should see it for the later sections."""
    w = dict(w)
    if not w.get("name") and w.get("name_options"):
        w["name"] = w["name_options"][0]
    return brief.world_brief(w, full=True)


def suggest(a: App, world_id: str, sections: list[str] | None = None, note: str = "", progress=None) -> None:
    """Fill in (or redo) sections of a draft world. Later sections see the earlier ones."""
    w = a.store.world(world_id)
    if not w:
        raise KeyError(f"no world {world_id}")
    todo = [s for s in SECTIONS if s in (sections or SECTIONS)]
    a.guard.for_llm()
    for section in todo:
        if progress:
            progress(f"Suggesting {section}…")
        w = a.store.world(world_id)
        if w.get({"core": "summary", "cosmos": "planets", "geography": "regions"}[section]):
            a.store.bump_generation(world_id, section)  # asked again: a fresh answer, not the cached one
        salt = a.store.generation(world_id, section)
        a.llm.cache_salt = f"world:{section}:{salt}"
        if section == "core":
            prev = {k: w.get(k) for k in ("name_options", "summary", "rules", "calendar", "main_species",
                                         "other_species")} if note else None
            others = [x for x in a.store.worlds() if x["world_id"] != world_id and x.get("status") == "ready"]
            out = a.llm.structured(WorldCore, a.prompts.render(
                "world_core", basics=basics_text(w.get("basics") or {}),
                other_worlds="\n".join(f"- {x['name']}: {x.get('summary', '')[:160]}" for x in others) or brief.NONE,
                revision=brief.revision_block(note, prev)), validate=_core_problems)
            fields = out.model_dump()
            if not (w.get("basics") or {}).get("name"):
                fields["name"] = out.name_options[0]
            a.store.update_world(world_id, fields)
        elif section == "cosmos":
            prev = {k: w.get(k) for k in ("solar_system", "planets")} if note else None
            out = a.llm.structured(WorldCosmos, a.prompts.render(
                "world_cosmos", world=_draft_text(w), revision=brief.revision_block(note, prev)),
                validate=_cosmos_problems)
            a.store.update_world(world_id, out.model_dump())
        else:
            prev = {"regions": w.get("regions"), "factions": w.get("factions"), "places": w.get("draft_places")} \
                if note else None
            out = a.llm.structured(WorldGeography, a.prompts.render(
                "world_geography", world=_draft_text(w), revision=brief.revision_block(note, prev)),
                validate=_geo_problems)
            regions = [{**r.model_dump(), "x": _clamp(r.x), "y": _clamp(r.y)} for r in out.regions]
            places = [{**p.model_dump(), "x": _clamp(p.x), "y": _clamp(p.y)} for p in out.places]
            a.store.update_world(world_id, {"regions": _spread(regions), "factions": [f.model_dump() for f in out.factions],
                                            "draft_places": places})


def _core_problems(d: WorldCore) -> list[str]:
    p = []
    if len([n for n in d.name_options if n.strip()]) < 3:
        p.append("name_options: give exactly 3 names")
    if not 3 <= len(d.rules) <= 7:
        p.append("rules: give 4-6 rules")
    return p


def _cosmos_problems(d: WorldCosmos) -> list[str]:
    homes = [x for x in d.planets if x.is_home_world]
    p = [] if len(homes) == 1 else ["planets: exactly one planet must have is_home_world true"]
    if not d.solar_system.stars:
        p.append("solar_system.stars: give at least one star")
    return p


def _geo_problems(d: WorldGeography) -> list[str]:
    p = []
    if not 3 <= len(d.regions) <= 9:
        p.append("regions: give 4-8 regions")
    names = {name_key(r.name) for r in d.regions}
    bad = [pl.name for pl in d.places if name_key(pl.region) not in names]
    if bad:
        p.append(f"places {bad}: region must be the exact name of one of the regions")
    if len(d.places) < 4:
        p.append("places: give 6-10 places")
    return p


def _spread(regions: list[dict]) -> list[dict]:
    """Nudge regions apart that the model put on (nearly) the same spot, so the map stays readable."""
    for i, r in enumerate(regions):
        for other in regions[:i]:
            if abs(r["x"] - other["x"]) < 8 and abs(r["y"] - other["y"]) < 8:
                r["x"] = _clamp(r["x"] + 14 * (1 if i % 2 else -1))
                r["y"] = _clamp(r["y"] + 9)
    return regions


# ---- save ------------------------------------------------------------------------------------

WORLD_FIELDS = ("name", "summary", "rules", "calendar", "factions", "solar_system", "planets", "main_species",
                "other_species", "regions")


def save(a: App, world_id: str, data: dict, finalize: bool = False) -> list[str]:
    """Write the creator's edited form. With finalize, the draft becomes a ready world and its ticked
    places become `places` documents. Returns the IDs of new places."""
    w = a.store.world(world_id)
    if not w:
        raise KeyError(f"no world {world_id}")
    fields = {k: data[k] for k in WORLD_FIELDS if k in data}
    if "regions" in fields:
        fields["regions"] = [{**r, "x": _clamp(r.get("x")), "y": _clamp(r.get("y")),
                              "terrain": r.get("terrain") if r.get("terrain") in TERRAINS else "plains"}
                             for r in fields["regions"] if r.get("name")]
    if "basics" in data:
        basics = {**(w.get("basics") or {}), **data["basics"]}
        fields.update(basics=basics, mode=world_mode(basics), visual_style=style_text(basics))
    if "places" in data:
        fields["draft_places"] = data["places"]
    a.store.update_world(world_id, fields)
    new_places: list[str] = []
    if finalize:
        w = a.store.world(world_id)
        if not (w.get("name") or "").strip():
            raise ValueError("give the world a name")
        for p in w.get("draft_places") or []:
            if p.get("name"):
                new_places.append(add_place(a, world_id, p)["place_id"])
        a.store.update("worlds", world_id, {"status": "ready"}, unset=["draft_places", "name_options"])
        index_world(a, world_id)
    return new_places


def add_place(a: App, world_id: str, p: dict, story_id: str = "") -> dict:
    existing = a.store.find_by_name("places", world_id, p["name"])
    if existing:
        return existing
    w = a.store.world(world_id) or {}
    region = next((r for r in w.get("regions") or [] if name_key(r["name"]) == name_key(p.get("region", ""))), None)
    x, y = p.get("x"), p.get("y")
    if (x in (None, "") or y in (None, "")) and region:
        import random
        rng = random.Random(name_key(p["name"]))
        x, y = region["x"] + rng.randint(-7, 7), region["y"] + rng.randint(-6, 6)
    doc = a.store.insert("places", {
        "world_id": world_id, "name": p["name"].strip(), "kind": p.get("kind", ""),
        "region": region["name"] if region else p.get("region", ""), "description": p.get("description", ""),
        "visual": p.get("visual", ""), "x": _clamp(x), "y": _clamp(y), "images": {},
        "created_by_story": story_id,
    })
    if a.embedder:
        a.embedder.index("places", a.store.find("places", {"place_id": doc["place_id"]})[0])
    return doc


def add_relic(a: App, world_id: str, r: dict, story_id: str = "") -> dict:
    existing = a.store.find_by_name("relics", world_id, r["name"])
    if existing:
        return existing
    doc = a.store.insert("relics", {"world_id": world_id, "name": r["name"].strip(),
                                    "description": r.get("description", ""), "visual": r.get("visual", ""),
                                    "owner": r.get("owner", ""), "created_by_story": story_id})
    if a.embedder:
        a.embedder.index("relics", doc)
    return doc


def index_world(a: App, world_id: str) -> int:
    """(Re-)embed a world and everything in it. Cheap: unchanged texts are skipped."""
    if not a.embedder:
        return 0
    n = a.embedder.index("worlds", a.store.find("worlds", {"world_id": world_id})[0])
    for coll in ("places", "relics", "characters", "stories"):
        n += a.embedder.index_many(coll, a.store.find(coll, {"world_id": world_id}))
    return n
