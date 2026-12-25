"""The world map: an SVG drawn from the world's regions and places (no image model needed).

Regions are Voronoi cells around their map positions (0-100 on each axis), cut to an organic
continent whose coastline comes from an SVG turbulence filter. Each region is coloured by its
terrain and gets a few terrain symbols; places are clickable pins with their names. Labels are
always spelled right, and the map changes the moment a region or place is edited.
"""
from __future__ import annotations

import html
import math
import random

W, H = 1000, 700
TERRAIN_COLORS = {
    "plains": "#d9d2a0", "forest": "#9dbb84", "mountains": "#bdb3a4", "desert": "#e8cf98", "swamp": "#a3b08a",
    "tundra": "#e4e8e6", "hills": "#c5c58f", "coast": "#d6d7ac", "islands": "#cfd9a6", "jungle": "#86ad74",
}
KIND_SHAPES = {"city": "square", "capital": "star", "castle": "castle", "fortress": "castle", "temple": "triangle",
               "harbour": "anchor", "harbor": "anchor", "port": "anchor", "ruin": "ruin", "village": "dot"}

Point = tuple[float, float]


def _xy(item: dict) -> Point:
    return float(item.get("x", 50)) * W / 100, float(item.get("y", 50)) * H / 100


def _clip(poly: list[Point], a: Point, b: Point) -> list[Point]:
    """Keep the half of `poly` closer to a than to b (Sutherland-Hodgman against the bisector)."""
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dy = b[0] - a[0], b[1] - a[1]

    def inside(p: Point) -> bool:
        return (p[0] - mx) * dx + (p[1] - my) * dy <= 0

    def cross(p: Point, q: Point) -> Point:
        dp = (p[0] - mx) * dx + (p[1] - my) * dy
        dq = (q[0] - mx) * dx + (q[1] - my) * dy
        t = dp / (dp - dq) if dp != dq else 0
        return p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])

    out: list[Point] = []
    for i, cur in enumerate(poly):
        prev = poly[i - 1]
        if inside(cur):
            if not inside(prev):
                out.append(cross(prev, cur))
            out.append(cur)
        elif inside(prev):
            out.append(cross(prev, cur))
    return out


def voronoi(points: list[Point]) -> list[list[Point]]:
    box = [(0.0, 0.0), (float(W), 0.0), (float(W), float(H)), (0.0, float(H))]
    cells = []
    for i, p in enumerate(points):
        cell = list(box)
        for j, q in enumerate(points):
            if i != j and cell and (p[0], p[1]) != (q[0], q[1]):
                cell = _clip(cell, p, q)
        cells.append(cell)
    return cells


def _inside(pt: Point, poly: list[Point]) -> bool:
    x, y = pt
    hit = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i - 1], poly[i]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-9) + x1:
            hit = not hit
    return hit


def _path(poly: list[Point]) -> str:
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in poly) + " Z" if poly else ""


def _icon(terrain: str, x: float, y: float) -> str:
    if terrain == "mountains":
        return f'<path d="M{x-9:.0f},{y+6:.0f} L{x:.0f},{y-8:.0f} L{x+9:.0f},{y+6:.0f}" class="ic-m"/>'
    if terrain in ("forest", "jungle"):
        return f'<circle cx="{x:.0f}" cy="{y:.0f}" r="4.5" class="ic-f"/><line x1="{x:.0f}" y1="{y+4:.0f}" x2="{x:.0f}" y2="{y+8:.0f}" class="ic-t"/>'
    if terrain == "hills":
        return f'<path d="M{x-8:.0f},{y+3:.0f} Q{x:.0f},{y-7:.0f} {x+8:.0f},{y+3:.0f}" class="ic-h"/>'
    if terrain == "desert":
        return f'<path d="M{x-7:.0f},{y:.0f} q3.5,-3 7,0 t7,0" class="ic-d"/>'
    if terrain == "swamp":
        return f'<path d="M{x-4:.0f},{y+3:.0f} l2,-6 M{x:.0f},{y+3:.0f} l0,-7 M{x+4:.0f},{y+3:.0f} l-2,-6" class="ic-s"/>'
    if terrain == "tundra":
        return f'<path d="M{x-4:.0f},{y:.0f} h8 M{x:.0f},{y-4:.0f} v8" class="ic-s"/>'
    return ""


def _marker(kind: str, x: float, y: float) -> str:
    shape = next((v for k, v in KIND_SHAPES.items() if k in (kind or "").lower()), "dot")
    if shape == "square":
        return f'<rect x="{x-5:.1f}" y="{y-5:.1f}" width="10" height="10" class="pin"/>'
    if shape == "star":
        pts = " ".join(f"{x + r * math.sin(i * math.pi / 5):.1f},{y - r * math.cos(i * math.pi / 5):.1f}"
                       for i, r in zip(range(10), [8, 3.5] * 5))
        return f'<polygon points="{pts}" class="pin"/>'
    if shape == "castle":
        return (f'<path d="M{x-6:.1f},{y+5:.1f} v-9 h3 v3 h2 v-3 h2 v3 h2 v-3 h3 v9 z" class="pin"/>')
    if shape == "triangle":
        return f'<path d="M{x:.1f},{y-7:.1f} L{x+6:.1f},{y+5:.1f} L{x-6:.1f},{y+5:.1f} z" class="pin"/>'
    if shape == "anchor":
        return (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" class="pin"/>'
                f'<path d="M{x:.1f},{y-4:.1f} v8 M{x-3:.1f},{y+1:.1f} q3,4 6,0" class="pin-in"/>')
    if shape == "ruin":
        return f'<path d="M{x-6:.1f},{y+5:.1f} v-8 M{x-2:.1f},{y+5:.1f} v-5 M{x+2:.1f},{y+5:.1f} v-9 M{x+6:.1f},{y+5:.1f} v-4" class="pin-ruin"/>'
    return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" class="pin"/>'


def render(world: dict, places: list[dict], link: str = "/places/{id}", highlight: set[str] | None = None) -> str:
    regions = [r for r in world.get("regions") or [] if r.get("name")]
    esc = html.escape
    seed = sum(map(ord, world.get("world_id", "") + world.get("name", ""))) % 1000
    rng = random.Random(seed)
    highlight = highlight or set()
    pts = [_xy(r) for r in regions] or [(W / 2, H / 2)]
    cells = voronoi(pts) if regions else []
    n = max(len(regions), 1)
    radius = max(120.0, min(260.0, 900 / math.sqrt(n)))

    land = "".join(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="{radius:.0f}"/>' for x, y in pts)
    land += "".join(f'<circle cx="{_xy(p)[0]:.0f}" cy="{_xy(p)[1]:.0f}" r="55"/>' for p in places)
    out = [
        f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" class="worldmap" role="img" '
        f'aria-label="Map of {esc(world.get("name", ""))}">',
        "<defs>",
        f'<filter id="coast" x="-20%" y="-20%" width="140%" height="140%"><feTurbulence type="fractalNoise" '
        f'baseFrequency="0.012" numOctaves="4" seed="{seed}"/><feDisplacementMap in="SourceGraphic" scale="90"/></filter>',
        f'<filter id="coastline" x="-20%" y="-20%" width="140%" height="140%"><feTurbulence type="fractalNoise" '
        f'baseFrequency="0.012" numOctaves="4" seed="{seed}"/><feDisplacementMap in="SourceGraphic" scale="90"/>'
        f'<feMorphology operator="dilate" radius="4"/></filter>',
        f'<mask id="land-{seed}"><rect width="{W}" height="{H}" fill="black"/>'
        f'<g fill="white" filter="url(#coast)">{land}</g></mask>',
        '<pattern id="waves" width="40" height="14" patternUnits="userSpaceOnUse">'
        '<path d="M0,7 q10,-6 20,0 t20,0" fill="none" stroke="#8fb8cc" stroke-width="1" opacity=".5"/></pattern>',
        "</defs>",
        "<style>.worldmap{font-family:Georgia,'Times New Roman',serif}"
        ".rg{stroke:#7a6a55;stroke-width:1.4;stroke-dasharray:5 4;fill-opacity:.95}"
        ".rl{font-size:15px;letter-spacing:.18em;fill:#4a3f33;text-anchor:middle;font-variant:small-caps;"
        "paint-order:stroke;stroke:#f3ecd8;stroke-width:3px;opacity:.85}"
        ".ic-m{fill:#a39888;stroke:#6e6354;stroke-width:1.2}.ic-f{fill:#6f9a5b;stroke:#4f7440;stroke-width:1}"
        ".ic-t{stroke:#5a4a3a;stroke-width:1.2}.ic-h{fill:none;stroke:#8d8a5a;stroke-width:1.5}"
        ".ic-d{fill:none;stroke:#b8995c;stroke-width:1.3}.ic-s{fill:none;stroke:#6d7d5c;stroke-width:1.2}"
        ".pin{fill:#8b2e2e;stroke:#fff8e8;stroke-width:1.5}.pin-in{fill:none;stroke:#fff8e8;stroke-width:1.3}"
        ".pin-ruin{fill:none;stroke:#8b2e2e;stroke-width:2.2}"
        ".pl{font-size:12.5px;fill:#2c241c;paint-order:stroke;stroke:#f6f0dc;stroke-width:3.5px}"
        ".plc a:hover .pl{fill:#8b2e2e;text-decoration:underline}.hl .pin{fill:#d0821f}"
        "</style>",
        f'<rect width="{W}" height="{H}" fill="#b5d3e0"/><rect width="{W}" height="{H}" fill="url(#waves)"/>',
        f'<g fill="#6d8797" filter="url(#coastline)">{land}</g>',
        f'<g mask="url(#land-{seed})"><rect width="{W}" height="{H}" fill="#e3dab8"/>',
    ]
    for r, cell in zip(regions, cells):
        color = TERRAIN_COLORS.get(r.get("terrain", ""), "#d9d2a0")
        out.append(f'<path d="{_path(cell)}" fill="{color}" class="rg"><title>{esc(r["name"])} '
                   f'({esc(r.get("kind", ""))}): {esc(r.get("description", ""))}</title></path>')
    for r, cell, (cx, cy) in zip(regions, cells, pts):
        terrain = r.get("terrain", "")
        placed = 0
        for _ in range(60):
            if placed >= 7:
                break
            x, y = cx + rng.uniform(-radius * .7, radius * .7), cy + rng.uniform(-radius * .5, radius * .5)
            if math.hypot(x - cx, y - cy) > 26 and _inside((x, y), cell):
                out.append(_icon(terrain, x, y))
                placed += 1
    out.append("</g>")
    for r, (cx, cy) in zip(regions, pts):
        out.append(f'<text x="{cx:.0f}" y="{cy - 22:.0f}" class="rl">{esc(r["name"].upper())}</text>')
    out.append('<g class="plc">')
    for p in places:
        x, y = _xy(p)
        cls = ' class="hl"' if p.get("place_id") in highlight else ""
        href = esc(link.format(id=p.get("place_id", "")))
        anchor = "start" if x < W - 140 else "end"
        dx = 9 if anchor == "start" else -9
        out.append(f'<a href="{href}"{cls}><title>{esc(p["name"])}: {esc(p.get("description", ""))}</title>'
                   f'{_marker(p.get("kind", ""), x, y)}<text x="{x + dx:.0f}" y="{y + 4:.0f}" class="pl" '
                   f'text-anchor="{anchor}">{esc(p["name"])}</text></a>')
    out.append("</g>")
    # compass rose
    out.append(f'<g transform="translate({W - 60},{H - 70})" opacity=".8"><circle r="26" fill="#f3ecd8" stroke="#7a6a55"/>'
               '<path d="M0,-22 L5,0 L0,22 L-5,0 z" fill="#7a6a55"/><path d="M0,-22 L5,0 L-5,0 z" fill="#8b2e2e"/>'
               '<text y="-30" text-anchor="middle" font-size="12" fill="#4a3f33">N</text></g>')
    out.append(f'<g transform="translate(24,24)"><rect width="{max(160, 13 * len(world.get("name", "")) + 40)}" height="40" '
               'rx="4" fill="#f3ecd8" stroke="#7a6a55" opacity=".92"/>'
               f'<text x="20" y="27" font-size="20" fill="#3a3027" letter-spacing=".08em">{esc(world.get("name", ""))}</text></g>')
    if not regions:
        out.append(f'<text x="{W / 2}" y="{H / 2}" text-anchor="middle" font-size="18" fill="#4a3f33">'
                   "No regions yet: suggest the geography to draw the map.</text>")
    out.append("</svg>")
    return "".join(out)
