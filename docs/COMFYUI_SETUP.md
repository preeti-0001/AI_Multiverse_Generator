# Setup: MongoDB, ComfyUI, voices, music and FFmpeg

Everything the pipeline needs on an RTX 4060 8 GB / 16 GB RAM Windows machine.
When you're done, `mvgen doctor` checks MongoDB, Ollama, FFmpeg and every ComfyUI
node and model file, and lists anything missing.

| Workflow | Used for | Needs |
|---|---|---|
| `workflows/images/image_plain` | The world's first view (it becomes the world's style image) | SDXL checkpoint |
| `workflows/images/image_styled` | Every other world image, in the world's style | SDXL + ComfyUI_IPAdapter_plus |
| `workflows/images/image_styled_character` | Character design sheets and keyframes with a character | SDXL + ComfyUI_IPAdapter_plus |
| `workflows/images/image_styled_face` | The same, plus IP-Adapter FaceID on the character's face portrait (`image.use_faceid`) | SDXL + ComfyUI_IPAdapter_plus + insightface + FaceID model and LoRA |
| `workflows/video/image_to_video_wan22_5b` | Animating a keyframe into a ~2 second clip | Wan 2.2 TI2V 5B (core nodes) |
| `workflows/audio/voice_design` | One designed voice per character and the narrator | ComfyUI-QwenTTS |
| `workflows/audio/voice_clone` | Every spoken line, in its character's voice | ComfyUI-QwenTTS |
| `workflows/audio/music_ace_step` | Instrumental background music per scene | ACE-Step 1.5 (core nodes) |

## 0. MongoDB

The knowledge base (worlds, characters, genres, themes, rules, events) and every
story file (plan.json, screenplay.json, shots.json and the rest) are stored in MongoDB.
Images, audio and video stay in folders.

1. Install **MongoDB Community Server** for Windows from
   https://www.mongodb.com/try/download/community (MSI). Keep "Install MongoD as a
   Service" ticked, so it starts with Windows.
2. Optional: install **MongoDB Compass** (offered by the same installer) to browse the data.
3. The app connects to `mongodb://localhost:27017`, database `multiverse`. To change
   that, set `MONGODB_URI` / `MONGODB_DATABASE` in `.env`.
4. `mvgen init` creates the indexes and loads the built-in genres, themes, story ideas,
   planner steps and global rules. There are no worlds or characters until the first
   story creates them.

## 1. ComfyUI

1. Install the [Windows portable build](https://docs.comfy.org/installation/comfyui_portable_windows).
   It has its own Python; don't install this app's packages into it.
2. Start it with `run_nvidia_gpu.bat` and open http://127.0.0.1:8188 once to check it runs.
3. Keep ComfyUI updated through its own updater; the Wan 2.2 nodes need a 2025 or later version.

If you get out-of-memory errors during video, add `--lowvram` to the line in
`run_nvidia_gpu.bat` that starts `main.py`.

## 2. Image model (SDXL)

Put an SDXL checkpoint in `ComfyUI\models\checkpoints\`. The default name in
`config/settings.yaml` is the official base model:

- `sd_xl_base_1.0.safetensors` from
  https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/sd_xl_base_1.0.safetensors

Any SDXL checkpoint works, and an illustration- or animation-tuned one will match
the style better. Set `image.checkpoint` to its file name and check its licence before
publishing.

## 3. One art style per world (IP-Adapter, recommended)

Every world gets one art style. The world design writes it as `visual_style`, and the
world's surface view becomes its style image. Every later picture in that world (other
views, species, characters, keyframes) uses the style text and the style image through
IP-Adapter "style transfer". Character pictures also use the character's front image,
so the face and outfit stay the same.

1. Install the node pack **ComfyUI_IPAdapter_plus** with ComfyUI-Manager, or
   `git clone https://github.com/cubiq/ComfyUI_IPAdapter_plus` into `ComfyUI\custom_nodes\`.
2. Download these two files and save them under exactly these names:

| Save as | Download |
|---|---|
| `ComfyUI\models\clip_vision\CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors` | https://huggingface.co/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors (rename it) |
| `ComfyUI\models\ipadapter\ip-adapter-plus_sdxl_vit-h.safetensors` | https://huggingface.co/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors |

Tuning, in `config/settings.yaml` under `image:`:
- `style_weight` (0.6): raise it if a world's pictures drift in style, lower it if
  everything looks like the same landscape.
- `character_weight` (0.7): raise it if a character's face changes between shots.
- A world can use its own checkpoint: set `checkpoint` on the world in MongoDB
  (`worlds` collection), for example an anime model for one world and a painterly one for another.

The node pack's author put it in maintenance-only mode in April 2025. It still works
with current ComfyUI. If it ever breaks, set `image.use_ipadapter: false`; the pipeline
then relies on the style text alone, so pictures will vary more.

### 3a. Face matching (IP-Adapter FaceID, recommended for realistic mode)

IP-Adapter Plus copies a reference picture's overall look. FaceID goes further: insightface
turns the character's approved face portrait into a face-identity embedding, and every later
picture of that character (side view, outfits, every keyframe) is steered toward that exact
face. The front view still steers body and clothing. It is on by default (`image.use_faceid`).

**Licence:** the FaceID weights and insightface's face models are for non-commercial research
use only. With `publishable: true` in `settings.yaml` the pipeline does not use FaceID.

1. Install `insightface` and `onnxruntime` into **ComfyUI's own Python** (not the app's venv).
   For the portable build, from the ComfyUI folder:

   ```powershell
   .\python_embeded\python.exe -m pip install onnxruntime insightface
   ```

   For **ComfyUI Desktop**, use its own environment's Python (pin 0.7.3, the version
   ComfyUI_IPAdapter_plus is written for):

   ```powershell
   & "$env:LOCALAPPDATA\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe" -m pip install onnxruntime "insightface==0.7.3"
   ```

   On Windows pip may try to compile insightface and fail without Visual C++ build tools.
   If it does, install a prebuilt insightface wheel that matches ComfyUI's Python version
   (see https://github.com/cubiq/ComfyUI_IPAdapter_plus/issues/162), then restart ComfyUI.
2. Download these two files and save them under exactly these names:

| Save as | Download |
|---|---|
| `ComfyUI\models\ipadapter\ip-adapter-faceid-plusv2_sdxl.bin` | https://huggingface.co/h94/IP-Adapter-FaceID/resolve/main/ip-adapter-faceid-plusv2_sdxl.bin |
| `ComfyUI\models\loras\ip-adapter-faceid-plusv2_sdxl_lora.safetensors` | https://huggingface.co/h94/IP-Adapter-FaceID/resolve/main/ip-adapter-faceid-plusv2_sdxl_lora.safetensors |

   The CLIP vision file from step 3 above is needed too. insightface's `buffalo_l` face model
   is fetched by insightface on first use into `ComfyUI\models\insightface\`; if that download
   fails, the first FaceID job reports it and you can place `buffalo_l` there by hand.
3. `mvgen doctor` checks the node, the FaceID model, its LoRA and the CLIP vision file.
   Only a real job proves insightface works: the first character design run is the test.

Tuning, under `image:`:
- `faceid_weight` (0.85): raise it if a face still drifts between shots; lower it if
  expressions look frozen or every shot looks like the same photo.
- `faceid_v2_weight` (1.0): how closely the face structure is copied (PLUS V2 only).
- `faceid_provider` (CPU): where insightface runs. CPU is fast enough for one face per
  image and keeps the 8 GB GPU free for SDXL.
- `faceid_preset`: `FACEID PLUS V2` (default), `FACEID`, `FACEID PORTRAIT (style transfer)`
  or `FACEID PORTRAIT UNNORM - SDXL only (strong)`; each needs its own model file (no LoRA for
  the portrait presets).

If FaceID gives trouble, set `image.use_faceid: false`; characters then use IP-Adapter Plus only.
Changing it re-draws keyframes on the next run (their fingerprints change), but approved,
locked design images are kept.

## 4. Video model (Wan 2.2 TI2V 5B)

From the [ComfyUI Wan 2.2 guide](https://docs.comfy.org/tutorials/video/wan/wan2_2):

| Save in | File | Download |
|---|---|---|
| `ComfyUI\models\diffusion_models\` | `wan2.2_ti2v_5B_fp16.safetensors` | https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors |
| `ComfyUI\models\vae\` | `wan2.2_vae.safetensors` | https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/vae/wan2.2_vae.safetensors |
| `ComfyUI\models\text_encoders\` | `umt5_xxl_fp8_e4m3fn_scaled.safetensors` | https://huggingface.co/Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors |

Wan 2.2 is Apache 2.0 and allows commercial use.

The 5B model is trained at 1280×704, so the app now renders keyframes and clips at that
size: smaller sizes were the main cause of warping and flicker between frames. Decoding
uses **VAE Decode (Tiled)** (tile 256, temporal 32) so 1280×704 fits in 8 GB. Expect
several minutes per 2-second clip. Motion prompts ask for small, slow movement and a
stable camera, and the negative prompt rules out morphing and face changes.

A smaller fp8 version of the 5B model also exists in the community; if you use one,
set `video.unet` to its file name.

### Fast video (optional, `video.fast`)

Only about a quarter of shots are animated (`video.key_shot_ratio: 0.25`); the rest are stills with a
slow pan or zoom. To make those clips faster as well, `video.fast: true` swaps in a distilled ("Turbo")
Wan 2.2 TI2V 5B checkpoint and samples with `video.fast_steps` (4) and `video.fast_cfg` (1.0).

The 4-step Lightning/distill LoRAs are published only for the Wan 2.2 **14B** models
([lightx2v/Wan2.2-Distill-Loras](https://huggingface.co/lightx2v/Wan2.2-Distill-Loras),
[Wan2.2-Lightning](https://github.com/ModelTC/Wan2.2-Lightning)). For the 5B model the equivalent is a
distilled Turbo checkpoint, for example
[hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF](https://huggingface.co/hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF).

- The workflow loads the model with the core **UNETLoader** node, so it needs a `.safetensors` file in
  `ComfyUI\models\diffusion_models\`. Set `video.fast_unet` to its exact file name. The default
  `Wan2_2-TI2V-5B-Turbo_fp16.safetensors` is a placeholder name.
- A GGUF file needs the ComfyUI-GGUF custom node and its own loader node, which the workflow does not use yet.
- `mvgen doctor` checks that the configured file is there.

## 4b. Voices (Qwen3-TTS)

1. Install **ComfyUI-QwenTTS** (https://github.com/1038lab/ComfyUI-QwenTTS) with
   ComfyUI-Manager, then restart ComfyUI.
2. The Qwen3-TTS models (Apache-2.0) download automatically on first use. The 1.7B
   model is the default (`audio.tts_model_size`); use `0.6B` if you're short on VRAM.

How it's used: each new character gets a designed reference voice from their `voice`
description, saved as `assets_library\characters\<ID>\voice_reference.flac`.
Every line they speak is cloned from it, so a character sounds the same in every story.
The narrator has one voice too (`audio.narrator_voice`). Subtitle timing comes from
the real length of each spoken line.

## 4c. Music (ACE-Step 1.5)

Download `ace_step_1.5_turbo_aio.safetensors` into `ComfyUI\models\checkpoints\` from
https://huggingface.co/Comfy-Org/ace_step_1.5_ComfyUI_files/blob/main/checkpoints/ace_step_1.5_turbo_aio.safetensors
(see the [ComfyUI ACE-Step 1.5 guide](https://docs.comfy.org/tutorials/audio/ace-step/ace-step-v1-5)).
ACE-Step 1.5 is MIT-licensed. The app makes one instrumental track per scene, mixed
under the dialogue at `audio.music_volume` (0.22). Turn it off with `audio.music_enabled: false`.

## 4d. Vector memory (nomic-embed-text, through Ollama)

```powershell
ollama pull nomic-embed-text
```

The embeddings run on the CPU (`embed.on_cpu: true`), so they never take GPU memory from ComfyUI. If the
model is missing, the app still works with simple name matching. `mvgen doctor` checks it, and
`mvgen reindex` embeds everything again.

## 5. FFmpeg

Assembly uses FFmpeg. Install it with `winget install Gyan.FFmpeg`, open a new terminal,
and check that `ffmpeg -version` works. If it isn't on PATH, set `export.ffmpeg` and
`export.ffprobe` to the full paths of the two `.exe` files.

## 6. Check everything

```powershell
mvgen doctor
```

It should end with `ComfyUI: all workflow nodes and model files found`. Otherwise it
lists each missing node or file.

## Working within 8 GB

- The app unloads Ollama before any ComfyUI job, and frees ComfyUI before any Ollama call.
- Only shots that fit in a clip slowed down at most 2× (about 4 seconds) are animated.
  Longer shots, such as dialogue, become stills with a slow pan or zoom.
- First run: set `video.max_clips: 3` to animate only 3 shots and see how long it takes.
- Fastest preview: set `video.enabled: false` and every shot becomes a moving still.
- Out of memory: lower `video.tile_size` to 192, then `video.frames` to 33. Only as a last
  resort lower `video.width`/`height` (and `image.wide_width`/`wide_height` to match),
  since smaller sizes bring back flicker. Close the ComfyUI browser tab while the app runs.
- If a clip fails, that shot becomes a still and `final_report.json` says so. The
  episode still gets made.
- If ComfyUI crashes, the app waits up to 3 minutes for it to come back, then resubmits.
  If it doesn't come back, restart it and press **Render** on the episode page again (or run `mvgen episode run EP_xxxx`); finished
  images and clips are kept.

## Using your own workflow

1. Build it in ComfyUI. Give each node the app needs to change a title
   (right-click the node, then Title), such as `Positive Prompt` or `Start Image`.
2. Export it with Workflow > Export (API) into `workflows\images\` or `workflows\video\`.
3. Copy the matching `.inputs.yaml` next to it, rename it, and adjust the node titles.
4. Keep the same inputs as the workflow you replace (see its `.inputs.yaml`), or point
   `video.workflow`, `audio.voice_design_workflow`, `audio.voice_clone_workflow` or
   `audio.music_workflow` at the new name.

Video workflows must save frames with **Save Image** (not a video node); the app turns
the frames into a clip. Audio workflows must end in **Save Audio**.
