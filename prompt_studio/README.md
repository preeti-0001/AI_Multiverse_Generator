# Prompt Studio

A light companion to the main Multiverse Studio (`mvgen`). It **designs and explains in text only** and
renders nothing itself: world, places, story, cast, character sheets, outfits, voices, scripts, shots and
music briefs. Every step gives you **copy-ready prompts**. You paste them into free image, video, voice and
music sites, then **upload the results back** into their slots. Each episode becomes a storyboard you can export.

It is fully separate from `mvgen`. It has its own folder, virtual environment, data and port (8100), and
it needs no MongoDB, ComfyUI, GPU renders or FFmpeg.

## Setup (Windows, PowerShell)

```powershell
cd prompt_studio
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"          # add ,claude for the Claude option: pip install -e ".[dev,claude]"
pstudio check                    # is the text AI reachable?
pstudio web                      # http://127.0.0.1:8100
```

### Text AI: Ollama (default) or Claude

- **Ollama** (free, offline). Uses the model set in `config.yaml` (`qwen3:4b` by default; `ollama list`
  shows yours). Each step takes 20–60 s on the GPU.
  **Close ComfyUI first** (or free its memory). If ComfyUI holds the GPU, Ollama runs on the CPU and each
  step takes several minutes. Check with `ollama ps`: the PROCESSOR column should say GPU.
- **Claude** (faster, better writing, paid per use). Install with the `claude` extra, sign in with
  `ant auth login` (or set `ANTHROPIC_API_KEY`), then set `llm.provider: claude` in `config.yaml` or run
  with `$env:PSTUDIO_LLM = "claude"`. It uses `claude-opus-5-5` at low effort. If a request is declined
  for safety reasons, the API retries it on a fallback model by itself.

The active AI is shown at the top right of every page.

## The workflow

1. **New world.** Pick an art style, a genre, magic and technology levels, and type an idea. The AI writes the
   overview, rules, factions, species, a **visual style** paragraph and 6 places. The visual style goes in
   front of every image prompt, so all pictures match.
2. **Places.** Each place has an *establishing image* prompt. Make the image and upload it. It becomes the
   background reference for shots there.
3. **Story.** Type an idea and the number of episodes. The AI writes the outline, then **Choose cast** reuses
   world characters or invents new ones.
4. **Characters.** **Design** gives you:
   - a design explanation (why they look, dress and sound like that), personality, history and mannerisms;
   - the **identity text**: face and body in fixed words, pasted word for word into every prompt with them;
   - prompts for the portrait, a front/side/back sheet, an expression sheet and each outfit;
   - a voice description and a sample line, for ElevenLabs Voice Design or similar.

   Make the **portrait first**, upload the best one, and attach it as the character reference everywhere
   else. That keeps the face consistent.
5. **Episode.** **Write script** gives scenes with place, characters, outfits, action and dialogue. **Plan shots**
   gives each scene a shot list. Every shot has a still-image prompt (identity + outfit + place + composition)
   and an image-to-video prompt. Each scene gets a music and ambience brief, and each dialogue line gets a
   copy button and an audio slot.
6. **Storyboard.** All shots in order, with your uploads, progress counts and total length.
7. **Export.** Markdown (every design and prompt) or ZIP (Markdown + `project.json` + every upload in folders).

Every page has **Re-design / Re-outline / Re-plan** with an optional note ("make her older", "add a chase"),
plus an **Edit by hand** form. Prompts are rebuilt from the design the moment you save, with no AI call.

## Free sites that work well (all have free tiers; limits change often)

| What | Sites | Tip |
|---|---|---|
| Character and place images | Bing Image Creator, Ideogram, Gemini, Leonardo, SeaArt, Tensor.art, Krea | Use the *tags + negative* format on Leonardo/SeaArt/Tensor.art and the plain format elsewhere. Upload the portrait as a character reference where the site allows it. |
| Image to video | Kling, Hailuo (MiniMax), Pika, Luma Dream Machine, Vidu | Upload the shot's still as the start frame and paste the motion prompt. Small motions keep faces stable. |
| Voices | ElevenLabs (Voice Design), ttsmaker, Kokoro / Piper (local) | Design a voice once, keep it, and use it for all of that character's lines. |
| Music | Suno, Udio, Stable Audio | Ask for instrumental so dialogue stays clear. |
| Ambience | Freesound, ElevenLabs Sound Effects | |

Upload limits: images (png, jpg, webp, gif), audio (mp3, wav, ogg, m4a, flac), video (mp4, webm, mov), up
to 200 MB each (`app.max_upload_mb`).

## Settings

`config.yaml` sets the provider, Ollama URL, model and context size, the Claude model and effort, the port,
the data folder and the shot aspect ratio (`16:9`, or `9:16` for shorts). Environment variables override
it: `PSTUDIO_LLM`, `PSTUDIO_OLLAMA_URL`, `PSTUDIO_OLLAMA_MODEL`, `PSTUDIO_CLAUDE_MODEL`, `PSTUDIO_DATA` and
`PSTUDIO_PORT`. You can also put them in `prompt_studio/.env`.

Data lives in `data/projects/<id>/project.json`, with uploads beside it in `uploads/`. To back up a world,
copy its folder.

## Code map

| File | What it does |
|---|---|
| `src/pstudio/design.py` | the AI steps: world, places, outline, cast, character, script, shots |
| `prompts/*.md` | the prompt each step sends (edit freely; `$name` placeholders) |
| `src/pstudio/packs.py` | turns designs into per-site prompts (no AI) |
| `src/pstudio/llm.py` | Ollama and Claude behind one `structured()` call |
| `src/pstudio/store.py` | JSON files and uploads |
| `src/pstudio/web/` | FastAPI + Jinja + htmx pages |

Tests use a fake AI and need no Ollama: `pytest`.
