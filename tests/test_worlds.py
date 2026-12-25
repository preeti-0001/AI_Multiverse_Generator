"""Worlds: draft from basics, AI suggestions, tick/edit/save, map, images."""
from mvgen.studio import images, mapsvg, presets, worlds

from .conftest import BASICS, ready_world


def test_draft_gets_mode_and_style_from_the_preset(make_app):
    a = make_app()
    wid = worlds.create_draft(a, {**BASICS, "art_style": "anime", "art_style_note": "cold blue light"})
    w = a.store.world(wid)
    assert w["status"] == "draft" and w["mode"] == "stylized"
    assert "anime" in w["visual_style"] and "cold blue light" in w["visual_style"]
    assert worlds.create_draft(a, BASICS) and a.store.world("WORLD_0002")["mode"] == "realistic"


def test_suggest_fills_every_section_and_later_sections_see_earlier_ones(make_app):
    a = make_app()
    wid = worlds.create_draft(a, {**BASICS, "tech": "two_sided", "tech_second": "future"})
    worlds.suggest(a, wid)
    w = a.store.world(wid)
    assert w["name"] == "Lumen" and w["name_options"] == ["Lumen", "Aster", "Veil"]
    assert len(w["rules"]) == 4 and w["calendar"]["current_year"] == 412
    assert [p["is_home_world"] for p in w["planets"]] == [True, False]
    assert len(w["regions"]) == 4 and len(w["draft_places"]) == 4
    core_prompt = next(t for m, t in a.llm.prompts if m == "WorldCore")
    assert "Two-sided" in core_prompt and "Futuristic" in core_prompt and "lantern canals" in core_prompt
    geo_prompt = next(t for m, t in a.llm.prompts if m == "WorldGeography")
    assert "Lumen" in geo_prompt and "Memories fade" in geo_prompt  # the core is in the later prompts


def test_suggesting_again_uses_a_fresh_cache_salt_and_the_note(make_app):
    a = make_app()
    wid = worlds.create_draft(a, BASICS)
    worlds.suggest(a, wid, ["core"])
    salt1 = a.llm.cache_salt
    worlds.suggest(a, wid, ["core"], note="make it colder")
    assert a.llm.cache_salt != salt1
    assert "make it colder" in a.llm.prompts[-1][1] and "Previous version" in a.llm.prompts[-1][1]


def test_save_keeps_ticked_items_and_finalize_creates_places(make_app):
    a = make_app()
    wid = worlds.create_draft(a, BASICS)
    worlds.suggest(a, wid)
    w = a.store.world(wid)
    regions = w["regions"][:3] + [{"name": "Isle of Ash", "kind": "island", "terrain": "volcano", "x": 200, "y": -5}]
    new = worlds.save(a, wid, {"name": "Lanternfall", "rules": ["Only one rule"], "regions": regions,
                               "places": w["draft_places"][:2]}, finalize=True)
    w = a.store.world(wid)
    assert w["status"] == "ready" and w["name"] == "Lanternfall" and w["rules"] == ["Only one rule"]
    isle = w["regions"][-1]
    assert isle["terrain"] == "plains" and isle["x"] == 96 and isle["y"] == 4  # unknown terrain, clamped position
    assert "draft_places" not in w and "name_options" not in w
    assert len(new) == 2 and {p["name"] for p in a.store.find("places", {"world_id": wid})} == {"Canal Market",
                                                                                               "Old Lighthouse"}
    assert a.store.embed_hash("places", new[0]) and a.store.embed_hash("worlds", wid)  # in vector memory


def test_map_draws_regions_places_and_links(make_app):
    a = make_app()
    wid = ready_world(a)
    w = a.store.world(wid)
    places = a.store.find("places", {"world_id": wid})
    svg = mapsvg.render(w, places)
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert "NORTHMARCH" in svg and "Canal Market" in svg and f'href="/places/{places[0]["place_id"]}"' in svg
    assert svg.count('class="rg"') == 4
    cells = mapsvg.voronoi([(100, 100), (900, 600)])
    assert all(len(c) >= 3 for c in cells)


def test_world_and_place_images_are_drawn_once(make_app):
    a = make_app()
    wid = ready_world(a)
    ids = [p["place_id"] for p in a.store.find("places", {"world_id": wid})]
    assert images.places(a, ids) == len(ids)
    w = a.store.world(wid)
    assert a.settings.path_of(w["images"]["style"]).exists()
    jobs = len(a.comfy.jobs)
    assert images.places(a, ids) == 0 and len(a.comfy.jobs) == jobs  # nothing missing: nothing drawn
    graph = a.comfy.graphs[-1]
    texts = [n["inputs"].get("text", "") for n in graph.values() if n["class_type"] == "CLIPTextEncode"]
    assert any("photorealistic" in t for t in texts) and any("cartoon" in t for t in texts)  # preset style + negative


def test_presets_cover_every_choice():
    assert presets.world_mode({"art_style": "photoreal"}) == "realistic"
    assert presets.world_mode({"art_style": "comic"}) == "stylized"
    text = presets.basics_text({"art_style": "oil", "magic": "high", "tech": "stone", "magic_note": "songs"})
    assert "Oil painting" in text and "everywhere" in text and "Stone age" in text and "songs" in text
