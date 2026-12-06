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
    publishable: bool = False
    kb_schema: KBSchema
    models: dict[str, Any] = Field(default_factory=dict)

    def path(self, key: str) -> Path:
        p = Path(getattr(self.paths, key))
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
