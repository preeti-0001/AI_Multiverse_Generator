from mvgen.story.selection import select


def test_selection_is_deterministic_and_valid(settings, imported):
    a = select(settings, imported, seed=42)
    b = select(settings, imported, seed=42)
    assert a == b
    assert a.world_id in {"WORLD_001", "WORLD_002"}
    assert a.format_id == "FMT_001"
    assert a.genre_id.startswith("GEN_")


def test_allowed_genres_respected(settings, imported):
    allowed = {"WORLD_001": {"GEN_001", "GEN_002"}, "WORLD_002": {"GEN_002", "GEN_003"}}
    for seed in range(40):
        s = select(settings, imported, seed=seed)
        assert s.genre_id in allowed[s.world_id]


def test_recent_worlds_are_down_weighted(settings, imported):
    for i in range(5):
        imported.execute(
            "INSERT INTO stories(story_id, world_id, created_at) VALUES (?, 'WORLD_001', ?)",
            (f"STORY_{i:04d}", f"2026-01-0{i + 1}T00:00:00"),
        )
    imported.commit()
    picks = [select(settings, imported, seed=s).world_id for s in range(200)]
    assert picks.count("WORLD_002") > 180
