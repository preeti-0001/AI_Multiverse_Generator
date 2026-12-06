"""Settings: config/settings.yaml + config/kb_schema.yaml + config/models.yaml + .env.

Precedence: environment variables (including .env) > YAML > defaults below.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field


class PathsConfig(BaseModel):
    knowledge_base: str = "data/knowledge_base"
    database: str = "data/database/multiverse.db"
    exports: str = "data/exports"
    stories: str = "stories"
    prompts: str = "prompts"
    logs: str = "logs"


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


class ComfyUIConfig(BaseModel):
    base_url: str = "http://127.0.0.1:8188"
    workflows: str = "workflows"
    poll_seconds: float = 2.0
    image_timeout: float = 600        # seconds per image job
    video_timeout: float = 2400       # seconds per video clip job
    restart_wait: float = 180         # how long to wait for ComfyUI to come back after a crash
    job_retries: int = 1              # resubmits after a crash or failed job


class VideoConfig(BaseModel):
    enabled: bool = True
    workflow: str = "image_to_video_wan22_5b"
    unet: str = "wan2.2_ti2v_5B_fp16.safetensors"
    text_encoder: str = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
    vae: str = "wan2.2_vae.safetensors"
    width: int = 640
    height: int = 352
    frames: int = 49                  # 4n+1; 49 frames at 24 fps is about 2 seconds
    fps: int = 24
    steps: int = 20
    cfg: float = 5.0
    shift: float = 8.0
    sampler: str = "uni_pc"
    scheduler: str = "simple"
    negative: str = "blurry, distorted face, extra limbs, static, flicker, text, watermark, low quality"
    max_stretch: float = 2.0          # slow a clip down at most this much to fill its shot
    max_clips: int = 0                # 0 = no limit; otherwise only the first N shots get video


class ImageConfig(BaseModel):
    checkpoint: str = "sd_xl_base_1.0.safetensors"
    reference_workflow: str = "character_reference"
    keyframe_workflow: str = "keyframe_ipadapter"   # or "keyframe" (no IP-Adapter)
    style: str = "cinematic animated film still, consistent character design, soft volumetric light"
    negative: str = "text, watermark, logo, blurry, deformed, extra fingers, bad anatomy, cropped, lowres"
    steps: int = 25
    cfg: float = 6.0
    sampler: str = "dpmpp_2m"
    scheduler: str = "karras"
    reference_width: int = 832
    reference_height: int = 1216
    keyframe_width: int = 1344
    keyframe_height: int = 768
    ipadapter_preset: str = "PLUS (high strength)"
    ipadapter_weight: float = 0.65


class ShotConfig(BaseModel):
    max_shots_per_scene: int = 10
    min_seconds: float = 2.0
    max_seconds: float = 8.0
    words_per_second: float = 2.6     # used to estimate line length until TTS exists
    line_padding: float = 0.6


class ExportConfig(BaseModel):
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    width: int = 1280
    height: int = 720
    fps: int = 24
    crf: int = 20
    preset: str = "medium"
    subtitles: str = "soft"           # soft (selectable track), burn (drawn into the picture) or none


class GPUConfig(BaseModel):
    free_comfyui_before_llm: bool = True
    unload_llm_before_comfyui: bool = True


class StoryConfig(BaseModel):
    max_scenes: int = 3
    min_scenes: int = 2
    max_characters: int = 2
    max_dialogue_lines_per_scene: int = 6
    target_seconds: int = 90
    recent_window: int = 5
    repeat_penalty: float = 0.25
    max_context_characters: int = 12
    max_context_events: int = 30


class ApprovalsConfig(BaseModel):
    screenplay: bool = True
    designs: bool = True
    episode: bool = True


class TableSchema(BaseModel):
    file: str | list[str]
    id_column: str
    name_column: str | None = None
    references: dict[str, str] = Field(default_factory=dict)
    # Optional, table-specific columns
    weight_column: str | None = None
    allowed_genres_column: str | None = None
    world_column: str | None = None
    original_column: str | None = None
    status_column: str | None = None
    kind_column: str | None = None
    rule_type_column: str | None = None
    subject_column: str | None = None
    value_column: str | None = None
    text_column: str | None = None

    @property
    def file_names(self) -> list[str]:
        return [self.file] if isinstance(self.file, str) else list(self.file)


REQUIRED_TABLES = (
    "worlds",
    "characters",
    "genres_formats",
    "themes",
    "continuity_rules",
    "start_here",
    "story_planner",
)


class KBSchema(BaseModel):
    tables: dict[str, TableSchema]

    def table(self, name: str) -> TableSchema:
        return self.tables[name]


class Settings(BaseModel):
    root: Path
    paths: PathsConfig = Field(default_factory=PathsConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    comfyui: ComfyUIConfig = Field(default_factory=ComfyUIConfig)
    gpu: GPUConfig = Field(default_factory=GPUConfig)
    story: StoryConfig = Field(default_factory=StoryConfig)
    approvals: ApprovalsConfig = Field(default_factory=ApprovalsConfig)
    image: ImageConfig = Field(default_factory=ImageConfig)
    video: VideoConfig = Field(default_factory=VideoConfig)
    shots: ShotConfig = Field(default_factory=ShotConfig)
    export: ExportConfig = Field(default_factory=ExportConfig)
    publishable: bool = False
    kb_schema: KBSchema
    models: dict[str, Any] = Field(default_factory=dict)

    def path(self, key: str) -> Path:
        return self.path_of(getattr(self.paths, key))

    def path_of(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else self.root / p

    @property
    def db_path(self) -> Path:
        return self.path("database")

    def story_dir(self, story_id: str) -> Path:
        return self.path("stories") / story_id


# Environment variable -> (section, key)
ENV_OVERRIDES = {
    "OLLAMA_BASE_URL": ("llm", "base_url"),
    "OLLAMA_MODEL": ("llm", "model"),
    "OLLAMA_CONTEXT": ("llm", "num_ctx"),
    "COMFYUI_BASE_URL": ("comfyui", "base_url"),
}


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping at the top level")
    return data


def find_root(start: Path | None = None) -> Path:
    """MVGEN_ROOT if set, else the nearest parent of `start` that has config/settings.yaml."""
    env_root = os.environ.get("MVGEN_ROOT")
    if env_root:
        return Path(env_root).resolve()
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "config" / "settings.yaml").exists():
            return candidate
    return here


def load_settings(root: Path | None = None) -> Settings:
    if root is None:
        # .env may itself set MVGEN_ROOT, so load it from the cwd first.
        load_dotenv(Path.cwd() / ".env", override=False)
        root = find_root()
    root = Path(root).resolve()
    load_dotenv(root / ".env", override=False)

    data = _read_yaml(root / "config" / "settings.yaml")
    for env_key, (section, key) in ENV_OVERRIDES.items():
        value = os.environ.get(env_key)
        if value:
            data.setdefault(section, {})[key] = value

    schema = _read_yaml(root / "config" / "kb_schema.yaml")
    if "tables" not in schema:
        raise ValueError(f"{root / 'config' / 'kb_schema.yaml'} is missing a 'tables' section")
    missing = [t for t in REQUIRED_TABLES if t not in schema["tables"]]
    if missing:
        raise ValueError(f"kb_schema.yaml is missing tables: {', '.join(missing)}")

    models = _read_yaml(root / "config" / "models.yaml")
    return Settings(root=root, kb_schema=KBSchema(**schema), models=models, **data)
