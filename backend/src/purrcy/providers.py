"""Multi-provider instance management, live model discovery, and SQLite model routing settings."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast, runtime_checkable
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from fastapi import HTTPException, status

from purrcy.config import HostConfig
from purrcy.contracts import (
    ModelOption,
    ModelRoleRouting,
    ModelSettingsResponse,
    ModelSettingsUpdateRequest,
    ProviderCreateRequest,
    ProviderInfo,
    ProviderKeyUpdateRequest,
    ProviderListResponse,
    ProviderModelsResponse,
    ProviderType,
    ProviderTypeInfo,
    ProviderVerifyRequest,
    ProviderVerifyResponse,
    SettingsUpdatedEvent,
)
from purrcy.db import Database
from purrcy.llm import MODEL_ROLES, RouterConfig
from purrcy.secrets import SecretStoreError

logger = logging.getLogger(__name__)

_MODEL_ROUTING_SETTINGS_KEY = "model_routing"
_PROVIDER_INSTANCES_SETTINGS_KEY = "provider_instances"
_VISION_CAPABILITIES_SETTINGS_KEY = "model_capabilities"
_MODEL_CACHE_TTL_SECONDS = 300.0
_MAX_REGISTRY_MODELS = 150


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    id: ProviderType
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

_PROVIDER_TYPE_MAP: dict[str, ProviderSpec] = {spec.id: spec for spec in SUPPORTED_PROVIDERS}


def validate_provider_type(raw_type: str) -> ProviderSpec:
    """Validate provider_type against the strict allowlist."""
    spec = _PROVIDER_TYPE_MAP.get(raw_type)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown LLM provider: {raw_type}",
        )
    return spec


def provider_secret_key(instance_id: str) -> str:
    """Namespaced SecretStore key for a validated provider instance's API key."""
    return f"provider:{instance_id}:api_key"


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


def _normalize_model_id(provider_type: ProviderType, raw_id: str) -> str:
    cleaned = raw_id.strip()
    if provider_type == "gemini" and cleaned.startswith("models/"):
        cleaned = cleaned.removeprefix("models/")
    prefix = f"{provider_type}/"
    if cleaned.startswith(prefix):
        return cleaned
    return f"{prefix}{cleaned}"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _reported_modality_support(item: Mapping[str, Any], target: str) -> bool | None:
    """Read provider-reported input modality support from a model listing entry."""
    architecture = cast(dict[str, Any] | None, item.get("architecture"))
    if not isinstance(architecture, dict):
        return None
    raw_modalities = cast(list[Any], architecture.get("input_modalities"))
    if not raw_modalities:
        return None
    return any(str(modality).strip().lower() == target for modality in raw_modalities)


def _reported_vision_support(item: Mapping[str, Any]) -> bool | None:
    """Read provider-reported image support from a model listing entry."""
    return _reported_modality_support(item, "image")


def _reported_pdf_support(item: Mapping[str, Any]) -> bool | None:
    """Read provider-reported native file/PDF support from a model listing entry."""
    return _reported_modality_support(item, "file")


def list_registry_models(
    provider_type: ProviderType,
    *,
    provider_id: str | None = None,
    provider_name: str | None = None,
) -> list[ModelOption]:
    """Fall back to LiteLLM's built-in model registry for a provider type."""
    import litellm

    raw_models = litellm.models_by_provider.get(provider_type, set())
    options: list[ModelOption] = []
    seen: set[str] = set()
    for raw_name in sorted(str(m) for m in raw_models):
        if "-x-" in raw_name.split("/", 1)[0]:
            continue
        full_id = _normalize_model_id(provider_type, raw_name)
        if full_id in seen:
            continue
        seen.add(full_id)
        label = full_id.removeprefix(f"{provider_type}/")
        options.append(
            ModelOption(
                id=full_id,
                label=label,
                provider_id=provider_id,
                provider_name=provider_name,
            )
        )
        if len(options) >= _MAX_REGISTRY_MODELS:
            break
    return options


@runtime_checkable
class ProviderDiscoveryClient(Protocol):
    async def list_models(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> list[ModelOption]: ...

    async def verify(
        self,
        provider_id: ProviderType,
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
        provider_id: ProviderType,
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

    def _parse_data_list(self, provider_id: ProviderType, items: Any) -> list[ModelOption]:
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
            options.append(
                ModelOption(
                    id=full_id,
                    label=label,
                    supports_vision=_reported_vision_support(typed_item),
                    supports_pdf=_reported_pdf_support(typed_item),
                )
            )
        return sorted(options, key=lambda opt: opt.id)

    async def verify(
        self,
        provider_id: ProviderType,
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


@dataclass(slots=True)
class _ProviderInstanceRecord:
    id: str
    provider_type: ProviderType
    name: str
    base_url: str | None = None


class _ConfigurableRouter(Protocol):
    def configure(self, router_config: RouterConfig) -> None: ...


class ProviderSettingsService:
    """Manages named provider instances, live model discovery, and SQLite model routing settings."""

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
        self._vision_capabilities: dict[str, bool] = {}
        self._pdf_capabilities: dict[str, bool] = {}
        self._openrouter_models_cache: tuple[float, list[ModelOption]] | None = None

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
                "role_providers": {},
                "fallback_models": [
                    m.strip() for m in self._config.llm.fallback_models if m.strip()
                ],
                "fallback_providers": [],
            }
            await self._write_setting(_MODEL_ROUTING_SETTINGS_KEY, seeded)

        self._vision_capabilities, self._pdf_capabilities = await self._read_model_capabilities()
        self._register_capability_prober()

        try:
            await self.sync_router()
        except SecretStoreError as exc:
            logger.warning("Skipping initial router key sync (%s): %s", exc.code, exc.message)

    def _register_capability_prober(self) -> None:
        """Let the router learn provider-reported capabilities for unknown models."""
        setter = getattr(self._llm_router, "set_vision_capability_prober", None)
        if callable(setter):
            setter(self._probe_vision_capabilities)

    async def _read_model_capabilities(self) -> tuple[dict[str, bool], dict[str, bool]]:
        stored = await self._read_setting(_VISION_CAPABILITIES_SETTINGS_KEY)
        if stored is None:
            return {}, {}
        data, _ = stored
        return (
            self._parse_bool_map(data.get("models")),
            self._parse_bool_map(data.get("pdf_models")),
        )

    @staticmethod
    def _parse_bool_map(raw: Any) -> dict[str, bool]:
        if not isinstance(raw, dict):
            return {}
        capabilities: dict[str, bool] = {}
        for model_id, value in cast(dict[Any, Any], raw).items():
            cleaned = str(model_id).strip()
            if cleaned and isinstance(value, bool):
                capabilities[cleaned] = value
        return capabilities

    async def _write_vision_capabilities(
        self,
        capabilities: Mapping[str, bool],
        pdf_capabilities: Mapping[str, bool] | None = None,
    ) -> bool:
        """Persist provider-reported vision/PDF capabilities; returns True when anything changed."""
        merged_vision = {**self._vision_capabilities, **capabilities}
        merged_pdf = (
            {**self._pdf_capabilities, **pdf_capabilities}
            if pdf_capabilities
            else dict(self._pdf_capabilities)
        )
        if merged_vision == self._vision_capabilities and merged_pdf == self._pdf_capabilities:
            return False
        self._vision_capabilities = merged_vision
        self._pdf_capabilities = merged_pdf
        await self._write_setting(
            _VISION_CAPABILITIES_SETTINGS_KEY,
            {
                "models": dict(sorted(merged_vision.items())),
                "pdf_models": dict(sorted(merged_pdf.items())),
            },
        )
        return True

    async def _probe_vision_capabilities(self, model_ids: Sequence[str]) -> dict[str, bool]:
        """Learn provider-reported vision capabilities for the given model IDs."""
        results: dict[str, bool] = {}
        by_provider: dict[str, list[str]] = {}
        for model_id in model_ids:
            cleaned = model_id.strip()
            if not cleaned or "/" not in cleaned:
                continue
            provider_type = cleaned.split("/", 1)[0].strip().lower()
            if provider_type not in _PROVIDER_TYPE_MAP:
                continue
            by_provider.setdefault(provider_type, []).append(cleaned)

        for provider_type, models in by_provider.items():
            if provider_type == "openrouter":
                options = await self._list_openrouter_models()
                for model_id in models:
                    for option in options:
                        if option.id == model_id and option.supports_vision is not None:
                            results[model_id] = option.supports_vision
            elif provider_type == "ollama":
                for model_id in models:
                    capability = await self._probe_ollama_vision(model_id)
                    if capability is not None:
                        results[model_id] = capability

        if results:
            await self._write_vision_capabilities(results)
        return results

    async def _list_openrouter_models(self) -> list[ModelOption]:
        """Fetch the OpenRouter model list (cached) with provider-reported capabilities."""
        now = time.monotonic()
        cached = self._openrouter_models_cache
        if cached is not None and cached[0] > now:
            return cached[1]

        instances = await self._read_instances()
        record = next((rec for rec in instances if rec.provider_type == "openrouter"), None)
        if record is None:
            return []
        spec = _PROVIDER_TYPE_MAP["openrouter"]
        api_key = self._get_stored_key(record.id)
        if api_key is None:
            return []
        base_url = record.base_url or spec.default_base_url
        try:
            models = await self._discovery.list_models(
                "openrouter",
                api_key=api_key,
                base_url=base_url,
            )
        except Exception as exc:
            logger.warning("OpenRouter model capability lookup failed: %s", exc)
            return []
        self._openrouter_models_cache = (now + self._cache_ttl, models)
        return models

    async def _learn_configured_capabilities(
        self,
        roles: ModelRoleRouting,
        fallbacks: Sequence[str],
    ) -> None:
        """Learn provider-reported capabilities for every configured model."""
        candidates: list[str] = []
        role_values = [
            roles.chat,
            roles.utility,
            roles.summarization,
            roles.memory_extraction,
            roles.browser,
            roles.vision,
        ]
        for value in role_values:
            if isinstance(value, str) and value.strip():
                candidates.append(value.strip())
        candidates.extend(fb.strip() for fb in fallbacks if fb.strip())
        if not candidates:
            return
        await self._probe_vision_capabilities(list(dict.fromkeys(candidates)))

    async def _probe_ollama_vision(self, model_id: str) -> bool | None:
        """Ask a local Ollama server whether the model accepts image inputs."""
        name = model_id.split("/", 1)[1] if "/" in model_id else model_id
        instances = await self._read_instances()
        record = next((rec for rec in instances if rec.provider_type == "ollama"), None)
        spec = _PROVIDER_TYPE_MAP["ollama"]
        base_url = (record.base_url if record else None) or spec.default_base_url or ""
        if not base_url:
            return None
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(f"{base_url.rstrip('/')}/api/show", json={"model": name})
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
        except Exception:
            return None
        capabilities = cast(list[Any], data.get("capabilities"))
        if not capabilities:
            return None
        return any(str(capability).strip().lower() == "vision" for capability in capabilities)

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

    async def _read_instances(self) -> list[_ProviderInstanceRecord]:
        stored = await self._read_setting(_PROVIDER_INSTANCES_SETTINGS_KEY)
        if stored is None:
            return []
        raw_data, _ = stored
        raw_items = raw_data.get("instances", [])
        if not isinstance(raw_items, list):
            return []
        records: list[_ProviderInstanceRecord] = []
        for item in cast(list[Any], raw_items):
            if not isinstance(item, dict):
                continue
            typed = cast(dict[str, Any], item)
            raw_id = str(typed.get("id", "")).strip()
            raw_type = str(typed.get("provider_type", "")).strip()
            raw_name = str(typed.get("name", "")).strip()
            if not raw_id or raw_type not in _PROVIDER_TYPE_MAP or not raw_name:
                continue
            raw_url = typed.get("base_url")
            base_url = str(raw_url) if isinstance(raw_url, str) and raw_url.strip() else None
            records.append(
                _ProviderInstanceRecord(
                    id=raw_id,
                    provider_type=cast(ProviderType, raw_type),
                    name=raw_name,
                    base_url=base_url,
                )
            )
        return records

    async def _write_instances(self, records: list[_ProviderInstanceRecord]) -> None:
        payload = {
            "instances": [
                {
                    "id": rec.id,
                    "provider_type": rec.provider_type,
                    "name": rec.name,
                    "base_url": rec.base_url,
                }
                for rec in records
            ]
        }
        await self._write_setting(_PROVIDER_INSTANCES_SETTINGS_KEY, payload)

    def _get_stored_key(self, instance_id: str) -> str | None:
        raw_key: str | None = self._secret_store.get(provider_secret_key(instance_id))
        if raw_key and raw_key.strip():
            return raw_key.strip()
        return None

    def _build_provider_info(self, rec: _ProviderInstanceRecord) -> ProviderInfo:
        spec = _PROVIDER_TYPE_MAP[rec.provider_type]
        raw_key = self._get_stored_key(rec.id)
        has_key = raw_key is not None
        configured = has_key if spec.requires_api_key else True
        return ProviderInfo(
            id=rec.id,
            provider_type=rec.provider_type,
            name=rec.name,
            requires_api_key=spec.requires_api_key,
            configured=configured,
            masked_suffix=mask_api_key(raw_key) if raw_key is not None else None,
            base_url=rec.base_url or spec.default_base_url,
        )

    def _provider_types_catalog(self) -> list[ProviderTypeInfo]:
        return [
            ProviderTypeInfo(
                id=spec.id,
                name=spec.name,
                requires_api_key=spec.requires_api_key,
                default_base_url=spec.default_base_url,
            )
            for spec in SUPPORTED_PROVIDERS
        ]

    async def list_providers(self) -> ProviderListResponse:
        instances = await self._read_instances()
        items = [self._build_provider_info(rec) for rec in instances]
        return ProviderListResponse(
            providers=items,
            provider_types=self._provider_types_catalog(),
            has_configured_provider=any(item.configured for item in items),
        )

    async def create_provider(self, req: ProviderCreateRequest) -> ProviderInfo:
        spec = validate_provider_type(req.provider_type)
        cleaned_name = req.name.strip()
        if not cleaned_name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Provider name must be non-empty.",
            )
        cleaned_key = req.api_key.strip() if req.api_key is not None else ""
        cleaned_base_url = _normalize_base_url(req.base_url)

        if spec.requires_api_key and not cleaned_key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{spec.name} requires a non-empty API key.",
            )

        instance_id = f"prov_{uuid4().hex[:12]}"
        if cleaned_key:
            self._secret_store.set(provider_secret_key(instance_id), cleaned_key)

        record = _ProviderInstanceRecord(
            id=instance_id,
            provider_type=spec.id,
            name=cleaned_name,
            base_url=cleaned_base_url or spec.default_base_url,
        )
        instances = await self._read_instances()
        instances.append(record)
        await self._write_instances(instances)

        await self.sync_router()
        await self._emit_updated("providers")
        return self._build_provider_info(record)

    async def set_provider_key(
        self,
        raw_provider_id: str,
        req: ProviderKeyUpdateRequest,
    ) -> ProviderInfo:
        instances = await self._read_instances()
        existing = next((rec for rec in instances if rec.id == raw_provider_id), None)

        if existing is None:
            # Backwards-compatible upsert when caller addresses a canonical provider type directly
            spec = validate_provider_type(raw_provider_id)
            cleaned_key = req.api_key.strip() if req.api_key is not None else ""
            cleaned_base_url = _normalize_base_url(req.base_url)
            if spec.requires_api_key and not cleaned_key:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"{spec.name} requires a non-empty API key.",
                )
            if cleaned_key:
                self._secret_store.set(provider_secret_key(spec.id), cleaned_key)
            record = _ProviderInstanceRecord(
                id=spec.id,
                provider_type=spec.id,
                name=(req.name.strip() if req.name and req.name.strip() else spec.name),
                base_url=cleaned_base_url or spec.default_base_url,
            )
            instances.append(record)
            await self._write_instances(instances)
            self._invalidate_cache(record.id)
            await self.sync_router()
            await self._emit_updated("providers")
            return self._build_provider_info(record)

        spec = _PROVIDER_TYPE_MAP[existing.provider_type]
        cleaned_key = req.api_key.strip() if req.api_key is not None else ""
        cleaned_base_url = _normalize_base_url(req.base_url)

        if cleaned_key:
            self._secret_store.set(provider_secret_key(existing.id), cleaned_key)
        if req.name is not None and req.name.strip():
            existing.name = req.name.strip()
        if cleaned_base_url is not None:
            existing.base_url = cleaned_base_url

        await self._write_instances(instances)
        self._invalidate_cache(existing.id)
        await self.sync_router()
        await self._emit_updated("providers")
        return self._build_provider_info(existing)

    async def delete_provider_key(self, raw_provider_id: str) -> ProviderInfo:
        instances = await self._read_instances()
        target = next((rec for rec in instances if rec.id == raw_provider_id), None)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider instance not found: {raw_provider_id}",
            )

        spec = _PROVIDER_TYPE_MAP[target.provider_type]
        self._secret_store.delete(provider_secret_key(target.id))
        remaining = [rec for rec in instances if rec.id != target.id]
        await self._write_instances(remaining)
        self._invalidate_cache(target.id)
        await self.sync_router()
        await self._emit_updated("providers")
        return ProviderInfo(
            id=target.id,
            provider_type=target.provider_type,
            name=target.name,
            requires_api_key=spec.requires_api_key,
            configured=False,
            masked_suffix=None,
            base_url=target.base_url,
        )

    async def verify_provider_draft(self, req: ProviderVerifyRequest) -> ProviderVerifyResponse:
        if req.provider_type is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="provider_type is required when verifying a new provider.",
            )
        spec = validate_provider_type(req.provider_type)
        api_key = req.api_key.strip() if req.api_key and req.api_key.strip() else None
        base_url = _normalize_base_url(req.base_url) or spec.default_base_url

        if spec.requires_api_key and not api_key:
            return ProviderVerifyResponse(
                provider_id=spec.id,
                ok=False,
                message=f"Enter an API key to verify {spec.name}.",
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

    async def verify_provider(
        self,
        raw_provider_id: str,
        req: ProviderVerifyRequest,
    ) -> ProviderVerifyResponse:
        instances = await self._read_instances()
        record = next((rec for rec in instances if rec.id == raw_provider_id), None)
        if record is None:
            spec = validate_provider_type(raw_provider_id)
            provider_type = spec.id
            stored_base_url = spec.default_base_url
            instance_id = spec.id
        else:
            spec = _PROVIDER_TYPE_MAP[record.provider_type]
            provider_type = record.provider_type
            stored_base_url = record.base_url or spec.default_base_url
            instance_id = record.id

        api_key = req.api_key.strip() if req.api_key and req.api_key.strip() else None
        if api_key is None:
            api_key = self._get_stored_key(instance_id)
        base_url = _normalize_base_url(req.base_url) or stored_base_url

        if spec.requires_api_key and not api_key:
            return ProviderVerifyResponse(
                provider_id=instance_id,
                ok=False,
                message=f"No API key provided or stored for {spec.name}.",
                model_count=None,
            )

        ok, message, model_count = await self._discovery.verify(
            provider_type,
            api_key=api_key,
            base_url=base_url,
        )
        return ProviderVerifyResponse(
            provider_id=instance_id,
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
        instances = await self._read_instances()
        record = next((rec for rec in instances if rec.id == raw_provider_id), None)
        if record is None:
            spec = validate_provider_type(raw_provider_id)
            instance_id = spec.id
            provider_type = spec.id
            provider_name = spec.name
            base_url = spec.default_base_url
        else:
            spec = _PROVIDER_TYPE_MAP[record.provider_type]
            instance_id = record.id
            provider_type = record.provider_type
            provider_name = record.name
            base_url = record.base_url or spec.default_base_url

        cache_key = (instance_id, base_url or "")
        now = time.monotonic()
        if not refresh:
            cached = self._model_cache.get(cache_key)
            if cached is not None and cached.expires_at > now:
                return ProviderModelsResponse(
                    provider_id=instance_id,
                    provider_type=provider_type,
                    source="cache",
                    models=list(cached.models),
                    allows_custom=True,
                )

        api_key = self._get_stored_key(instance_id)

        warning: str | None = None
        if not spec.requires_api_key or api_key is not None:
            try:
                live_models = await self._discovery.list_models(
                    provider_type,
                    api_key=api_key,
                    base_url=base_url,
                )
                if live_models:
                    tagged = [
                        ModelOption(
                            id=m.id,
                            label=m.label,
                            provider_id=instance_id,
                            provider_name=provider_name,
                            supports_vision=m.supports_vision,
                            supports_pdf=m.supports_pdf,
                        )
                        for m in live_models
                    ]
                    self._model_cache[cache_key] = _CacheEntry(
                        models=list(tagged),
                        expires_at=now + self._cache_ttl,
                    )
                    reported = {
                        m.id: m.supports_vision for m in tagged if m.supports_vision is not None
                    }
                    reported_pdf = {
                        m.id: m.supports_pdf for m in tagged if m.supports_pdf is not None
                    }
                    if await self._write_vision_capabilities(reported, reported_pdf):
                        await self.sync_router()
                    return ProviderModelsResponse(
                        provider_id=instance_id,
                        provider_type=provider_type,
                        source="live",
                        models=tagged,
                        allows_custom=True,
                    )
            except Exception as exc:
                warning = f"Live discovery unavailable ({exc}); showing built-in registry."
        else:
            warning = "Save an API key to query live models; showing built-in registry."

        registry_models = list_registry_models(
            provider_type,
            provider_id=instance_id,
            provider_name=provider_name,
        )
        return ProviderModelsResponse(
            provider_id=instance_id,
            provider_type=provider_type,
            source="registry",
            models=registry_models,
            allows_custom=True,
            warning=warning,
        )

    async def get_model_settings(self) -> ModelSettingsResponse:
        stored = await self._read_setting(_MODEL_ROUTING_SETTINGS_KEY)
        if stored is None:
            roles = ModelRoleRouting(chat=self._config.llm.default_chat_model.strip())
            role_providers: dict[str, str] = {}
            fallbacks = [m.strip() for m in self._config.llm.fallback_models if m.strip()]
            fallback_providers: list[str | None] = []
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
                    "browser": _clean_optional(roles_dict.get("browser")),
                    "vision": _clean_optional(roles_dict.get("vision")),
                    "approval_judge": _clean_optional(roles_dict.get("approval_judge")),
                    **extra_roles,
                }
            )
            raw_rp = data.get("role_providers", {})
            role_providers = (
                {
                    str(k).strip(): str(v).strip()
                    for k, v in cast(dict[Any, Any], raw_rp).items()
                    if str(k).strip() and isinstance(v, str) and v.strip()
                }
                if isinstance(raw_rp, dict)
                else {}
            )
            raw_fb = data.get("fallback_models", [])
            fallbacks = (
                [str(m).strip() for m in cast(list[Any], raw_fb) if str(m).strip()]
                if isinstance(raw_fb, list)
                else []
            )
            raw_fbp = data.get("fallback_providers", [])
            fallback_providers = (
                [
                    (str(p).strip() if isinstance(p, str) and p.strip() else None)
                    for p in cast(list[Any], raw_fbp)
                ]
                if isinstance(raw_fbp, list)
                else []
            )

        return ModelSettingsResponse(
            roles=roles,
            role_providers=role_providers,
            effective_roles=_compute_effective_roles(roles),
            fallback_models=fallbacks,
            fallback_providers=fallback_providers,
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
                "browser": _clean_optional(req.roles.browser),
                "vision": _clean_optional(req.roles.vision),
                "approval_judge": _clean_optional(req.roles.approval_judge),
                **cleaned_extra,
            }
        )
        cleaned_role_providers = {
            k.strip(): v.strip() for k, v in req.role_providers.items() if k.strip() and v.strip()
        }

        cleaned_fallbacks: list[str] = []
        cleaned_fallback_providers: list[str | None] = []
        seen_fb: set[tuple[str, str | None]] = set()
        for idx, item in enumerate(req.fallback_models):
            cleaned = item.strip()
            raw_fb_prov = req.fallback_providers[idx] if idx < len(req.fallback_providers) else None
            fb_prov = (
                raw_fb_prov.strip()
                if isinstance(raw_fb_prov, str) and raw_fb_prov.strip()
                else None
            )
            key = (cleaned, fb_prov)
            if cleaned and key not in seen_fb:
                seen_fb.add(key)
                cleaned_fallbacks.append(cleaned)
                cleaned_fallback_providers.append(fb_prov)

        payload = {
            "roles": {
                "chat": cleaned_roles.chat,
                "utility": cleaned_roles.utility,
                "summarization": cleaned_roles.summarization,
                "memory_extraction": cleaned_roles.memory_extraction,
                "browser": cleaned_roles.browser,
                "vision": cleaned_roles.vision,
                "approval_judge": cleaned_roles.approval_judge,
                **cleaned_extra,
            },
            "role_providers": cleaned_role_providers,
            "fallback_models": cleaned_fallbacks,
            "fallback_providers": cleaned_fallback_providers,
        }
        updated_at = await self._write_setting(_MODEL_ROUTING_SETTINGS_KEY, payload)

        await self._learn_configured_capabilities(cleaned_roles, cleaned_fallbacks)
        await self.sync_router()
        await self._emit_updated("model")
        return ModelSettingsResponse(
            roles=cleaned_roles,
            role_providers=cleaned_role_providers,
            effective_roles=_compute_effective_roles(cleaned_roles),
            fallback_models=cleaned_fallbacks,
            fallback_providers=cleaned_fallback_providers,
            updated_at=updated_at,
        )

    async def sync_router(self) -> None:
        """Rebuild the in-process LLMRouter with current SQLite routing and SecretStore keys."""
        if not hasattr(self._llm_router, "configure"):
            return

        settings = await self.get_model_settings()
        instances = await self._read_instances()

        api_keys_by_type: dict[str, str] = {}
        base_urls_by_type: dict[str, str] = {}
        instance_api_keys: dict[str, str] = {}
        instance_base_urls: dict[str, str] = {}

        for rec in instances:
            spec = _PROVIDER_TYPE_MAP[rec.provider_type]
            stored_key = self._get_stored_key(rec.id)
            if stored_key is not None:
                instance_api_keys[rec.id] = stored_key
                api_keys_by_type.setdefault(rec.provider_type, stored_key)
            resolved_url = rec.base_url or spec.default_base_url
            if resolved_url is not None:
                instance_base_urls[rec.id] = resolved_url
                base_urls_by_type.setdefault(rec.provider_type, resolved_url)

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
                api_keys=api_keys_by_type,
                base_urls=base_urls_by_type,
                role_providers=settings.role_providers,
                fallback_providers=tuple(settings.fallback_providers),
                instance_api_keys=instance_api_keys,
                instance_base_urls=instance_base_urls,
                vision_capabilities=dict(self._vision_capabilities),
                pdf_capabilities=dict(self._pdf_capabilities),
            )
        )

    def _invalidate_cache(self, instance_id: str) -> None:
        keys = [k for k in self._model_cache if k[0] == instance_id]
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
        "browser": roles.browser or chat,
        "vision": roles.vision or chat,
        "approval_judge": roles.approval_judge or roles.utility or chat,
    }
    for extra_role, extra_val in (roles.model_extra or {}).items():
        if isinstance(extra_val, str) and extra_val.strip():
            effective[extra_role] = extra_val.strip()
        else:
            effective[extra_role] = chat
    return effective
