"""Character design prompts: the whole body, the clothes as written, and no scenery."""
from mvgen.story.media import design_style
from mvgen.studio.images import body_prompt, face_prompt

CHAR = {"name": "Queen Elara", "age": 38, "gender": "female", "species": "human",
        "appearance": "long silver hair in a braid (left shoulder)"}


def test_body_prompt_puts_framing_then_fix_then_clothes():
    p = body_prompt(CHAR, "a sapphire velvet gown", "a silver rune on her left hand")
    assert p.startswith("(full body shot, head to toe:1.3)")
    assert p.index("full body") < p.index("silver rune") < p.index("sapphire") < p.index("silver hair")
    assert "(wearing a sapphire velvet gown:1.15)" in p and "38-year-old female human" in p
    assert "Elara" not in p                                        # names only add noise (and crowns)
    assert r"braid \(left shoulder\)" in p                         # stored brackets aren't read as weights


def test_face_prompt_is_a_close_up():
    p = face_prompt(CHAR)
    assert p.startswith("close-up portrait") and "full body" not in p and "wearing" not in p


def test_design_style_drops_scene_words():
    assert design_style("anime key visual, clean cel shading, detailed painted background") == \
        "anime key visual, clean cel shading"
    assert design_style("photorealistic film still, 35mm lens, shallow depth of field, film grain") == \
        "photorealistic film still, film grain"
