# AI Multiverse Generator — Design (v5)

> A local studio for building worlds, writing stories in them, and turning each story's
> episodes into 2–5 minute videos, on one laptop (RTX 4060 8 GB, 16 GB RAM, optional NPU).

v5 replaces the random "pick a genre and theme" pipeline with a flow the user drives from
the web portal: **World → Story → Episode**. Every world, place, artifact and character is
stored once and reused, and everything is shown as readable pages and forms, never as raw JSON.

## 1. The flow

```
Worlds ── create a world: art style, magic, tech level, one-line idea (optional)
  │        → the AI suggests name, summary, rules, calendar, factions, solar system,
  │          planets, species, regions (kingdoms, countries…) and places
  │        → you tick, edit or ask again for each section → Save
  │
  └─ World page: Map · Stories · Characters · Places & artifacts · About
       │
       └─ New story (in this world)
            1. Outline     your words → the AI writes the outline + N episode summaries      [approve]
            2. Cast        reuses world characters first; new ones are designed; characters
                           from another world can transmigrate / reincarnate (new linked character) [approve]
            3. Setting     reuses world places first; new places and artifacts only when needed  [approve]
            4. Episodes    one per summary; "add episode" any time
                 a. Script    scene outline (place, time, who wears which outfit) → each scene's
                              action and dialogue → continuity check                     [approve]
                 b. Render    designs (new outfits, places) → voices → shots → keyframes      [approve images]
                              → key clips (video) + still shots (pan/zoom) → music → episode  [approve video]
                 c. Publish   recap and lasting events go into memory
```

**Quick mode** (per story) accepts every step automatically; everything stays editable afterwards.

## 2. Data (MongoDB)

| Collection | One document per | Main fields |
|---|---|---|
| `worlds` | world | basics (style preset, magic, tech, idea), `mode` (realistic/stylized from the style), `visual_style`, summary, rules, calendar, factions, solar_system, planets, main/other species, **regions** (name, kind, terrain, map x/y), images, embedding |
| `places` | place in a world | name, kind, region, description, `visual` (image prompt), map x/y, image, embedding |
| `relics` | artifact (object) in a world | name, description, visual, owner, embedding |
| `characters` | character | world, appearance, personality, voice, history, **wardrobe** (outfits, each with one image), `linked_from` (transmigrated/reincarnated from), identity (seed, locked face refs), voice reference, embedding |
| `stories` | story | world, your idea, outline + episode plan, cast (character + role), setting (place and artifact IDs), step, approvals, quick mode, summary, embedding |
| `episodes` | episode | story, number, summary, target minutes, **script** (scenes), continuity, status, recap, embedding |
| `events` | lasting fact | death, injury, travel, reveal, meeting, gain, loss |
| `jobs` | background job | kind, target, status, progress, error, seconds |
| `logs` | timing record | job/stage/LLM/image timings for the Logs page |
| `artifacts`, `stage_runs`, `items`, `notes`, `llm_cache`, `leases`, `counters` | render-pipeline bookkeeping (keyed by episode ID) |

Images live in `assets_library/` (worlds, places, characters and outfits) and
`stories/<EPISODE_ID>/` (keyframes, clips, audio, the final episode).

### Vector memory

Every world, place, artifact, character, story outline and episode recap gets an embedding
from **`nomic-embed-text`** through Ollama, run on the CPU so the GPU stays free. The vector is
stored in the document itself (no extra server). Search is a cosine similarity in Python, which
is instant at this size (hundreds of items). Uses:

- cast step: the world characters closest to the outline are offered first
- setting step: the closest existing places are offered first, so a new place is made only when nothing fits
- episode scripts: recaps of earlier episodes and the closest other stories in the world give the writer its memory

If the embedding model is missing, everything still works; lists are just not ranked.

### Summary first, details later (small model)

`qwen3:4b` has a 16K context, so nothing is ever written in one big call:
world core → cosmos → geography; story outline → episode summaries; episode → scene outline →
one scene at a time (with the previous scene's ending and last lines). Each step sees short
summaries of the earlier ones, never the full text. Published episodes leave a recap that later
episodes read instead of the script.

## 3. Video on 8 GB (a + c)

A 3-minute episode is about 7 scenes and 40–60 shots. Rendering every shot with Wan 2.2 would take
many hours, so:

- **(a) Key shots only**: the storyboard marks the dramatic moments; about `video.key_shot_ratio`
  (25 %) of shots become video clips. The rest are stills of the same quality with a slow pan or
  zoom, timed to the dialogue.
- **(c) Turbo model**: `video.fast` switches Wan 2.2 TI2V 5B to its 4-step Turbo checkpoint (same
  workflow, a different model file, 4 steps, cfg 1).

Consistency: each character's face portrait is locked once approved (IP-Adapter FaceID); each outfit
has one reference image; each place has one reference image, which is used as the style image for
every keyframe set there.

## 4. Render pipeline (per episode)

The proven stage runner (resume, input hashing, incremental media, LLM cache) runs once per episode:

| Stage | Does | Gate |
|---|---|---|
| `import` | approved script → screenplay, cast with outfits, places, story bible | |
| `shot_plan` | LLM storyboard; marks key shots | |
| `designs` | any missing character, outfit and place images | |
| `voices`, `dialogue_audio` | Qwen3-TTS voice per character, every line spoken | |
| `shots` | storyboard fitted to the real audio; picks video vs still | |
| `keyframes` | one SDXL image per shot | **images** |
| `clips`, `music` | Wan 2.2 clips for key shots; ACE-Step music per scene | |
| `assemble` | FFmpeg: segments, mix, subtitles | **video** |
| `publish` | recap + events into memory | |

All LLM writing happens before ComfyUI starts, so the GPU switches between Ollama and ComfyUI as
rarely as possible. With the NPU (Lemonade), there is no switching at all.

## 5. Interfaces

- **Web portal** (`mvgen web`): FastAPI + server-rendered pages + htmx (vendored, no Node). Long work
  runs as background jobs in one worker (one GPU); pages show live progress.
- **CLI** (minimal): `init`, `doctor`, `web`, `episode run`, `unlock`, `export`.
- **Logs page**: each job's and stage's time, LLM calls and cache hits, images and clips made.

## 6. Environment

| Item | Value |
|---|---|
| OS | Windows 11 |
| GPU | RTX 4060 Laptop, 8 GB |
| LLM | Ollama `qwen3:4b` (or Lemonade on an XDNA 2 NPU) |
| Embeddings | Ollama `nomic-embed-text` on the CPU |
| Images | SDXL + IP-Adapter Plus + FaceID (ComfyUI) |
| Video | Wan 2.2 TI2V 5B (Turbo optional) |
| Audio | Qwen3-TTS, ACE-Step 1.5 |
| Database | MongoDB Community |
