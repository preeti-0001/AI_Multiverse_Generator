"""Web portal: every page renders readable HTML, and the main flows work through the forms."""
import json
import threading
from urllib.parse import quote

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
        cid = cast[0]["character_id"]
        page = web.get(f"/characters/{cid}")
        assert page.status_code == 200 and "Redraw Face" in page.text and "Redraw Full body" in page.text

        # redraw one outfit with a fix: only that picture is drawn, with the fix in its prompt
        c = a.store.character(cid)
        oid = c["wardrobe"][-1]["outfit_id"]
        n = len(a.comfy.graphs)
        web.post(f"/characters/{cid}", data={"action": "redraw", "target": oid, "note": "bright red scarf",
                                             "description": "a long grey wool coat"})
        studio.wait()
        assert len(a.comfy.graphs) == n + 1 and "bright red scarf" in json.dumps(a.comfy.graphs[-1])
        o = next(o for o in a.store.character(cid)["wardrobe"] if o["outfit_id"] == oid)
        assert o["note"] == "bright red scarf" and o["description"] == "a long grey wool coat" and o["seed"]
        assert o["image"].endswith(f"outfit_{oid}.png")

        # redraw just the face: the full body stays as it was
        front_before = a.store.character(cid)["images"]["front"]
        web.post(f"/characters/{cid}", data={"action": "redraw", "target": "portrait_face", "note": "green eyes"})
        studio.wait()
        assert len(a.comfy.graphs) == n + 2 and "green eyes" in json.dumps(a.comfy.graphs[-1])
        c = a.store.character(cid)
        assert c["design"]["portrait_face"]["note"] == "green eyes" and c["images"]["front"] == front_before

        # a locked face can't be redrawn, but an outfit can
        a.store.lock_character(cid, {}, {})
        r = web.post(f"/characters/{cid}", data={"action": "redraw", "target": "front"})
        assert "locked" in r.text and len(a.comfy.graphs) == n + 2
        assert "Redraw Face" not in r.text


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


def test_character_voice_design_upload_and_preview(make_app):
    from .conftest import tone_flac

    a = make_app()
    sid = story_at_episodes(a, ready_world(a))
    cid = a.store.story(sid)["cast"][0]["character_id"]
    client, studio = _client(a)
    with client as web:
        page = web.get(f"/characters/{cid}")
        assert "No voice yet" in page.text and "Design voice" in page.text and "Upload a recording" in page.text
        r = web.post(f"/characters/{cid}", data={"action": "voice-preview", "voice-line": "Hello"})
        assert "no voice yet" in r.text

        # design from a description
        web.post(f"/characters/{cid}", data={"action": "voice-design", "voice-description": "gravelly old sailor"})
        studio.wait()
        ref = a.store.character(cid)["voice_reference"]
        assert ref["source"] == "designed" and ref["description"] == "gravelly old sailor"
        assert "gravelly old sailor" in json.dumps(a.comfy.graphs[-1])
        page = web.get(f"/characters/{cid}")
        assert "<audio" in page.text and "Hear it" in page.text
        assert web.get("/files/" + ref["path"]).status_code == 200

        # listen to a line in that voice
        web.post(f"/characters/{cid}", data={"action": "voice-preview", "voice-line": "Fair winds, friend."})
        studio.wait()
        prev = a.store.character(cid)["voice_preview"]
        assert prev["text"] == "Fair winds, friend." and "Fair winds, friend." in json.dumps(a.comfy.graphs[-1])
        assert prev["path"] in web.get(f"/characters/{cid}").text

        # upload a recording: needs an audio file and its transcript
        r = web.post(f"/characters/{cid}", data={"action": "voice-upload", "voice-transcript": "hi"},
                     files={"voice-file": ("notes.txt", b"text", "text/plain")})
        assert "choose an audio file" in r.text
        r = web.post(f"/characters/{cid}", data={"action": "voice-upload", "voice-transcript": "Hello there."},
                     files={"voice-file": ("me.flac", tone_flac(1.0), "audio/flac")})
        assert "Voice uploaded" in r.text and "Uploaded recording" in r.text
        c = a.store.character(cid)
        assert c["voice_reference"]["source"] == "uploaded" and c["voice_reference"]["text"] == "Hello there."
        assert c["voice_preview"] is None and not a.settings.path_of(prev["path"]).exists()


def test_rewrite_places_and_cast(make_app):
    a = make_app()
    wid = ready_world(a)
    sid = story_at_episodes(a, wid)
    eid = a.store.episodes(sid)[0]["episode_id"]
    a.store.put_artifact(eid, "script.md", "old script")
    folder = a.settings.story_dir(eid)
    folder.mkdir(parents=True, exist_ok=True)
    made_chars = [c["character_id"] for c in a.store.characters() if c.get("first_story") == sid]
    made_places = [p["place_id"] for p in a.store.find("places", {"created_by_story": sid})]
    made_relics = [r["relic_id"] for r in a.store.find("relics", {"created_by_story": sid})]
    assert made_chars and made_places and made_relics
    pic = a.settings.path("library") / "characters" / made_chars[0] / "front.png"
    pic.parent.mkdir(parents=True, exist_ok=True)
    pic.write_bytes(b"png")
    client, studio = _client(a)
    with client as web:
        page = web.get(f"/stories/{sid}")
        assert "Restart from a phase" not in page.text
        assert "Rewrite cast" in web.get(f"/stories/{sid}?step=cast").text
        assert "Rewrite places & artifacts" in web.get(f"/stories/{sid}?step=setting").text

        # rewrite the places and artifacts: they and the episodes go, the cast stays approved
        r = web.post(f"/stories/{sid}/rewrite", data={"step": "setting", "note": "more islands"})
        assert "Rewriting the places and artifacts" in r.text and "episode(s) removed" in r.text
        studio.wait()
        s = a.store.story(sid)
        assert s["step"] == "setting" and set(s["approvals"]) == {"outline", "cast"} and not s["quick"]
        assert a.store.episodes(sid) == [] and not a.store.has_artifact(eid, "script.md") and not folder.exists()
        assert not any(a.store.place(p) for p in made_places)
        assert not a.store.find("relics", {"relic_id": {"$in": made_relics}})
        assert all(a.store.character(c) for c in made_chars)
        assert s["setting_proposal"]["places"]  # chosen anew
        web.post(f"/stories/{sid}/setting", data={"action": "approve"})
        studio.wait()
        assert a.store.find("places", {"created_by_story": sid}) and a.store.episodes(sid)

        # rewrite the cast: only the story's own characters are redesigned, in place; everything else stays
        eps_before = [e["episode_id"] for e in a.store.episodes(sid)]
        places_before = a.store.story(sid)["setting"]
        before = {c: a.store.character(c) for c in made_chars}
        wardrobe_ids = {c: [o["outfit_id"] for o in d["wardrobe"]] for c, d in before.items()}
        page = web.get(f"/stories/{sid}?step=cast")
        assert "redesigns only this story's own characters" in page.text
        r = web.post(f"/stories/{sid}/rewrite", data={"step": "cast", "note": "make them older"})
        assert "Redesigning the cast" in r.text
        studio.wait()
        s = a.store.story(sid)
        assert set(s["approvals"]) >= {"outline", "cast", "setting"} and s["step"] == "episodes"
        assert [m["character_id"] for m in s["cast"]] and s["setting"] == places_before
        assert [e["episode_id"] for e in a.store.episodes(sid)] == eps_before
        for cid, old in before.items():
            new = a.store.character(cid)
            assert new and new["name"] == old["name"] and new["world_id"] == old["world_id"]
            assert [o["outfit_id"] for o in new["wardrobe"]][:len(wardrobe_ids[cid])] == wardrobe_ids[cid]
            assert (new.get("images") or {}).get("front")  # drawn again
        assert a.store.find("places", {"created_by_story": sid})
        job = a.store.jobs(sid, limit=1)[0]
        assert job["kind"] == "redesign" and job["status"] == "done", job

        r = web.post(f"/stories/{sid}/rewrite", data={"step": "outline"})
        assert "only the places and artifacts" in r.text


def test_jobs_page_cancel_stop_and_delete(make_app):
    a = make_app()
    client, studio = _client(a)
    started, release = threading.Event(), threading.Event()
    ran = []

    def slow(p):
        started.set()
        for i in range(200):
            release.wait(0.05)
            p(f"step {i}")
        ran.append("slow")

    with client as web:
        running = studio.submit("t1", "X", "Slow job", slow)
        queued = studio.submit("t2", "Y", "Waiting job", lambda p: ran.append("queued"))
        assert started.wait(5)
        page = web.get("/jobs")
        assert page.status_code == 200 and "Slow job" in page.text and "Waiting job" in page.text
        assert f"/jobs/{queued}/cancel" in page.text
        assert "Waiting job" in web.get("/jobs/panel").text and "/cancel" in web.get("/jobs/panel").text

        r = web.post(f"/jobs/{queued}/cancel", data={"next": "/logs"})
        assert "/logs" in str(r.url) and "removed from the queue" in r.text
        assert a.store.job(queued)["status"] == "cancelled"
        r = web.post(f"/jobs/{running}/cancel")
        assert "Stopping" in r.text
        studio.wait(10)
        assert a.store.job(running)["status"] == "cancelled" and ran == []  # neither job ran to the end

        r = web.post(f"/jobs/{queued}/delete")
        assert "Job deleted" in r.text and a.store.job(queued) is None
        assert "Waiting job" not in web.get("/jobs").text
        r = web.post(f"/jobs/{running}/cancel", data={"next": "//evil.example"})
        assert str(r.url).endswith(f"/jobs?msg={quote('That job is already cancelled.')}")
        web.post("/jobs/clear")
        assert a.store.jobs() == []
        assert "not found" in web.post("/jobs/NOPE/delete").text


def test_delete_story(make_app):
    a = make_app()
    wid = ready_world(a)
    keep = story_at_episodes(a, wid)
    gone = story_at_episodes(a, wid, idea="A lighthouse keeper's secret")
    eid = a.store.episodes(gone)[0]["episode_id"]
    folder = a.settings.story_dir(eid)
    folder.mkdir(parents=True, exist_ok=True)
    made_places = [p["place_id"] for p in a.store.find("places", {"created_by_story": keep})]
    client, studio = _client(a)
    with client as web:
        assert "Delete story" in web.get(f"/stories/{gone}").text

        # without the box: the story and its episodes go, what it added stays in the world
        n_chars = len(a.store.characters())
        r = web.post(f"/stories/{gone}/delete")
        assert "Deleted the story" in r.text and f"/worlds/{wid}" in str(r.url)
        assert a.store.story(gone) is None and a.store.episodes(gone) == [] and not folder.exists()
        assert len(a.store.characters()) == n_chars and a.store.story(keep)

        # with the box: what it added goes too
        made_chars = [c["character_id"] for c in a.store.characters() if c.get("first_story") == keep]
        web.post(f"/stories/{keep}/delete", data={"forget": "1"})
        assert a.store.story(keep) is None
        assert not any(a.store.character(c) for c in made_chars) and not any(a.store.place(p) for p in made_places)
        assert "not found" in web.post(f"/stories/{keep}/delete").text.lower()


def test_delete_story_keeps_what_another_story_uses_or_mentions(make_app):
    a = make_app()
    wid = ready_world(a)
    gone = story_at_episodes(a, wid)
    other = story_at_episodes(a, wid, idea="A lighthouse keeper's secret")
    chars = [c for c in a.store.characters() if c.get("first_story") == gone]
    places = a.store.find("places", {"created_by_story": gone})
    relics = a.store.find("relics", {"created_by_story": gone})
    assert len(chars) >= 2 and places and relics
    # the other story casts one character, mentions another by name in its outline, and a place and
    # an artifact in an episode
    o = a.store.story(other)
    a.store.update_story(other, {"cast": o["cast"] + [{"character_id": chars[0]["character_id"], "role": "guest"}],
                                 "outline": {**o["outline"], "logline": f"{chars[1]['name']} returns."}})
    ep = a.store.episodes(other)[0]
    a.store.update_episode(ep["episode_id"], {"recap": f"They hid the {relics[0]['name'].lower()}.",
                                              "script": {"scenes": [{"place_id": places[0]["place_id"],
                                                                     "characters": []}]}})
    client, studio = _client(a)
    with client as web:
        web.post(f"/stories/{gone}/delete", data={"forget": "1"})
    assert a.store.story(gone) is None
    assert a.store.character(chars[0]["character_id"]) and a.store.character(chars[1]["character_id"])
    assert a.store.place(places[0]["place_id"])
    assert a.store.find("relics", {"relic_id": relics[0]["relic_id"]})
    assert not any(a.store.character(c["character_id"]) for c in chars[2:])
    assert not any(a.store.place(p["place_id"]) for p in places[1:])
