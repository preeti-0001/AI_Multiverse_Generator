"""Reference images for the world's things: the world's style image, one image per place, each
character's front view and face portrait, and one image per outfit.

They are drawn once and reused by every story and episode: places steer every keyframe set there
(as the style image), outfits steer the body and clothes, the face portrait steers the face (FaceID).
Every function draws only what is missing, unless `force` is given.
"""
from __future__ import annotations

import logging
import random
from pathlib import Path
from typing import TYPE_CHECKING

from ..story.media import _first, image_job, identity_seed, run_jobs, world_image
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


DESIGN_KEYS = ("front", "portrait_face")


def _tweak(spec: dict | None, default_seed: int) -> tuple[int, str]:
    """(seed, fix words) for one design image: set by a manual redraw, else the identity seed."""
    spec = spec or {}
    return int(spec.get("seed") or default_seed), _esc((spec.get("note") or "").strip())


def _esc(text: str) -> str:
    """ComfyUI reads (words:1.2) as weighting: brackets in stored text must be literal."""
    return text.replace("(", r"\(").replace(")", r"\)")


def _who(c: dict) -> str:
    """Who to draw, for the design pictures: age, gender, species and the fixed face/body words.
    No name: the image model doesn't know it, and a title in it ("Queen ...") only adds a crown."""
    person = " ".join(str(x) for x in (f"{c['age']}-year-old" if c.get("age") else "", c.get("gender", ""),
                                       c.get("species", "")) if x)
    return ", ".join(x for x in (person, _esc(c.get("appearance", ""))) if x)


def body_prompt(c: dict, clothes: str, note: str = "") -> str:
    """A full-body reference picture: the framing first (SDXL weighs the first words most), then the
    fix asked for, then the clothes (weighted up so they win over the art style), then face and body."""
    return ", ".join(x for x in (
        "(full body shot, head to toe:1.3), one person standing, front view, centered, whole figure in frame, "
        "(feet and shoes visible:1.2), arms relaxed, " + PLAIN_BG,
        note,
        f"(wearing {_esc(clothes)}:1.15)",
        _who(c),
    ) if x)


def face_prompt(c: dict, note: str = "") -> str:
    return ", ".join(x for x in (
        f"close-up portrait of the face, head and shoulders, looking at the viewer, {PLAIN_BG}", note, _who(c),
    ) if x)


def character(a: App, character_id: str, force: bool = False, only: str | None = None) -> dict:
    """Front view (in the everyday outfit) and face portrait. A locked character is never redrawn.

    `only` ("front" or "portrait_face") draws just that image; otherwise a new front view also
    brings a new face portrait drawn from it."""
    c = a.store.character(character_id)
    images = dict(c.get("images") or {})
    locked = (c.get("identity") or {}).get("locked")
    folder = _char_folder(a, character_id)
    keys = (only,) if only else DESIGN_KEYS
    need = [k for k in keys if force or not _exists(a, images.get(k))]
    if not only and "front" in need and "portrait_face" not in need:
        need.append("portrait_face")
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
    base_seed = identity_seed(c)
    ic = a.settings.image
    design = c.get("design") or {}
    wardrobe = c.get("wardrobe") or []
    clothes = wardrobe[0]["description"] if wardrobe else "simple everyday clothes"
    if "front" in need:
        seed, note = _tweak(design.get("front"), base_seed)
        dest = folder / "front.png"
        world_image(ctx, w, body_prompt(c, clothes, note), seed, _portrait(a), dest, design=True,
                    extra_negative=ic.full_body_negative)
        images["front"] = ctx.rel(dest)
    if "portrait_face" in need:
        seed, note = _tweak(design.get("portrait_face"), base_seed)
        dest = folder / "portrait_face.png"
        front = folder / "front.png"
        world_image(ctx, w, face_prompt(c, note), seed, _portrait(a), dest,
                    character_ref=front if front.exists() else None, design=True)
        images["portrait_face"] = ctx.rel(dest)
    a.store.update_character(character_id, {"images": images}, unlocked=not locked)
    if wardrobe and not wardrobe[0].get("image") and images.get("front"):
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
    base_seed, ic = identity_seed(c), a.settings.image
    front = a.settings.path_of(images["front"])
    face = a.settings.path_of(images["portrait_face"])
    jobs, dests = [], {}
    for o in todo:
        seed, note = _tweak(o, base_seed)
        dest = folder / f"outfit_{o['outfit_id']}.png"
        # the front view steers the body only lightly here, or its everyday clothes leak into every outfit
        wf, values = image_job(ctx, w, body_prompt(c, o["description"], note), seed, _portrait(a),
                               f"mvgen/{character_id}/{o['outfit_id']}", character_ref=front, face_ref=face,
                               design=True, character_weight=ic.outfit_character_weight,
                               extra_negative=ic.full_body_negative)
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


def redraw(a: App, character_id: str, target: str, note: str = "", new_seed: bool = True) -> None:
    """Redraw one picture of a character: "portrait_face", "front" (full body) or an outfit id.

    `note` is added to that picture's prompt (e.g. "short silver hair, scar over the left eye") and kept
    for later redraws; `new_seed` picks a fresh variation, since the same seed and prompt give the same
    picture. The face and full body can't change while the face is locked; outfits always can (they keep
    the locked face through FaceID)."""
    c = a.store.character(character_id)
    seed = random.randrange(1, 2**31) if new_seed else None
    if target in DESIGN_KEYS:
        if (c.get("identity") or {}).get("locked"):
            raise RuntimeError(f"{c['name']}'s face is locked; unlock it to redraw the {_LABELS[target]}")
        design = dict(c.get("design") or {})
        spec = dict(design.get(target) or {})
        spec["note"] = note.strip()
        if seed:
            spec["seed"] = seed
        design[target] = spec
        a.store.update("characters", character_id, {"design": design})
        character(a, character_id, force=True, only=target)
        return
    wardrobe = list(c.get("wardrobe") or [])
    outfit = next((o for o in wardrobe if o["outfit_id"] == target), None)
    if outfit is None:
        raise ValueError(f"{c['name']} has no outfit {target}")
    outfit["note"] = note.strip()
    if seed:
        outfit["seed"] = seed
    a.store.update("characters", character_id, {"wardrobe": wardrobe})
    outfits(a, character_id, [target], force=True)


_LABELS = {"front": "full body", "portrait_face": "face"}


def new_seeds(a: App, character_id: str) -> None:
    """Fresh seeds for every design image (kept notes stay), so "redraw everything" gives new pictures."""
    c = a.store.character(character_id)
    design = {k: dict((c.get("design") or {}).get(k) or {}, seed=random.randrange(1, 2**31)) for k in DESIGN_KEYS}
    wardrobe = [dict(o, seed=random.randrange(1, 2**31)) for o in c.get("wardrobe") or []]
    a.store.update("characters", character_id, {"design": design, "wardrobe": wardrobe})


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
