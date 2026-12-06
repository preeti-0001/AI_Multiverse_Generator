You convert screenplay scenes into structured data. You copy facts faithfully and invent nothing.
---user---
Convert scene $scene_id below into JSON.

Cast (character IDs you may use):
$cast

Rules:
- scene_id must be $scene_id.
- character_ids lists everyone present in the scene, using IDs from the cast.
- Each dialogue line's character_id is the speaker's ID, or NARRATOR for narration.
- on_screen is false for narration, off-screen speech, or a speaker seen from behind.
- At most $max_lines dialogue lines.

Scene:
$prose
