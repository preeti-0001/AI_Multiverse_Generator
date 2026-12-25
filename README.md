# AI Multiverse Video Generator

Local pipeline that writes interconnected stories in a shared multiverse and turns each
one into a short episode: world and character design sheets, keyframes, animated clips,
character voices, music, and burned-in subtitles.

- The knowledge base and every story file live in **MongoDB**. Images, audio and video stay in folders.
- Worlds and characters are not picked from a list. Each story checks whether its world
  and characters already exist in MongoDB and creates them when they don't.
- Every world has **one art style**, used for all of its pictures.

See [docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md) for MongoDB, ComfyUI models and nodes,
and [docs/DESIGN.md](docs/DESIGN.md) for the design.

## Setup (Windows, PowerShell)

1. Install MongoDB Community Server (as a Windows service), Ollama, ComfyUI and FFmpeg:
   [docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md). Then pull the model:

   ```powershell
   ollama pull qwen3:4b
   ```

2. Create the app's own virtual environment (separate from ComfyUI's Python):

   ```powershell
   cd D:\AI_Multiverse_Generator
   py -3.13 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   ```

3. Optional: copy `.env.example` to `.env` to change URLs, the model or `MONGODB_URI`.

4. Set up the database and check everything:

   ```powershell
   mvgen init      # folders, MongoDB indexes, built-in genres/themes/ideas/planner/rules
   mvgen doctor    # MongoDB, Ollama, FFmpeg, ComfyUI nodes and model files
   ```

The database starts with no worlds or characters. The first story creates them.

## Making a story
Ollama, ComfyUI and FFmpeg must be set up first ([docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md));
`mvgen doctor` checks all three. (If `ffmpeg` is not found, add WinGet's links folder to the path:
`$env:Path += ";$env:LOCALAPPDATA\Microsoft\WinGet\Links"`.)

The easiest way is the guided mode, which runs the story and asks for your review at every gate:

```powershell
mvgen story new --guided           # runs, stops at each gate, shows the checklist, asks: approve / revise / reject
mvgen story guided STORY_0001      # continue a story the same way
```

Or the web interface, which shows worlds, characters (with their design images), stories,
keyframes and episodes, and has the same review panel:

```powershell
mvgen web                          # http://127.0.0.1:8000
```

Or step by step:

```powershell
mvgen story new                    # selection + world; waits at the world gate (if the world is new)
mvgen story review STORY_0001      # show what is waiting, with its checklist; approve / revise / reject
mvgen story run STORY_0001         # continues to the next gate
mvgen story revise STORY_0001 --note "Make Kito older" --target CHAR_0002   # a change, applied on the next run
mvgen story approve STORY_0001 --comment "faces ok"
```

The gates, in order ([docs/REVIEW_PROTOCOL.md](docs/REVIEW_PROTOCOL.md) has the checklists):

1. **world**: a newly designed world (a reused canon world passes on its own)
2. **cast**: newly designed characters (reused canon characters pass on their own)
3. **screenplay**: the script, the continuity report and the storyboard, before any GPU work
4. **designs**: world and character images; approving **locks every character's face**
5. **episode**: the finished video; approving publishes the story to canon

`mvgen story status STORY_0001` shows each stage. `mvgen story list` lists stories.
`mvgen --profile draft story run STORY_0001` checks a story fast (stills instead of video,
fewer image steps, no music); `--profile final` renders at higher quality.

### Realistic mode and consistency

`story.mode: realistic` (the default) makes every story grounded: events need causes, no
coincidences or unexplained magic, natural dialogue, and photoreal images (the
`image.realistic_style` text and negative prompt are added to every picture; a photoreal
SDXL checkpoint such as RealVisXL gives much better faces than the base model).
`story.mode: stylized` allows anything the world's own rules allow.

To keep the story easy for the model to follow and free of drift:

- `story_bible.md` lists the fixed facts once (world, places, every character's ID, name, age
  and look, the plot beats in order) and is repeated verbatim in every scene, shot and
  continuity prompt.
- Every scene in the outline has a beat and an `ends_with`; each scene is written from the
  previous scene's real ending and last lines, and the outline's place, time and cast are
  copied into the scene, so the script can't drift from the outline.
- `script.md` is the whole screenplay in one fixed, line-numbered format
  (`SCENE 1 [SCENE_001] ...`, `L1 CHAR_0001 (Mira Vale) [nervous, on screen]: "..."`).

### Faces that never change

Each character has a fixed identity: one seed for every picture of them, a fixed appearance
text used word for word, and (once the designs gate is approved) locked reference images:
IP-Adapter FaceID matches every picture's face to the approved face portrait through an
insightface face embedding (`image.use_faceid`; setup and licence in
[docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md#3a-face-matching-ip-adapter-faceid-recommended-for-realistic-mode)),
and IP-Adapter Plus keeps body and clothing (the face portrait for close and medium shots, the
front view for wide shots). A locked
character's appearance and images can't be changed by any stage, revision or edit; the
storyboard prompt is told not to describe looks at all. `mvgen kb unlock CHAR_0001` lifts the
lock (the next design images will show a new face).

### Speed

- LLM replies are cached by their exact prompt (`llm_cache`): re-running a stage whose prompt
  did not change is instant. Rejecting a stage gives it a new cache salt, so it is written fresh.
- All writing (including the storyboard) happens before any GPU work, so Ollama and ComfyUI
  swap the GPU as few times as possible.
- ComfyUI jobs are queued a few ahead (`comfyui.queue_ahead`), so the GPU never waits for us.
- Keyframes, clips, dialogue lines and music are incremental: each remembers a fingerprint of
  what made it, and only items whose inputs changed are made again.
- Media files are tracked by size and modification time instead of being re-read; uploads to
  ComfyUI happen once per file; shot segments are encoded in parallel (`export.workers`).

### What a story creates

**World** (only if the story's world doesn't exist yet), saved in the `worlds` collection
with `world_id, name, description, era, current_year, calendar, technology, magic, rules,
forbidden_terms, key_locations, visual_style, allowed_genres, weight, star_system,
main_species, other_species, image_location, images`, plus `canon_status` and
`created_by_story`. Images in `assets_library\worlds\<WORLD_ID>\`:

- `view_1_star_system.png` (its stars and planets), `view_2_planet.png` (the home world from orbit),
  `view_3_surface.png` (a landscape; this is the world's style image)
- `species_<name>.png` for the main intelligent species and each other species

**Characters** (only those not already in MongoDB; checked by ID, then by name inside the world),
saved in `characters` with `character_id, name, world_id, original_id, status, role, species,
birth_year, appearance, clothing, outfits, personality, voice, relationships, history,
first_story, timeline_position, image_location, images, voice_reference`.
Images in `assets_library\characters\<CHAR_ID>\`: `front, side, portrait_face,
portrait_full_body, outfit_1 … outfit_5` and `voice_reference.flac`.

New worlds and characters are **drafts** until you approve the episode. Rejecting the
story's world or cast stage deletes its drafts.

**Story records** in the `artifacts` collection (one document per file, with `story_id`
and `name`; earlier versions are kept in `artifact_history`): `selection.json, world.json, premise.md,
plan.json, cast.json, story_bible.md, scene_list.json, scenes/SCENE_###.md/.json, screenplay.json,
script.md, continuity_report.json, shot_plan.json, world_design.json,
character_design.json, voices.json, line_timings.json, shots.json, clips.json, music.json,
final_report.json, approvals.json, kb_changes.json`. `stage_runs` tracks each stage.

**Media** in `stories\STORY_0001\`: `assets\keyframes\`, `videos\shots\`,
`audio\dialogue\`, `audio\music\`, and `final\episode.mp4` with `final\subtitles.srt`.

### Subtitles and audio

- Every line is spoken with the character's own designed voice (Qwen3-TTS); narration uses the narrator voice.
- Subtitles are timed from the real audio, cleaned of stage directions, never overlap,
  and are at most two lines. They're **burned into the picture** by default, so every
  player shows them. `export.subtitles: soft` gives a selectable track instead.
- Music is one instrumental track per scene (ACE-Step 1.5), mixed under the dialogue.

### Resume, edits and redo

- If a run fails, run `mvgen story run STORY_0001` again. Finished stages, images, clips
  and audio files are reused.
- To change something, prefer a note: `mvgen story revise STORY_0001 --stage plan --note "..."`
  (or the web review panel). The stage is redone from its current version plus the note.
- To edit a story file: `mvgen story export STORY_0001`, edit the file in
  `data\exports\STORY_0001\`, then `mvgen story put STORY_0001 plan.json data\exports\STORY_0001\plan.json`
  (checked against its schema), or use the edit links in the web interface.
  The next `story run` re-runs only the stages after it.
- To redo an image, leave a note on it (`--stage character_design --target CHAR_0001/side`).
- `mvgen story reject STORY_0001 --stage plan` clears the plan and everything after it, for fresh writing.
- An approval is void if the content it approved changes afterwards.
- Only one run uses the pipeline (the GPU) at a time; the CLI and the web share a lease in MongoDB.

## Knowledge base commands

```powershell
mvgen kb worlds                    # worlds (canon and draft) and their image folders
mvgen kb characters --world WORLD_0001
mvgen kb show CHAR_0001            # everything stored for one world or character
mvgen kb export                    # every collection to data\exports\kb\*.json
mvgen kb unlock CHAR_0001          # allow a locked character's look to change again
mvgen kb seed --force              # reload the built-in genres/themes/ideas/rules
```

Edit genres, themes, ideas and global rules in MongoDB (for example with Compass) or in
`src\mvgen\seed\seed.json` followed by `mvgen kb seed --force`.

## Continuity rules

Checked in Python on every screenplay:

- Every character is in the cast; every speaker is in the scene.
- Dead characters (status `dead` or a `death` event) don't appear.
- A world's `forbidden_terms` don't appear in its scenes.
- Characters with `world_locked: true` never leave their world.
- With the global `requires_crossing` rule, a character outside their home world needs
  a `travel` event, or must be an alternate version native to this world.
- First-milestone limits (3 scenes, 2 characters, 6 lines per scene).

Guidance rules and each world's own `rules` are reviewed by the model; its notes appear
as warnings. Approval is refused while the report has errors; `--force` overrides it.

## Tests

```powershell
pytest
```

The tests use an in-memory MongoDB and fake Ollama/ComfyUI, and run a full story to a
finished episode with real FFmpeg. Nothing needs to be running.
