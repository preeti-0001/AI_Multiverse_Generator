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
$env:Path += ";C:\Users\Prity\AppData\Local\Microsoft\WinGet\Links"
Ollama, ComfyUI and FFmpeg must be set up first ([docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md)); 
`mvgen doctor` checks all three.

```powershell
mvgen story new                    # world, premise, plan, cast, screenplay, continuity check; then waits
mvgen story export STORY_0001      # writes the story's JSON/MD to data\exports\STORY_0001\ to read
mvgen story approve STORY_0001     # 1. approve the screenplay
mvgen story run STORY_0001         # world + character design images; then waits
mvgen story approve STORY_0001     # 2. approve the designs (look in assets_library\)
mvgen story run STORY_0001         # voices, lines, shots, keyframes, clips, music, assembly; then waits
mvgen story approve STORY_0001     # 3. approve the episode
mvgen story run STORY_0001         # publish: new world/characters and events become canon
```

`mvgen story status STORY_0001` shows each stage. `mvgen story list` lists stories.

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
and `name`): `selection.json, world.json, premise.md, plan.json, cast.json, scene_list.json,
scenes/SCENE_###.md/.json, screenplay.json, continuity_report.json, world_design.json,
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
- To edit a story file: `mvgen story export STORY_0001`, edit the file in
  `data\exports\STORY_0001\`, then `mvgen story put STORY_0001 plan.json data\exports\STORY_0001\plan.json`.
  The next `story run` re-runs only the stages after it.
- To redo an image, delete it from its folder and run again before approving.
- `mvgen story reject STORY_0001 --stage plan` clears the plan and everything after it.
- An approval is void if the approved content changes afterwards.

## Knowledge base commands

```powershell
mvgen kb worlds                    # worlds (canon and draft) and their image folders
mvgen kb characters --world WORLD_0001
mvgen kb show CHAR_0001            # everything stored for one world or character
mvgen kb export                    # every collection to data\exports\kb\*.json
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
