# AI Multiverse Video Generator — Design (v4)

> A locally runnable AI storytelling and video production system that creates
> interconnected stories, characters, environments, dialogue and complete video
> episodes while keeping continuity across a shared multiverse.

v3 moves the knowledge base and every story file to MongoDB, creates worlds and characters on demand with design sheets, gives each world one art style, and adds voices, music and burned-in subtitles. The changes from the original plan:

| Area | v1 | v2 |
|---|---|---|
| Source of truth | 7 CSVs "canonical", plus a per-story tracker | **MongoDB is canonical** for the knowledge base and every story file. Worlds and characters are created by stories as drafts and become canon when the episode is approved. |
| Story selection | LLM picks world, genre, theme | **Python** picks by weighted random, avoiding recent combinations |
| Screenplay | One long LLM call, 8K context | Premise → plan → scene list → **one scene per call**, free text then structured extraction |
| JSON | Validate after the fact | **Ollama structured outputs** (schema from Pydantic), thinking off, retry once with the error |
| Continuity | Checked after the final render | Checked **right after the screenplay**, before any GPU work. Hard rules in Python, soft notes from the LLM |
| Audio | After video | **TTS before shot planning**; line length sets shot length |
| Episode assembly | ComfyUI workflows | **Python + FFmpeg** on files. ComfyUI generates; it does not edit episodes |
| GPU sharing | "One job at a time" rule | A **GPU guard** unloads Ollama before ComfyUI work and frees ComfyUI before LLM work |
| First milestone | Full pipeline, 720p | 60–90 s, 3 scenes, 1–2 characters, 480p/16 fps upscaled at export, no lip-sync |


### v4 changes

| Area | v3 | v4 |
|---|---|---|
| Story style | Any | `story.mode: realistic` (default): grounded cause and effect, no unexplained magic, natural dialogue, photoreal image prompts. `stylized` keeps v3 behaviour. |
| Consistency | Each prompt got its own slice of canon | A **story bible** (fixed facts, IDs, ages, looks, beats) repeated verbatim in every scene/shot/check prompt; scene beats and `ends_with`; each scene written from the previous scene's real ending; `script.md` in one fixed line-numbered format |
| Faces | Front view as IP-Adapter reference | Per-character identity seed and fixed appearance text; face portrait for close/medium shots, front for wide; **locked** at the designs gate (store refuses look changes) |
| Review | 3 gates, approve or reject | 5 gates (world, cast, screenplay, designs, episode) with checklists ([REVIEW_PROTOCOL.md](REVIEW_PROTOCOL.md)); approve / **revise with notes** / edit / reject; drafts revised in place; artifact history |
| Speed | Every re-run called the LLM again; whole folders re-made | LLM reply cache; storyboard before any GPU work (fewer GPU swaps); ComfyUI jobs queued ahead; incremental media items by fingerprint; stat-based hashing; parallel FFmpeg segments; `draft`/`final` profiles |
| Interfaces | CLI | CLI and **web interface** (`mvgen web`, FastAPI) over one service layer; background runs in one worker; a MongoDB lease keeps runs one at a time |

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
| Database | MongoDB Community (local service), `pymongo` |
| External tools | FFmpeg on PATH |

Two separate environments, pinned versions. Record the ComfyUI commit and each
custom node's commit next to the workflows.

---

## 2. Knowledge base (MongoDB)

### 2.1 Storage

MongoDB is the single source of truth for text and structured data. Files on disk
are only images, audio and video.

| Collection | Holds |
|---|---|
| `worlds` | One document per world (fields below), `canon_status` draft/canon, `created_by_story`, `images` |
| `characters` | One document per character (fields below), `voice_reference` |
| `genres` (`kind`: genre or format), `themes`, `start_ideas`, `story_planner`, `rules` | Built-in seed data (`src/mvgen/seed/seed.json`), editable |
| `events` | Lasting facts per story: death, injury, travel, reveal, meeting, gain, loss |
| `stories` | One per story: seed, status, world, genre, theme, title |
| `artifacts` | Every story file (`plan.json`, `screenplay.json`, `premise.md`, …) as `{story_id, name, content, hash}` |
| `stage_runs` | Stage status, input hash, attempts, errors |
| `counters`, `meta` | ID sequences; narrator voice; seed marker |

Image folders: `assets_library/worlds/<WORLD_ID>/`, `assets_library/characters/<CHAR_ID>/`,
`assets_library/narrator/`. Per-story media: `stories/<STORY_ID>/`.

### 2.2 Worlds: check, then create

1. Python decides whether the story uses an existing canon world (weighted, avoiding
   recent ones) or asks for a new one (`story.new_world_chance`; always new while no
   canon world exists).
2. The model proposes a world (`WorldChoice`). It is looked up by ID, then by name. If it
   exists, it is reused.
3. Otherwise the model designs it (`WorldDesign`): description, era, current year and
   calendar, technology, magic, rules, forbidden terms, 2–6 key locations, **one visual
   style**, allowed genres, star system (stars, planets, the one home world and its
   moons), the main intelligent species, and 1–4 other species (status: dominant,
   common, rare, rumoured or extinct). Saved as a draft.
4. The `world_design` stage renders three views (star system, home planet from orbit,
   surface) and one image per species. The surface view becomes the world's style image.

### 2.3 Characters: check, then create

The plan names 1–2 characters. Each is looked up by ID, then by name inside the world.
Missing ones are designed by the model (`CharacterDesign`: species, birth year, appearance,
clothing, 5 outfits, personality, voice, relationships, history, timeline position) and
saved as drafts with `original_id` for alternate selves. The `character_design` stage
renders front, side, face portrait, full-body portrait and the 5 outfits; every view
after the front uses the front image as an IP-Adapter reference.

### 2.4 Draft and canon

New worlds and characters are drafts owned by their story. Other stories can't see them.
Rejecting the world or cast stage deletes them. Publishing (after the episode is
approved) makes them canon, records the story's events, and marks deaths.

### 2.5 Continuity rules

Hard checks in Python: cast membership, speakers, dead characters, world-locked
characters, forbidden terms per world, `requires_crossing` (travel events), and
milestone limits. Guidance rules (global and per world) go to the model, whose notes
are warnings.

---

## 3. Pipeline

| # | Stage | Engine | Output |
|---|---|---|---|
| 1 | selection | Python | `selection.json` |
| 2 | world (check or create) | LLM | `world.json`, world document |
| 3 | premise | LLM | `premise.md` |
| 4 | plan | LLM | `plan.json` |
| 5 | cast (check or create) | LLM | `cast.json`, character documents |
| 6 | scene list | LLM | `scene_list.json` |
| 7 | screenplay (one scene per call) | LLM | `scenes/*`, `screenplay.json` |
| 8 | continuity → **gate: screenplay** | Python + LLM | `continuity_report.json` |
| 9 | world design | ComfyUI | world images, `world_design.json` |
| 10 | character design → **gate: designs** | ComfyUI | character images, `character_design.json` |
| 11 | voices | ComfyUI (Qwen3-TTS) | `voice_reference.flac` per character, `voices.json` |
| 12 | dialogue audio | ComfyUI (Qwen3-TTS) | one file per line, `line_timings.json` |
| 13 | shots | LLM | `shots.json` (shot length fits the real line lengths) |
| 14 | keyframes | ComfyUI (SDXL + IP-Adapter) | `assets/keyframes/*.png` at 1280×704 |
| 15 | clips | ComfyUI (Wan 2.2 5B) | `videos/shots/*.mp4`, `clips.json` |
| 16 | music | ComfyUI (ACE-Step 1.5) | `audio/music/*.flac`, `music.json` |
| 17 | assemble → **gate: episode** | FFmpeg | `final/episode.mp4`, `subtitles.srt`, `final_report.json` |
| 18 | publish | LLM + Python | events, drafts → canon, `kb_changes.json` |

A stage re-runs only when its input hash changes (code version, prompts, settings,
workflow files, upstream artifacts and media files).

**Consistency measures.** One art style per world (style text, style image through
IP-Adapter style transfer, optional per-world checkpoint). Characters keep their look
through their front image. Video runs at Wan 2.2 5B's native 1280×704 with tiled VAE
decoding, calm motion prompts and a negative prompt against morphing; clips stretched
to fit a shot are frame-interpolated.

**Audio and subtitles.** Lines are spoken with each character's own cloned voice; the
mix places each line at its shot offset with music underneath, then a limiter.
Subtitles use the real line timings, are cleaned of stage directions, never overlap,
wrap to two lines, and are burned in by default.

### 3.1 LLM calls

- Structured calls pass `format` = JSON schema from the Pydantic model, `think: false`,
  temperature 0–0.2. On validation failure: one retry with the error appended, then
  the stage fails with the raw output saved.
- Creative calls (premise, scene prose) are free text at temperature ~0.8, streamed.
- Prompts include only the KB rows relevant to the story (selected world, its
  characters, rules for them), never whole collections.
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

- `.env` — machine-specific URLs (Ollama, ComfyUI, `MONGODB_URI`), never committed.
- `config/settings.yaml` — everything else: models, temperatures, context size,
  approval gates, selection weights, milestone limits.
- `config/models.yaml` — every media model with `license` and `commercial_ok`.
  With `publishable: true`, the pipeline refuses non-commercial models.

All three load into one Pydantic settings object. Environment variables override YAML.

---

## 5. CLI

```
mvgen init                      # folders, MongoDB indexes, seed data
mvgen doctor                    # MongoDB, Ollama, FFmpeg, ComfyUI nodes and models
mvgen kb worlds | characters [--world ID] | show ID | export | seed [--force]
mvgen story new [--seed N]      # create a story and run stages up to the first gate
mvgen story run STORY_ID        # resume from the last completed stage
mvgen story status | list | export STORY_ID
mvgen story show STORY_ID plan.json
mvgen story put STORY_ID plan.json FILE    # replace a story file; later stages re-run
mvgen story approve STORY_ID [--force]     # pass the current gate
mvgen story reject STORY_ID --stage plan   # clear a stage and its dependants (deletes its drafts)
```

---

## 6. First milestone

| Item | Target |
|---|---|
| Length | 60–90 seconds, 3 scenes |
| Cast | 1 world, 1–2 characters, 1 character per shot |
| Speech | Narration + off-screen / over-the-shoulder dialogue, no lip-sync |
| Video | 1280×704, 24 fps, ~2 s clips (Wan 2.2 5B native size), 720p export |
| Models | SDXL + IP-Adapter, Wan 2.2 5B, Qwen3-TTS, ACE-Step 1.5 |
| Done when | A story re-runs and resumes from any stage without regenerating approved assets |

## 7. Roadmap

**Status (Dec 2026):** the whole pipeline is built: MongoDB knowledge base, world and
character creation with design sheets, one art style per world, voices, music,
keyframes, clips, assembly with burned-in subtitles, and publishing to canon.

Next:
1. Tune on the real machine: IP-Adapter weights, clip timing per GPU minute, voice quality.
2. Lip-sync for on-screen lines.
3. Upscaling and frame interpolation for smoother motion.
4. Automation: queue several stories, dashboard.

Track minutes of usable video per GPU hour and re-roll rate per shot type from stage 6 on.

## 8. Licensing

Every model carries a licence entry. Wan 2.2 is Apache 2.0; LTX-2 uses a
conditional community licence; Qwen3-TTS is Apache 2.0 and
ACE-Step 1.5 is MIT; some image models (e.g. FLUX.1-dev) are non-commercial. Only clone voices you own or have rights to. Disclose
realistic synthetic content where a platform requires it.
