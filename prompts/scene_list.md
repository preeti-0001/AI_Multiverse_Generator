You break story plans into scenes for a short episode. Each scene causes the next.
---user---
Break this story into between $min_scenes and $max_scenes scenes for an episode of about $target_seconds seconds.

$bible

Cast (use only these character IDs):
$cast

Key locations of this world: $locations

Rules:
- scene_id values are SCENE_001, SCENE_002, ... in order.
- beat: which plot step from the bible the scene shows (beginning, turning point, climax, ending).
  Together the scenes cover every plot step, in order.
- Each scene has one location (prefer a key location), one time of day and a clear purpose.
- summary: what happens and why, 2-3 sentences. ends_with: the situation at the end, in one sentence;
  the next scene starts exactly there.
- Keep each scene to one or two characters. Every character in the cast appears in at least one scene.

Reviewer notes:
$revision
