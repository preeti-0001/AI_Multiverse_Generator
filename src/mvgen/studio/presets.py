"""The choices offered when a world is created: art style, magic and technology level.

An art style decides the world's `mode`: "realistic" worlds get grounded stories and photoreal
pictures; "stylized" worlds may be fantastical (within their own rules).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ArtStyle:
    key: str
    label: str
    mode: str          # realistic | stylized
    style: str         # added to every image prompt of the world
    negative: str = ""
    hint: str = ""     # shown under the choice


ART_STYLES: list[ArtStyle] = [
    ArtStyle("photoreal", "Photoreal cinematic", "realistic",
             "photorealistic cinematic film still, live-action, natural light, realistic skin texture, 35mm lens, "
             "shallow depth of field, subtle film grain",
             "cartoon, anime, illustration, painting, drawing, 3d render, cgi, plastic skin, doll",
             "Looks like a live-action film. A photoreal SDXL checkpoint (e.g. RealVisXL) helps faces a lot."),
    ArtStyle("anime", "Anime", "stylized",
             "anime key visual, clean cel shading, crisp line art, vibrant colours, detailed painted background",
             "photo, photorealistic, 3d render, western cartoon", "Japanese TV/film animation look."),
    ArtStyle("painted_anime", "Hand-painted anime landscape", "stylized",
             "hand-painted anime film still, soft watercolour backgrounds, warm gentle light, lush nature, "
             "whimsical detailed scenery", "photo, photorealistic, 3d render", "Soft, warm, painterly animation."),
    ArtStyle("animated_3d", "3D animated film", "stylized",
             "3d animated feature film still, stylized characters, soft global illumination, expressive faces, "
             "rich colours, subsurface scattering", "photo, flat 2d, sketch", "Family 3D animation look."),
    ArtStyle("comic", "Comic / graphic novel", "stylized",
             "graphic novel panel art, bold ink outlines, flat colours with halftone shading, dramatic shadows",
             "photo, photorealistic, 3d render, blurry", "Inked comic-book look."),
    ArtStyle("watercolor", "Watercolour storybook", "stylized",
             "watercolour storybook illustration, soft washes, visible paper texture, delicate ink lines, muted palette",
             "photo, photorealistic, 3d render, harsh lines", "Gentle children's-book illustration."),
    ArtStyle("oil", "Oil painting", "stylized",
             "classical oil painting, visible brush strokes, rich chiaroscuro lighting, canvas texture, painterly detail",
             "photo, photorealistic, 3d render, flat colours", "Old-master painting look."),
    ArtStyle("dark_fantasy", "Dark fantasy painterly", "stylized",
             "dark fantasy concept art, moody painterly lighting, muted desaturated palette, fog and atmosphere, "
             "intricate detail", "bright cheerful colours, cartoon, photo", "Grim, atmospheric concept art."),
    ArtStyle("pixel", "Pixel art", "stylized",
             "detailed pixel art, 16-bit era, limited colour palette, crisp pixels, dithering",
             "photo, blurry, smooth gradients, 3d render", "Retro game look (stills animate less well)."),
]
ART_STYLE_INDEX = {s.key: s for s in ART_STYLES}


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    text: str          # what the AI is told


MAGIC_LEVELS: list[Choice] = [
    Choice("none", "No magic", "There is no magic. Nothing supernatural is real; at most people believe in myths."),
    Choice("myth", "Myth only", "Magic exists only in legends and beliefs; nobody can prove it is real."),
    Choice("rare", "Rare and subtle", "Magic is real but rare, subtle, costly and feared; few people have ever seen it."),
    Choice("common", "Common", "Magic is a known, practised craft with clear rules, costs and limits."),
    Choice("high", "High magic", "Magic is everywhere and shapes daily life, politics and war, within firm rules."),
]
MAGIC_INDEX = {c.key: c for c in MAGIC_LEVELS}

TECH_LEVELS: list[Choice] = [
    Choice("stone", "Stone age", "Stone age: stone and bone tools, fire, hunting and gathering, small tribes."),
    Choice("bronze", "Bronze age", "Bronze age: bronze tools and weapons, early cities, chariots, writing on clay."),
    Choice("1600s", "1600s", "Early modern, like the 1600s: sailing ships, muskets, printing presses, monarchies."),
    Choice("1800s", "1800s", "Industrial, like the 1800s: steam engines, railways, telegraph, gas lamps, factories."),
    Choice("2000s", "2000s", "Present day, like the 2000s: cars, phones, the internet, modern cities."),
    Choice("future", "Futuristic / advanced", "Futuristic: advanced AI, space travel, robotics, energy weapons."),
    Choice("post_apoc", "Post-apocalypse", "Post-apocalyptic: a ruined advanced civilisation; survivors scavenge "
           "old technology among ruins."),
    Choice("two_sided", "Two-sided", "Two-sided: two societies with very different technology live side by side "
           "(the second level is given below), and the gap between them drives conflict."),
]
TECH_INDEX = {c.key: c for c in TECH_LEVELS}


def style_text(basics: dict) -> str:
    style = ART_STYLE_INDEX.get(basics.get("art_style", ""), ART_STYLES[0])
    extra = (basics.get("art_style_note") or "").strip()
    return f"{style.style}, {extra}" if extra else style.style


def world_mode(basics: dict) -> str:
    return ART_STYLE_INDEX.get(basics.get("art_style", ""), ART_STYLES[0]).mode


def basics_text(basics: dict) -> str:
    """The user's choices, in words the model understands."""
    style = ART_STYLE_INDEX.get(basics.get("art_style", ""), ART_STYLES[0])
    magic = MAGIC_INDEX.get(basics.get("magic", ""), MAGIC_LEVELS[0])
    tech = TECH_INDEX.get(basics.get("tech", ""), TECH_LEVELS[4])
    lines = [f"Look: {style.label} ({'grounded and realistic' if style.mode == 'realistic' else 'stylized'})",
             f"Magic: {magic.text}", f"Technology: {tech.text}"]
    if tech.key == "two_sided" and basics.get("tech_second"):
        second = TECH_INDEX.get(basics["tech_second"])
        lines.append(f"The second society's technology: {second.text if second else basics['tech_second']}")
    for key, label in (("magic_note", "About the magic"), ("tech_note", "About the technology"),
                       ("idea", "The creator's idea")):
        if (basics.get(key) or "").strip():
            lines.append(f"{label}: {basics[key].strip()}")
    return "\n".join(lines)
