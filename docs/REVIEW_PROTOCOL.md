# Review protocol

Work is approved in this order:

**story outline → cast → places & artifacts → episode script → images → final video**

The first three happen once per story. The last three happen for each episode. Each step is a page in the
web studio with an **Approve** button. **Quick mode** (on the story page) approves everything by itself and
renders episode 1. You can still open any step afterwards and change it.

Earlier steps cost only LLM time. Images cost GPU minutes, and video costs the most. So it pays to get faces
right at the cast step and the story right at the script step.

## Story outline

Your idea, expanded by the AI into a logline, tone, themes and N episode summaries.

- Does it say what you meant? Edit the text directly, or leave a note and write it again.
- Is each episode summary one clear event that leads to the next?
- Is the number of episodes right? You can add more later.

## Cast

Proposed characters: existing ones from this world (ranked by how well they fit), new ones, and characters
**linked** from another world (*transmigrated*: same look, new world; *reincarnated*: new body, same soul).

- Do you want to reuse anyone the AI did not pick? Add them from the world's characters.
- For new characters: is the appearance specific (face, eyes, hair, skin, build, one distinctive mark)?
  The appearance text decides the face in every picture.
- Are the characters easy to tell apart? Do their voices sound different?
- Does each one start with an outfit that fits the world's tech level?

Dead characters are never proposed.

## Places & artifacts

The places and objects the story uses. Existing places are reused where possible, because each one already
has a picture.

- Is every place the story needs here? Are new places in the right region of the map?
- Are the artifacts (relics, weapons, letters, devices) the ones the plot turns on?

Approving creates the characters, places and episodes, and starts drawing their reference images.

## Episode script

First the outline: each scene's place, characters, their outfits, and what happens. Then the full scenes.
Nothing has been drawn yet.

- Does each scene follow from the one before?
- Does each character act and speak like themselves?
- Is each outfit right? A new outfit costs one reference image; reusing one is free.
- The **continuity** box lists problems found in code: unknown places or characters, dead characters,
  outfits a character does not own, outfit changes within a scene, speakers who are not in the scene,
  scenes that are too long or empty, and supernatural words in a world without magic. It can also show
  softer notes from the AI. Errors block approval; **Approve anyway** overrides them.

Edit any scene inline, move scenes, or rewrite one scene with a note.

## Images

Every shot as a still, before any video is made. Redrawing a still is cheap; a clip is not.

- Is every character the same person in every shot, wearing the right outfit for the scene?
- Does each place look the same in every shot set there?
- Any deformed hands, eyes or faces, text or watermarks?
- Does each picture show what the script says happens?

Approving **locks every character's face**. Then the key shots (about a quarter) are animated, music is
made and the episode is put together.

## Final video

- Is every character the same person in every shot? Is the motion natural (no melting faces)?
- Does each line have the right voice, and are the subtitles in time?
- Is the music under the dialogue? Is the pacing right?

Approving publishes the episode. Its recap and events (deaths, travel) go into the world's memory, and later
episodes remember them.

## Responses at the images and video reviews

| Response | What it does |
|---|---|
| **Approve** | Continues the render. |
| **Revise** (a note) | Redoes one stage (storyboard, keyframes, clips or music), optionally for one shot, from its current version plus your note. Only what depends on it is redone. |
| **Reject** | Throws away a stage and everything after it, and makes them fresh. |

Write one change per note, as an instruction, naming what to keep: "make the hall darker; keep the banners"
beats "the hall looks wrong".
