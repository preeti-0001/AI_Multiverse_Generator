"""Export a world as one Markdown document (every design and prompt), or a ZIP of that plus all uploads."""
from __future__ import annotations

import io
import re
import zipfile

from .models import Project
from .packs import Pack, character_packs, identity, music_pack, place_packs, shot_packs, speaker_name, voice_text
from .store import Store


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "world"


def _pack_md(pack: Pack, uploads: dict) -> list[str]:
    out = [f"**{pack.label}**" + (f" ({pack.aspect})" if pack.aspect else "")]
    out += ["```", pack.positive, "```"]
    if pack.negative:
        out.append(f"Negative: `{pack.negative}`")
    if pack.slot and pack.slot in uploads:
        out.append(f"Uploaded: `{uploads[pack.slot].path}`")
    return out + [""]


def to_markdown(p: Project, aspect: str) -> str:
    w = p.world
    md = [f"# {p.display_name}", "", f"*{w.logline}*" if w.logline else "", "", w.overview, ""]
    if w.rules:
        md += ["## Rules", *[f"- {r}" for r in w.rules], ""]
    if w.factions:
        md += ["## Factions", *[f"- **{f.name}**: {f.description}" for f in w.factions], ""]
    if w.species:
        md += ["## Species", *[f"- **{s.name}**: {s.description}" for s in w.species], ""]
    if w.look:
        md += ["## Visual style", w.look, f"Palette: {w.palette}", ""]

    md += ["## Places", ""]
    for pl in p.places:
        md += [f"### {pl.name}", f"*{pl.kind}* · {pl.mood}", "", pl.description, ""]
        for pk in place_packs(p, pl, aspect):
            md += _pack_md(pk, pl.uploads)

    md += ["## Characters", ""]
    for c in p.characters:
        md += [f"### {c.name}", f"*{c.role}*", "", c.brief, ""]
        if c.design:
            d = c.design
            md += [d.summary, "", "**Identity (use word for word):**", "", f"> {identity(c)}", "",
                   f"**Personality:** {d.personality}", "", f"**History:** {d.history}", "",
                   f"**Mannerisms:** {d.mannerisms}", "", f"**Voice:** {voice_text(c)}", ""]
            for pack in character_packs(p, c):
                md += _pack_md(pack, c.uploads)

    for s in p.stories:
        md += [f"## Story: {s.title or 'Untitled'}", "", f"*{s.logline}*", "", s.synopsis, ""]
        if s.cast:
            md += ["**Cast:** " + ", ".join(f"{speaker_name(p, e.character_id)} ({e.role})" for e in s.cast), ""]
        for e in s.episodes:
            md += [f"### Episode {e.number}: {e.title}", "", e.summary, ""]
            for n, sc in enumerate(e.scenes, start=1):
                md += [f"#### Scene {n}: {sc.place_name}, {sc.time_of_day}", "", sc.action, ""]
                md += [f"- **{speaker_name(p, ln.speaker_id)}** ({ln.emotion}): {ln.text}" for ln in sc.lines] + [""]
                for k, sh in enumerate(sc.shots, start=1):
                    md += [f"**Shot {n}.{k}**: {sh.framing}, {sh.camera_move}, {sh.duration}s", ""]
                    for pack in shot_packs(p, sc, sh, aspect):
                        md += _pack_md(pack, sh.uploads)
                mp = music_pack(sc)
                if mp:
                    md += _pack_md(mp, sc.uploads)
    return "\n".join(md).replace("\n\n\n", "\n\n")


def to_zip(store: Store, p: Project, aspect: str) -> tuple[str, bytes]:
    name = _slug(p.display_name)
    buf = io.BytesIO()
    folder = store.folder(p.id)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{name}/{name}.md", to_markdown(p, aspect))
        z.writestr(f"{name}/project.json", p.model_dump_json(indent=2))
        uploads = folder / "uploads"
        if uploads.exists():
            for f in sorted(uploads.rglob("*")):
                if f.is_file():
                    z.write(f, f"{name}/{f.relative_to(folder).as_posix()}")
    return f"{name}.zip", buf.getvalue()
