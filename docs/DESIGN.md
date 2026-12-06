# AI Multiverse Video Generator — Design (v2)

> A locally runnable AI storytelling and video production system that creates
> interconnected stories, characters, environments, dialogue and complete video
> episodes while keeping continuity across a shared multiverse.

This version folds in the fixes from the plan review. The main changes from v1:

| Area | v1 | v2 |
|---|---|---|
| Source of truth | 7 CSVs "canonical", plus SQLite, plus a per-story tracker | **SQLite is canonical.** CSVs are seed and export files. Stories propose a change set; one updater applies it after approval. |
| Story selection | LLM picks world, genre, theme | **Python** picks by weighted random, avoiding recent combinations |
| Screenplay | One long LLM call, 8K context | Premise → plan → scene list → **one scene per call**, free text then structured extraction |
| JSON | Validate after the fact | **Ollama structured outputs** (schema from Pydantic), thinking off, retry once with the error |
| Continuity | Checked after the final render | Checked **right after the screenplay**, before any GPU work. Hard rules in Python, soft notes from the LLM |
| Audio | After video | **TTS before shot planning**; line length sets shot length |
| Episode assembly | ComfyUI workflows | **Python + FFmpeg** on files. ComfyUI generates; it does not edit episodes |
| GPU sharing | "One job at a time" rule | A **GPU guard** unloads Ollama before ComfyUI work and frees ComfyUI before LLM work |
| First milestone | Full pipeline, 720p | 60–90 s, 3 scenes, 1–2 characters, 480p/16 fps upscaled at export, no lip-sync |

---

## 1. Environment

| Item | Value |
|---|---|
| OS | Windows |
| GPU | RTX 4060, 8 GB |
| RAM | 16 GB (32 GB is the most valuable upgrade) |
| App Python | 3.13 in its own venv |
| ComfyUI | Separate install with its own embedded Python (portable build ships 3.13). Never install app packages into it. |
| LLM runtime | Ollama, default model `qwen3:4b-instruct-2507` (non-thinking). Model is a config value; try 8B/14B quants since the LLM never shares the GPU with ComfyUI. |
| Database | SQLite (stdlib `sqlite3`, no ORM) |
| External tools | FFmpeg on PATH (assembly, Phase 7) |

Two separate environments, pinned versions. Record the ComfyUI commit and each
custom node's commit next to the workflows.

---

## 2. Knowledge base

### 2.1 Storage

- `data/knowledge_base/*.csv` — the seven seed files you maintain by hand.
- `data/database/multiverse.db` — canonical store after import.
- `data/exports/*.csv` — read-only exports regenerated after every approved change.

`Genres_&_Formats.csv` is accepted under that name, but `Genres_and_Formats.csv`
is preferred (no `&` in paths).

### 2.2 Import and checks

`config/kb_schema.yaml` maps each CSV to its ID column, name column and any
reference columns (e.g. `Character_Tracker.world_id → Worlds.world_id`). The
importer:

1. Reads each CSV as UTF-8 (falls back to UTF-8-SIG / cp1252 and reports it).
2. Checks: file present, ID column present, IDs non-empty and unique, references resolve.
3. Writes each row into `kb_records` (table, id, name, JSON of all columns), so the
   app works with whatever columns your CSVs have.
4. Refuses to import over an existing database unless `--force` is given, so
   approved story changes are never wiped by accident.

### 2.3 Schema (canonical tables)

| Table | Holds |
|---|---|
| `kb_records` | Every seed row: `table_name`, `record_id`, `name`, `data` (JSON) |
| `characters` | Character ID, name, world, `original_id` (alternate selves), status, profile JSON |
| `relationships` | `from_id`, `to_id`, type, since story |
| `events` | Ledger: story, world, in-world order, character, kind (`death`, `injury`, `travel`, `reveal`…), detail |
| `stories` | Story ID, selection, status, created/approved timestamps |
| `stage_runs` | Story, stage, status, input hash, output path, error, attempts, timestamps |
| `kb_changes` | Proposed change sets per story and whether they were applied |

### 2.4 Rules

1. Seed CSVs are never overwritten by the app.
2. New characters get IDs from the ID generator (`CHAR_0001` style, never reused).
3. Alternate versions set `original_id`.
4. Each story writes `kb_changes.json`. Nothing reaches the canonical tables until
   `approve` applies it in a single transaction.

### 2.5 Continuity rules

`Continuity_Rules.csv` may contain two kinds of rows:

- **Machine-checkable** rows with `rule_type`, `subject`, `value` columns. Supported types:
  `character_dead` (subject may not appear), `world_forbids` (term may not appear in
  scenes set in that world), `character_world_locked` (character may not appear in
  other worlds), `requires_crossing` (cross-world appearances need a recorded crossing event).
- **Guidance** rows (anything else): passed to the LLM as soft checks; results are warnings.

---

## 3. Pipeline

Every story is a job with a story ID. Each stage writes its output file to
`stories/<STORY_ID>/` and a row in `stage_runs` with the hash of its inputs. A
stage is skipped when its output exists and the input hash is unchanged, which
gives resume and caching in one mechanism.

| # | Stage | Engine | Output |
|---|---|---|---|
| 1 | Load and check KB | Python | — |
| 2 | Select world / genre / theme / format | Python (weighted random) | `selection.json` |
| 3 | Premise | LLM (free text) | `premise.md` |
| 4 | Plan | LLM (structured) | `plan.json` |
| 5 | Scene list | LLM (structured) | `scene_list.json` |
| 6 | Screenplay, one scene per call | LLM (free text → structured) | `scenes/SCENE_###.md`, `screenplay.json` |
| 7 | Continuity check | Python hard rules + LLM soft notes | `continuity_report.json` |
| — | **Approval gate 1** (plan + screenplay) | You | `approvals.json` |
| 8 | Resolve characters, locations, props | Python + LLM | `cast.json`, `kb_changes.json` |
| 9 | Dialogue and narration TTS | ComfyUI | `audio/lines/*.wav`, `line_timings.json` |
| 10 | Shot planning (durations from audio) | LLM + Python | `shots.json` |
| 11 | Reference sheets, environments, props (new assets only) | ComfyUI | `assets/...` |
| — | **Approval gate 2** (designs) | You | |
| 12 | Keyframes, then image-to-video per shot (pan/zoom fallback) | ComfyUI | `videos/shots/*.mp4` |
| 13 | Music and effects cues | ComfyUI | `audio/music`, `audio/effects` |
| 14 | Assembly: concat, mix, subtitles, upscale, encode | Python + FFmpeg | `final/episode.mp4` |
| 15 | Final checks (assets, durations, sync) | Python | `final_report.json` |
| — | **Approval gate 3** (episode) | You | |
| 16 | Apply KB change set, re-export CSVs | Python | DB + `data/exports/` |

Approval gates are a per-gate setting in `config/settings.yaml`, on by default.

### 3.1 LLM calls

- Structured calls pass `format` = JSON schema from the Pydantic model, `think: false`,
  temperature 0–0.2. On validation failure: one retry with the error appended, then
  the stage fails with the raw output saved.
- Creative calls (premise, scene prose) are free text at temperature ~0.8, streamed.
- Prompts include only the KB rows relevant to the story (selected world, its
  characters, rules for them), never whole CSVs.
- `num_ctx` defaults to 16384. The client estimates prompt size and refuses to send a
  prompt that would be silently truncated.

### 3.2 GPU guard

One process-wide guard owns the GPU:

- Before ComfyUI work: `POST /api/generate {"model": …, "keep_alive": 0}` to Ollama.
- Before LLM work: `POST /free {"unload_models": true, "free_memory": true}` to ComfyUI.
- Work is batched by stage (all LLM, then all TTS, then all images, then all video).

### 3.3 ComfyUI workflows (Phase 3+)

- API-format JSON in `workflows/`, plus a sidecar `*.inputs.yaml` mapping logical input
  names (`prompt`, `seed`, `image`) to **node titles**, not numeric IDs.
- Each job records workflow file hash, model names, seed and inputs.
- Health-check ComfyUI before each job; restart and resubmit after a crash.
- Clip check: frame count, not mostly black, motion above a threshold.

---

## 4. Configuration

- `.env` — machine-specific paths and URLs only (never committed).
- `config/settings.yaml` — everything else: models, temperatures, context size,
  approval gates, selection weights, milestone limits.
- `config/kb_schema.yaml` — CSV column mapping.
- `config/models.yaml` — every media model with `license` and `commercial_ok`.
  With `publishable: true`, the pipeline refuses non-commercial models.

All three load into one Pydantic settings object. Environment variables override YAML.

---

## 5. CLI

```
mvgen init                      # create folders and database
mvgen kb import [--force]       # seed SQLite from the CSVs
mvgen kb check                  # validate CSVs without importing
mvgen kb export                 # write data/exports/*.csv
mvgen story new [--seed N]      # create a story and run stages up to the first gate
mvgen story run STORY_ID        # resume from the last completed stage
mvgen story status STORY_ID
mvgen story approve STORY_ID    # pass the current gate
mvgen story reject STORY_ID --stage plan   # clear a stage and its dependants
```

---

## 6. First milestone

| Item | Target |
|---|---|
| Length | 60–90 seconds, 3 scenes |
| Cast | 1 world, 1–2 characters, 1 character per shot |
| Speech | Narration + off-screen / over-the-shoulder dialogue, no lip-sync |
| Video | 480p, 16 fps, 2–4 s clips, upscaled to 720p/24 fps at export |
| Models | One image, one video, one TTS engine, pinned |
| Done when | A story re-runs and resumes from any stage without regenerating approved assets |

## 7. Roadmap

**Status (Dec 2026):** stages 1–7, shot planning, references, keyframes, image-to-video
clips and FFmpeg assembly are built. Dialogue timing is estimated from word count until
TTS exists; episodes have subtitles and a silent audio track. Applying `kb_changes.json`
to the canon is not built yet.

1. **Foundation** (this code): config, KB import/check, SQLite, Ollama client,
   stages 1–7, gate 1, resume. Deliverable: an approved, continuity-checked screenplay.
2. **Cast and change sets:** stage 8, `approve` applying `kb_changes.json`, CSV export.
3. **ComfyUI client + one image workflow** (references, environments, keyframes).
4. **TTS** with per-character reference voice clips; line timings.
5. **Assembly with FFmpeg:** a slideshow episode from stills, pan/zoom and audio.
6. **Image-to-video** per shot, replacing stills where it works.
7. **Music/effects, subtitles, upscale and interpolation.**
8. **Automation:** queues, recent-combination avoidance, dashboard.

Track minutes of usable video per GPU hour and re-roll rate per shot type from stage 6 on.

## 8. Licensing

Every model carries a licence entry. Wan 2.2 is Apache 2.0; LTX-2 uses a
conditional community licence; some TTS weights and image models (e.g. FLUX.1-dev)
are non-commercial. Only clone voices you own or have rights to. Disclose
realistic synthetic content where a platform requires it.
