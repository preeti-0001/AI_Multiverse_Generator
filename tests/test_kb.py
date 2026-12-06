
import pytest

from mvgen import db
from mvgen.ids import next_id
from mvgen.kb import store


def test_examples_pass_checks(settings):
    _, issues = store.check(settings)
    assert not [i for i in issues if i.level == "error"], [str(i) for i in issues]


def test_import_populates_tables(imported):
    assert len(db.records(imported, "worlds")) == 2
    chars = {r["character_id"]: r for r in imported.execute("SELECT * FROM characters")}
    assert chars["CHAR_0002"]["original_id"] == "CHAR_0001"
    assert chars["CHAR_0003"]["status"] == "dead"


def test_reimport_needs_force(settings, imported):
    with pytest.raises(store.ImportRefused):
        store.import_seed(settings, imported)
    store.import_seed(settings, imported, force=True)


def test_duplicate_and_bad_reference_are_errors(settings, project):
    path = project / "data" / "knowledge_base" / "Character_Tracker.csv"
    path.write_text(
        path.read_text(encoding="utf-8")
        + 'CHAR_0001,Copy,WORLD_001,,alive,,,\n'
        + 'CHAR_0009,Ghost,WORLD_404,,alive,,,\n',
        encoding="utf-8",
    )
    _, issues = store.check(settings)
    messages = [str(i) for i in issues if i.level == "error"]
    assert any("duplicate ID 'CHAR_0001'" in m for m in messages)
    assert any("WORLD_404" in m for m in messages)


def test_missing_file_is_error(settings, project):
    (project / "data" / "knowledge_base" / "Themes.csv").unlink()
    _, issues = store.check(settings)
    assert any(i.table == "themes" and i.level == "error" for i in issues)


def test_cp1252_file_is_read_with_warning(settings, project):
    path = project / "data" / "knowledge_base" / "Themes.csv"
    path.write_bytes(
        "theme_id,name,emotion,visual_style,weight\nTHM_001,Caf\xe9 nights,calm,soft,1\n".encode("cp1252")
    )
    tables, issues = store.check(settings)
    assert tables["themes"].rows[0]["name"] == "Café nights"
    assert any(i.table == "themes" and i.level == "warning" for i in issues)


def test_ampersand_filename_still_accepted(settings, project):
    kb = project / "data" / "knowledge_base"
    (kb / "Genres_and_Formats.csv").rename(kb / "Genres_&_Formats.csv")
    tables, issues = store.check(settings)
    assert tables["genres_formats"].path.name == "Genres_&_Formats.csv"
    assert not [i for i in issues if i.level == "error"]


def test_ids_never_reuse_existing(imported):
    assert next_id(imported, "CHAR") == "CHAR_0004"
    assert next_id(imported, "CHAR") == "CHAR_0005"


def test_export_roundtrip(settings, imported):
    paths = store.export(settings, imported)
    names = {p.name for p in paths}
    assert "worlds.csv" in names
    text = (settings.path("exports") / "characters.csv").read_text(encoding="utf-8")
    assert "Mira Vale" in text
