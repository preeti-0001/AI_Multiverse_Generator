"""End to end through the web app with the fake AI: world -> story -> cast -> designs -> script -> shots."""
from __future__ import annotations

import io
import re
import zipfile

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _new_world(client) -> str:
    r = client.post("/worlds", data={"style": "Anime", "genre": "Fantasy", "idea": "star thieves"}, follow_redirects=False)
    assert r.status_code == 303
    return re.match(r"/w/([a-f0-9]{8})", r.headers["location"]).group(1)


def _store(client):
    return client.app.state.studio.store


def test_full_flow(client, fake):
    pid = _new_world(client)
    p = _store(client).get(pid)
    assert p.world.name == "Lumen Reach" and len(p.places) == 2  # world job also suggested places
    assert "Lumen Reach" in client.get(f"/w/{pid}").text

    r = client.post(f"/w/{pid}/stories", data={"idea": "A girl steals a star", "episodes": 2}, follow_redirects=False)
    sid = re.search(r"/s/([a-f0-9]{8})", r.headers["location"]).group(1)
    st = _store(client).get(pid).story(sid)
    assert st.title == "The Last Lantern" and [e.number for e in st.episodes] == [1, 2]

    client.post(f"/w/{pid}/s/{sid}/cast")
    p = _store(client).get(pid)
    assert [c.name for c in p.characters] == ["Mira", "Oren"] and len(p.story(sid).cast) == 2
    client.post(f"/w/{pid}/s/{sid}/cast")  # re-cast reuses the same characters by name
    assert len(_store(client).get(pid).characters) == 2

    client.post(f"/w/{pid}/s/{sid}/design-cast")
    p = _store(client).get(pid)
    assert all(c.design for c in p.characters)
    mira = p.characters[0]
    page = client.get(f"/w/{pid}/c/{mira.id}").text
    assert "Oval face, green eyes" in page and "Finders keepers." in page and "Character sheet" in page

    eid = p.story(sid).episodes[0].id
    client.post(f"/w/{pid}/s/{sid}/e/{eid}/script", data={"scenes": 2})
    p = _store(client).get(pid)
    ep = p.story(sid).episodes[0]
    assert len(ep.scenes) == 2
    assert ep.scenes[0].place_id == p.place_named("Glass Harbour").id
    vault = p.place_named("Sunken Vault")  # new place, then described by a follow-up call
    assert vault and vault.visual == "Sunken Vault stone piers, glowing lanterns"
    assert ep.scenes[1].characters == []  # unknown character ids dropped

    client.post(f"/w/{pid}/s/{sid}/e/{eid}/shots")
    ep = _store(client).get(pid).story(sid).episodes[0]
    shot = ep.scenes[0].shots[0]
    assert shot.duration == 10 and shot.line_indexes == [0, 1]  # clamped, bad index dropped
    assert ep.scenes[0].shots[1].character_ids == [] and ep.scenes[0].music.genre == "orchestral"

    page = client.get(f"/w/{pid}/s/{sid}/e/{eid}").text
    assert "Oval face, green eyes" in page  # identity is inside the shot prompt
    assert "black wrap and soft boots" in page  # with the scene's outfit
    assert client.get(f"/w/{pid}/s/{sid}/e/{eid}/storyboard").status_code == 200

    # upload a still, see it on the storyboard, export it
    r = client.post(f"/w/{pid}/upload/{shot.id}/still", files={"file": ("frame.png", PNG, "image/png")},
                    headers={"referer": f"http://testserver/w/{pid}/s/{sid}/e/{eid}"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/w/{pid}/s/{sid}/e/{eid}")
    up = _store(client).get(pid).entity(shot.id).uploads["still"]
    assert client.get(f"/files/{pid}/{up.path}").content == PNG
    assert "stills 1/4" in client.get(f"/w/{pid}/s/{sid}/e/{eid}/storyboard").text

    z = zipfile.ZipFile(io.BytesIO(client.get(f"/w/{pid}/export.zip").content))
    names = z.namelist()
    assert any(n.endswith(f"uploads/{shot.id}/still.png") for n in names)
    md = client.get(f"/w/{pid}/export.md").text
    assert "Lumen Reach" in md and "Quiet now." in md and "Shot 1.1" in md

    # every prompt template rendered without missing variables
    assert {name for name, _ in fake.calls} >= {"WorldOut", "PlacesOut", "OutlineOut", "CastOut", "CharacterOut", "ScriptOut", "ShotsOut"}


def test_pages_and_edits(client):
    pid = _new_world(client)
    client.post(f"/w/{pid}/edit", data={"name": "Renamed", "rules": "one\ntwo", "factions": "A: first\nB: second"})
    p = _store(client).get(pid)
    assert p.world.name == "Renamed" and p.world.rules == ["one", "two"] and p.world.factions[1].description == "second"

    r = client.post(f"/w/{pid}/characters/add", data={"name": "Kade", "brief": "a smuggler"}, follow_redirects=False)
    cid = r.headers["location"].rsplit("/", 1)[1].split("?")[0]
    assert "Not designed yet" in client.get(f"/w/{pid}/c/{cid}").text
    client.post(f"/w/{pid}/c/{cid}/edit", data={"name": "Kade", "appearance": "Square jaw", "outfits": "Coat: long grey coat"})
    c = _store(client).get(pid).character(cid)
    assert c.design.appearance == "Square jaw" and c.design.outfits[0].name == "Coat"

    pl = _store(client).get(pid).places[0]
    assert client.get(f"/w/{pid}/p/{pl.id}").status_code == 200
    assert client.get(f"/w/{pid}/p/nothere1").status_code == 404
    assert client.get("/").status_code == 200


def test_upload_rules(client, settings):
    pid = _new_world(client)
    pl = _store(client).get(pid).places[0]
    r = client.post(f"/w/{pid}/upload/{pl.id}/image", files={"file": ("x.exe", b"MZ", "application/octet-stream")}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = client.post(f"/w/{pid}/upload/{pl.id}/Bad-Slot", files={"file": ("a.png", PNG)}, follow_redirects=False)
    assert "err=" in r.headers["location"] and "bad%20slot" in r.headers["location"]
    client.post(f"/w/{pid}/upload/{pl.id}/image", files={"file": ("a.png", PNG)})
    client.post(f"/w/{pid}/upload/{pl.id}/image", files={"file": ("b.jpg", PNG)})  # replaces, old file removed
    folder = _store(client).folder(pid) / "uploads" / pl.id
    assert [f.name for f in folder.iterdir()] == ["image.jpg"]
    client.post(f"/w/{pid}/upload/{pl.id}/image/delete")
    assert not list(folder.iterdir()) and "image" not in _store(client).get(pid).place(pl.id).uploads
    # files outside uploads/ are never served
    assert client.get(f"/files/{pid}/project.json").status_code == 404
    assert client.get(f"/files/{pid}/uploads/../project.json").status_code == 404
    assert client.get(f"/files/{pid}/..%2F..%2Fconfig.yaml").status_code == 404


def test_place_has_image_and_gif_slots(client):
    pid = _new_world(client)
    pl = _store(client).get(pid).places[0]
    page = client.get(f"/w/{pid}/p/{pl.id}").text
    assert "Establishing image" in page and "Animated loop (GIF)" in page and 'accept=".gif,video/mp4,video/webm"' in page
    r = client.post(f"/w/{pid}/upload/{pl.id}/gif", files={"file": ("still.png", PNG)}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    client.post(f"/w/{pid}/upload/{pl.id}/image", files={"file": ("a.png", PNG)})
    client.post(f"/w/{pid}/upload/{pl.id}/gif", files={"file": ("loop.gif", b"GIF89a...")})
    ups = _store(client).get(pid).place(pl.id).uploads
    assert ups["image"].media == "image" and ups["gif"].path.endswith("gif.gif")
    assert f"/files/{pid}/{ups['gif'].path}" in client.get(f"/w/{pid}/p/{pl.id}").text
    client.post(f"/w/{pid}/upload/{pl.id}/gif", files={"file": ("loop.mp4", b"....")})  # an MP4 loop is fine too
    assert "autoplay loop muted" in client.get(f"/w/{pid}/p/{pl.id}").text
    assert "Animated loop (GIF)" in client.get(f"/w/{pid}/export.md").text


def test_failed_job_is_reported(client, fake):
    def boom(messages, model):
        raise RuntimeError("Ollama is not reachable")
    fake.structured = boom
    r = client.post("/worlds", data={"style": "Anime", "genre": "Fantasy"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and "not%20reachable" in r.headers["location"]
