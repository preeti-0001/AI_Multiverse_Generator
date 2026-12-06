# AI Multiverse Video Generator

Local pipeline that writes interconnected stories in a shared multiverse and, in later
phases, turns them into short video episodes with ComfyUI.

It goes from the knowledge base to a finished MP4: story, screenplay, continuity check,
shot plan, character portraits, keyframes, short animated clips, and FFmpeg assembly with
subtitles. Voice and music come next. See [docs/DESIGN.md](docs/DESIGN.md) for the design
and roadmap, and [docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md) for the ComfyUI models and
nodes.

## Setup (Windows, PowerShell)

1. Install [Ollama](https://ollama.com) and pull the model:

   ```powershell
   ollama pull qwen3:4b-instruct-2507
   ```

2. Create the app's own virtual environment (keep it separate from ComfyUI's Python):

   ```powershell
   cd D:\AI_Multiverse_Generator
   py -3.13 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   ```

3. Optional: copy `.env.example` to `.env` and change the URLs or model.

4. The seven knowledge-base CSVs are already in `data\knowledge_base\`, with a starter
   multiverse: 5 worlds, 14 characters (including 3 alternate selves), 9 genres and
   4 formats, 8 themes, 18 continuity rules, 12 story ideas and 13 story-planning
   elements. Edit them freely; `config\kb_schema.yaml` already matches their columns.
   If you add or rename a column used for IDs, links or selection, update that file too.
   Every other column is passed to the model as-is.

5. Check and import:

   ```powershell
   mvgen init
   mvgen kb check
   mvgen kb import
   mvgen doctor
   ```

## Making a story
$env:Path += ";C:\Users\Prity\AppData\Local\Microsoft\WinGet\Links"
Ollama, ComfyUI and FFmpeg must be set up first ([docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md));
`mvgen doctor` checks all three.

```powershell
mvgen story new                    # story -> screenplay -> continuity check, then waits
mvgen story approve STORY_0001     # approve the screenplay
mvgen story run STORY_0001         # shot plan + character portraits, then waits
mvgen story approve STORY_0001     # approve the character designs
mvgen story run STORY_0001         # keyframes, clips, assembly, then waits
mvgen story approve STORY_0001     # approve the episode
mvgen story status STORY_0001
```

There are three approval points: the screenplay, the character designs and the
finished episode. Turn any of them off under `approvals:` in `config\settings.yaml`.

Everything for a story is in `stories\STORY_0001\`:

| File | Stage |
|---|---|
| `selection.json` | World, genre, theme, format, starting idea (chosen in Python, seeded) |
| `premise.md` | Premise |
| `plan.json` | Story plan; new characters get provisional IDs `NEW_01`, `NEW_02` |
| `scene_list.json` | Scene outline |
| `scenes\SCENE_###.md` / `.json` | Each scene as prose, then as structured data |
| `screenplay.json` | All scenes |
| `continuity_report.json` | Errors, warnings and notes |
| `cast.json`, `kb_changes.json` | Characters with their look; proposed new characters for the canon |
| `line_timings.json` | Estimated length of each line (real voice timing comes with TTS) |
| `shots.json` | Shots per scene, durations, and which are animated or still |
| `assets\characters\<ID>\reference.png` | Character portraits |
| `assets\keyframes\<SHOT>.png` | First frame of each shot |
| `videos\shots\<SHOT>.mp4` | Animated clips |
| `final\episode.mp4`, `final\subtitles.srt` | The episode (720p, 24 fps, H.264, AAC, subtitle track) |
| `final_report.json` | Duration check and any shots that fell back to stills |
| `approvals.json` | What you approved, tied to the exact content |

To keep a character's approved portrait for future stories, copy it to
`assets_library\characters\<ID>\reference.png`; existing characters reuse it from there.

### Resume, edits and redo

- If a run fails (Ollama crash, bad output), run `mvgen story run STORY_0001`. Finished
  stages and finished scenes are reused.
- You can edit any output by hand, including `shots.json` (for example, switch a shot's `mode` between `video` and `still`). The next `story run` re-runs only the stages after it.
  Editing a prompt in `prompts\` re-runs the stages that use it.
- `mvgen story reject STORY_0001 --stage plan` clears the plan and everything after it.
- An approval is void if the approved content changes afterwards.

## Continuity rules

`Continuity_Rules.csv` rows with one of these `rule_type` values are checked in Python:

| rule_type | subject | value | Meaning |
|---|---|---|---|
| `world_forbids` | world ID | term | The term may not appear in scenes set in that world |
| `character_dead` | character ID | | The character may not appear |
| `character_world_locked` | character ID | world ID | The character may not appear in other worlds |
| `requires_crossing` | character ID or `*` | | Appearing outside the home world needs a `travel` event |

Rows with any other or empty `rule_type` are guidance: the model reviews the screenplay
against them and its notes appear as warnings. Characters with status `dead` and `death`
events in the database are also enforced.

The approval is refused while the report has errors; `--force` overrides it.

## Settings

`config\settings.yaml` holds models, context size, temperatures, first-milestone limits
(3 scenes, 2 characters, 6 lines per scene) and approval gates. `.env` overrides URLs and
the model name.

If Ollama rejects requests with an error about `think`, set `send_think_flag: false`.

## Tests

```powershell
pytest
```

The tests use a fake model, so Ollama doesn't need to be running.

## What's next

- Voices (TTS) and music. Episodes currently have a silent audio track and subtitles.
- Applying each approved story's `kb_changes.json` to the database (permanent IDs for new characters, events).
