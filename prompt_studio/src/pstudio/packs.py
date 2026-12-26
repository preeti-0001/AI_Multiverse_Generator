"""Prompt packs: copy-ready prompts built from the stored design, in code.

Nothing here calls the AI, so editing a design or switching the target site is instant. Each pack
names the upload slot where the result made on the external site goes back in.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import Character, NamedText, Place, Project, Scene, Shot

NEG_PERSON = ("blurry, low quality, deformed hands, extra fingers, extra limbs, distorted face, "
              "asymmetrical eyes, text, watermark, signature, cropped head")
NEG_SHEET = NEG_PERSON + ", different characters, inconsistent outfit, background scenery"
NEG_PLACE = "people, characters, text, watermark, signature, blurry, low quality, distorted perspective"
NEG_SHOT = NEG_PERSON + ", subtitles, speech bubbles, split screen"

IMAGE_SITES = {
    "natural": "Plain language: Bing Image Creator, Ideogram, Gemini, ChatGPT, Meta AI, Krea",
    "tags": "Tags + negative: Leonardo, SeaArt, Tensor.art, Stable Diffusion",
    "mj": "Midjourney-style parameters",
}


@dataclass
class Pack:
    key: str                     # unique on the page, used for html ids
    label: str
    kind: str                    # image | video | voice | music | text
    positive: str
    negative: str = ""
    aspect: str = ""
    notes: str = ""
    slot: str = ""               # upload slot for the result
    accept: str = ""             # image | audio | video
    targets: list[tuple[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------- formatting
def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return re.sub(r"\s+([.,])", r"\1", text)


def lc(text: str) -> str:
    """Lowercase the first letter of a fragment placed mid-sentence ('A cloak' -> 'a cloak') when its
    first word is a common word, so names ('Kael's coat') and acronyms keep their capitals."""
    text = (text or "").strip()
    first = text.split(" ", 1)[0].rstrip(",")
    if first and first[0].isupper() and first.lower() in _COMMON:
        return text[0].lower() + text[1:]
    return text


_COMMON = {"a", "an", "the", "low", "high", "mid", "medium", "deep", "soft", "warm", "slow", "fast", "quick", "steady",
           "male", "female", "young", "old", "teen", "adult", "elderly", "child", "smooth", "rough", "breathy",
           "gravelly", "husky", "raspy", "crisp", "clear", "bright", "dark", "light", "calm", "moderate", "minimal",
           "neutral", "slight", "slightly", "very", "long", "short", "black", "white", "grey", "gray", "blue", "red",
           "green", "brown", "simple", "loose", "fitted", "heavy", "lightweight", "thin", "thick", "worn", "patched"}


def sentence_join(*parts: str) -> str:
    out = []
    for part in parts:
        part = _clean(part).rstrip(".")
        if part:
            out.append(part)
    return ". ".join(out) + ("." if out else "")


def tags(text: str) -> str:
    """'A tall woman. Red hair, green eyes.' -> 'A tall woman, Red hair, green eyes'"""
    pieces = re.split(r"[.;\n]+|,\s*", text)
    seen, out = set(), []
    for piece in pieces:
        piece = piece.strip(" .")
        if piece and piece.lower() not in seen:
            seen.add(piece.lower())
            out.append(piece)
    return ", ".join(out)


def image_targets(positive: str, negative: str, aspect: str) -> list[tuple[str, str]]:
    natural = f"{positive} Aspect ratio {aspect}." if aspect else positive
    sd = tags(positive) + (f"\n\nNegative prompt: {negative}" if negative else "")
    no = ", ".join(negative.split(", ")[:6])
    mj = tags(positive) + (f" --ar {aspect}" if aspect else "") + (f" --no {no}" if no else "")
    return [(IMAGE_SITES["natural"], natural), (IMAGE_SITES["tags"], sd), (IMAGE_SITES["mj"], mj)]


def _image(key: str, label: str, positive: str, negative: str, aspect: str, slot: str, notes: str = "") -> Pack:
    return Pack(key=key, label=label, kind="image", positive=positive, negative=negative, aspect=aspect,
                notes=notes, slot=slot, accept="image", targets=image_targets(positive, negative, aspect))


def style_of(p: Project) -> str:
    return p.world.look or p.style or ""


# ---------------------------------------------------------------- characters
def identity(c: Character) -> str:
    """The fixed look, pasted word for word into every prompt with this character."""
    d = c.design
    if d is None:
        return sentence_join(c.name, c.brief)
    return sentence_join(f"{c.name}, {d.species}, {d.age}", d.appearance)


def outfit_of(c: Character, name: str = "") -> NamedText | None:
    if not c.design or not c.design.outfits:
        return None
    n = name.strip().lower()
    return next((o for o in c.design.outfits if o.name.strip().lower() == n), None) or (
        None if n else c.design.outfits[0])


REF_NOTE = ("Keep the face the same everywhere: once the portrait is uploaded here, attach it as the "
            "character / image reference on sites that allow it (Leonardo Character Reference, Ideogram "
            "Character, Gemini or ChatGPT with an image, Kling Elements).")


def character_packs(p: Project, c: Character) -> list[Pack]:
    if c.design is None:
        return []
    d, style = c.design, style_of(p)
    who = identity(c)
    first = outfit_of(c)
    wearing = f"wearing {lc(first.description)}" if first else ""
    packs = [
        _image("portrait", "Portrait (face reference)", sentence_join(
            style, f"Character portrait of {who.rstrip('.')}", wearing,
            "head and shoulders, facing the camera, neutral expression, plain light grey background, soft even studio light"),
            NEG_PERSON + ", multiple people", "3:4", "portrait",
            "Make this first and pick the best face. It becomes the reference for every other picture."),
        _image("turnaround", "Character sheet: front, side, back", sentence_join(
            style, f"Character reference sheet of {who.rstrip('.')}", wearing,
            "full body shown three times side by side: front view, side view, back view, same character, "
            "standing in a relaxed neutral pose, plain white background, even lighting"),
            NEG_SHEET, "16:9", "turnaround", REF_NOTE),
        _image("expressions", "Expression sheet", sentence_join(
            style, f"Expression sheet of {who.rstrip('.')}",
            "a grid of head shots of the same character showing: " + "; ".join(d.expressions),
            "plain background"), NEG_SHEET, "1:1", "expressions", REF_NOTE),
    ]
    for i, o in enumerate(d.outfits):
        packs.append(_image(f"outfit_{i}", f"Outfit: {o.name}", sentence_join(
            style, f"Full body character design of {who.rstrip('.')}", f"wearing {lc(o.description)}",
            "standing pose, facing three-quarters to the camera, plain background"),
            NEG_PERSON + ", multiple people", "2:3", f"outfit_{i}", REF_NOTE))
    packs.append(voice_pack(c))
    return packs


def voice_text(c: Character) -> str:
    v = c.design.voice if c.design else None
    if v is None:
        return ""
    age = f"{v.age.strip()}-year-old" if v.age.strip().isdigit() else lc(v.age)
    who = " ".join(x for x in (age, lc(v.gender)) if x)
    traits = [lc(x) for x in (v.pitch and f"{v.pitch} pitch", v.pace and f"{v.pace} pace",
                              v.accent and f"{v.accent} accent", v.texture) if x]
    head = ", ".join([f"A {who} voice" if who else "A voice", *traits]) if (who or traits) else ""
    return sentence_join(head, v.description)


def voice_pack(c: Character) -> Pack:
    desc = voice_text(c)
    sample = c.design.voice.sample_line if c.design else ""
    return Pack(key="voice", label="Voice", kind="voice", positive=desc, slot="voice", accept="audio",
                notes="Design the voice from the description, generate the sample line, and upload the take you like. "
                      "Reuse the same voice (or clone this sample) for all of this character's lines.",
                targets=[("Voice description: ElevenLabs Voice Design, Hume, other voice designers", desc),
                         ("Sample line to generate", sample)])


# ---------------------------------------------------------------- places
def place_pack(p: Project, place: Place, aspect: str) -> Pack:
    pos = sentence_join(style_of(p), f"Establishing shot of {place.name}, {place.kind}".rstrip(", "),
                        place.visual or place.description, place.mood and f"mood: {place.mood}", "no people")
    return _image("place", "Establishing image", pos, NEG_PLACE, aspect, "image",
                  "Use this as the background reference for every shot in this place.")


GIF_EXT = {".gif", ".mp4", ".webm"}


def place_gif_pack(p: Project, place: Place, aspect: str) -> Pack:
    """A short seamless loop of the place: animate the establishing image, then save it as a GIF."""
    motion = sentence_join(
        f"Subtle looping ambient motion in {place.name}" + (f", {lc(place.mood)} mood" if place.mood else ""),
        "Only small natural movement that fits the scene, such as drifting clouds or mist, moving water, swaying "
        "plants, flickering lights or floating dust",
        "Camera locked off, no people, no cuts, the last frame matches the first so it loops seamlessly")
    scene = sentence_join(style_of(p), f"{place.name}, {place.kind}".rstrip(", "), place.visual or place.description)
    return Pack(key="place_gif", label="Animated loop (GIF)", kind="gif", positive=motion, slot="gif", accept="gif",
                aspect=aspect,
                notes="Upload the establishing image as the start frame (and end frame, if the site allows) and make a "
                      "3 to 5 second clip. Turn it into a GIF with a free converter such as ezgif.com (Video to GIF), "
                      "or upload the MP4 / WebM here as is.",
                targets=[("Image-to-video loop: Kling, Hailuo, Pika, Luma, Vidu, Wan", f"{motion} 4 seconds."),
                         ("Text-to-video / text-to-GIF (no start frame)", sentence_join(scene, motion))])


def place_packs(p: Project, place: Place, aspect: str) -> list[Pack]:
    return [place_pack(p, place, aspect), place_gif_pack(p, place, aspect)]


# ---------------------------------------------------------------- shots
def shot_packs(p: Project, scene: Scene, shot: Shot, aspect: str) -> list[Pack]:
    place = p.place(scene.place_id)
    outfits = {x.character_id: x.outfit for x in scene.characters}
    people = []
    for cid in shot.character_ids:
        c = p.character(cid)
        if c:
            o = outfit_of(c, outfits.get(cid, ""))
            people.append(sentence_join(identity(c).rstrip("."), f"wearing {lc(o.description)}" if o else outfits.get(cid, "")))
    setting = ""
    if place:
        setting = f"Setting: {place.name}, {place.visual or place.description}"
    pos = sentence_join(style_of(p), f"{shot.framing} shot, {shot.composition}", setting,
                        scene.time_of_day and f"time of day: {scene.time_of_day}", *people)
    refs = [p.character(cid).name for cid in shot.character_ids if p.character(cid)]
    if refs:
        note = f"Attach the uploaded portrait of {', '.join(refs)} as character reference, and the place image as style reference."
    else:
        note = "Attach the uploaded place image as a style / composition reference."
    image = _image(f"shot_{shot.id}_img", "Still image", pos, NEG_SHOT, aspect, "still", note)
    motion = sentence_join(shot.motion, shot.camera_move and f"Camera: {shot.camera_move}")
    video = Pack(key=f"shot_{shot.id}_vid", label="Animate (image-to-video)", kind="video", positive=motion,
                 slot="clip", accept="video", aspect=aspect,
                 notes=f"Upload the still as the start frame, {shot.duration} seconds. Keep motion small so the face stays stable.",
                 targets=[("Image-to-video: Kling, Hailuo, Pika, Luma, Vidu, Wan", f"{motion} {shot.duration} seconds."),
                          ("Text-to-video (no start frame)", sentence_join(pos, motion))])
    return [image, video]


def speaker_name(p: Project, speaker_id: str) -> str:
    c = p.character(speaker_id)
    return c.name if c else speaker_id


def music_pack(scene: Scene) -> Pack | None:
    m = scene.music
    if m is None:
        return None
    pos = ", ".join(x for x in (m.genre, m.mood, m.instruments, m.tempo) if x) + ", instrumental, background score"
    return Pack(key=f"music_{scene.id}", label="Music & ambience", kind="music", positive=pos, slot="music",
                accept="audio", notes="Instrumental only, so dialogue stays clear.",
                targets=[("Suno / Udio / Stable Audio (instrumental)", pos),
                         ("Ambience (sound effects sites, Freesound, ElevenLabs SFX)", m.ambience)])
