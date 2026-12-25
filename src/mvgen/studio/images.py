"""Reference images for the world's things: the world's style image, one image per place, each
character's front view and face portrait, and one image per outfit.

They are drawn once and reused by every story and episode: places steer every keyframe set there
(as the style image), outfits steer the body and clothes, the face portrait steers the face (FaceID).
Every function draws only what is missing, unless `force` is given.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from ..story.media import _first, image_job, identity_prompt, identity_seed, run_jobs, world_image
from ..story.stages import StoryContext, stable_seed

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)

PLAIN_BG = "plain light grey background"


def _ctx(a: App, world: dict, key: str) -> StoryContext:
    ctx = a.story(key)
    ctx.world_mode = world.get("mode", "stylized")
    return ctx


def _wide(a: App) -> tuple[int, int]:
    return a.settings.image.wide_width, a.settings.image.wide_height


def _portrait(a: App) -> tuple[int, int]:
    return a.settings.image.portrait_width, a.settings.image.portrait_height


def _exists(a: App, rel: str | None) -> bool:
    return bool(rel) and a.settings.path_of(rel).exists()


def world_style(a: App, world_id: str, force: bool = False) -> str | None:
    """The world's style image: a wide establishing view. Every other picture of the world follows it."""
    w = a.store.world(world_id)
    images = dict(w.get("images") or {})
    if _exists(a, images.get("style")) and not force:
        return images["style"]
    ctx = _ctx(a, w, world_id)
    a.guard.for_comfyui()
    regions = ", ".join(f"{r['name']} ({r.get('terrain', '')})" for r in (w.get("regions") or [])[:3])
    dest = a.settings.path("library") / "worlds" / world_id / "style.png"
    world_image(ctx, w, f"epic wide establishing landscape of the world of {w.get('name', '')}: {w.get('summary', '')} "
                f"{regions}", stable_seed(world_id + "style"), _wide(a), dest, use_style=False)
    images["style"] = ctx.rel(dest)
    a.store.update_world(world_id, {"images": images})
    return images["style"]


def places(a: App, place_ids: list[str], force: bool = False, progress=None) -> int:
    """One wide reference image per place, in the world's style. Returns how many were drawn."""
    todo = []
    for pid in place_ids:
        p = a.store.place(pid)
        if p and (force or not _exists(a, (p.get("images") or {}).get("main"))):
            todo.append(p)
    if not todo:
        return 0
    w = a.store.world(todo[0]["world_id"])
    world_style(a, w["world_id"])
    w = a.store.world(w["world_id"])
    ctx = _ctx(a, w, w["world_id"])
    a.guard.for_comfyui()
    jobs, dests = [], {}
    for p in todo:
        dest = a.settings.path("library") / "places" / p["place_id"] / "main.png"
        prompt = (f"wide establishing shot of {p['name']}, a {p.get('kind', 'place')} in {p.get('region', '')}: "
                  f"{p.get('visual') or p.get('description', '')}, no people, cinematic composition")
        wf, values = image_job(ctx, w, prompt, stable_seed(p["place_id"]) % 2**31, _wide(a), f"mvgen/{p['place_id']}/main")
        jobs.append((p["place_id"], wf, values))
        dests[p["place_id"]] = dest
    n = 0
    for key, refs in run_jobs(ctx, jobs, a.settings.comfyui.image_timeout):
        path = _first(ctx, refs, dests[key], key)
        a.store.update("places", key, {"images": {"main": ctx.rel(path)}})
        n += 1
        if progress:
            progress(f"Drew {n} of {len(todo)} places")
    return n


def _char_folder(a: App, cid: str) -> Path:
    return a.settings.path("library") / "characters" / cid


def character(a: App, character_id: str, force: bool = False) -> dict:
    """Front view (in the everyday outfit) and face portrait. A locked character is never redrawn."""
    c = a.store.character(character_id)
    images = dict(c.get("images") or {})
    locked = (c.get("identity") or {}).get("locked")
    folder = _char_folder(a, character_id)
    need = [k for k in ("front", "portrait_face") if force or not _exists(a, images.get(k))]
    if not need:
        return images
    if locked:
        raise RuntimeError(f"{character_id} {c['name']} is locked but is missing {need}; unlock it to draw new ones "
                           "(the face will change)")
    w = a.store.world(c["world_id"])
    world_style(a, w["world_id"])
    w = a.store.world(w["world_id"])
    ctx = _ctx(a, w, character_id)
    a.guard.for_comfyui()
    who, seed = identity_prompt(c), identity_seed(c)
    wardrobe = c.get("wardrobe") or []
    clothes = wardrobe[0]["description"] if wardrobe else "simple everyday clothes"
    if "front" in need:
        dest = folder / "front.png"
        world_image(ctx, w, f"{who}, wearing {clothes}, full body, front view, standing straight, arms relaxed, "
                    f"facing the viewer, {PLAIN_BG}", seed, _portrait(a), dest)
        images["front"] = ctx.rel(dest)
    if "portrait_face" in need or "front" in need:
        dest = folder / "portrait_face.png"
        world_image(ctx, w, f"{who}, close-up portrait of the face, head and shoulders, looking at the viewer, "
                    f"{PLAIN_BG}", seed, _portrait(a), dest, character_ref=folder / "front.png")
        images["portrait_face"] = ctx.rel(dest)
    a.store.update_character(character_id, {"images": images}, unlocked=not locked)
    if wardrobe and not wardrobe[0].get("image"):
        wardrobe[0]["image"] = images["front"]   # the front view already shows the everyday outfit
        a.store.update("characters", character_id, {"wardrobe": wardrobe})
    return images


def outfits(a: App, character_id: str, outfit_ids: list[str] | None = None, force: bool = False) -> int:
    """One full-body image per outfit, same face (FaceID) and body as the character's front view."""
    c = a.store.character(character_id)
    character(a, character_id)
    c = a.store.character(character_id)
    images = c.get("images") or {}
    folder = _char_folder(a, character_id)
    wardrobe = list(c.get("wardrobe") or [])
    todo = [o for o in wardrobe if (outfit_ids is None or o["outfit_id"] in outfit_ids)
            and (force or not _exists(a, o.get("image")))]
    if not todo:
        return 0
    w = a.store.world(c["world_id"])
    ctx = _ctx(a, w, character_id)
    a.guard.for_comfyui()
    who, seed = identity_prompt(c), identity_seed(c)
    front = a.settings.path_of(images["front"])
    face = a.settings.path_of(images["portrait_face"])
    jobs, dests = [], {}
    for o in todo:
        dest = folder / f"outfit_{o['outfit_id']}.png"
        wf, values = image_job(ctx, w, f"{who}, wearing {o['description']}, full body, front view, standing, {PLAIN_BG}",
                               seed, _portrait(a), f"mvgen/{character_id}/{o['outfit_id']}", character_ref=front,
                               face_ref=face)
        jobs.append((o["outfit_id"], wf, values))
        dests[o["outfit_id"]] = dest
    n = 0
    for key, refs in run_jobs(ctx, jobs, a.settings.comfyui.image_timeout):
        path = _first(ctx, refs, dests[key], key)
        for o in wardrobe:
            if o["outfit_id"] == key:
                o["image"] = ctx.rel(path)
        a.store.update("characters", character_id, {"wardrobe": wardrobe})
        n += 1
    return n


def drop_character(a: App, character_id: str) -> None:
    """Forget a character's design images (after its look changed). Refused while locked."""
    c = a.store.character(character_id)
    if (c.get("identity") or {}).get("locked"):
        raise RuntimeError(f"{c['name']}'s look is locked; unlock it first")
    for rel in (c.get("images") or {}).values():
        if isinstance(rel, str):
            a.settings.path_of(rel).unlink(missing_ok=True)
    wardrobe = c.get("wardrobe") or []
    for o in wardrobe:
        if o.get("image"):
            a.settings.path_of(o["image"]).unlink(missing_ok=True)
            o["image"] = None
    a.store.update_character(character_id, {"images": {}, "wardrobe": wardrobe})
