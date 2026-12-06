# AI Multiverse Video Generator

Local pipeline that writes interconnected stories in a shared multiverse and, in later
phases, turns them into short video episodes with ComfyUI.

This is **Phase 1 (Foundation)**: knowledge base, SQLite store, Ollama client and the story
stages from world selection to a continuity-checked screenplay, with resume and an
approval gate. See [docs/DESIGN.md](docs/DESIGN.md) for the full design and roadmap.

## Setup (Windows, PowerShell)

1. Install [Ollama](https://ollama.com) and pull the model:

   ```powershell
   ollama pull qwen3:4b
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

```powershell
mvgen story new              # picks world/genre/theme, writes premise, plan, scenes, checks continuity
mvgen story status STORY_0001
mvgen story approve STORY_0001
mvgen story list
```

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
| `approvals.json` | What you approved, tied to the exact content |

### Resume, edits and redo

- If a run fails (Ollama crash, bad output), run `mvgen story run STORY_0001`. Finished
  stages and finished scenes are reused.
- You can edit any output by hand. The next `story run` re-runs only the stages after it.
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

Phase 2 assigns real IDs to new characters and applies each approved story's changes to
the database. Then come the ComfyUI client, TTS, FFmpeg assembly and image-to-video, in the
order in the design doc.
