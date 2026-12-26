"""Settings from config.yaml, overridden by environment variables (and a .env file)."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel


class OllamaConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    model: str = "qwen3:4b"
    num_ctx: int = 8192
    num_predict: int = 4096
    temperature: float = 0.7
    keep_alive: str = "30m"
    send_think_flag: bool = True
    timeout: int = 600


class ClaudeConfig(BaseModel):
    model: str = "claude-opus-5-5"
    effort: str = "low"
    max_tokens: int = 16000


class AppConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8100
    data: str = "data"
    aspect: str = "16:9"
    max_upload_mb: int = 200


class Settings(BaseModel):
    root: Path
    provider: str = "ollama"
    ollama: OllamaConfig = OllamaConfig()
    claude: ClaudeConfig = ClaudeConfig()
    app: AppConfig = AppConfig()

    @property
    def data_dir(self) -> Path:
        p = Path(self.app.data)
        return p if p.is_absolute() else self.root / p

    @property
    def prompts_dir(self) -> Path:
        return self.root / "prompts"


def default_root() -> Path:
    """prompt_studio/ (the folder holding config.yaml); PSTUDIO_ROOT overrides."""
    env = os.environ.get("PSTUDIO_ROOT")
    return Path(env) if env else Path(__file__).resolve().parents[2]


def load_settings(root: Path | None = None) -> Settings:
    root = root or default_root()
    load_dotenv(root / ".env", override=False)
    raw: dict = {}
    cfg = root / "config.yaml"
    if cfg.exists():
        raw = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
    s = Settings(
        root=root,
        provider=(raw.get("llm") or {}).get("provider", "ollama"),
        ollama=OllamaConfig(**(raw.get("ollama") or {})),
        claude=ClaudeConfig(**(raw.get("claude") or {})),
        app=AppConfig(**(raw.get("app") or {})),
    )
    env = os.environ.get
    if env("PSTUDIO_LLM"):
        s.provider = env("PSTUDIO_LLM", "").strip().lower()
    if env("PSTUDIO_OLLAMA_URL"):
        s.ollama.base_url = env("PSTUDIO_OLLAMA_URL", "")
    if env("PSTUDIO_OLLAMA_MODEL"):
        s.ollama.model = env("PSTUDIO_OLLAMA_MODEL", "")
    if env("PSTUDIO_CLAUDE_MODEL"):
        s.claude.model = env("PSTUDIO_CLAUDE_MODEL", "")
    if env("PSTUDIO_DATA"):
        s.app.data = env("PSTUDIO_DATA", "")
    if env("PSTUDIO_PORT"):
        s.app.port = int(env("PSTUDIO_PORT", "8100"))
    if s.provider not in ("ollama", "claude"):
        raise ValueError(f"llm provider must be 'ollama' or 'claude', not {s.provider!r}")
    return s
