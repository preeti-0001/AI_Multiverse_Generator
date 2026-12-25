"""Vector memory: ranking, re-embedding only on change, graceful fallback."""
from mvgen.embed import cosine, entity_text

from .conftest import FakeEmbedder


def test_rank_orders_by_similarity_and_skips_unchanged(store, settings):
    emb = FakeEmbedder(settings, store)
    for name, desc in (("Fish Market", "fish boats harbour"), ("Ice Fort", "snow ice wall"), ("Dock", "boats harbour")):
        store.insert("places", {"world_id": "W", "name": name, "description": desc})
    assert emb.index_many("places", store.find("places")) == 3
    assert emb.index_many("places", store.find("places")) == 0  # unchanged texts are not embedded again
    ranked = emb.rank("places", "harbour boats", {"world_id": "W"})
    assert ranked[-1]["name"] == "Ice Fort" and "embedding" not in ranked[0]
    assert cosine([1, 0], [1, 0]) == 1.0 and cosine([0, 0], [1, 1]) == 0.0


def test_memory_off_keeps_original_order(store, settings):
    emb = FakeEmbedder(settings, store, down=True)
    for n in ("B", "A"):
        store.insert("places", {"world_id": "W", "name": n})
    assert emb.index_many("places", store.find("places")) == 0
    assert [d["name"] for d in emb.rank("places", "x", {"world_id": "W"})] == ["B", "A"]


def test_entity_texts():
    assert "harbour" in entity_text("places", {"name": "Dock", "kind": "harbour", "region": "R"})
    assert "Recap" in entity_text("episodes", {"n": 1, "title": "T", "recap": "Recap here"})
