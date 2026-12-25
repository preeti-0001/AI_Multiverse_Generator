"""Web interface over the same service layer as the CLI, with fake Ollama/ComfyUI."""
import time

from fastapi.testclient import TestClient

from mvgen.story import runner
from mvgen.web.server import create_app

from .test_pipeline import run_to_gate


def _wait_for_job(a, sid, timeout=60):
    deadline = time.time() + timeout
    while a.store.active_job(sid):
        assert time.time() < deadline, "run did not finish"
        time.sleep(0.1)
    return a.store.jobs(sid, limit=1)[0]


def test_pages_and_review_flow(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=40)
    run_to_gate(a, sid, "designs")
    with TestClient(create_app(a)) as web:
        page = web.get("/")
        assert page.status_code == 200 and "Lumen" in page.text and sid in page.text
        world_id = a.story(sid).read_raw("world.json")["world_id"]
        page = web.get(f"/worlds/{world_id}")
        assert page.status_code == 200 and "Canal Market" in page.text and "/files/assets_library/" in page.text
        cid = a.story(sid).cast()[0]["character_id"]
        page = web.get(f"/characters/{cid}")
        assert page.status_code == 200 and "portrait_face" in page.text

        page = web.get(f"/stories/{sid}")
        assert page.status_code == 200 and "Review: World and character images" in page.text
        assert "Approving locks every character" in page.text
        img = next(line for line in page.text.splitlines() if "/files/assets_library/characters/" in line)
        url = img.split('src="')[1].split('"')[0].replace("&amp;", "&")
        assert web.get(url).status_code == 200
        assert web.get("/files/config/settings.yaml").status_code == 404  # only media folders are served

        # request a change to one view, then approve and continue in the background
        r = web.post(f"/stories/{sid}/revise", data={"item": f"character_design::{cid}/side", "note": "turn right"})
        assert r.status_code == 200 and "Note NOTE_" in r.text
        assert not (a.settings.path_of(a.store.character(cid)["image_location"]) / "side.png").exists()
        r = web.post(f"/stories/{sid}/run")
        assert "Run started" in r.text
        job = _wait_for_job(a, sid)
        assert job["status"] == "done" and job["waiting_gate"] == "designs", job
        r = web.post(f"/stories/{sid}/approve", data={"comment": "faces ok", "and_run": "1"})
        assert "Approved designs" in r.text
        job = _wait_for_job(a, sid)
        assert job["status"] == "done" and job["waiting_gate"] == "episode", job
        assert a.store.character(cid)["identity"]["locked"]

        data = web.get(f"/api/stories/{sid}").json()
        assert data["review"]["gate"] == "episode" and data["review"]["checklist"]
        assert web.get(f"/api/stories/{sid}/artifacts/script.md").json()["content"].startswith("TITLE:")
        assert web.get("/api/worlds").json()[0]["world_id"] == world_id
        assert web.get(f"/stories/{sid}").text.count("<video") >= 1


def test_edit_page_validates(make_app):
    a = make_app()
    sid = runner.create_story(a.story, seed=41)
    run_to_gate(a, sid, "screenplay")
    with TestClient(create_app(a)) as web:
        page = web.get(f"/stories/{sid}/edit/plan.json")
        assert page.status_code == 200 and "&#34;title&#34;" in page.text
        r = web.post(f"/stories/{sid}/edit/plan.json", data={"content": "{not json"})
        assert "not valid JSON" in r.text
        r = web.post(f"/api/stories/{sid}/actions/revise", json={"note": "shorter", "stage": "plan"})
        assert r.status_code == 200 and r.json()["redo_from"] == "plan"
        r = web.post(f"/api/stories/{sid}/actions/revise", json={"note": "x", "stage": "publish"})
        assert r.status_code == 400
