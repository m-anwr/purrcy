"""Multi-provider API key storage, live model discovery, and SQLite model routing settings."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast, runtime_checkable
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException, status

from purrcy.config import HostConfig
from purrcy.contracts import (
    ModelOption,
    ModelRoleRouting,
    ModelSettingsResponse,
    ModelSettingsUpdateRequest,
    ProviderId,
    ProviderInfo,
    ProviderKeyUpdateRequest,
    ProviderListResponse,
    ProviderModelsResponse,
    ProviderVerifyRequest,
    ProviderVerifyResponse,
    SettingsUpdatedEvent,
)
from purrcy.db import Database
from purrcy.llm import MODEL_ROLES, RouterConfig
from purrcy.secrets import SecretStoreError

logger = logging.getLogger(__name__)

_MODEL_ROUTING_SETTINGS_KEY = "model_routing"
_PROVIDER_CONFIG_SETTINGS_KEY = "provider_config"
_MODEL_CACHE_TTL_SECONDS = 300.0
_MAX_REGISTRY_MODELS = 150


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    id: ProviderId
    name: str
    requires_api_key: bool
    default_base_url: str | None = None


SUPPORTED_PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec(id="openai", name="OpenAI", requires_api_key=True),
    ProviderSpec(id="anthropic", name="Anthropic", requires_api_key=True),
    ProviderSpec(id="gemini", name="Google Gemini", requires_api_key=True),
    ProviderSpec(id="openrouter", name="OpenRouter", requires_api_key=True),
    ProviderSpec(
        id="ollama",
        name="Ollama (Local)",
        requires_api_key=False,
        default_base_url="http://127.0.0.1:11434",
    ),
)

_PROVIDER_MAP: dict[str, ProviderSpec] = {spec.id: spec for spec in SUPPORTED_PROVIDERS}


def validate_provider_id(raw_id: str) -> ProviderSpec:
    """Validate provider_id against the strict allowlist (prevents arbitrary SecretStore access)."""
    spec = _PROVIDER_MAP.get(raw_id)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown LLM provider: {raw_id}",
        )
    return spec


def provider_secret_key(provider_id: ProviderId) -> str:
    """Namespaced SecretStore key for an LLM provider's API key."""
    return f"provider:{provider_id}:api_key"


def mask_api_key(raw_key: str) -> str:
    """Return a display-safe masked suffix for a stored API key."""
    cleaned = raw_key.strip()
    if len(cleaned) >= 4:
        return f"••••{cleaned[-4:]}"
    return "••••"


def _normalize_base_url(raw_url: str | None) -> str | None:
    if raw_url is None:
        return None
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provider base_url must be a valid http:// or https:// URL.",
        )
    return cleaned


def _normalize_model_id(provider_id: ProviderId, raw_id: str) -> str:
    cleaned = raw_id.strip()
    if provider_id == "gemini" and cleaned.startswith("models/"):
        cleaned = cleaned.removeprefix("models/")
    prefix = f"{provider_id}/"
    if cleaned.startswith(prefix):
        return cleaned
    return f"{prefix}{cleaned}"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def list_registry_models(provider_id: ProviderId) -> list[ModelOption]:
    """Fall back to LiteLLM's built-in model registry for a provider."""
    import litellm

    raw_models = litellm.models_by_provider.get(provider_id, set())
    options: list[ModelOption] = []
    seen: set[str] = set()
    for raw_name in sorted(str(m) for m in raw_models):
        # Skip non-chat image-dimension keys like "1024-x-1024/gpt-image-1.5"
        if "-x-" in raw_name.split("/", 1)[0]:
            continue
        full_id = _normalize_model_id(provider_id, raw_name)
        if full_id in seen:
            continue
        seen.add(full_id)
        label = full_id.removeprefix(f"{provider_id}/")
        options.append(ModelOption(id=full_id, label=label))
        if len(options) >= _MAX_REGISTRY_MODELS:
            break
    return options


@runtime_checkable
class ProviderDiscoveryClient(Protocol):
    async def list_models(
        self,
        provider_id: ProviderId,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> list[ModelOption]: ...

    async def verify(
        self,
        provider_id: ProviderId,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> tuple[bool, str, int | None]: ...


class HttpProviderDiscoveryClient:
    """Queries native LLM provider model listing endpoints for discovery and key verification."""

    def __init__(self, timeout_seconds: float = 10.0) -> None:
        self._timeout = timeout_seconds

    async def list_models(
        self,
        provider_id: ProviderId,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> list[ModelOption]:
        if provider_id != "ollama" and not api_key:
            raise RuntimeError("No API key configured for live model discovery.")

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            if provider_id == "openai":
                resp = await client.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
                return self._parse_data_list(provider_id, data.get("data", []))

            if provider_id == "anthropic":
                resp = await client.get(
                    "https://api.anthropic.com/v1/models",
                    headers={
                        "x-api-key": str(api_key),
                        "anthropic-version": "2023-06-01",
                    },
                )
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
                return self._parse_data_list(provider_id, data.get("data", []))

            if provider_id == "gemini":
                resp = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": str(api_key)},
                )
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
                items = data.get("models", [])
                options: list[ModelOption] = []
                if isinstance(items, list):
                    for item in cast(list[Any], items):
                        if not isinstance(item, dict):
                            continue
                        typed_item = cast(dict[str, Any], item)
                        raw_name = str(typed_item.get("name", "")).strip()
                        if not raw_name:
                            continue
                        full_id = _normalize_model_id("gemini", raw_name)
                        label = str(
                            typed_item.get("displayName") or full_id.removeprefix("gemini/")
                        )
                        options.append(ModelOption(id=full_id, label=label))
                return sorted(options, key=lambda opt: opt.id)

            if provider_id == "openrouter":
                resp = await client.get(
                    "https://openrouter.ai/api/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
                return self._parse_data_list(provider_id, data.get("data", []))

            # Ollama local endpoint
            resolved_base = (base_url or "http://127.0.0.1:11434").rstrip("/")
            resp = await client.get(f"{resolved_base}/api/tags")
            resp.raise_for_status()
            data = cast(dict[str, Any], resp.json())
            items = data.get("models", [])
            options = []
            if isinstance(items, list):
                for item in cast(list[Any], items):
                    if not isinstance(item, dict):
                        continue
                    typed_item = cast(dict[str, Any], item)
                    name = str(typed_item.get("name", "")).strip()
                    if not name:
                        continue
                    full_id = _normalize_model_id("ollama", name)
                    options.append(ModelOption(id=full_id, label=name))
            return sorted(options, key=lambda opt: opt.id)

    def _parse_data_list(self, provider_id: ProviderId, items: Any) -> list[ModelOption]:
        options: list[ModelOption] = []
        if not isinstance(items, list):
            return options
        for item in cast(list[Any], items):
            if not isinstance(item, dict):
                continue
            typed_item = cast(dict[str, Any], item)
            raw_id = str(typed_item.get("id", "")).strip()
            if not raw_id:
                continue
            full_id = _normalize_model_id(provider_id, raw_id)
            label = str(typed_item.get("display_name") or typed_item.get("name") or raw_id)
            options.append(ModelOption(id=full_id, label=label))
        return sorted(options, key=lambda opt: opt.id)

    async def verify(
        self,
        provider_id: ProviderId,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> tuple[bool, str, int | None]:
        try:
            models = await self.list_models(provider_id, api_key=api_key, base_url=base_url)
            return True, f"Verified ({len(models)} models available).", len(models)
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code in {401, 403}:
                return False, "Authentication failed (invalid API key).", None
            return False, f"Provider returned HTTP {code}.", None
        except Exception as exc:
            return False, f"Unable to reach provider: {exc}", None


@dataclass(slots=True)
class _CacheEntry:
    models: list[ModelOption]
    expires_at: float


class _ConfigurableRouter(Protocol):
    def configure(self, router_config: RouterConfig) -> None: ...


class ProviderSettingsService:
    """Manages provider credentials, live model discovery, and SQLite model routing settings."""

    def __init__(
        self,
        *,
        db: Database,
        secret_store: Any,
        llm_router: Any,
        config: HostConfig,
        discovery: ProviderDiscoveryClient | None = None,
        on_settings_updated: Callable[[SettingsUpdatedEvent], Awaitable[None]] | None = None,
        cache_ttl_seconds: float = _MODEL_CACHE_TTL_SECONDS,
    ) -> None:
        self._db = db
        self._secret_store = secret_store
        self._llm_router = llm_router
        self._config = config
        self._discovery: ProviderDiscoveryClient = discovery or HttpProviderDiscoveryClient()
        self._on_settings_updated = on_settings_updated
        self._cache_ttl = cache_ttl_seconds
        self._model_cache: dict[tuple[str, str], _CacheEntry] = {}

    async def initialize(self) -> None:
        """Seed SQLite model routing from static TOML defaults on first boot and sync router."""
        existing = await self._read_setting(_MODEL_ROUTING_SETTINGS_KEY)
        if existing is None:
            seeded = {
                "roles": {
                    "chat": self._config.llm.default_chat_model.strip(),
                    "utility": None,
                    "summarization": None,
                    "memory_extraction": None,
                },
                "fallback_models": [
                    m.strip() for m in self._config.llm.fallback_models if m.strip()
                ],
            }
            await self._write_setting(_MODEL_ROUTING_SETTINGS_KEY, seeded)

        try:
            await self.sync_router()
        except SecretStoreError as exc:
            logger.warning("Skipping initial router key sync (%s): %s", exc.code, exc.message)

    async def _read_setting(self, key: str) -> tuple[dict[str, Any], str] | None:
        cursor = await self._db.connection.execute(
            "SELECT value_json, updated_at FROM settings WHERE key = ?",
            (key,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        parsed = json.loads(str(row["value_json"]))
        if not isinstance(parsed, dict):
            return None
        return cast(dict[str, Any], parsed), str(row["updated_at"])

    async def _write_setting(self, key: str, value: dict[str, Any]) -> str:
        now = _utc_now_iso()
        await self._db.connection.execute(
            """
            INSERT INTO settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, sort_keys=True), now),
        )
        await self._db.connection.commit()
        return now

    async def _read_provider_configs(self) -> dict[str, dict[str, Any]]:
        stored = await self._read_setting(_PROVIDER_CONFIG_SETTINGS_KEY)
        if stored is None:
            return {}
        raw_map, _ = stored
        result: dict[str, dict[str, Any]] = {}
        for k, v in raw_map.items():
            if isinstance(v, dict):
                result[str(k)] = cast(dict[str, Any], v)
        return result

    async def _write_provider_configs(self, configs: dict[str, dict[str, Any]]) -> None:
        await self._write_setting(_PROVIDER_CONFIG_SETTINGS_KEY, configs)

    def _get_stored_key(self, provider_id: ProviderId) -> str | None:
        raw_key: str | None = self._secret_store.get(provider_secret_key(provider_id))
        if raw_key and raw_key.strip():
            return raw_key.strip()
        return None

    def _resolve_base_url(
        self,
        spec: ProviderSpec,
        provider_configs: dict[str, dict[str, Any]],
        override: str | None = None,
    ) -> str | None:
        if override is not None:
            return override
        meta = provider_configs.get(spec.id, {})
        stored_url = meta.get("base_url")
        return (
            str(stored_url) if isinstance(stored_url, str) and stored_url else spec.default_base_url
        )

    def _build_provider_info(
        self,
        spec: ProviderSpec,
        provider_configs: dict[str, dict[str, Any]],
    ) -> ProviderInfo:
        raw_key = self._get_stored_key(spec.id)
        has_key = raw_key is not None
        meta = provider_configs.get(spec.id, {})
        base_url = self._resolve_base_url(spec, provider_configs)
        configured = has_key if spec.requires_api_key else bool(meta.get("configured")) or has_key

        return ProviderInfo(
            id=spec.id,
            name=spec.name,
            requires_api_key=spec.requires_api_key,
            configured=configured,
            masked_suffix=mask_api_key(raw_key) if raw_key is not None else None,
            base_url=base_url,
        )

    async def list_providers(self) -> ProviderListResponse:
        provider_configs = await self._read_provider_configs()
        items = [self._build_provider_info(spec, provider_configs) for spec in SUPPORTED_PROVIDERS]
        return ProviderListResponse(
            providers=items,
            has_configured_provider=any(item.configured for item in items),
        )

    async def set_provider_key(
        self,
        raw_provider_id: str,
        req: ProviderKeyUpdateRequest,
    ) -> ProviderInfo:
        spec = validate_provider_id(raw_provider_id)
        cleaned_key = req.api_key.strip() if req.api_key is not None else ""
        cleaned_base_url = _normalize_base_url(req.base_url)

        if spec.requires_api_key and not cleaned_key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{spec.name} requires a non-empty API key.",
            )

        if cleaned_key:
            self._secret_store.set(provider_secret_key(spec.id), cleaned_key)

        provider_configs = await self._read_provider_configs()
        entry = dict(provider_configs.get(spec.id, {}))
        if not spec.requires_api_key:
            entry["configured"] = True
            entry["base_url"] = cleaned_base_url or spec.default_base_url
        elif cleaned_base_url is not None:
            entry["base_url"] = cleaned_base_url
        if entry:
            provider_configs[spec.id] = entry
            await self._write_provider_configs(provider_configs)

        self._invalidate_cache(spec.id)
        await self.sync_router()
        await self._emit_updated("providers")
        return self._build_provider_info(spec, provider_configs)

    async def delete_provider_key(self, raw_provider_id: str) -> ProviderInfo:
        spec = validate_provider_id(raw_provider_id)
        self._secret_store.delete(provider_secret_key(spec.id))

        provider_configs = await self._read_provider_configs()
        if spec.id in provider_configs:
            del provider_configs[spec.id]
            await self._write_provider_configs(provider_configs)

        self._invalidate_cache(spec.id)
        await self.sync_router()
        await self._emit_updated("providers")
        return self._build_provider_info(spec, provider_configs)

    async def verify_provider(
        self,
        raw_provider_id: str,
        req: ProviderVerifyRequest,
    ) -> ProviderVerifyResponse:
        spec = validate_provider_id(raw_provider_id)
        provider_configs = await self._read_provider_configs()

        api_key = req.api_key.strip() if req.api_key and req.api_key.strip() else None
        if api_key is None:
            api_key = self._get_stored_key(spec.id)

        base_url = self._resolve_base_url(
            spec,
            provider_configs,
            override=_normalize_base_url(req.base_url),
        )

        if spec.requires_api_key and not api_key:
            return ProviderVerifyResponse(
                provider_id=spec.id,
                ok=False,
                message=f"No API key provided or stored for {spec.name}.",
                model_count=None,
            )

        ok, message, model_count = await self._discovery.verify(
            spec.id,
            api_key=api_key,
            base_url=base_url,
        )
        return ProviderVerifyResponse(
            provider_id=spec.id,
            ok=ok,
            message=message,
            model_count=model_count,
        )

    async def list_provider_models(
        self,
        raw_provider_id: str,
        *,
        refresh: bool = False,
    ) -> ProviderModelsResponse:
        spec = validate_provider_id(raw_provider_id)
        provider_configs = await self._read_provider_configs()
        base_url = self._resolve_base_url(spec, provider_configs)

        cache_key = (spec.id, base_url or "")
        now = time.monotonic()
        if not refresh:
            cached = self._model_cache.get(cache_key)
            if cached is not None and cached.expires_at > now:
                return ProviderModelsResponse(
                    provider_id=spec.id,
                    source="cache",
                    models=list(cached.models),
                    allows_custom=True,
                )

        api_key = self._get_stored_key(spec.id)

        warning: str | None = None
        if not spec.requires_api_key or api_key is not None:
            try:
                live_models = await self._discovery.list_models(
                    spec.id,
                    api_key=api_key,
                    base_url=base_url,
                )
                if live_models:
                    self._model_cache[cache_key] = _CacheEntry(
                        models=list(live_models),
                        expires_at=now + self._cache_ttl,
                    )
                    return ProviderModelsResponse(
                        provider_id=spec.id,
                        source="live",
                        models=live_models,
                        allows_custom=True,
                    )
            except Exception as exc:
                warning = f"Live discovery unavailable ({exc}); showing built-in registry."
        else:
            warning = "Save an API key to query live models; showing built-in registry."

        registry_models = list_registry_models(spec.id)
        return ProviderModelsResponse(
            provider_id=spec.id,
            source="registry",
            models=registry_models,
            allows_custom=True,
            warning=warning,
        )

    async def get_model_settings(self) -> ModelSettingsResponse:
        stored = await self._read_setting(_MODEL_ROUTING_SETTINGS_KEY)
        if stored is None:
            roles = ModelRoleRouting(chat=self._config.llm.default_chat_model.strip())
            fallbacks = [m.strip() for m in self._config.llm.fallback_models if m.strip()]
            updated_at: str | None = None
        else:
            data, updated_at = stored
            raw_roles = data.get("roles", {})
            roles_dict = cast(dict[str, Any], raw_roles) if isinstance(raw_roles, dict) else {}
            extra_roles: dict[str, Any] = {
                str(k): _clean_optional(v)
                for k, v in roles_dict.items()
                if str(k) not in MODEL_ROLES and _clean_optional(v) is not None
            }
            roles = ModelRoleRouting.model_validate(
                {
                    "chat": str(roles_dict.get("chat") or "").strip(),
                    "utility": _clean_optional(roles_dict.get("utility")),
                    "summarization": _clean_optional(roles_dict.get("summarization")),
                    "memory_extraction": _clean_optional(roles_dict.get("memory_extraction")),
                    **extra_roles,
                }
            )
            raw_fb = data.get("fallback_models", [])
            fallbacks = (
                [str(m).strip() for m in cast(list[Any], raw_fb) if str(m).strip()]
                if isinstance(raw_fb, list)
                else []
            )

        return ModelSettingsResponse(
            roles=roles,
            effective_roles=_compute_effective_roles(roles),
            fallback_models=fallbacks,
            updated_at=updated_at,
        )

    async def update_model_settings(
        self,
        req: ModelSettingsUpdateRequest,
    ) -> ModelSettingsResponse:
        chat_model = req.roles.chat.strip()
        if not chat_model:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="roles.chat is required and must be a non-empty model ID.",
            )

        raw_extra = req.roles.model_extra or {}
        cleaned_extra: dict[str, str] = {}
        for extra_k, extra_v in raw_extra.items():
            cleaned_v = _clean_optional(extra_v)
            if extra_k.strip() and cleaned_v is not None:
                cleaned_extra[extra_k.strip()] = cleaned_v

        cleaned_roles = ModelRoleRouting.model_validate(
            {
                "chat": chat_model,
                "utility": _clean_optional(req.roles.utility),
                "summarization": _clean_optional(req.roles.summarization),
                "memory_extraction": _clean_optional(req.roles.memory_extraction),
                **cleaned_extra,
            }
        )
        cleaned_fallbacks: list[str] = []
        seen_fb: set[str] = set()
        for item in req.fallback_models:
            cleaned = item.strip()
            if cleaned and cleaned not in seen_fb:
                seen_fb.add(cleaned)
                cleaned_fallbacks.append(cleaned)

        payload = {
            "roles": {
                "chat": cleaned_roles.chat,
                "utility": cleaned_roles.utility,
                "summarization": cleaned_roles.summarization,
                "memory_extraction": cleaned_roles.memory_extraction,
                **cleaned_extra,
            },
            "fallback_models": cleaned_fallbacks,
        }
        updated_at = await self._write_setting(_MODEL_ROUTING_SETTINGS_KEY, payload)

        await self.sync_router()
        await self._emit_updated("model")
        return ModelSettingsResponse(
            roles=cleaned_roles,
            effective_roles=_compute_effective_roles(cleaned_roles),
            fallback_models=cleaned_fallbacks,
            updated_at=updated_at,
        )

    async def sync_router(self) -> None:
        """Rebuild the in-process LLMRouter with current SQLite routing and SecretStore keys."""
        if not hasattr(self._llm_router, "configure"):
            return

        settings = await self.get_model_settings()
        provider_configs = await self._read_provider_configs()

        api_keys: dict[str, str] = {}
        base_urls: dict[str, str] = {}
        for spec in SUPPORTED_PROVIDERS:
            stored_key = self._get_stored_key(spec.id)
            if stored_key is not None:
                api_keys[spec.id] = stored_key
            resolved_url = self._resolve_base_url(spec, provider_configs)
            if resolved_url is not None:
                base_urls[spec.id] = resolved_url

        roles_map: dict[str, str] = {"chat": settings.roles.chat}
        for role in MODEL_ROLES:
            if role == "chat":
                continue
            override = getattr(settings.roles, role, None)
            if isinstance(override, str) and override.strip():
                roles_map[role] = override.strip()
        for extra_role, extra_val in (settings.roles.model_extra or {}).items():
            if isinstance(extra_val, str) and extra_val.strip():
                roles_map[extra_role] = extra_val.strip()

        configurable = cast(_ConfigurableRouter, self._llm_router)
        configurable.configure(
            RouterConfig(
                roles=roles_map,
                fallback_models=tuple(settings.fallback_models),
                api_keys=api_keys,
                base_urls=base_urls,
            )
        )

    def _invalidate_cache(self, provider_id: ProviderId) -> None:
        keys = [k for k in self._model_cache if k[0] == provider_id]
        for key in keys:
            self._model_cache.pop(key, None)

    async def _emit_updated(self, scope: Literal["providers", "model"]) -> None:
        if self._on_settings_updated is None:
            return
        event = SettingsUpdatedEvent(type="settings.updated", scope=scope)
        await self._on_settings_updated(event)


def _clean_optional(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _compute_effective_roles(roles: ModelRoleRouting) -> dict[str, str]:
    chat = roles.chat.strip()
    effective = {
        "chat": chat,
        "utility": roles.utility or chat,
        "summarization": roles.summarization or chat,
        "memory_extraction": roles.memory_extraction or chat,
    }
    for extra_role, extra_val in (roles.model_extra or {}).items():
        if isinstance(extra_val, str) and extra_val.strip():
            effective[extra_role] = extra_val.strip()
        else:
            effective[extra_role] = chat
    return effective
