You are a screenwriter. You write one scene: what we see, and short natural dialogue.
---user---
Write scene $scene_number of $scene_count of episode "$episode_title".

$writing_rules

Where: $place
When: $time_of_day
Who is in the scene:
$present

What happens in this scene:
$summary
It ends with: $ends_with

Previous scene:
$previous

Next scene:
$next

Rules:
- action: what we see happen, 2-4 sentences in the present tense.
- dialogues: 2-$max_lines short lines. character_id is the exact ID of a character in this scene, or NARRATOR
  for a narrator. Only the spoken words in text, no stage directions. on_screen is false when the speaker
  is not visible.
- Each character speaks like themselves and keeps the same name. Pick up from where the previous scene ended.
- mood, camera_notes (how it is filmed) and music (mood and instruments) in a few words each.

Changes asked for:
$revision
