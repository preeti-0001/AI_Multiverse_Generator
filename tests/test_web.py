"""Web portal: every page renders readable HTML, and the main flows work through the forms."""
from fastapi.testclient import TestClient

from mvgen.web.server import create_app

from .conftest import ready_world, story_at_episodes


def _client(a):
    web = create_app(a)
    return TestClient(web), web.state.studio


def test_create_world_through_the_forms(make_app):
    a = make_app()
    client, studio = _client(a)
    with client as web:
        assert web.get("/").status_code == 200 and "Create a world" in web.get("/").text
        page = web.get("/worlds/new")
        assert "Photoreal cinematic" in page.text and "Post-apocalypse" in page.text and "Two-sided" in page.text
        r = web.post("/worlds/new", data={"art_style": "nope", "magic": "none", "tech": "1800s"})
        assert "Choose an art style" in r.text
        r = web.post("/worlds/new", data={"art_style": "anime", "magic": "rare", "tech": "future", "idea": "sky whales"})
        assert r.status_code == 200 and "/setup" in str(r.url)
        studio.wait()
        wid = a.store.worlds()[0]["world_id"]
        page = web.get(f"/worlds/{wid}/setup")
        assert "Lumen" in page.text and "Memories fade" in page.text and "Canal Market" in page.text
        assert "{" not in page.text.split("<main>")[1].split("<form")[0]  # no raw JSON shown
        w = a.store.world(wid)
        form = {"name": "Skyreach", "summary": "Whales in the sky", "has_places": "1", "action": "finalize",
                "rules-0-keep": "1", "rules-0-text": "Whales never land", "rules-1-text": "dropped (not ticked)",
                "rules-2-new": "1", "rules-2-text": "Clouds are sacred",
                "calendar-name": "Whale years", "calendar-current_year": "88", "art_style": "anime", "magic": "rare",
                "tech": "future"}
        for i, r_ in enumerate(w["regions"]):
            form.update({f"regions-{i}-keep": "1", f"regions-{i}-name": r_["name"], f"regions-{i}-terrain": r_["terrain"],
                         f"regions-{i}-x": str(r_["x"]), f"regions-{i}-y": str(r_["y"]), f"regions-{i}-kind": "kingdom"})
        form.update({"places-0-keep": "1", "places-0-name": "Cloud Port", "places-0-region": w["regions"][0]["name"]})
        r = web.post(f"/worlds/{wid}/setup", data=form)
        assert r.status_code == 200
        w = a.store.world(wid)
        assert w["status"] == "ready" and w["name"] == "Skyreach"
        assert w["rules"] == ["Whales never land", "Clouds are sacred"] and w["calendar"]["current_year"] == 88
        assert [p["name"] for p in a.store.find("places", {"world_id": wid})] == ["Cloud Port"]
        studio.wait()
        for tab in ("map", "stories", "characters", "places", "about"):
            page = web.get(f"/worlds/{wid}?tab={tab}")
            assert page.status_code == 200, tab
        assert "<svg" in web.get(f"/worlds/{wid}?tab=map").text
        assert "Whales never land" in web.get(f"/worlds/{wid}?tab=about").text
        pid = a.store.find("places", {"world_id": wid})[0]["place_id"]
        page = web.get(f"/places/{pid}")
        assert page.status_code == 200 and "/files/assets_library/places/" in page.text
        img = page.text.split('src="/files/')[1].split('"')[0].replace("&amp;", "&")
        assert web.get("/files/" + img).status_code == 200
        assert web.get("/files/config/settings.yaml").status_code == 404  # only media folders are served


def test_story_steps_through_the_forms(make_app):
    a = make_app()
    wid = ready_world(a)
    client, studio = _client(a)
    with client as web:
        r = web.post(f"/worlds/{wid}/stories/new", data={"idea": "A courier", "episodes": "2", "minutes": "3"})
        sid = str(r.url).rsplit("/", 1)[-1].split("?")[0]
        studio.wait()
        page = web.get(f"/stories/{sid}")
        assert "The Wrong Delivery" in page.text and "Approve outline" in page.text
        web.post(f"/stories/{sid}/outline", data={"action": "approve", "o-title": "Better Title", "o-logline": "x",
                                                  "ep-0-keep": "1", "ep-0-title": "One", "ep-0-summary": "a",
                                                  "ep-1-keep": "1", "ep-1-title": "Two", "ep-1-summary": "b"})
        studio.wait()
        assert a.store.story(sid)["title"] == "Better Title"
        page = web.get(f"/stories/{sid}?step=cast")
        assert "Mira Vale" in page.text and "Approve cast" in page.text and "Appearance" in page.text
        web.post(f"/stories/{sid}/cast", data={"action": "approve"})
        studio.wait()
        page = web.get(f"/stories/{sid}?step=setting")
        assert "Ferry Dock" in page.text and "reused" in page.text
        web.post(f"/stories/{sid}/setting", data={"action": "approve"})
        studio.wait()
        page = web.get(f"/stories/{sid}?step=episodes")
        assert "Episode 1: One" in page.text
        cast = a.store.story(sid)["cast"]
        assert web.get(f"/characters/{cast[0]['character_id']}").status_code == 200


def test_episode_page_script_and_render(make_app):
    a = make_app()
    sid = story_at_episodes(a, ready_world(a))
    eid = a.store.episodes(sid)[0]["episode_id"]
    client, studio = _client(a)
    with client as web:
        assert "Write the script" in web.get(f"/episodes/{eid}").text
        web.post(f"/episodes/{eid}/script", data={"action": "write"})
        studio.wait()
        page = web.get(f"/episodes/{eid}")
        assert "Is anyone here?" in page.text and "Scene 1" in page.text and "Continuity check" in page.text
        assert "yellow" not in page.text or "raincoat" in page.text
        sc = a.store.episode(eid)["script"]["scenes"][0]
        cid = sc["characters"][0]["character_id"]
        r = web.post(f"/episodes/{eid}/scenes/0", data={
            "action": "save", "place_id": sc["place_id"], "time_of_day": "dawn", "n_chars": "0",
            "c0-id": cid, "c0-keep": "1", "c0-outfit": "O2", "summary": "s", "scene_action": "Fog rolls in.",
            "l-0-keep": "1", "l-0-character_id": cid, "l-0-text": "Hello fog.", "l-0-emotion": "calm", "l-0-on_screen": "1"})
        assert r.status_code == 200
        sc = a.store.episode(eid)["script"]["scenes"][0]
        assert sc["time_of_day"] == "dawn" and sc["characters"] == [{"character_id": cid, "outfit_id": "O2"}]
        assert sc["dialogues"][0]["text"] == "Hello fog."
        web.post(f"/episodes/{eid}/script", data={"action": "approve"})
        studio.wait()
        page = web.get(f"/episodes/{eid}")
        assert "Review: Pictures" in page.text and "Approve images" in page.text
        web.post(f"/episodes/{eid}/render", data={"action": "approve"})
        studio.wait()
        assert "Review: Episode" in web.get(f"/episodes/{eid}").text
        web.post(f"/episodes/{eid}/render", data={"action": "approve"})
        studio.wait()
        assert a.store.episode(eid)["status"] == "published"
        assert "Finished episode" in web.get(f"/episodes/{eid}").text
        page = web.get("/logs")
        assert page.status_code == 200 and "Render episode 1" in page.text and "keyframes" in page.text


def test_jobs_panel_reloads_when_done(make_app):
    a = make_app()
    client, studio = _client(a)
    with client as web:
        r = web.get("/jobs/panel?targets=X&had=1")
        assert r.headers.get("HX-Refresh") == "true"
        assert web.get("/jobs/panel?targets=X&had=0").headers.get("HX-Refresh") is None
