# Review protocol

Every story stops at up to five review gates. At each gate a person checks what was made,
using the checklist below, and chooses one of four responses. Both the web interface
(`mvgen web`) and the CLI (`mvgen story review`, or `mvgen story new --guided`) show the
same material and the same checklist.

## The four responses

| Response | What it does | When to use it |
|---|---|---|
| **Approve** | Opens the gate. The next run continues. | Everything on the checklist is fine. |
| **Revise** (a note) | Saves an instruction for one stage, optionally for one item. The next run redoes that stage from its current version plus the note, keeps everything the note does not mention, and redoes only what depends on it. | Something specific should change: "make Kito older", "end SCENE_002 on a quiet moment", "rain on the window in SCENE_001_SHOT_02". |
| **Edit** | Replaces a file (plan, outline, script, storyboard) or a draft world/character directly. Checked against its schema; the old version is kept. | You know exactly what the text should say. |
| **Reject** | Throws away a stage and everything after it; the next run writes them fresh, with new wording. | The direction is wrong, not the details. |

Notes are **standing instructions**: they stay attached to their stage. If something upstream
changes later, the re-run still follows them. `mvgen story notes STORY_0001` lists them.

How to write a good note: one change per note, as an instruction, naming what to keep if it
matters. "Make Mira ten years older; keep her red coat" beats "Mira looks wrong".

## The gates

### 1. World (only when the story created a new world)

Reusing a canon world needs no review: it is shared with other stories and never edited here.

- Is it believable as a real place: society, technology and history fit together?
- In realistic mode: no unexplained magic or impossible technology?
- Are the 2-6 key locations specific enough to film?
- Is `visual_style` one clear look (photoreal live-action in realistic mode)?
- Are the rules and forbidden terms right? Is the year and calendar right?
- Is it clearly different from the worlds that already exist?

Notes go to `world`. The draft keeps its ID and folder.

### 2. Characters (only when the story created new characters)

The appearance text decides a character's face in every picture, so this is the cheapest
place to get faces right.

- Is each appearance specific: face shape, eyes, hair, skin, build and one distinctive mark?
- Do names, species and age (birth year) fit the world and their role?
- Does each personality fit what the plan asks them to do?
- Would the voice description let you hear one clear voice?
- Are the characters easy to tell apart?

Notes go to `cast`, with the character's ID as the target. Only that character is redesigned.
To change who is in the story, revise the `plan`.

### 3. Story and script

The script (`script.md`), the continuity report, the storyboard and the story bible.
Nothing has been drawn yet, so changes cost only LLM time.

- Does the plot follow the story bible's beats, in order, with a clear conflict and ending?
- Does every scene follow from the one before (cause and effect, no coincidences)?
- Does each character act and speak like themselves, with the same name throughout?
- Is the dialogue natural and short, and does every line belong to the right speaker?
- Are there continuity errors or warnings to fix?
- Storyboard: one character per shot, slow and simple motion, every line in a shot?

Notes go to `screenplay` (target a scene, e.g. `SCENE_002`, or the whole script),
`scene_list`, `plan`, `premise` or `shot_plan` (target a scene). Approving with continuity
errors needs `--force` (CLI) or the "approve despite errors" box (web).

### 4. World and character images

**Approving this gate locks every character's look.** From then on the face portrait and the
front view are the identity references for every keyframe, and the character's appearance
and images cannot change (`mvgen kb unlock CHAR_0001` undoes this; new images will show a
different face).

- Is each character the same person in every view (front, face, side, outfits)?
- Does each face match the appearance text?
- Any deformed hands, eyes or faces, or text and watermarks?
- Do all images share the world's one style?
- Do the world views and species images match the world design?

Notes go to `character_design` (target `CHAR_0001` for all of their images, or
`CHAR_0001/side` for one) or `world_design` (target `WORLD_0001`, or one view). The images the
note is about are deleted and drawn again with the note added to the prompt. Redrawing the
front view or face portrait redraws every view that follows from it.

### 5. Episode

Approving publishes the story: its new world, characters and events become canon.

- Is every character the same person in every shot?
- Does each spoken line have the right voice and speaker?
- Are subtitles readable and in time with the voices?
- Is the motion natural (no morphing, flicker or melting faces)?
- Is the music under the dialogue, never over it? Is the pacing right?

Notes go to `keyframes` or `clips` (target a shot, e.g. `SCENE_001_SHOT_02`), `music`
(target a scene), `shot_plan` or `screenplay`. Only the items the note touches are made again:
a new keyframe also re-animates that one clip; every other picture, clip, line and music cue
is reused.

## Turning gates off

`approvals:` in `config/settings.yaml` turns each gate on or off. A gate that is off passes
on its own.
