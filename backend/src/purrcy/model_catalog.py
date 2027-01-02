"""Bundled and lazily refreshed models.dev catalog for Tier 1 HTTP Model Providers."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

WireFormat = Literal["openai_compatible", "anthropic", "gemini", "openrouter", "ollama"]

VALID_WIRE_FORMATS: frozenset[str] = frozenset(
    {"openai_compatible", "anthropic", "gemini", "openrouter", "ollama"}
)

MODELS_DEV_API_URL = "https://models.dev/api.json"
DEFAULT_CATALOG_TTL_SECONDS = 86_400.0  # 24 hours

# Canonical pinned order shown at the top of the Settings Drawer provider picker.
PINNED_PROVIDER_IDS: tuple[str, ...] = (
    "openai",
    "anthropic",
    "gemini",
    "openrouter",
    "ollama",
    "custom_openai",
    "custom_anthropic",
    "custom_gemini",
    "custom_ollama",
)

# First-party SDK default base URLs when models.dev omits `api`.
_KNOWN_DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "xai": "https://api.x.ai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "togetherai": "https://api.together.xyz/v1",
    "deepinfra": "https://api.deepinfra.com/v1/openai",
    "perplexity": "https://api.perplexity.ai",
    "cerebras": "https://api.cerebras.ai/v1",
    "cohere": "https://api.cohere.ai/compatibility/v1",
    "venice": "https://api.venice.ai/api/v1",
    "aihubmix": "https://aihubmix.com/v1",
    "vercel": "https://ai-gateway.vercel.sh/v1",
}

# Friendly display name overrides for core providers.
_DISPLAY_NAME_OVERRIDES: dict[str, str] = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Google Gemini",
    "openrouter": "OpenRouter",
    "ollama": "Ollama (Local)",
    "xai": "xAI",
}

# Tier 2 (enterprise cloud IAM) and Tier 3 (OAuth/subscription) adapters excluded from Tier 1.
_EXCLUDED_NPM_PACKAGES: frozenset[str] = frozenset(
    {
        "@ai-sdk/amazon-bedrock",
        "@ai-sdk/google-vertex",
        "@ai-sdk/google-vertex/anthropic",
        "@ai-sdk/azure",
        "watsonx-ai-provider",
        "@jerome-benoit/sap-ai-provider",
        "gitlab-ai-provider",
        "ai-gateway-provider",
        "@qvac/ai-sdk-provider",
        "@saladtechnologies-oss/ai-sdk-provider",
        "merge-gateway-ai-sdk-provider",
    }
)

_EXCLUDED_PROVIDER_IDS: frozenset[str] = frozenset(
    {
        "amazon-bedrock",
        "google-vertex",
        "google-vertex-anthropic",
        "azure",
        "azure-cognitive-services",
        "watsonx",
        "sap-ai-core",
        "gitlab",
        "github-copilot",
        "github-copilot-enterprise",
        "cloudflare-ai-gateway",
    }
)

_OPENAI_COMPATIBLE_NPMS: frozenset[str] = frozenset(
    {
        "@ai-sdk/openai",
        "@ai-sdk/openai-compatible",
        "@ai-sdk/groq",
        "@ai-sdk/xai",
        "@ai-sdk/mistral",
        "@ai-sdk/togetherai",
        "@ai-sdk/deepinfra",
        "@ai-sdk/perplexity",
        "@ai-sdk/cerebras",
        "@ai-sdk/cohere",
        "venice-ai-sdk-provider",
        "@aihubmix/ai-sdk-provider",
        "@ai-sdk/gateway",
    }
)


@dataclass(frozen=True, slots=True)
class CatalogModel:
    id: str
    label: str
    supports_vision: bool | None = None
    supports_pdf: bool | None = None
    context_limit: int | None = None
    tool_call: bool | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class CatalogProvider:
    id: str
    name: str
    wire_format: WireFormat
    requires_api_key: bool
    default_base_url: str | None = None
    is_custom: bool = False
    is_local: bool = False
    pinned: bool = False
    doc_url: str | None = None
    models: tuple[CatalogModel, ...] = ()


_BUILTIN_CUSTOM_AND_LOCAL: tuple[CatalogProvider, ...] = (
    CatalogProvider(
        id="ollama",
        name="Ollama (Local)",
        wire_format="ollama",
        requires_api_key=False,
        default_base_url="http://127.0.0.1:11434",
        is_custom=False,
        is_local=True,
        pinned=True,
    ),
    CatalogProvider(
        id="custom_openai",
        name="Custom (OpenAI-compatible)",
        wire_format="openai_compatible",
        requires_api_key=False,
        default_base_url=None,
        is_custom=True,
        is_local=False,
        pinned=True,
    ),
    CatalogProvider(
        id="custom_anthropic",
        name="Custom (Anthropic-compatible)",
        wire_format="anthropic",
        requires_api_key=False,
        default_base_url=None,
        is_custom=True,
        is_local=False,
        pinned=True,
    ),
    CatalogProvider(
        id="custom_gemini",
        name="Custom (Gemini-compatible)",
        wire_format="gemini",
        requires_api_key=False,
        default_base_url=None,
        is_custom=True,
        is_local=False,
        pinned=True,
    ),
    CatalogProvider(
        id="custom_ollama",
        name="Custom (Ollama)",
        wire_format="ollama",
        requires_api_key=False,
        default_base_url="http://127.0.0.1:11434",
        is_custom=True,
        is_local=True,
        pinned=True,
    ),
)

_BUILTIN_FALLBACK_CORE: tuple[CatalogProvider, ...] = (
    CatalogProvider(
        id="openai",
        name="OpenAI",
        wire_format="openai_compatible",
        requires_api_key=True,
        default_base_url="https://api.openai.com/v1",
        pinned=True,
    ),
    CatalogProvider(
        id="anthropic",
        name="Anthropic",
        wire_format="anthropic",
        requires_api_key=True,
        default_base_url="https://api.anthropic.com",
        pinned=True,
    ),
    CatalogProvider(
        id="gemini",
        name="Google Gemini",
        wire_format="gemini",
        requires_api_key=True,
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        pinned=True,
    ),
    CatalogProvider(
        id="openrouter",
        name="OpenRouter",
        wire_format="openrouter",
        requires_api_key=True,
        default_base_url="https://openrouter.ai/api/v1",
        pinned=True,
    ),
)


def _is_local_url(url: str | None) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").strip().lower()
    return host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def _resolve_wire_format(canonical_id: str, npm: str | None) -> WireFormat | None:
    if canonical_id in _EXCLUDED_PROVIDER_IDS:
        return None
    if npm in _EXCLUDED_NPM_PACKAGES:
        return None
    if canonical_id == "openrouter" or npm == "@openrouter/ai-sdk-provider":
        return "openrouter"
    if canonical_id == "gemini" or npm == "@ai-sdk/google":
        return "gemini"
    if canonical_id == "anthropic" or npm == "@ai-sdk/anthropic":
        return "anthropic"
    if canonical_id == "ollama":
        return "ollama"
    if npm in _OPENAI_COMPATIBLE_NPMS:
        return "openai_compatible"
    return None


def _extract_input_modalities(raw_model: Mapping[str, Any]) -> list[str] | None:
    # Support pruned snapshot (`input_modalities`) and live models.dev (`modalities.input`)
    direct = raw_model.get("input_modalities")
    if isinstance(direct, list) and direct:
        return [str(m).strip().lower() for m in cast(list[Any], direct) if str(m).strip()]
    modalities = raw_model.get("modalities")
    if isinstance(modalities, Mapping):
        inputs = cast(Mapping[str, Any], modalities).get("input")
        if isinstance(inputs, list) and inputs:
            return [str(m).strip().lower() for m in cast(list[Any], inputs) if str(m).strip()]
    return None


def _parse_catalog_models(raw_models: Any) -> tuple[CatalogModel, ...]:
    if not isinstance(raw_models, Mapping):
        return ()
    parsed: list[CatalogModel] = []
    seen: set[str] = set()
    for raw_key, raw_item in cast(Mapping[str, Any], raw_models).items():
        if not isinstance(raw_item, Mapping):
            continue
        item = cast(Mapping[str, Any], raw_item)
        model_id = str(item.get("id") or raw_key).strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        label = str(item.get("name") or model_id).strip() or model_id
        inputs = _extract_input_modalities(item)
        supports_vision: bool | None = None
        supports_pdf: bool | None = None
        if inputs is not None:
            supports_vision = "image" in inputs
            supports_pdf = "pdf" in inputs or "file" in inputs
        context_limit: int | None = None
        raw_ctx = item.get("context_limit")
        if isinstance(raw_ctx, int):
            context_limit = raw_ctx
        else:
            limit_obj = item.get("limit")
            if isinstance(limit_obj, Mapping):
                ctx = cast(Mapping[str, Any], limit_obj).get("context")
                if isinstance(ctx, int):
                    context_limit = ctx
        raw_tool_call = item.get("tool_call")
        tool_call = raw_tool_call if isinstance(raw_tool_call, bool) else None
        raw_status = item.get("status")
        status_str = (
            str(raw_status).strip() if isinstance(raw_status, str) and raw_status.strip() else None
        )
        parsed.append(
            CatalogModel(
                id=model_id,
                label=label,
                supports_vision=supports_vision,
                supports_pdf=supports_pdf,
                context_limit=context_limit,
                tool_call=tool_call,
                status=status_str,
            )
        )
    parsed.sort(key=lambda m: m.id.lower())
    return tuple(parsed)


def prune_models_dev_payload(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Prune a full models.dev api.json payload down to the fields Purrcy uses."""
    pruned: dict[str, Any] = {}
    for raw_pid, raw_prov in raw.items():
        if not isinstance(raw_prov, Mapping):
            continue
        prov = cast(Mapping[str, Any], raw_prov)
        models_out: dict[str, Any] = {}
        raw_models = prov.get("models")
        if isinstance(raw_models, Mapping):
            for raw_mid, raw_m in cast(Mapping[str, Any], raw_models).items():
                if not isinstance(raw_m, Mapping):
                    continue
                m = cast(Mapping[str, Any], raw_m)
                entry: dict[str, Any] = {
                    "id": str(m.get("id") or raw_mid),
                    "name": str(m.get("name") or raw_mid),
                }
                inputs = _extract_input_modalities(m)
                if inputs:
                    entry["input_modalities"] = inputs
                limit_obj = m.get("limit")
                if isinstance(limit_obj, Mapping):
                    ctx = cast(Mapping[str, Any], limit_obj).get("context")
                    if isinstance(ctx, int):
                        entry["context_limit"] = ctx
                elif isinstance(m.get("context_limit"), int):
                    entry["context_limit"] = m["context_limit"]
                if isinstance(m.get("tool_call"), bool):
                    entry["tool_call"] = m["tool_call"]
                if isinstance(m.get("status"), str) and m["status"].strip():
                    entry["status"] = m["status"].strip()
                models_out[str(raw_mid)] = entry
        pruned[str(raw_pid)] = {
            "id": str(prov.get("id") or raw_pid),
            "name": str(prov.get("name") or raw_pid),
            "npm": prov.get("npm"),
            "api": prov.get("api"),
            "env": prov.get("env") if isinstance(prov.get("env"), list) else [],
            "doc": prov.get("doc"),
            "models": models_out,
        }
    return pruned


def parse_catalog_providers(raw: Mapping[str, Any]) -> dict[str, CatalogProvider]:
    """Parse a models.dev JSON mapping into Tier 1 CatalogProvider entries + built-ins."""
    providers: dict[str, CatalogProvider] = {}
    pinned_set = set(PINNED_PROVIDER_IDS)

    for raw_pid, raw_prov in raw.items():
        if not isinstance(raw_prov, Mapping):
            continue
        prov = cast(Mapping[str, Any], raw_prov)
        pid = str(prov.get("id") or raw_pid).strip().lower()
        if not pid:
            continue
        # Normalize models.dev's "google" to Purrcy's canonical "gemini" ID.
        canonical_id = "gemini" if pid == "google" else pid
        npm = str(prov.get("npm")).strip() if isinstance(prov.get("npm"), str) else None
        wire_format = _resolve_wire_format(canonical_id, npm)
        if wire_format is None:
            continue

        raw_api = prov.get("api")
        base_url: str | None = (
            str(raw_api).strip().rstrip("/")
            if isinstance(raw_api, str) and raw_api.strip()
            else _KNOWN_DEFAULT_BASE_URLS.get(canonical_id)
        )
        # Skip OpenAI-compatible entries that have neither an api URL nor a known default.
        if wire_format == "openai_compatible" and not base_url:
            continue

        is_local = _is_local_url(base_url) or canonical_id in {"ollama", "lmstudio"}
        requires_api_key = not is_local
        name = _DISPLAY_NAME_OVERRIDES.get(
            canonical_id,
            str(prov.get("name") or canonical_id).strip() or canonical_id,
        )
        doc_raw = prov.get("doc")
        doc_url = str(doc_raw).strip() if isinstance(doc_raw, str) and doc_raw.strip() else None
        models = _parse_catalog_models(prov.get("models"))

        providers[canonical_id] = CatalogProvider(
            id=canonical_id,
            name=name,
            wire_format=wire_format,
            requires_api_key=requires_api_key,
            default_base_url=base_url,
            is_custom=False,
            is_local=is_local,
            pinned=canonical_id in pinned_set,
            doc_url=doc_url,
            models=models,
        )

    for fallback in _BUILTIN_FALLBACK_CORE:
        providers.setdefault(fallback.id, fallback)

    for builtin in _BUILTIN_CUSTOM_AND_LOCAL:
        providers[builtin.id] = builtin

    return providers


CatalogFetcher = Callable[[], Awaitable[Mapping[str, Any]]]


async def _default_catalog_fetcher() -> Mapping[str, Any]:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(MODELS_DEV_API_URL)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected models.dev payload (expected JSON object).")
        return cast(Mapping[str, Any], payload)


class ModelCatalog:
    """In-memory catalog backed by bundled snapshot and lazy disk cache."""

    def __init__(
        self,
        *,
        cache_path: Path | None = None,
        refresh_enabled: bool = True,
        ttl_seconds: float = DEFAULT_CATALOG_TTL_SECONDS,
        fetcher: CatalogFetcher | None = None,
    ) -> None:
        self._cache_path = cache_path
        self._refresh_enabled = refresh_enabled
        self._ttl_seconds = ttl_seconds
        self._fetcher: CatalogFetcher = fetcher or _default_catalog_fetcher
        self._providers: dict[str, CatalogProvider] = {}
        self._source: Literal["bundled", "cache", "live"] = "bundled"
        self._updated_at: str | None = None
        self._loaded_epoch: float = 0.0
        self._last_attempt_epoch: float = 0.0
        self._refresh_task: asyncio.Task[bool] | None = None
        self._load_initial()

    def _load_initial(self) -> None:
        if self._cache_path is not None and self._cache_path.is_file():
            try:
                raw = json.loads(self._cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._providers = parse_catalog_providers(cast(Mapping[str, Any], raw))
                    stat = self._cache_path.stat()
                    self._loaded_epoch = stat.st_mtime
                    self._updated_at = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
                    self._source = "cache"
                    return
            except Exception as exc:
                logger.warning("Failed to load cached model catalog %s: %s", self._cache_path, exc)

        self._load_bundled()

    def _load_bundled(self) -> None:
        try:
            data_file = resources.files("purrcy.data").joinpath("models_catalog.json.gz")
            with data_file.open("rb") as raw_fh, gzip.open(raw_fh, "rt", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                self._providers = parse_catalog_providers(cast(Mapping[str, Any], raw))
                self._source = "bundled"
                self._loaded_epoch = 0.0
                self._updated_at = None
                return
        except Exception as exc:
            logger.warning("Failed to load bundled model catalog snapshot: %s", exc)

        self._providers = parse_catalog_providers({})
        self._source = "bundled"
        self._loaded_epoch = 0.0
        self._updated_at = None

    @property
    def source(self) -> Literal["bundled", "cache", "live"]:
        return self._source

    @property
    def updated_at(self) -> str | None:
        return self._updated_at

    def is_stale(self) -> bool:
        if self._loaded_epoch <= 0.0:
            return True
        return (time.time() - self._loaded_epoch) >= self._ttl_seconds

    def get_provider(self, provider_type: str) -> CatalogProvider | None:
        cleaned = provider_type.strip().lower()
        if cleaned == "google":
            cleaned = "gemini"
        return self._providers.get(cleaned)

    def list_providers(self) -> list[CatalogProvider]:
        pinned_rank = {pid: idx for idx, pid in enumerate(PINNED_PROVIDER_IDS)}
        return sorted(
            self._providers.values(),
            key=lambda p: (
                0 if p.id in pinned_rank else 1,
                pinned_rank.get(p.id, 999),
                p.name.lower(),
            ),
        )

    def list_models(self, provider_type: str) -> list[CatalogModel]:
        provider = self.get_provider(provider_type)
        if provider is None:
            return []
        return list(provider.models)

    def get_model(self, provider_type: str, model_id: str) -> CatalogModel | None:
        provider = self.get_provider(provider_type)
        if provider is None:
            return None
        cleaned = model_id.strip()
        if not cleaned:
            return None
        for m in provider.models:
            if m.id == cleaned:
                return m
        # Fallback: check without leading provider prefix (e.g. legacy "openai/gpt-4o")
        if "/" in cleaned:
            prefix, bare = cleaned.split("/", 1)
            if prefix.lower() in {provider.id, "google"}:
                for m in provider.models:
                    if m.id == bare:
                        return m
        return None

    async def refresh(self, *, force: bool = False) -> bool:
        if not force and not self._refresh_enabled:
            return False
        if not force and not self.is_stale():
            return False
        self._last_attempt_epoch = time.monotonic()
        try:
            raw = await self._fetcher()
            pruned = prune_models_dev_payload(raw)
            parsed = parse_catalog_providers(pruned)
            if not parsed:
                return False
            self._providers = parsed
            now = time.time()
            self._loaded_epoch = now
            self._updated_at = datetime.fromtimestamp(now, tz=UTC).isoformat()
            self._source = "live"
            if self._cache_path is not None:
                self._cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._cache_path.with_suffix(".tmp")
                tmp.write_text(
                    json.dumps(pruned, separators=(",", ":"), sort_keys=True),
                    encoding="utf-8",
                )
                tmp.replace(self._cache_path)
            return True
        except Exception as exc:
            logger.warning("Model catalog refresh failed (keeping existing snapshot): %s", exc)
            return False

    def maybe_refresh_background(self) -> None:
        if not self._refresh_enabled or not self.is_stale():
            return
        if self._last_attempt_epoch > 0.0 and (time.monotonic() - self._last_attempt_epoch) < 900.0:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._refresh_task = loop.create_task(self.refresh(force=False))
