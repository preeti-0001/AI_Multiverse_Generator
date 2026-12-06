# ComfyUI setup for the video stages

The app sends four workflows to ComfyUI. Here is everything they need on an
RTX 4060 8 GB / 16 GB RAM Windows machine. When you're done, `mvgen doctor` checks
every node and model file and lists anything missing.

| Workflow | Used for | Needs |
|---|---|---|
| `workflows/images/character_reference` | One portrait per character | SDXL checkpoint |
| `workflows/images/keyframe` | Shots without a character | SDXL checkpoint |
| `workflows/images/keyframe_ipadapter` | Shots with a character, matched to their portrait | SDXL + ComfyUI_IPAdapter_plus |
| `workflows/video/image_to_video_wan22_5b` | Animating a keyframe into a ~2 second clip | Wan 2.2 TI2V 5B (core ComfyUI nodes only) |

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

## 3. Character consistency (IP-Adapter, recommended)

1. Install the node pack **ComfyUI_IPAdapter_plus** with ComfyUI-Manager, or
   `git clone https://github.com/cubiq/ComfyUI_IPAdapter_plus` into `ComfyUI\custom_nodes\`.
2. Download these two files and save them under exactly these names:

| Save as | Download |
|---|---|
| `ComfyUI\models\clip_vision\CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors` | https://huggingface.co/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors (rename it) |
| `ComfyUI\models\ipadapter\ip-adapter-plus_sdxl_vit-h.safetensors` | https://huggingface.co/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors |

The node pack's author put it in maintenance-only mode in April 2025. It still works
with current ComfyUI. If it ever breaks, set `image.keyframe_workflow: keyframe`; the
pipeline then relies on the written character description alone, so faces will vary
more between shots.

## 4. Video model (Wan 2.2 TI2V 5B)

From the [ComfyUI Wan 2.2 guide](https://docs.comfy.org/tutorials/video/wan/wan2_2):

| Save in | File | Download |
|---|---|---|
| `ComfyUI\models\diffusion_models\` | `wan2.2_ti2v_5B_fp16.safetensors` | https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors |
| `ComfyUI\models\vae\` | `wan2.2_vae.safetensors` | https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/vae/wan2.2_vae.safetensors |
| `ComfyUI\models\text_encoders\` | `umt5_xxl_fp8_e4m3fn_scaled.safetensors` | https://huggingface.co/Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors |

Wan 2.2 is Apache 2.0 and allows commercial use.

ComfyUI says the 5B model fits 8 GB with its automatic offloading. Expect each 2-second
clip at 640×352 to take a few minutes. A smaller fp8 version of the 5B model also exists
in the community; if you use one, set `video.unet` to its file name.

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
- Out of memory: lower `video.frames` to 33 and `video.width`/`height` to 512×288.
  Close the browser tab running the ComfyUI page while the app runs.
- If a clip fails, that shot becomes a still and `final_report.json` says so. The
  episode still gets made.
- If ComfyUI crashes, the app waits up to 3 minutes for it to come back, then resubmits.
  If it doesn't come back, restart it and run `mvgen story run STORY_xxxx`; finished
  images and clips are kept.

## Using your own workflow

1. Build it in ComfyUI. Give each node the app needs to change a title
   (right-click the node, then Title), such as `Positive Prompt` or `Start Image`.
2. Export it with Workflow > Export (API) into `workflows\images\` or `workflows\video\`.
3. Copy the matching `.inputs.yaml` next to it, rename it, and adjust the node titles.
4. Point `image.keyframe_workflow`, `image.reference_workflow` or `video.workflow` at the new name.

Video workflows must save frames with **Save Image** (not a video node); the app turns
the frames into a clip.
