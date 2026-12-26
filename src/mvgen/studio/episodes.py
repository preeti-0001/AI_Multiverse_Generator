"""Episode scripts: a scene outline first (place, time, who wears what), then each scene's action
and dialogue, one call per scene, each seeing only the previous scene's ending and last lines.
Then a continuity check (Python rules, plus a few soft notes from the model).

Memory: an episode sees the recaps of the story's published episodes (or the summaries of
earlier ones not yet made), never their full scripts, so the prompts stay small.
"""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from pydantic import Field, create_model

from ..story.models import ContinuityFinding, SoftNotes
from . import brief
from .models import EpisodeOutline, SceneOutline, SceneWriting, SuggestedEpisode
from .stories import StepError, new_episode

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)

NARRATOR = "NARRATOR"
SUPERNATURAL = ("magic", "spell", "teleport", "superpower", "telepathy", "wizard", "witchcraft", "levitate",
                "resurrect", "invisible", "curse")


def _load(a: App, episode_id: str) -> tuple[dict, dict, dict]:
    ep = a.store.episode(episode_id)
    if not ep:
        raise KeyError(f"no episode {episode_id}")
    s = a.store.story(ep["story_id"])
    return ep, s, a.store.world(ep["world_id"])


def scene_count(a: App, minutes: float) -> tuple[int, int]:
    cfg = a.settings.episode
    target = round(minutes * 60 / cfg.seconds_per_scene)
    lo = max(cfg.min_scenes, target - 1)
    return lo, max(lo, min(cfg.max_scenes, target + 1))


def recaps(a: App, s: dict, before: int) -> str:
    rows = [e for e in a.store.episodes(s["story_id"]) if e["n"] < before][-a.settings.episode.recap_episodes:]
    return "\n".join(f"Episode {e['n']} {e['title']}: {e.get('recap') or e.get('summary', '')}" for e in rows) \
        or "This is the first episode."


def _context(a: App, s: dict) -> tuple[list[dict], list[dict], list[dict]]:
    cast = [c for c in (a.store.character(m["character_id"]) for m in s.get("cast") or []) if c]
    roles = {m["character_id"]: m.get("role", "") for m in s.get("cast") or []}
    for c in cast:
        c["role"] = roles.get(c["character_id"]) or c.get("role", "")
    setting = s.get("setting") or {}
    places = [p for p in (a.store.place(pid) for pid in setting.get("places", [])) if p]
    relics = a.store.find("relics", {"relic_id": {"$in": setting.get("relics", [])}})
    return cast, places, relics


# ---- writing ----------------------------------------------------------------------------------

def write_script(a: App, episode_id: str, note: str = "", scene: int | None = None, progress=None) -> None:
    """Write the whole script (outline, then scenes), or with `scene` rewrite just that scene."""
    ep, s, w = _load(a, episode_id)
    cast, places, relics = _context(a, s)
    if not cast or not places:
        raise StepError("the story needs an approved cast and setting first")
    a.guard.for_llm()
    before = ep.get("status") or "planned"
    if before == "scripting":  # left over from a job that died
        before = "script_ready" if (ep.get("script") or {}).get("scenes") else "planned"
    a.store.update_episode(episode_id, {"status": "scripting"})
    try:
        _write(a, episode_id, ep, s, w, cast, places, relics, note, scene, progress)
    except BaseException:
        # Put the old status back, or the page shows "Writing the script…" for a job that has died.
        a.store.update_episode(episode_id, {"status": before})
        raise


def _write(a: App, episode_id: str, ep, s, w, cast, places, relics, note: str, scene, progress) -> None:
    script = ep.get("script") or {}
    if scene is None:
        if script and not note:
            a.store.bump_generation(episode_id, "script")  # "write again": a fresh answer
        a.llm.cache_salt = f"script:{a.store.generation(episode_id, 'script')}"
        if progress:
            progress("Planning the scenes…")
        script = _outline(a, ep, s, w, cast, places, relics, note, script)
        a.store.update_episode(episode_id, {"script": script, "title": script["title"]})
        todo = range(len(script["scenes"]))
    else:
        if not script or not 0 <= scene < len(script.get("scenes", [])):
            raise StepError("no such scene")
        a.store.bump_generation(episode_id, f"scene{scene}")
        a.llm.cache_salt = f"scene{scene}:{a.store.generation(episode_id, f'scene{scene}')}"
        todo = [scene]
    for i in todo:
        if progress:
            progress(f"Writing scene {i + 1} of {len(script['scenes'])}…")
        _write_scene(a, ep, w, script, i, cast, places, note if scene is not None else "")
        a.store.update_episode(episode_id, {"script": script})
    check(a, episode_id, soft=True)
    a.store.update_episode(episode_id, {"status": "script_ready"})


def _outline(a: App, ep, s, w, cast, places, relics, note: str, previous: dict) -> dict:
    lo, hi = scene_count(a, ep.get("minutes", 3))
    place_ids = {p["place_id"] for p in places}
    wardrobe = {c["character_id"]: {o["outfit_id"] for o in c.get("wardrobe") or []} for c in cast}

    def validate(o: EpisodeOutline) -> list[str]:
        probs = []
        if not lo <= len(o.scenes) <= hi:
            probs.append(f"scenes: write between {lo} and {hi} scenes, not {len(o.scenes)}")
        for k, sc in enumerate(o.scenes, start=1):
            if sc.place_id not in place_ids:
                probs.append(f"scene {k}: place_id must be one of {sorted(place_ids)}")
            if not sc.characters:
                probs.append(f"scene {k}: put at least one character in it")
            for ap in sc.characters:
                if ap.character_id not in wardrobe:
                    probs.append(f"scene {k}: {ap.character_id} is not in the cast {sorted(wardrobe)}")
                elif ap.outfit_id and ap.outfit_id not in wardrobe[ap.character_id]:
                    probs.append(f"scene {k}: {ap.character_id} has no outfit {ap.outfit_id}; use one of "
                                 f"{sorted(wardrobe[ap.character_id])} or describe a new one")
                elif not ap.outfit_id and not ap.new_outfit_description.strip():
                    probs.append(f"scene {k}: {ap.character_id} needs an outfit_id or a new outfit description")
        return probs

    # The scene count goes into the JSON schema too: Ollama turns the schema into a grammar, so a small
    # model cannot stop after one scene, which it does even when the prompt and the retry ask for more.
    outline_model = create_model("EpisodeOutline", __base__=EpisodeOutline,
                                 scenes=(list[SceneOutline], Field(min_length=lo, max_length=hi)))
    out = a.llm.structured(outline_model, a.prompts.render(
        "episode_outline", n=ep["n"], title=(s.get("outline") or {}).get("title", ""), world=brief.world_brief(w),
        writing_rules=brief.writing_rules(w), outline=brief.outline_text(s.get("outline") or {}),
        recaps=recaps(a, s, ep["n"]), episode_title=ep["title"], episode_summary=ep.get("summary", ""),
        cast=brief.characters_text(cast, with_wardrobe=True), places=brief.places_text(places),
        relics=brief.relics_text(relics), min_scenes=lo, max_scenes=hi, minutes=ep.get("minutes", 3),
        revision=brief.revision_block(note, _outline_only(previous) if note else None),
    ), validate=validate, temperature=a.settings.llm.creative_temperature)
    scenes = []
    for sc in out.scenes:
        chars = []
        for ap in sc.characters:
            oid = ap.outfit_id or add_outfit(a, ap.character_id, ap.new_outfit_name or "new outfit",
                                             ap.new_outfit_description)
            chars.append({"character_id": ap.character_id, "outfit_id": oid})
        scenes.append({"place_id": sc.place_id, "time_of_day": sc.time_of_day, "characters": chars,
                       "summary": sc.summary, "ends_with": sc.ends_with, "action": "", "dialogues": [],
                       "mood": "", "camera_notes": "", "music": ""})
    return {"title": out.title or ep["title"], "summary": out.summary, "scenes": scenes}


def _outline_only(script: dict) -> dict:
    return {"title": script.get("title"), "scenes": [{k: sc.get(k) for k in ("place_id", "time_of_day", "characters",
                                                                            "summary", "ends_with")}
                                                     for sc in script.get("scenes", [])]}


def add_outfit(a: App, character_id: str, name: str, description: str) -> str:
    c = a.store.character(character_id) or {}
    wardrobe = list(c.get("wardrobe") or [])
    for o in wardrobe:
        if o["description"].strip().lower() == description.strip().lower():
            return o["outfit_id"]
    nums = [int(m.group(1)) for o in wardrobe if (m := re.match(r"O(\d+)$", o["outfit_id"]))]
    oid = f"O{max(nums, default=0) + 1}"
    wardrobe.append({"outfit_id": oid, "name": name.strip() or "outfit", "description": description.strip(), "image": None})
    a.store.update("characters", character_id, {"wardrobe": wardrobe})
    return oid


def _names(cast: list[dict]) -> dict[str, str]:
    return {c["character_id"]: c["name"] for c in cast}


def _write_scene(a: App, ep, w, script: dict, i: int, cast, places, note: str) -> None:
    scenes = script["scenes"]
    sc = scenes[i]
    names = _names(cast)
    by_id = {c["character_id"]: c for c in cast}
    place = next((p for p in places if p["place_id"] == sc["place_id"]), {})
    present_ids = [x["character_id"] for x in sc["characters"]]
    max_lines = a.settings.episode.max_dialogue_lines_per_scene

    def outfit(cid: str, oid: str) -> str:
        return next((o["name"] for o in by_id.get(cid, {}).get("wardrobe") or [] if o["outfit_id"] == oid), oid)

    present = "\n".join(f"- {cid} {names.get(cid, cid)} ({by_id.get(cid, {}).get('role', '')}), wearing "
                        f"{outfit(cid, x['outfit_id'])}. Personality: {by_id.get(cid, {}).get('personality', '')}"
                        for x in sc["characters"] for cid in [x["character_id"]])
    if i:
        prev = scenes[i - 1]
        last = prev.get("dialogues", [])[-3:]
        previous = f"{prev['summary']} It ended with: {prev.get('ends_with', '')}" + (
            "\nIts last lines:\n" + "\n".join(f"  {names.get(d['character_id'], d['character_id'])}: \"{d['text']}\""
                                               for d in last) if last else "")
    else:
        previous = "This is the first scene of the episode."
    nxt = scenes[i + 1]["summary"] if i + 1 < len(scenes) else "This is the last scene: it ends the episode."

    def validate(o: SceneWriting) -> list[str]:
        probs = []
        for d in o.dialogues:
            if d.character_id != NARRATOR and d.character_id not in present_ids:
                probs.append(f"speaker {d.character_id} must be one of {present_ids} or {NARRATOR}")
            if not d.text.strip():
                probs.append("every line needs text")
        if len(o.dialogues) > max_lines:
            probs.append(f"at most {max_lines} lines, not {len(o.dialogues)}")
        return probs

    out = a.llm.structured(SceneWriting, a.prompts.render(
        "scene_write", scene_number=i + 1, scene_count=len(scenes), episode_title=script.get("title", ep["title"]),
        writing_rules=brief.writing_rules(w), place=f"{place.get('name', '')}: {place.get('description', '')}",
        time_of_day=sc["time_of_day"], present=present, summary=sc["summary"], ends_with=sc["ends_with"],
        previous=previous, next=nxt, max_lines=max_lines,
        revision=brief.revision_block(note, {k: sc.get(k) for k in ("action", "dialogues")} if note else None),
    ), validate=validate, temperature=a.settings.llm.creative_temperature)
    sc.update(out.model_dump())


def save_scene(a: App, episode_id: str, index: int, data: dict) -> None:
    ep, s, w = _load(a, episode_id)
    script = ep.get("script") or {}
    if not 0 <= index < len(script.get("scenes", [])):
        raise StepError("no such scene")
    script["scenes"][index].update(data)
    a.store.update_episode(episode_id, {"script": script, "status": "script_ready"})
    check(a, episode_id, soft=False)


def move_scene(a: App, episode_id: str, index: int, action: str) -> None:
    ep = a.store.episode(episode_id)
    scenes = (ep.get("script") or {}).get("scenes", [])
    if not 0 <= index < len(scenes):
        raise StepError("no such scene")
    if action == "delete":
        if len(scenes) == 1:
            raise StepError("an episode needs at least one scene")
        scenes.pop(index)
    elif action == "up" and index > 0:
        scenes[index - 1], scenes[index] = scenes[index], scenes[index - 1]
    elif action == "down" and index + 1 < len(scenes):
        scenes[index + 1], scenes[index] = scenes[index], scenes[index + 1]
    a.store.update_episode(episode_id, {"script": ep["script"], "status": "script_ready"})
    check(a, episode_id, soft=False)


def approve_script(a: App, episode_id: str, force: bool = False) -> None:
    ep = a.store.episode(episode_id)
    if not (ep.get("script") or {}).get("scenes"):
        raise StepError("write the script first")
    report = check(a, episode_id, soft=False, keep_soft=True)
    if not report["passed"] and not force:
        raise StepError("the continuity check found errors; fix them or approve anyway")
    a.store.update_episode(episode_id, {"status": "script_approved"})


# ---- continuity ---------------------------------------------------------------------------------

def check(a: App, episode_id: str, soft: bool = False, keep_soft: bool = False) -> dict:
    """Hard rules in Python (errors and warnings); with `soft`, the model adds notes as warnings."""
    ep, s, w = _load(a, episode_id)
    cast, places, relics = _context(a, s)
    script = ep.get("script") or {}
    findings: list[ContinuityFinding] = []

    def add(level: str, check_: str, msg: str, scene: int | None = None) -> None:
        findings.append(ContinuityFinding(level=level, check=check_, scene_id=f"Scene {scene + 1}" if scene is not None
                                          else None, message=msg))

    cast_ids = {c["character_id"] for c in cast}
    place_ids = {p["place_id"] for p in places}
    dead = {e["character_id"] for e in a.store.events(character_ids=list(cast_ids), limit=1000)
            if e["kind"] == "death" and e.get("story_id") != episode_id}
    max_lines = a.settings.episode.max_dialogue_lines_per_scene
    last_outfit: dict[str, str] = {}
    for i, sc in enumerate(script.get("scenes", [])):
        if sc.get("place_id") not in place_ids:
            world_place = a.store.place(sc.get("place_id", ""))
            if world_place and world_place["world_id"] == w["world_id"]:
                add("warning", "place", f"{world_place['name']} is not in this story's setting", i)
            else:
                add("error", "place", f"unknown place {sc.get('place_id')}", i)
        present = [x["character_id"] for x in sc.get("characters", [])]
        for x in sc.get("characters", []):
            cid = x["character_id"]
            c = a.store.character(cid)
            if not c:
                add("error", "character", f"unknown character {cid}", i)
                continue
            if cid not in cast_ids:
                add("warning", "character", f"{c['name']} is not in this story's cast", i)
            if c.get("status") == "dead" or cid in dead:
                add("error", "character_dead", f"{c['name']} is dead", i)
            if x.get("outfit_id") not in {o["outfit_id"] for o in c.get("wardrobe") or []}:
                add("error", "outfit", f"{c['name']} has no outfit {x.get('outfit_id')}", i)
            if cid in last_outfit and last_outfit[cid] != x.get("outfit_id"):
                add("info", "outfit_change", f"{c['name']} changes clothes here; make sure the story explains it", i)
            last_outfit[cid] = x.get("outfit_id")
        for d in sc.get("dialogues", []):
            if d.get("character_id") != NARRATOR and d.get("character_id") not in present:
                add("error", "speaker", f"{d.get('character_id')} speaks but is not in the scene", i)
        if len(sc.get("dialogues", [])) > max_lines:
            add("warning", "length", f"{len(sc['dialogues'])} lines; at most {max_lines} fit the time", i)
        if not sc.get("action") and not sc.get("dialogues"):
            add("warning", "empty", "this scene has no action or dialogue yet", i)
        if (w.get("basics") or {}).get("magic") == "none":
            text = " ".join([sc.get("action", "")] + [d.get("text", "") for d in sc.get("dialogues", [])]).lower()
            for word in SUPERNATURAL:
                if re.search(r"\b" + word + r"\b", text):
                    add("warning", "realism", f"'{word}' in a world without magic", i)

    if soft and script.get("scenes"):
        names = _names(cast)
        script_txt = script_text(script, names, {p["place_id"]: p["name"] for p in places})
        try:
            notes = a.llm.structured(SoftNotes, a.prompts.render(
                "continuity_soft", guidance="\n".join(f"- {r}" for r in w.get("rules") or []) or brief.NONE,
                bible=brief.world_brief(w) + "\n\nCast:\n" + brief.characters_text(cast),
                events=recaps(a, s, ep["n"]), screenplay=script_txt))
            findings += [ContinuityFinding(level="warning", check="writer_notes", scene_id=n.scene_id, message=n.note)
                         for n in notes.notes[:8]]
        except Exception as exc:  # noqa: BLE001 - soft notes are optional
            log.warning("soft continuity notes failed: %s", exc)
    elif keep_soft:
        old = (ep.get("continuity") or {}).get("findings") or []
        findings += [ContinuityFinding(**f) for f in old if f.get("check") == "writer_notes"]
    report = {"passed": not any(f.level == "error" for f in findings),
              "findings": [f.model_dump() for f in findings]}
    a.store.update_episode(episode_id, {"continuity": report})
    return report


def script_text(script: dict, names: dict[str, str], place_names: dict[str, str]) -> str:
    out = [f"TITLE: {script.get('title', '')}", ""]
    for i, sc in enumerate(script.get("scenes", []), start=1):
        who = ", ".join(names.get(x["character_id"], x["character_id"]) for x in sc.get("characters", []))
        out.append(f"Scene {i}: {place_names.get(sc.get('place_id'), sc.get('place_id'))}, {sc.get('time_of_day', '')}. "
                   f"Present: {who}")
        out.append(f"  {sc.get('action') or sc.get('summary', '')}")
        for d in sc.get("dialogues", []):
            out.append(f"  {names.get(d['character_id'], d['character_id'])}: \"{d['text']}\"")
        out.append("")
    return "\n".join(out)


# ---- more episodes ---------------------------------------------------------------------------------

def add_episode(a: App, story_id: str, title: str = "", summary: str = "", wish: str = "") -> str:
    """A new episode at the end of the story: the creator's title and summary, or the AI's suggestion."""
    s = a.store.story(story_id)
    w = a.store.world(s["world_id"])
    n = max([e["n"] for e in a.store.episodes(story_id)], default=0) + 1
    if not (title.strip() and summary.strip()):
        a.guard.for_llm()
        out = a.llm.structured(SuggestedEpisode, a.prompts.render(
            "suggest_episode", n=n, world=brief.world_brief(w), outline=brief.outline_text(s.get("outline") or {}),
            recaps=recaps(a, s, n), wish=wish or title or "(none)"), temperature=a.settings.llm.creative_temperature)
        title, summary = title.strip() or out.title, summary.strip() or out.summary
    eid = new_episode(a, s, n, title.strip(), summary.strip())
    outline = dict(s.get("outline") or {})
    outline["episodes"] = list(outline.get("episodes") or []) + [{"title": title, "summary": summary}]
    a.store.update_story(story_id, {"outline": outline, "episodes_planned": len(outline["episodes"])})
    return eid
