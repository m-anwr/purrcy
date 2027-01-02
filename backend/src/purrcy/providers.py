"""Multi-provider instance management, models.dev catalog, live discovery, and model routing."""

from __future__ import annotations

import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast, runtime_checkable
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from fastapi import HTTPException, status

from purrcy.config import HostConfig
from purrcy.contracts import (
    CatalogRefreshResponse,
    ModelOption,
    ModelRoleRouting,
    ModelSettingsResponse,
    ModelSettingsUpdateRequest,
    ProviderCreateRequest,
    ProviderHeaderMask,
    ProviderInfo,
    ProviderKeyUpdateRequest,
    ProviderListResponse,
    ProviderModelsResponse,
    ProviderType,
    ProviderTypeInfo,
    ProviderVerifyRequest,
    ProviderVerifyResponse,
    SettingsUpdatedEvent,
    WireFormat,
)
from purrcy.db import Database
from purrcy.llm import MODEL_ROLES, RouterConfig
from purrcy.model_catalog import (
    VALID_WIRE_FORMATS,
    CatalogProvider,
    ModelCatalog,
)
from purrcy.secrets import SecretStoreError

logger = logging.getLogger(__name__)

_MODEL_ROUTING_SETTINGS_KEY = "model_routing"
_PROVIDER_INSTANCES_SETTINGS_KEY = "provider_instances"
_VISION_CAPABILITIES_SETTINGS_KEY = "model_capabilities"
_MODEL_CACHE_TTL_SECONDS = 300.0
_MAX_REGISTRY_MODELS = 150

_DEFAULT_WIRE_BASE_URLS: dict[WireFormat, str] = {
    "openai_compatible": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://127.0.0.1:11434",
}

_LEGACY_PROVIDER_WIRE_FORMAT: dict[str, WireFormat] = {
    "openai": "openai_compatible",
    "anthropic": "anthropic",
    "gemini": "gemini",
    "openrouter": "openrouter",
    "ollama": "ollama",
}


def provider_secret_key(instance_id: str) -> str:
    """Namespaced SecretStore key for a validated provider instance's API key."""
    return f"provider:{instance_id}:api_key"


def provider_headers_secret_key(instance_id: str) -> str:
    """Namespaced SecretStore key for a provider instance's custom HTTP headers JSON."""
    return f"provider:{instance_id}:headers"


def mask_api_key(raw_key: str) -> str:
    """Return a display-safe masked suffix for a stored API key or header secret."""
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


def _sanitize_custom_headers(raw: Mapping[str, str] | None) -> dict[str, str]:
    if not raw:
        return {}
    cleaned: dict[str, str] = {}
    for raw_k, raw_v in raw.items():
        k = raw_k.strip()
        v = raw_v.strip()
        if not k or not v:
            continue
        if any(ch in k for ch in ("\r", "\n", ":")):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid HTTP header name: {k!r}",
            )
        if any(ch in v for ch in ("\r", "\n")):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid HTTP header value for {k!r}",
            )
        cleaned[k] = v
    return cleaned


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


def _strip_known_prefix(model_id: str, provider_type: str) -> str:
    cleaned = model_id.strip()
    if provider_type == "gemini" and cleaned.startswith("models/"):
        cleaned = cleaned.removeprefix("models/")
    prefix = f"{provider_type}/"
    if cleaned.startswith(prefix):
        return cleaned.removeprefix(prefix)
    return cleaned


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
        native_id = _strip_known_prefix(raw_name, provider_type)
        if not native_id or native_id in seen:
            continue
        seen.add(native_id)
        options.append(
            ModelOption(
                id=native_id,
                label=native_id,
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
    ) -> tuple[bool, str, int | None] | tuple[bool, str, int | None, bool]: ...


class HttpProviderDiscoveryClient:
    """Queries HTTP LLM provider/gateway model listing endpoints by wire format."""

    def __init__(self, timeout_seconds: float = 10.0) -> None:
        self._timeout = timeout_seconds

    async def list_models(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
        wire_format: WireFormat | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> list[ModelOption]:
        wf: WireFormat = wire_format or _LEGACY_PROVIDER_WIRE_FORMAT.get(
            provider_id, "openai_compatible"
        )
        resolved_base = (base_url or _DEFAULT_WIRE_BASE_URLS[wf]).rstrip("/")
        headers: dict[str, str] = dict(extra_headers or {})

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            if wf == "ollama":
                resp = await client.get(f"{resolved_base}/api/tags", headers=headers)
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
                items = data.get("models", [])
                options: list[ModelOption] = []
                if isinstance(items, list):
                    for item in cast(list[Any], items):
                        if not isinstance(item, dict):
                            continue
                        typed_item = cast(dict[str, Any], item)
                        name = str(typed_item.get("name", "")).strip()
                        if not name:
                            continue
                        options.append(ModelOption(id=name, label=name))
                return sorted(options, key=lambda opt: opt.id.lower())

            if wf == "gemini":
                if api_key and "x-goog-api-key" not in {k.lower() for k in headers}:
                    headers["x-goog-api-key"] = str(api_key)
                resp = await client.get(f"{resolved_base}/models", headers=headers)
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
                items = data.get("models", [])
                options = []
                if isinstance(items, list):
                    for item in cast(list[Any], items):
                        if not isinstance(item, dict):
                            continue
                        typed_item = cast(dict[str, Any], item)
                        raw_name = str(typed_item.get("name", "")).strip()
                        if not raw_name:
                            continue
                        native_id = raw_name.removeprefix("models/")
                        label = str(typed_item.get("displayName") or native_id)
                        options.append(ModelOption(id=native_id, label=label))
                return sorted(options, key=lambda opt: opt.id.lower())

            if wf == "anthropic":
                lower_keys = {k.lower() for k in headers}
                if api_key and "x-api-key" not in lower_keys:
                    headers["x-api-key"] = str(api_key)
                if "anthropic-version" not in lower_keys:
                    headers["anthropic-version"] = "2023-06-01"
                models_url = (
                    f"{resolved_base}/models"
                    if resolved_base.endswith("/v1")
                    else f"{resolved_base}/v1/models"
                )
                resp = await client.get(models_url, headers=headers)
                resp.raise_for_status()
                data = cast(dict[str, Any], resp.json())
                return self._parse_data_list(data.get("data", []))

            # openai_compatible and openrouter
            lower_keys = {k.lower() for k in headers}
            if api_key and "authorization" not in lower_keys:
                headers["Authorization"] = f"Bearer {api_key}"
            resp = await client.get(f"{resolved_base}/models", headers=headers)
            resp.raise_for_status()
            data = cast(dict[str, Any], resp.json())
            return self._parse_data_list(data.get("data", []))

    def _parse_data_list(self, items: Any) -> list[ModelOption]:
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
            label = str(typed_item.get("display_name") or typed_item.get("name") or raw_id)
            options.append(
                ModelOption(
                    id=raw_id,
                    label=label,
                    supports_vision=_reported_vision_support(typed_item),
                    supports_pdf=_reported_pdf_support(typed_item),
                )
            )
        return sorted(options, key=lambda opt: opt.id.lower())

    async def verify(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
        wire_format: WireFormat | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> tuple[bool, str, int | None, bool]:
        try:
            models = await self.list_models(
                provider_id,
                api_key=api_key,
                base_url=base_url,
                wire_format=wire_format,
                extra_headers=extra_headers,
            )
            return True, f"Verified ({len(models)} models available).", len(models), False
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code in {401, 403}:
                return False, "Authentication failed (invalid API key or headers).", None, False
            if code in {404, 405}:
                return (
                    True,
                    "Endpoint reached, but /models listing is not supported — "
                    "you can still save and enter model IDs manually.",
                    None,
                    True,
                )
            return False, f"Provider returned HTTP {code}.", None, False
        except Exception as exc:
            return False, f"Unable to reach provider: {exc}", None, False


@dataclass(slots=True)
class _CacheEntry:
    models: list[ModelOption]
    expires_at: float


@dataclass(slots=True)
class _ProviderInstanceRecord:
    id: str
    provider_type: str
    wire_format: WireFormat
    name: str
    base_url: str | None = None


class _ConfigurableRouter(Protocol):
    def configure(self, router_config: RouterConfig) -> None: ...


class ProviderSettingsService:
    """Manages named Model Providers, models.dev catalog, live discovery, and model routing."""

    def __init__(
        self,
        *,
        db: Database,
        secret_store: Any,
        llm_router: Any,
        config: HostConfig,
        discovery: ProviderDiscoveryClient | None = None,
        catalog: ModelCatalog | None = None,
        catalog_cache_path: Path | None = None,
        on_settings_updated: Callable[[SettingsUpdatedEvent], Awaitable[None]] | None = None,
        cache_ttl_seconds: float = _MODEL_CACHE_TTL_SECONDS,
    ) -> None:
        self._db = db
        self._secret_store = secret_store
        self._llm_router = llm_router
        self._config = config
        self._discovery: ProviderDiscoveryClient = discovery or HttpProviderDiscoveryClient()
        self._catalog = catalog or ModelCatalog(
            cache_path=catalog_cache_path,
            refresh_enabled=config.llm.catalog_refresh_enabled,
        )
        self._on_settings_updated = on_settings_updated
        self._cache_ttl = cache_ttl_seconds
        self._model_cache: dict[tuple[str, str], _CacheEntry] = {}
        self._vision_capabilities: dict[str, bool] = {}
        self._pdf_capabilities: dict[str, bool] = {}
        self._openrouter_models_cache: tuple[float, list[ModelOption]] | None = None

    def _resolve_catalog_provider(self, raw_type: str) -> CatalogProvider:
        spec = self._catalog.get_provider(raw_type)
        if spec is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Unknown Model Provider type: {raw_type}",
            )
        return spec

    async def _call_discovery_list_models(
        self,
        provider_type: str,
        *,
        api_key: str | None,
        base_url: str | None,
        wire_format: WireFormat,
        extra_headers: Mapping[str, str],
    ) -> list[ModelOption]:
        fn = self._discovery.list_models
        params = inspect.signature(fn).parameters
        kwargs: dict[str, Any] = {"api_key": api_key, "base_url": base_url}
        if "wire_format" in params:
            kwargs["wire_format"] = wire_format
        if "extra_headers" in params:
            kwargs["extra_headers"] = extra_headers
        return await fn(provider_type, **kwargs)

    async def _call_discovery_verify(
        self,
        provider_type: str,
        *,
        api_key: str | None,
        base_url: str | None,
        wire_format: WireFormat,
        extra_headers: Mapping[str, str],
    ) -> tuple[bool, str, int | None, bool]:
        fn = self._discovery.verify
        params = inspect.signature(fn).parameters
        kwargs: dict[str, Any] = {"api_key": api_key, "base_url": base_url}
        if "wire_format" in params:
            kwargs["wire_format"] = wire_format
        if "extra_headers" in params:
            kwargs["extra_headers"] = extra_headers
        raw = await fn(provider_type, **kwargs)
        if len(raw) == 4:
            ok, msg, cnt, warn = raw
            return ok, msg, cnt, warn
        ok, msg, cnt = raw
        return ok, msg, cnt, False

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
        instances = await self._read_instances()
        openrouter_options: list[ModelOption] | None = None

        for model_id in model_ids:
            cleaned = model_id.strip()
            if not cleaned:
                continue
            # Check OpenRouter live capabilities if relevant
            if cleaned.startswith("openrouter/") or any(
                rec.wire_format == "openrouter" for rec in instances
            ):
                if openrouter_options is None:
                    openrouter_options = await self._list_openrouter_models()
                bare = cleaned.removeprefix("openrouter/")
                for option in openrouter_options:
                    if option.id in {cleaned, bare} and option.supports_vision is not None:
                        results[cleaned] = option.supports_vision
                        break
            if cleaned not in results and (
                cleaned.startswith("ollama/")
                or any(rec.wire_format == "ollama" for rec in instances)
            ):
                capability = await self._probe_ollama_vision(cleaned)
                if capability is not None:
                    results[cleaned] = capability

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
        record = next((rec for rec in instances if rec.wire_format == "openrouter"), None)
        if record is None:
            return []
        api_key = self._get_stored_key(record.id)
        if api_key is None:
            return []
        base_url = record.base_url or _DEFAULT_WIRE_BASE_URLS["openrouter"]
        extra_headers = self._get_stored_headers(record.id)
        try:
            models = await self._call_discovery_list_models(
                record.provider_type,
                api_key=api_key,
                base_url=base_url,
                wire_format="openrouter",
                extra_headers=extra_headers,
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
        name = model_id.removeprefix("ollama/").removeprefix("ollama_chat/")
        instances = await self._read_instances()
        record = next((rec for rec in instances if rec.wire_format == "ollama"), None)
        if record is None:
            return None
        base_url = record.base_url or _DEFAULT_WIRE_BASE_URLS["ollama"]
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(
                    f"{base_url.rstrip('/')}/api/show",
                    json={"model": name},
                    headers=self._get_stored_headers(record.id),
                )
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
            if not raw_id or not raw_type or not raw_name:
                continue
            raw_wf = str(typed.get("wire_format") or "").strip()
            if raw_wf in VALID_WIRE_FORMATS:
                wire_format = cast(WireFormat, raw_wf)
            else:
                catalog_spec = self._catalog.get_provider(raw_type)
                if catalog_spec is not None:
                    wire_format = catalog_spec.wire_format
                else:
                    wire_format = _LEGACY_PROVIDER_WIRE_FORMAT.get(raw_type, "openai_compatible")
            raw_url = typed.get("base_url")
            base_url = str(raw_url) if isinstance(raw_url, str) and raw_url.strip() else None
            records.append(
                _ProviderInstanceRecord(
                    id=raw_id,
                    provider_type=raw_type,
                    wire_format=wire_format,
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
                    "wire_format": rec.wire_format,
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

    def _get_stored_headers(self, instance_id: str) -> dict[str, str]:
        raw: str | None = self._secret_store.get(provider_headers_secret_key(instance_id))
        if not raw or not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {
            str(k).strip(): str(v).strip()
            for k, v in cast(dict[Any, Any], parsed).items()
            if str(k).strip() and isinstance(v, str) and v.strip()
        }

    def _set_stored_headers(self, instance_id: str, headers: Mapping[str, str]) -> None:
        if not headers:
            self._secret_store.delete(provider_headers_secret_key(instance_id))
            return
        self._secret_store.set(
            provider_headers_secret_key(instance_id),
            json.dumps(dict(sorted(headers.items())), sort_keys=True),
        )

    def _build_provider_info(self, rec: _ProviderInstanceRecord) -> ProviderInfo:
        spec = self._catalog.get_provider(rec.provider_type)
        requires_api_key = spec.requires_api_key if spec is not None else False
        default_base_url = spec.default_base_url if spec is not None else None
        raw_key = self._get_stored_key(rec.id)
        stored_headers = self._get_stored_headers(rec.id)
        has_key = raw_key is not None
        configured = has_key if requires_api_key else True
        return ProviderInfo(
            id=rec.id,
            provider_type=rec.provider_type,
            wire_format=rec.wire_format,
            name=rec.name,
            requires_api_key=requires_api_key,
            configured=configured,
            masked_suffix=mask_api_key(raw_key) if raw_key is not None else None,
            base_url=rec.base_url or default_base_url,
            custom_headers=[
                ProviderHeaderMask(name=k, masked_value=mask_api_key(v))
                for k, v in sorted(stored_headers.items())
            ],
        )

    def _provider_types_catalog(self) -> list[ProviderTypeInfo]:
        return [
            ProviderTypeInfo(
                id=spec.id,
                name=spec.name,
                wire_format=spec.wire_format,
                requires_api_key=spec.requires_api_key,
                default_base_url=spec.default_base_url,
                is_custom=spec.is_custom,
                is_local=spec.is_local,
                pinned=spec.pinned,
                doc_url=spec.doc_url,
                model_count=len(spec.models),
            )
            for spec in self._catalog.list_providers()
        ]

    async def list_providers(self) -> ProviderListResponse:
        self._catalog.maybe_refresh_background()
        instances = await self._read_instances()
        items = [self._build_provider_info(rec) for rec in instances]
        return ProviderListResponse(
            providers=items,
            provider_types=self._provider_types_catalog(),
            has_configured_provider=any(item.configured for item in items),
            catalog_source=self._catalog.source,
            catalog_updated_at=self._catalog.updated_at,
        )

    async def refresh_catalog(self) -> CatalogRefreshResponse:
        ok = await self._catalog.refresh(force=True)
        if ok:
            self._model_cache.clear()
            self._openrouter_models_cache = None
            await self.sync_router()
            await self._emit_updated("providers")
            count = len(self._catalog.list_providers())
            return CatalogRefreshResponse(
                ok=True,
                source=self._catalog.source,
                provider_count=count,
                updated_at=self._catalog.updated_at,
                message=f"Catalog refreshed ({count} providers available).",
            )
        return CatalogRefreshResponse(
            ok=False,
            source=self._catalog.source,
            provider_count=len(self._catalog.list_providers()),
            updated_at=self._catalog.updated_at,
            message="Unable to refresh catalog from models.dev; keeping existing snapshot.",
        )

    async def create_provider(self, req: ProviderCreateRequest) -> ProviderInfo:
        spec = self._resolve_catalog_provider(req.provider_type)
        cleaned_name = req.name.strip()
        if not cleaned_name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Provider name must be non-empty.",
            )
        wire_format: WireFormat = req.wire_format or spec.wire_format
        cleaned_key = req.api_key.strip() if req.api_key is not None else ""
        cleaned_base_url = _normalize_base_url(req.base_url)
        cleaned_headers = _sanitize_custom_headers(req.custom_headers)

        if spec.requires_api_key and not cleaned_key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{spec.name} requires a non-empty API key.",
            )
        if spec.is_custom and not (cleaned_base_url or spec.default_base_url):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{spec.name} requires a valid Base URL.",
            )

        instance_id = f"prov_{uuid4().hex[:12]}"
        if cleaned_key:
            self._secret_store.set(provider_secret_key(instance_id), cleaned_key)
        if cleaned_headers:
            self._set_stored_headers(instance_id, cleaned_headers)

        record = _ProviderInstanceRecord(
            id=instance_id,
            provider_type=spec.id,
            wire_format=wire_format,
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
            # Backwards-compatible upsert when caller addresses a catalog provider type directly
            spec = self._resolve_catalog_provider(raw_provider_id)
            cleaned_key = req.api_key.strip() if req.api_key is not None else ""
            cleaned_base_url = _normalize_base_url(req.base_url)
            cleaned_headers = _sanitize_custom_headers(req.custom_headers)
            if spec.requires_api_key and not cleaned_key:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"{spec.name} requires a non-empty API key.",
                )
            if cleaned_key:
                self._secret_store.set(provider_secret_key(spec.id), cleaned_key)
            if cleaned_headers:
                self._set_stored_headers(spec.id, cleaned_headers)
            record = _ProviderInstanceRecord(
                id=spec.id,
                provider_type=spec.id,
                wire_format=spec.wire_format,
                name=(req.name.strip() if req.name and req.name.strip() else spec.name),
                base_url=cleaned_base_url or spec.default_base_url,
            )
            instances.append(record)
            await self._write_instances(instances)
            self._invalidate_cache(record.id)
            await self.sync_router()
            await self._emit_updated("providers")
            return self._build_provider_info(record)

        cleaned_key = req.api_key.strip() if req.api_key is not None else ""
        cleaned_base_url = _normalize_base_url(req.base_url)

        if cleaned_key:
            self._secret_store.set(provider_secret_key(existing.id), cleaned_key)
        if req.custom_headers is not None or req.remove_headers:
            merged_headers = self._get_stored_headers(existing.id)
            for name_to_remove in req.remove_headers or []:
                merged_headers.pop(name_to_remove.strip(), None)
            if req.custom_headers is not None:
                merged_headers.update(_sanitize_custom_headers(req.custom_headers))
            self._set_stored_headers(existing.id, merged_headers)
        if req.name is not None and req.name.strip():
            existing.name = req.name.strip()
        if cleaned_base_url is not None:
            existing.base_url = cleaned_base_url

        await self._write_instances(instances)
        self._invalidate_cache(existing.id)
        await self.sync_router()
        await self._emit_updated("providers")
        return self._build_provider_info(existing)

    async def _find_provider_references(self, instance_id: str) -> list[str]:
        settings = await self.get_model_settings()
        refs: list[str] = []
        for role, bound_id in settings.role_providers.items():
            if bound_id == instance_id:
                refs.append(role)
        for idx, fb_id in enumerate(settings.fallback_providers):
            if fb_id == instance_id:
                refs.append(f"fallback #{idx + 1}")
        return refs

    async def delete_provider_key(self, raw_provider_id: str) -> ProviderInfo:
        instances = await self._read_instances()
        target = next((rec for rec in instances if rec.id == raw_provider_id), None)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider instance not found: {raw_provider_id}",
            )

        refs = await self._find_provider_references(target.id)
        if refs:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Cannot remove '{target.name}' because it is currently assigned to: "
                    f"{', '.join(refs)}. Reassign those roles first."
                ),
            )

        spec = self._catalog.get_provider(target.provider_type)
        requires_api_key = spec.requires_api_key if spec is not None else False
        self._secret_store.delete(provider_secret_key(target.id))
        self._secret_store.delete(provider_headers_secret_key(target.id))
        remaining = [rec for rec in instances if rec.id != target.id]
        await self._write_instances(remaining)
        self._invalidate_cache(target.id)
        await self.sync_router()
        await self._emit_updated("providers")
        return ProviderInfo(
            id=target.id,
            provider_type=target.provider_type,
            wire_format=target.wire_format,
            name=target.name,
            requires_api_key=requires_api_key,
            configured=False,
            masked_suffix=None,
            base_url=target.base_url,
            custom_headers=[],
        )

    async def verify_provider_draft(self, req: ProviderVerifyRequest) -> ProviderVerifyResponse:
        if req.provider_type is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="provider_type is required when verifying a new provider.",
            )
        spec = self._resolve_catalog_provider(req.provider_type)
        wire_format: WireFormat = req.wire_format or spec.wire_format
        api_key = req.api_key.strip() if req.api_key and req.api_key.strip() else None
        base_url = _normalize_base_url(req.base_url) or spec.default_base_url
        extra_headers = _sanitize_custom_headers(req.custom_headers)

        if spec.requires_api_key and not api_key:
            return ProviderVerifyResponse(
                provider_id=spec.id,
                ok=False,
                message=f"Enter an API key to verify {spec.name}.",
                model_count=None,
            )
        if spec.is_custom and not base_url:
            return ProviderVerifyResponse(
                provider_id=spec.id,
                ok=False,
                message=f"Enter a Base URL to verify {spec.name}.",
                model_count=None,
            )

        ok, message, model_count, warning = await self._call_discovery_verify(
            spec.id,
            api_key=api_key,
            base_url=base_url,
            wire_format=wire_format,
            extra_headers=extra_headers,
        )
        return ProviderVerifyResponse(
            provider_id=spec.id,
            ok=ok,
            message=message,
            model_count=model_count,
            warning=warning,
        )

    async def verify_provider(
        self,
        raw_provider_id: str,
        req: ProviderVerifyRequest,
    ) -> ProviderVerifyResponse:
        instances = await self._read_instances()
        record = next((rec for rec in instances if rec.id == raw_provider_id), None)
        if record is None:
            spec = self._resolve_catalog_provider(raw_provider_id)
            provider_type = spec.id
            wire_format = req.wire_format or spec.wire_format
            requires_api_key = spec.requires_api_key
            display_name = spec.name
            stored_base_url = spec.default_base_url
            instance_id = spec.id
        else:
            spec = self._catalog.get_provider(record.provider_type)
            provider_type = record.provider_type
            wire_format = req.wire_format or record.wire_format
            requires_api_key = spec.requires_api_key if spec is not None else False
            display_name = record.name
            stored_base_url = record.base_url or (spec.default_base_url if spec else None)
            instance_id = record.id

        api_key = req.api_key.strip() if req.api_key and req.api_key.strip() else None
        if api_key is None:
            api_key = self._get_stored_key(instance_id)
        base_url = _normalize_base_url(req.base_url) or stored_base_url
        extra_headers = self._get_stored_headers(instance_id)
        if req.custom_headers:
            extra_headers.update(_sanitize_custom_headers(req.custom_headers))

        if requires_api_key and not api_key:
            return ProviderVerifyResponse(
                provider_id=instance_id,
                ok=False,
                message=f"No API key provided or stored for {display_name}.",
                model_count=None,
            )

        ok, message, model_count, warning = await self._call_discovery_verify(
            provider_type,
            api_key=api_key,
            base_url=base_url,
            wire_format=wire_format,
            extra_headers=extra_headers,
        )
        return ProviderVerifyResponse(
            provider_id=instance_id,
            ok=ok,
            message=message,
            model_count=model_count,
            warning=warning,
        )

    def _enrich_with_catalog(
        self,
        provider_type: str,
        models: Sequence[ModelOption],
        *,
        instance_id: str,
        provider_name: str,
    ) -> list[ModelOption]:
        enriched: list[ModelOption] = []
        for m in models:
            cat_model = self._catalog.get_model(provider_type, m.id)
            supports_vision = (
                m.supports_vision
                if m.supports_vision is not None
                else (cat_model.supports_vision if cat_model is not None else None)
            )
            supports_pdf = (
                m.supports_pdf
                if m.supports_pdf is not None
                else (cat_model.supports_pdf if cat_model is not None else None)
            )
            label = m.label
            if (not label or label == m.id) and cat_model is not None and cat_model.label:
                label = cat_model.label
            enriched.append(
                ModelOption(
                    id=m.id,
                    label=label,
                    provider_id=instance_id,
                    provider_name=provider_name,
                    supports_vision=supports_vision,
                    supports_pdf=supports_pdf,
                )
            )
        return enriched

    async def list_provider_models(
        self,
        raw_provider_id: str,
        *,
        refresh: bool = False,
    ) -> ProviderModelsResponse:
        self._catalog.maybe_refresh_background()
        instances = await self._read_instances()
        record = next((rec for rec in instances if rec.id == raw_provider_id), None)
        if record is None:
            spec = self._resolve_catalog_provider(raw_provider_id)
            instance_id = spec.id
            provider_type = spec.id
            wire_format = spec.wire_format
            provider_name = spec.name
            requires_api_key = spec.requires_api_key
            base_url = spec.default_base_url
        else:
            spec = self._catalog.get_provider(record.provider_type)
            instance_id = record.id
            provider_type = record.provider_type
            wire_format = record.wire_format
            provider_name = record.name
            requires_api_key = spec.requires_api_key if spec is not None else False
            base_url = record.base_url or (spec.default_base_url if spec else None)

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
        extra_headers = self._get_stored_headers(instance_id)

        warning: str | None = None
        if not requires_api_key or api_key is not None:
            try:
                live_models = await self._call_discovery_list_models(
                    provider_type,
                    api_key=api_key,
                    base_url=base_url,
                    wire_format=wire_format,
                    extra_headers=extra_headers,
                )
                if live_models:
                    tagged = self._enrich_with_catalog(
                        provider_type,
                        live_models,
                        instance_id=instance_id,
                        provider_name=provider_name,
                    )
                    self._model_cache[cache_key] = _CacheEntry(
                        models=list(tagged),
                        expires_at=now + self._cache_ttl,
                    )
                    # Only persist live-reported capabilities so live remains authoritative
                    reported = {
                        m.id: m.supports_vision
                        for m in live_models
                        if m.supports_vision is not None
                    }
                    reported_pdf = {
                        m.id: m.supports_pdf for m in live_models if m.supports_pdf is not None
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
                warning = f"Live discovery unavailable ({exc}); showing catalog models."
        else:
            warning = "Save an API key to query live models; showing catalog models."

        catalog_models = self._catalog.list_models(provider_type)
        if catalog_models:
            options = [
                ModelOption(
                    id=m.id,
                    label=m.label,
                    provider_id=instance_id,
                    provider_name=provider_name,
                    supports_vision=m.supports_vision,
                    supports_pdf=m.supports_pdf,
                )
                for m in catalog_models
            ]
            return ProviderModelsResponse(
                provider_id=instance_id,
                provider_type=provider_type,
                source="catalog",
                models=options,
                allows_custom=True,
                warning=warning,
            )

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

    def _catalog_capabilities_for_routing(
        self,
        roles_map: Mapping[str, str],
        role_providers: Mapping[str, str],
        fallback_models: Sequence[str],
        fallback_providers: Sequence[str | None],
        instances_by_id: Mapping[str, _ProviderInstanceRecord],
    ) -> tuple[dict[str, bool], dict[str, bool]]:
        """Resolve models.dev catalog vision/PDF capabilities for configured models."""
        vision: dict[str, bool] = {}
        pdf: dict[str, bool] = {}
        pairs: list[tuple[str, str | None]] = []
        chat_inst = role_providers.get("chat")
        for role, model_id in roles_map.items():
            inst_id = role_providers.get(role) or chat_inst
            pairs.append((model_id, inst_id))
        for idx, model_id in enumerate(fallback_models):
            inst_id = fallback_providers[idx] if idx < len(fallback_providers) else None
            pairs.append((model_id, inst_id))

        for model_id, inst_id in pairs:
            rec = instances_by_id.get(inst_id) if inst_id else None
            provider_type = rec.provider_type if rec is not None else None
            if provider_type is None and "/" in model_id:
                provider_type = model_id.split("/", 1)[0].strip().lower()
            if not provider_type:
                continue
            cat_model = self._catalog.get_model(provider_type, model_id)
            if cat_model is None:
                continue
            if cat_model.supports_vision is not None:
                vision[model_id] = cat_model.supports_vision
            if cat_model.supports_pdf is not None:
                pdf[model_id] = cat_model.supports_pdf
        return vision, pdf

    async def sync_router(self) -> None:
        """Rebuild the in-process LLMRouter with current SQLite routing and SecretStore keys."""
        if not hasattr(self._llm_router, "configure"):
            return

        settings = await self.get_model_settings()
        instances = await self._read_instances()
        instances_by_id = {rec.id: rec for rec in instances}

        api_keys_by_type: dict[str, str] = {}
        base_urls_by_type: dict[str, str] = {}
        instance_api_keys: dict[str, str] = {}
        instance_base_urls: dict[str, str] = {}
        instance_wire_formats: dict[str, str] = {}
        instance_provider_types: dict[str, str] = {}
        instance_extra_headers: dict[str, dict[str, str]] = {}

        for rec in instances:
            spec = self._catalog.get_provider(rec.provider_type)
            instance_wire_formats[rec.id] = rec.wire_format
            instance_provider_types[rec.id] = rec.provider_type
            stored_key = self._get_stored_key(rec.id)
            if stored_key is not None:
                instance_api_keys[rec.id] = stored_key
                api_keys_by_type.setdefault(rec.provider_type, stored_key)
            resolved_url = rec.base_url or (spec.default_base_url if spec else None)
            if resolved_url is not None:
                # Only pass explicit api_base to LiteLLM when it differs from LiteLLM's
                # built-in default for core providers, or for non-core/custom/local endpoints.
                is_core_default = (
                    rec.provider_type in {"openai", "anthropic", "gemini", "openrouter"}
                    and spec is not None
                    and resolved_url == spec.default_base_url
                )
                if not is_core_default:
                    instance_base_urls[rec.id] = resolved_url
                    base_urls_by_type.setdefault(rec.provider_type, resolved_url)
            stored_headers = self._get_stored_headers(rec.id)
            if stored_headers:
                instance_extra_headers[rec.id] = stored_headers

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

        cat_vision, cat_pdf = self._catalog_capabilities_for_routing(
            roles_map,
            settings.role_providers,
            settings.fallback_models,
            settings.fallback_providers,
            instances_by_id,
        )
        # Precedence: live provider-reported capabilities override models.dev catalog
        merged_vision = {**cat_vision, **self._vision_capabilities}
        merged_pdf = {**cat_pdf, **self._pdf_capabilities}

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
                instance_wire_formats=instance_wire_formats,
                instance_provider_types=instance_provider_types,
                instance_extra_headers=instance_extra_headers,
                vision_capabilities=merged_vision,
                pdf_capabilities=merged_pdf,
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
