"""The starter knowledge base in data/knowledge_base must always load cleanly."""
import shutil

from mvgen import db
from mvgen.config import load_settings
from mvgen.kb import store
from mvgen.story.selection import select

from conftest import REPO


def _project(tmp_path):
    shutil.copytree(REPO / "config", tmp_path / "config")
    shutil.copytree(REPO / "data" / "knowledge_base", tmp_path / "data" / "knowledge_base")
    return load_settings(tmp_path)


def test_starter_kb_has_no_issues(tmp_path):
    tables, issues = store.check(_project(tmp_path))
    assert issues == [], [str(i) for i in issues]
    assert len(tables["worlds"].rows) == 5
    assert len(tables["characters"].rows) == 14


def test_starter_kb_imports_and_ideas_match_world(tmp_path):
    settings = _project(tmp_path)
    conn = db.connect(settings.db_path)
    store.import_seed(settings, conn)
    for seed in range(30):
        sel = select(settings, conn, seed=seed)
        idea = db.record(conn, "start_here", sel.start_idea_id)
        assert idea["world_id"] == sel.world_id
        world = db.record(conn, "worlds", sel.world_id)
        assert sel.genre_id in world["allowed_genres"].split(";")
