"""Environment-driven configuration. Nothing secret is ever hardcoded."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

VERSION = "1.0.0"

DEFAULT_MODEL = "particle-ai/particle-1:free"
DEFAULT_FALLBACKS = ("nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free,"
                     "liquid/lfm-3-1.7b:free,"
                     "google/gemma-4-31b-it:free")


class ConfigError(RuntimeError):
    pass


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _id_list(raw: str) -> set[int]:
    out: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


def _normalise_db_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if "sslmode=" not in url and "localhost" not in url and "127.0.0.1" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return url


@dataclass
class Config:
    telegram_token: str = ""
    webhook_secret: str = ""
    public_url: str = ""
    mode: str = "webhook"
    telegram_api_base: str = "https://api.telegram.org"
    database_url: str = ""
    openrouter_key: str = ""
    openrouter_base: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = DEFAULT_MODEL
    fallback_models: list[str] = field(default_factory=list)
    temperature: float = 0.9
    max_tokens: int = 600
    llm_timeout: float = 40.0
    llm_retries: int = 2
    history_limit: int = 14
    memory_top_k: int = 10
    memory_enabled: bool = True
    allowed_ids: set[int] = field(default_factory=set)
    setup_code: str = ""
    log_level: str = "INFO"
    app_name: str = "Luna"
    port: int = 8080
    persona: dict = field(default_factory=dict)

    def missing(self) -> list[str]:
        gaps = []
        if not self.telegram_token:
            gaps.append("TELEGRAM_BOT_TOKEN")
        if not self.database_url:
            gaps.append("DATABASE_URL")
        if not self.openrouter_key:
            gaps.append("OPENROUTER_API_KEY")
        return gaps

    @property
    def usable(self) -> bool:
        return not self.missing()


def load_config(env: dict | None = None) -> Config:
    if env is not None:
        old = os.environ
        os.environ = {**os.environ, **env}  # type: ignore[assignment]
        try:
            return load_config()
        finally:
            os.environ = old  # type: ignore[assignment]

    cfg = Config()
    cfg.telegram_token = _env("TELEGRAM_BOT_TOKEN")
    cfg.webhook_secret = _env("TELEGRAM_WEBHOOK_SECRET")
    cfg.public_url = (_env("PUBLIC_URL") or _env("RENDER_EXTERNAL_URL")).rstrip("/")
    cfg.mode = (_env("MODE", "webhook") or "webhook").lower()
    cfg.telegram_api_base = (_env("TELEGRAM_API_BASE", "https://api.telegram.org") or
                             "https://api.telegram.org").rstrip("/")
    cfg.database_url = _normalise_db_url(_env("DATABASE_URL"))
    cfg.openrouter_key = _env("OPENROUTER_API_KEY")
    cfg.openrouter_base = (_env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1") or
                           "https://openrouter.ai/api/v1").rstrip("/")
    cfg.openrouter_model = _env("OPENROUTER_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL
    fallbacks = [m.strip() for m in _env("OPENROUTER_FALLBACK_MODELS", DEFAULT_FALLBACKS).split(",") if m.strip()]
    cfg.fallback_models = [m for m in fallbacks if m != cfg.openrouter_model]
    cfg.temperature = _env_float("LUNA_TEMPERATURE", 0.9)
    cfg.max_tokens = _env_int("LUNA_MAX_TOKENS", 600)
    cfg.llm_timeout = _env_float("LUNA_LLM_TIMEOUT", 40.0)
    cfg.llm_retries = _env_int("LUNA_LLM_RETRIES", 2)
    cfg.history_limit = _env_int("LUNA_HISTORY_LIMIT", 14)
    cfg.memory_top_k = _env_int("LUNA_MEMORY_TOP_K", 10)
    cfg.memory_enabled = (_env("LUNA_MEMORY", "on").lower() not in ("off", "0", "false", "no"))
    cfg.allowed_ids = _id_list(_env("ALLOWED_TELEGRAM_USER_IDS"))
    cfg.setup_code = _env("SETUP_CODE")
    cfg.log_level = (_env("LOG_LEVEL", "INFO") or "INFO").upper()
    cfg.app_name = _env("LUNA_NAME", "Luna") or "Luna"
    cfg.port = _env_int("PORT", 8080)
    cfg.persona = persona_overrides(_env("LUNA_PERSONA_JSON"))
    return cfg


def persona_overrides(raw: str) -> dict:
    """Personality knobs, kept as a plain dict so they can move to the DB later."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
