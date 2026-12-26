"""Settings: config/settings.yaml + config/models.yaml + .env.

Precedence: environment variables (including .env) > YAML > defaults below.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field


class PathsConfig(BaseModel):
    library: str = "assets_library"      # world and character design images, voice references
    stories: str = "stories"             # per-story images, audio and video
    prompts: str = "prompts"
    logs: str = "logs"
    exports: str = "data/exports"


class MongoConfig(BaseModel):
    uri: str = "mongodb://localhost:27017"
    database: str = "multiverse"


class LLMConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    model: str = "qwen3:4b-instruct-2507"
    num_ctx: int = 16384
    num_predict: int = 4096
    creative_temperature: float = 0.8
    structured_temperature: float = 0.1
    send_think_flag: bool = True
    structured_retries: int = 1
    connect_timeout: float = 10
    read_timeout: float = 600
    chars_per_token: float = 3.5
    keep_alive: str = "30m"              # keep the model loaded between calls (GpuGuard still unloads it)
    cache: bool = True                   # identical prompts reuse the stored reply instead of calling Ollama


class NPUConfig(BaseModel):
    """Story writing on an AMD Ryzen AI NPU through Lemonade Server, when the laptop has one.

    auto: used only if a supported NPU is found AND Lemonade is running with an NPU model;
    otherwise Ollama, exactly as before. true: skip the hardware check (Lemonade must be running).
    false: always Ollama.
    """
    enabled: Literal["auto"] | bool = "auto"
    # Tried in order. 13305 + /v1 is current Lemonade; 8000 + /api/v1 is older releases.
    server_urls: list[str] = Field(default_factory=lambda: ["http://localhost:13305/v1", "http://localhost:8000/api/v1"])
    model: str = ""                      # blank: the first NPU model Lemonade lists
    json_mode: bool = True               # send response_format json_object for structured calls
    probe_timeout: float = 2.0           # seconds per URL when looking for Lemonade


class ComfyUIConfig(BaseModel):
    base_url: str = "http://127.0.0.1:8188"
    workflows: str = "workflows"
    poll_seconds: float = 2.0
    image_timeout: float = 600
    video_timeout: float = 3600
    audio_timeout: float = 900
    restart_wait: float = 180
    job_retries: int = 1
    queue_ahead: int = 3                 # jobs kept queued in ComfyUI so the GPU never waits for the next one


class GPUConfig(BaseModel):
    free_comfyui_before_llm: bool = True
    unload_llm_before_comfyui: bool = True


class EmbedConfig(BaseModel):
    """Vector memory: embeddings from Ollama, stored inside the MongoDB documents."""
    enabled: bool = True
    model: str = "nomic-embed-text"
    on_cpu: bool = True                  # num_gpu 0: the GPU stays free for ComfyUI
    timeout: float = 60


class EpisodeConfig(BaseModel):
    """Episode scripts and the story steps."""
    default_minutes: float = 3.0         # 2-5 minutes per episode
    seconds_per_scene: float = 25.0      # scenes = minutes * 60 / this
    min_scenes: int = 3
    max_scenes: int = 12
    max_dialogue_lines_per_scene: int = 8
    max_characters_per_story: int = 6
    default_episodes: int = 4
    context_items: int = 12              # how many ranked characters/places a prompt sees
    recap_episodes: int = 6              # earlier-episode recaps an episode script sees


class ApprovalsConfig(BaseModel):
    """Review gates inside an episode's render. A story in quick mode skips them all."""
    images: bool = True                  # keyframes, outfits and places before any video is made
    video: bool = True                   # the finished episode, before it is published


class ImageConfig(BaseModel):
    checkpoint: str = "sd_xl_base_1.0.safetensors"
    style_suffix: str = "consistent art style, high detail, coherent lighting"
    negative: str = (
        "text, watermark, logo, signature, blurry, deformed, extra fingers, extra limbs, bad anatomy, "
        "cropped, lowres, photo collage, split screen, multiple views"
    )
    steps: int = 25
    cfg: float = 6.0
    sampler: str = "dpmpp_2m"
    scheduler: str = "karras"
    portrait_width: int = 832
    portrait_height: int = 1216
    wide_width: int = 1280               # matches the video size, so keyframes are not cropped
    wide_height: int = 704
    ipadapter_preset: str = "PLUS (high strength)"
    style_weight: float = 0.6            # how strongly the world's style image steers every picture
    character_weight: float = 0.7        # how strongly a character's front image steers their look
    # A character's design pictures (face, full body, outfits): one person on a plain background.
    design_style_weight: float = 0.35    # the world's style image is a landscape: lower keeps its scenery/colours out
    outfit_character_weight: float = 0.35  # the front view (everyday clothes) steers new outfits this much; FaceID keeps the face
    design_negative: str = "scenery, landscape, detailed background, sky, trees, buildings, multiple people, crowd"
    full_body_negative: str = (
        "close-up, upper body, cowboy shot, portrait, cropped legs, cut off feet, cut off head, out of frame"
    )
    use_ipadapter: bool = True           # false: text prompts only (no ComfyUI_IPAdapter_plus needed)
    # IP-Adapter FaceID: matches the face itself (insightface embedding of the approved face portrait),
    # not just the overall look. Needs insightface plus the FaceID model and LoRA in ComfyUI.
    use_faceid: bool = True
    faceid_preset: str = "FACEID PLUS V2"
    faceid_weight: float = 0.85          # raise if faces still drift; lower if expressions look frozen
    faceid_v2_weight: float = 1.0        # PLUS V2 only: how closely the face structure is copied
    faceid_lora_strength: float = 0.6
    faceid_provider: str = "CPU"         # insightface runs here; CPU keeps the 8 GB GPU free
    # worlds in realistic mode: added to every image prompt / negative prompt
    realistic_style: str = (
        "photorealistic cinematic film still, live-action, natural light, realistic skin texture, "
        "35mm lens, shallow depth of field"
    )
    realistic_negative: str = "cartoon, anime, illustration, painting, drawing, 3d render, cgi, plastic skin, doll"


class VideoConfig(BaseModel):
    enabled: bool = True
    workflow: str = "image_to_video_wan22_5b"
    unet: str = "wan2.2_ti2v_5B_fp16.safetensors"
    text_encoder: str = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
    vae: str = "wan2.2_vae.safetensors"
    width: int = 1280                    # Wan 2.2 5B is trained at 1280x704; lower sizes distort
    height: int = 704
    frames: int = 49                     # 4n+1; 49 frames at 24 fps is about 2 seconds
    fps: int = 24
    steps: int = 20
    cfg: float = 5.0
    shift: float = 8.0
    sampler: str = "uni_pc"
    scheduler: str = "simple"
    tile_size: int = 256                 # tiled VAE decode keeps 1280x704 inside 8 GB
    temporal_size: int = 32
    negative: str = (
        "morphing, warping, flicker, jitter, changing face, identity change, distorted face, extra limbs, "
        "blurry, low quality, text, watermark, sudden cuts, fast motion"
    )
    motion_suffix: str = "subtle natural motion, stable camera, consistent character, same face throughout"
    max_stretch: float = 2.0
    max_clips: int = 0                   # 0 = no limit
    key_shot_ratio: float = 0.25         # share of shots animated; the rest are stills with pan/zoom
    # Wan 2.2 TI2V 5B Turbo (4 steps). Same workflow, different model file. Used when fast is true.
    fast: bool = False
    fast_unet: str = "Wan2_2-TI2V-5B-Turbo_fp16.safetensors"
    fast_steps: int = 4
    fast_cfg: float = 1.0

    @property
    def run_unet(self) -> str:
        return self.fast_unet if self.fast else self.unet

    @property
    def run_steps(self) -> int:
        return self.fast_steps if self.fast else self.steps

    @property
    def run_cfg(self) -> float:
        return self.fast_cfg if self.fast else self.cfg


class AudioConfig(BaseModel):
    tts_enabled: bool = True
    voice_design_workflow: str = "voice_design"
    voice_clone_workflow: str = "voice_clone"
    tts_model_size: str = "1.7B"
    language: str = "English"
    voice_sample_text: str = (
        "The rain had not stopped for three days, but I kept walking, because somebody had to."
    )
    narrator_voice: str = "A calm, warm, mature storyteller voice with clear diction and a slow pace"
    music_enabled: bool = True
    music_workflow: str = "music_ace_step"
    music_checkpoint: str = "ace_step_1.5_turbo_aio.safetensors"
    music_volume: float = 0.22           # under dialogue
    dialogue_volume: float = 1.0
    gap_between_lines: float = 0.35


class ShotConfig(BaseModel):
    max_shots_per_scene: int = 6
    min_seconds: float = 2.0
    max_seconds: float = 8.0
    words_per_second: float = 2.6        # only used when TTS is off
    line_padding: float = 0.6


class ExportConfig(BaseModel):
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    width: int = 1280
    height: int = 720
    fps: int = 24
    crf: int = 20
    preset: str = "medium"
    subtitles: str = "burn"              # burn (always visible), soft (selectable track) or none
    speaker_names: bool = True           # "Mira: ..." in subtitles
    workers: int = 4                     # shot segments encoded in parallel


class WebConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000


class Settings(BaseModel):
    root: Path
    paths: PathsConfig = Field(default_factory=PathsConfig)
    mongo: MongoConfig = Field(default_factory=MongoConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    npu: NPUConfig = Field(default_factory=NPUConfig)
    comfyui: ComfyUIConfig = Field(default_factory=ComfyUIConfig)
    gpu: GPUConfig = Field(default_factory=GPUConfig)
    embed: EmbedConfig = Field(default_factory=EmbedConfig)
    episode: EpisodeConfig = Field(default_factory=EpisodeConfig)
    approvals: ApprovalsConfig = Field(default_factory=ApprovalsConfig)
    image: ImageConfig = Field(default_factory=ImageConfig)
    video: VideoConfig = Field(default_factory=VideoConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    shots: ShotConfig = Field(default_factory=ShotConfig)
    export: ExportConfig = Field(default_factory=ExportConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    profile: str = ""
    publishable: bool = False
    models: dict[str, Any] = Field(default_factory=dict)

    def path(self, key: str) -> Path:
        return self.path_of(getattr(self.paths, key))

    def path_of(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else self.root / p

    @property
    def faceid_active(self) -> bool:
        """FaceID's models are non-commercial: never used when the output is meant to be published."""
        return self.image.use_ipadapter and self.image.use_faceid and not self.publishable

    def story_dir(self, story_id: str) -> Path:
        return self.path("stories") / story_id


ENV_OVERRIDES = {
    "OLLAMA_BASE_URL": ("llm", "base_url"),
    "OLLAMA_MODEL": ("llm", "model"),
    "OLLAMA_CONTEXT": ("llm", "num_ctx"),
    "EMBED_MODEL": ("embed", "model"),
    "MVGEN_NPU": ("npu", "enabled"),
    "LEMONADE_MODEL": ("npu", "model"),
    "COMFYUI_BASE_URL": ("comfyui", "base_url"),
    "MONGODB_URI": ("mongo", "uri"),
    "MONGODB_DATABASE": ("mongo", "database"),
}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping at the top level")
    return data


def find_root(start: Path | None = None) -> Path:
    env_root = os.environ.get("MVGEN_ROOT")
    if env_root:
        return Path(env_root).resolve()
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "config" / "settings.yaml").exists():
            return candidate
    return here


def load_settings(root: Path | None = None, profile: str | None = None) -> Settings:
    """profile (or MVGEN_PROFILE) applies a named section of `profiles:` in settings.yaml on top."""
    if root is None:
        load_dotenv(Path.cwd() / ".env", override=False)
        root = find_root()
    root = Path(root).resolve()
    load_dotenv(root / ".env", override=False)

    data = _read_yaml(root / "config" / "settings.yaml")
    profiles = data.pop("profiles", {}) or {}
    profile = profile or os.environ.get("MVGEN_PROFILE") or data.get("profile") or ""
    if profile:
        if profile not in profiles:
            raise ValueError(f"unknown profile '{profile}'; settings.yaml defines {sorted(profiles) or 'none'}")
        data = _merge(data, profiles[profile])
        data["profile"] = profile
    for env_key, (section, key) in ENV_OVERRIDES.items():
        value = os.environ.get(env_key)
        if value:
            data.setdefault(section, {})[key] = value
    if os.environ.get("LEMONADE_BASE_URL"):
        data.setdefault("npu", {})["server_urls"] = [os.environ["LEMONADE_BASE_URL"]]
    models = _read_yaml(root / "config" / "models.yaml")
    return Settings(root=root, models=models, **data)
