"""Static Host Node configuration loaded from TOML with PURRCY_* env overrides."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

DEFAULT_CONFIG_TOML = """\
# Purrcy Host Node configuration
# Static host and boot settings live here. Secrets are stored in SecretStore,
# never in this file. Environment variables prefixed with PURRCY_ override
# values below (e.g. PURRCY_SERVER_PORT=8787).

[server]
host = "127.0.0.1"
port = 8787

[tunnel]
# Options: "none", "cloudflared_named", "cloudflared_quick", "tailscale_funnel"
provider = "none"
# Optional public URL for cloudflared_named (e.g. "https://purrcy.example.com")
# public_url = ""
# Target startup readiness timeout in seconds
readiness_timeout_seconds = 10.0

[security]
# Explicit browser origins allowed for CORS and WebSocket upgrades
allowed_origins = [
    "https://app.purrcy.ai",
    "https://appassets.androidplatform.net",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
# Options: "keyring", "vault"
secret_store = "keyring"

[llm]
# Initial defaults seeded into runtime settings on first boot
default_chat_model = ""
fallback_models = []

[memory]
embedding_model = "BAAI/bge-small-en-v1.5"
# Optional override: "fastembed" (local CPU) or "litellm" (provider aembedding API)
# embedding_provider = "fastembed"
trace_retention_days = 90

[tools]
default_working_dir = ""
shell_allowlist_prefixes = []

[background_tasks]
max_concurrent = 4
agent_max_iterations = 25
shell_default_timeout_seconds = 1800
shell_max_timeout_seconds = 7200

[browser]
enabled = true
# Options: "chromium", "chrome", "msedge"
channel = "chromium"
idle_timeout_minutes = 15
# Empty uses <data_dir>/browser-downloads
downloads_dir = ""
allowed_origins = []
blocked_origins = []
trace_screenshot_retention_days = 7
trace_screenshot_max_mb = 250

[web]
enabled = true
# Options: "auto", "ddgs", "searxng" (auto uses SearXNG when searxng_url is set)
search_provider = "auto"
searxng_url = ""
# Never silently downgrade a configured SearXNG to ddgs unless enabled here
search_fallback_to_ddgs = false
# Allow the isolated headless renderer as the last-resort fetch tier
tier3_enabled = true

[skills]
enabled = true

[mcp]
enabled = true

[push]
enabled = true
# VAPID JWT "sub" claim: a contact URL or mailto the push services can reach.
# Defaults to a non-PII project URL; override with your own contact if desired.
subject = "https://app.purrcy.ai"

[logging]
level = "INFO"
to_file = true
"""


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8787


class TunnelConfig(BaseModel):
    provider: Literal["none", "cloudflared_named", "cloudflared_quick", "tailscale_funnel"] = "none"
    public_url: str = ""
    readiness_timeout_seconds: float = Field(default=10.0, gt=0.0, le=120.0)


class SecurityConfig(BaseModel):
    allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "https://app.purrcy.ai",
            "https://appassets.androidplatform.net",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]
    )
    secret_store: Literal["keyring", "vault"] = "keyring"


class LLMConfig(BaseModel):
    default_chat_model: str = ""
    fallback_models: list[str] = Field(default_factory=list)


class MemoryConfig(BaseModel):
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_provider: Literal["fastembed", "litellm"] | None = None
    trace_retention_days: int = 90


class ToolsConfig(BaseModel):
    default_working_dir: str = ""
    shell_allowlist_prefixes: list[str] = Field(default_factory=list)
    max_tool_iterations: int = Field(default=30, ge=1, le=200)


class BackgroundTasksConfig(BaseModel):
    max_concurrent: int = Field(default=4, ge=1, le=32)
    agent_max_iterations: int = Field(default=40, ge=1, le=200)
    shell_default_timeout_seconds: float = Field(default=1800.0, gt=0.0, le=86400.0)
    shell_max_timeout_seconds: float = Field(default=7200.0, gt=0.0, le=86400.0)


class BrowserConfig(BaseModel):
    enabled: bool = True
    channel: Literal["chromium", "chrome", "msedge"] = "chromium"
    idle_timeout_minutes: int = Field(default=15, ge=1, le=240)
    downloads_dir: str = ""
    allowed_origins: list[str] = Field(default_factory=list)
    blocked_origins: list[str] = Field(default_factory=list)
    trace_screenshot_retention_days: int = Field(default=7, ge=1, le=365)
    trace_screenshot_max_mb: int = Field(default=250, ge=10, le=10240)


class WebConfig(BaseModel):
    enabled: bool = True
    search_provider: Literal["auto", "ddgs", "searxng"] = "auto"
    searxng_url: str = ""
    search_fallback_to_ddgs: bool = False
    tier3_enabled: bool = True


class SkillsConfig(BaseModel):
    enabled: bool = True


class McpConfig(BaseModel):
    enabled: bool = True


class PushConfig(BaseModel):
    enabled: bool = True
    subject: str = "https://app.purrcy.ai"


class LoggingConfig(BaseModel):
    level: str = "INFO"
    to_file: bool = True


class HostConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    tunnel: TunnelConfig = Field(default_factory=TunnelConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    background_tasks: BackgroundTasksConfig = Field(default_factory=BackgroundTasksConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    push: PushConfig = Field(default_factory=PushConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)


_ENV_MAP: dict[str, tuple[str, str, type[Any]]] = {
    "PURRCY_SERVER_HOST": ("server", "host", str),
    "PURRCY_SERVER_PORT": ("server", "port", int),
    "PURRCY_TUNNEL_PROVIDER": ("tunnel", "provider", str),
    "PURRCY_TUNNEL_PUBLIC_URL": ("tunnel", "public_url", str),
    "PURRCY_TUNNEL_READINESS_TIMEOUT_SECONDS": ("tunnel", "readiness_timeout_seconds", float),
    "PURRCY_SECURITY_ALLOWED_ORIGINS": ("security", "allowed_origins", list),
    "PURRCY_SECURITY_SECRET_STORE": ("security", "secret_store", str),
    "PURRCY_LLM_DEFAULT_CHAT_MODEL": ("llm", "default_chat_model", str),
    "PURRCY_LLM_FALLBACK_MODELS": ("llm", "fallback_models", list),
    "PURRCY_MEMORY_EMBEDDING_MODEL": ("memory", "embedding_model", str),
    "PURRCY_MEMORY_EMBEDDING_PROVIDER": ("memory", "embedding_provider", str),
    "PURRCY_MEMORY_TRACE_RETENTION_DAYS": ("memory", "trace_retention_days", int),
    "PURRCY_TOOLS_DEFAULT_WORKING_DIR": ("tools", "default_working_dir", str),
    "PURRCY_TOOLS_SHELL_ALLOWLIST_PREFIXES": ("tools", "shell_allowlist_prefixes", list),
    "PURRCY_BACKGROUND_TASKS_MAX_CONCURRENT": ("background_tasks", "max_concurrent", int),
    "PURRCY_BACKGROUND_TASKS_AGENT_MAX_ITERATIONS": (
        "background_tasks",
        "agent_max_iterations",
        int,
    ),
    "PURRCY_BACKGROUND_TASKS_SHELL_DEFAULT_TIMEOUT_SECONDS": (
        "background_tasks",
        "shell_default_timeout_seconds",
        float,
    ),
    "PURRCY_BACKGROUND_TASKS_SHELL_MAX_TIMEOUT_SECONDS": (
        "background_tasks",
        "shell_max_timeout_seconds",
        float,
    ),
    "PURRCY_BROWSER_ENABLED": ("browser", "enabled", bool),
    "PURRCY_BROWSER_CHANNEL": ("browser", "channel", str),
    "PURRCY_BROWSER_IDLE_TIMEOUT_MINUTES": ("browser", "idle_timeout_minutes", int),
    "PURRCY_BROWSER_DOWNLOADS_DIR": ("browser", "downloads_dir", str),
    "PURRCY_BROWSER_ALLOWED_ORIGINS": ("browser", "allowed_origins", list),
    "PURRCY_BROWSER_BLOCKED_ORIGINS": ("browser", "blocked_origins", list),
    "PURRCY_BROWSER_TRACE_SCREENSHOT_RETENTION_DAYS": (
        "browser",
        "trace_screenshot_retention_days",
        int,
    ),
    "PURRCY_BROWSER_TRACE_SCREENSHOT_MAX_MB": ("browser", "trace_screenshot_max_mb", int),
    "PURRCY_WEB_ENABLED": ("web", "enabled", bool),
    "PURRCY_WEB_SEARCH_PROVIDER": ("web", "search_provider", str),
    "PURRCY_WEB_SEARXNG_URL": ("web", "searxng_url", str),
    "PURRCY_WEB_SEARCH_FALLBACK_TO_DDGS": ("web", "search_fallback_to_ddgs", bool),
    "PURRCY_WEB_TIER3_ENABLED": ("web", "tier3_enabled", bool),
    "PURRCY_SKILLS_ENABLED": ("skills", "enabled", bool),
    "PURRCY_MCP_ENABLED": ("mcp", "enabled", bool),
    "PURRCY_PUSH_ENABLED": ("push", "enabled", bool),
    "PURRCY_PUSH_SUBJECT": ("push", "subject", str),
    "PURRCY_LOGGING_LEVEL": ("logging", "level", str),
    "PURRCY_LOGGING_TO_FILE": ("logging", "to_file", bool),
}


def _coerce_env_value(raw: str, target_type: type[Any]) -> Any:
    if target_type is bool:
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    if target_type is int:
        return int(raw.strip())
    if target_type is float:
        return float(raw.strip())
    if target_type is list:
        return [item.strip() for item in raw.split(",") if item.strip()]
    return raw


def load_config_readonly(
    config_file: Path,
    env: Mapping[str, str] | None = None,
) -> HostConfig:
    """Load config from TOML (if present) and PURRCY_* env overrides without creating files."""
    raw_data: dict[str, Any] = (
        tomllib.loads(config_file.read_text(encoding="utf-8")) if config_file.exists() else {}
    )
    environ = os.environ if env is None else env

    for env_key, (section, field_name, target_type) in _ENV_MAP.items():
        if env_key in environ and environ[env_key] != "":
            section_dict = raw_data.setdefault(section, {})
            if isinstance(section_dict, dict):
                section_dict[field_name] = _coerce_env_value(environ[env_key], target_type)

    return HostConfig.model_validate(raw_data)


def load_or_create_config(
    config_file: Path,
    env: Mapping[str, str] | None = None,
) -> HostConfig:
    """Create a commented default config.toml if missing, then load with PURRCY_* overrides."""
    if not config_file.exists():
        config_file.parent.mkdir(parents=True, exist_ok=True)
        config_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")

    return load_config_readonly(config_file, env=env)
