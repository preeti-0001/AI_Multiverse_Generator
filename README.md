# AI Multiverse Video Generator

A local studio for building worlds, writing stories set in them, and turning each episode into a
2–5 minute video with character voices, music and subtitles. Everything runs on one laptop:
Ollama (`qwen3:4b`) writes, ComfyUI draws and animates, and FFmpeg assembles.

**World → Story → Episode**

1. **World.** Pick an art style, a magic level and a tech level. The AI suggests a name, rules,
   factions, a calendar, a solar system, planets, the main species, regions and places. Tick, edit
   or re-suggest each section. Each world gets a map of its kingdoms and places.
2. **Story.** Write a few lines of idea. The AI expands them into an outline with N episode summaries.
   You approve, in order: **outline → cast → places & artifacts**. The cast reuses the world's
   characters where it can, and can bring in someone *transmigrated* or *reincarnated* from another
   world, as a new character linked to the original.
3. **Episode.** The AI writes a script outline first: each scene's place, characters and their outfits,
   and what happens. Then it writes the full scenes. You approve the **script**, then the **images**,
   then the **final video**.

**Quick mode** auto-approves every step and renders episode 1. You can still fix anything afterwards.

**Want it faster?** [prompt_studio/](prompt_studio/README.md) is a separate, text-only companion app. It
designs everything and gives copy-ready prompts for free image, video, voice and music sites, and you
upload the results back. It needs no ComfyUI or MongoDB.

The web studio is the main interface. Data lives in **MongoDB**; images, audio and video stay in folders.
See [docs/DESIGN.md](docs/DESIGN.md) for the design and [docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md)
for MongoDB, ComfyUI models and nodes.

## Setup (Windows, PowerShell)

1. Install MongoDB Community Server (as a Windows service), Ollama, ComfyUI and FFmpeg
   ([docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md)). Then pull the writing model and the embedding model:

   ```powershell
   ollama pull qwen3:4b
   ollama pull nomic-embed-text
   ```

2. Create the app's own virtual environment (separate from ComfyUI's Python):

   ```powershell
   py -3.13 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   ```

3. Optional: copy `.env.example` to `.env` to change URLs, the model or `MONGODB_URI`.

4. Set up and check:

   ```powershell
   mvgen init      # folders and MongoDB indexes
   mvgen doctor    # MongoDB, LLM (Ollama or NPU), vector memory, FFmpeg, ComfyUI nodes and model files
   mvgen web       # http://127.0.0.1:8000
   ```

(If `ffmpeg` is not found, add WinGet's links folder to the path:
`$env:Path += ";$env:LOCALAPPDATA\Microsoft\WinGet\Links"`.)

## Using the studio

- **Home** lists your worlds. Use **New world** to start one.
- **A world** has tabs: map, stories, characters, places, about. Click a place on the map to open it.
- **A story** shows a stepper (outline → cast → setting → episodes). Each step has an **Approve** button;
  **Quick mode** runs the rest by itself. **Add episode** plans another episode by hand or with the AI.
- **An episode** shows the screenplay. Edit any scene inline, and see continuity problems (unknown places,
  dead characters, wrong outfits, speakers not in the scene) before any GPU work starts. After you approve the
  script, the render runs and stops for review at **images** and **video**. At each review you can approve,
  leave a note ("make the castle darker"), or reject a stage.
- **Jobs.** Long work (AI writing, drawing, rendering) runs in the background, one job at a time, because
  there is one GPU. The job panel shows progress and the page refreshes when a job finishes.
- **Logs** (top bar) lists every job and render stage with its duration, cache hits and errors.

### Characters and wardrobe

Each character has one fixed identity: a seed, an appearance text used word for word, a front image and a
face portrait. Every picture of them matches that face through IP-Adapter FaceID
([setup and licence](docs/COMFYUI_SETUP.md#3a-face-matching-ip-adapter-faceid-recommended-for-realistic-mode)).
Approving an episode's images **locks** the face. On the character page, **Unlock** (or `mvgen unlock CHAR_0001`)
lets it change again.

Each character has a **wardrobe**. An episode script picks an existing outfit for each scene or creates a new
one. A new outfit costs one reference image, drawn once and reused afterwards.

### Vector memory

Worlds, places, artifacts, characters, stories and episodes are embedded with `nomic-embed-text`. The
embeddings run on the CPU, so the GPU stays free. When the AI casts a story, picks its places or writes an
episode, it gets only the most relevant items (`episode.context_items`) and short recaps of earlier episodes,
not the whole world. This keeps `qwen3:4b`'s prompts short. If the embedding model is missing, everything still
works with simple matching. `mvgen reindex` rebuilds every embedding.

### Speed

- **Summary first, details later.** The outline and episode summaries are short. A scene is written in full
  only when its episode's script is written.
- **Key shots only.** About 25% of shots (`video.key_shot_ratio`), spread across the episode, are animated
  with Wan 2.2. The rest are stills with a slow pan or zoom.
- **Fast video (optional).** `video.fast: true` uses a distilled Wan 2.2 TI2V 5B "Turbo" checkpoint with
  4 steps and cfg 1.0 (`video.fast_unet`, `fast_steps`, `fast_cfg`). Put the checkpoint in
  `ComfyUI\models\diffusion_models\` and set `fast_unet` to its file name; `mvgen doctor` checks that the file
  is there.
- LLM replies are cached by prompt. Re-running an unchanged step is instant, and "suggest again" or a
  rejection forces fresh writing.
- All writing happens before any GPU work, so Ollama and ComfyUI swap the GPU as few times as possible.
- Keyframes, clips, dialogue lines and music are incremental. Only items whose inputs changed are made again.
- `mvgen --profile draft ...` renders fast (stills, fewer steps, no music); `--profile final` renders at
  higher quality.

### NPU (optional)

On a laptop with an AMD Ryzen AI 300-series chip (XDNA 2 NPU: Strix, Krackan, Strix Halo), writing can run on
the NPU through [Lemonade Server](https://lemonade-server.ai) instead of Ollama. The GPU then belongs to ComfyUI
for the whole run.

With `npu.enabled: auto` (the default), the app uses the NPU only when all of these hold. Otherwise it uses Ollama:

1. the machine has an XDNA 2 NPU;
2. Lemonade Server is running (`http://localhost:13305/v1`, or `:8000/api/v1` on older releases);
3. Lemonade has an NPU model installed (a FastFlowLM / RyzenAI model, or an older `-NPU` / `-Hybrid` one).

`mvgen doctor` prints which backend was picked and why. XDNA 1 and Intel NPUs are reported but not used. Set
`npu.model` to pick a model, `npu.enabled: false` to never use the NPU, or `true` to skip the hardware check.

### Audio and subtitles

- Every line is spoken in the character's own designed voice (Qwen3-TTS). Narration uses the narrator voice.
- Music: one instrumental track per scene (ACE-Step 1.5), mixed under the dialogue.
- Subtitles are timed from the real audio and are at most two lines. They are burned into the picture by default;
  `export.subtitles: soft` gives a selectable track instead.

### Where things are stored

- MongoDB collections: `worlds`, `places`, `relics` (artifacts), `characters`, `stories`, `episodes`, plus
  `events` (deaths, travel and other canon facts from published episodes), `artifacts` (render files per episode),
  `stage_runs`, `jobs`, `logs`, `llm_cache`, `meta`.
- `assets_library\`: world, place and character images, outfits and voice references.
- `stories\<EP_ID>\`: keyframes, shot videos, dialogue and music, and `final\episode.mp4` with `final\subtitles.srt`.

## Command line

The CLI is kept small; the studio does everything else.

```powershell
mvgen init | doctor | web
mvgen episode run EP_0001          # render an episode whose script is approved, up to its next review
mvgen episode approve EP_0001      # approve the review it is waiting at
mvgen episode status EP_0001
mvgen unlock CHAR_0001             # let a locked face change again
mvgen export                       # backup of all collections to data\exports\*.json
mvgen reindex                      # rebuild the vector memory
```

## Tests

```powershell
pytest
```

The tests use an in-memory MongoDB, fake Ollama, ComfyUI and embeddings, and real FFmpeg. Nothing needs to be running.
