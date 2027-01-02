"""In-process LiteLLM router behind the injectable LLMRouter protocol."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

from purrcy.config import HostConfig, load_config_readonly
from purrcy.paths import resolve_paths

MODEL_ROLES: tuple[str, ...] = (
    "chat",
    "utility",
    "summarization",
    "memory_extraction",
    "browser",
    "vision",
    "approval_judge",
)

RouterFactory = Callable[[list[dict[str, Any]], list[dict[str, list[str]]]], Any]

# Async hook used to learn provider-reported capabilities for models LiteLLM
# does not know (e.g. a newer OpenRouter model ID).
VisionCapabilityProber = Callable[[Sequence[str]], Awaitable[Mapping[str, bool]]]


def _empty_str_dict() -> dict[str, str]:
    return {}


def _empty_headers_dict() -> dict[str, dict[str, str]]:
    return {}


@dataclass(frozen=True, slots=True)
class LLMTextDelta:
    delta: str


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class LLMStepMetadata:
    """Diagnostic model, fallback, and token usage metadata for a single LLM step."""

    model_provider: str | None = None
    model_id: str | None = None
    fallback_used: bool = False
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


LLMStreamItem = LLMTextDelta | LLMToolCall | LLMStepMetadata


@dataclass(frozen=True, slots=True)
class RouterConfig:
    """Immutable routing & credential snapshot used to build a LiteLLM Router."""

    roles: Mapping[str, str]
    fallback_models: tuple[str, ...] = ()
    api_keys: Mapping[str, str] = field(default_factory=_empty_str_dict)
    base_urls: Mapping[str, str] = field(default_factory=_empty_str_dict)
    role_providers: Mapping[str, str] = field(default_factory=_empty_str_dict)
    fallback_providers: tuple[str | None, ...] = ()
    instance_api_keys: Mapping[str, str] = field(default_factory=_empty_str_dict)
    instance_base_urls: Mapping[str, str] = field(default_factory=_empty_str_dict)
    instance_wire_formats: Mapping[str, str] = field(default_factory=_empty_str_dict)
    instance_provider_types: Mapping[str, str] = field(default_factory=_empty_str_dict)
    instance_extra_headers: Mapping[str, Mapping[str, str]] = field(
        default_factory=_empty_headers_dict
    )
    vision_capabilities: Mapping[str, bool] = field(default_factory=dict)  # pyright: ignore[reportUnknownVariableType]
    pdf_capabilities: Mapping[str, bool] = field(default_factory=dict)  # pyright: ignore[reportUnknownVariableType]


@dataclass(frozen=True, slots=True)
class _RouterSnapshot:
    config: RouterConfig
    router: Any
    effective_roles: dict[str, str]


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        mapping = cast(Mapping[str, Any], obj)
        return mapping.get(name)
    return getattr(obj, name, None)


def _extract_choice_content(payload: Any, container_field: str) -> str:
    """Extract text content from choices[0].<delta|message>.content."""
    choices = _field(payload, "choices")
    if not isinstance(choices, list) or not choices:
        return ""
    typed_choices = cast(list[Any], choices)
    container = _field(typed_choices[0], container_field)
    if container is None:
        return ""
    content = _field(container, "content")
    return content if isinstance(content, str) else ""


def _extract_delta_tool_calls(payload: Any) -> list[Any]:
    """Extract streamed tool_calls delta list from choices[0].delta.tool_calls."""
    choices = _field(payload, "choices")
    if not isinstance(choices, list) or not choices:
        return []
    typed_choices = cast(list[Any], choices)
    delta = _field(typed_choices[0], "delta")
    if delta is None:
        return []
    tool_calls = _field(delta, "tool_calls")
    return cast(list[Any], tool_calls) if isinstance(tool_calls, list) else []


def infer_provider_from_model(model_id: str) -> str | None:
    """Extract the canonical provider prefix from a LiteLLM model ID (e.g. 'openai/gpt-4o')."""
    cleaned = model_id.strip()
    if "/" in cleaned:
        prefix = cleaned.split("/", 1)[0].strip().lower()
        if prefix in {"openai", "anthropic", "gemini", "openrouter", "ollama"}:
            return prefix
        if prefix == "ollama_chat":
            return "ollama"
    lowered = cleaned.lower()
    if lowered.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-")):
        return "openai"
    if lowered.startswith("claude-"):
        return "anthropic"
    if lowered.startswith("gemini-"):
        return "gemini"
    return None


def _strip_provider_prefix(model_id: str) -> str:
    cleaned = model_id.strip().lower()
    if "/" in cleaned:
        return cleaned.split("/", 1)[1]
    return cleaned


def model_supports_vision(model_id: str | None) -> bool:
    """Return True if LiteLLM's model capability registry reports vision support for model_id."""
    if not model_id or not model_id.strip():
        return False
    try:
        import litellm

        return bool(litellm.supports_vision(model=model_id.strip()))
    except Exception:
        return False


def model_supports_pdf(model_id: str | None) -> bool:
    """Return True if LiteLLM's registry reports native PDF input support for model_id."""
    if not model_id or not model_id.strip():
        return False
    try:
        import litellm

        return bool(litellm.supports_pdf_input(model=model_id.strip()))
    except Exception:
        return False


def resolve_pdf_capability(
    model_id: str | None,
    reported: Mapping[str, bool] | None = None,
) -> bool:
    """Resolve whether a model accepts native PDF file blocks."""
    if not model_id or not model_id.strip():
        return False
    cleaned = model_id.strip()
    if reported:
        value = reported.get(cleaned)
        if isinstance(value, bool):
            return value
    return model_supports_pdf(cleaned)


def _registry_knows_model(model_id: str) -> bool:
    """Return True when LiteLLM's registry has an entry for the model (vision support or not)."""
    import litellm

    known = cast(dict[str, Any], litellm.model_cost)  # pyright: ignore[reportUnknownMemberType]
    if model_id in known:
        return True
    if "/" not in model_id:
        return False
    prefix, bare = model_id.split("/", 1)
    provider_models = litellm.models_by_provider.get(prefix.lower())
    if provider_models is None:
        return False
    return bare in provider_models or f"{prefix}/{bare}" in provider_models


def registry_vision_capability(model_id: str | None) -> bool | None:
    """Tri-state vision capability from LiteLLM's registry.

    Returns True/False when the registry knows the model, and None when the
    registry has no entry for it (unknown capability, e.g. a newer model ID or a
    provider-specific model name that LiteLLM does not track).
    """
    if not model_id or not model_id.strip():
        return None
    cleaned = model_id.strip()
    if model_supports_vision(cleaned):
        return True
    try:
        return False if _registry_knows_model(cleaned) else None
    except Exception:
        return None


def resolve_vision_capability(
    model_id: str | None,
    reported: Mapping[str, bool] | None = None,
) -> bool | None:
    """Resolve a model's vision capability.

    Provider-reported capabilities (e.g. OpenRouter's ``input_modalities``) are
    authoritative; otherwise LiteLLM's registry decides, and unknown models stay
    unknown (``None``) instead of being assumed text-only.
    """
    if not model_id or not model_id.strip():
        return None
    cleaned = model_id.strip()
    if reported:
        value = reported.get(cleaned)
        if isinstance(value, bool):
            return value
    return registry_vision_capability(cleaned)


def _is_fallback_model(
    primary_model: str,
    observed_model: str | None,
    *,
    observed_provider: str | None = None,
) -> bool:
    """Return True when the observed completion model/provider differs from the primary config."""
    if not primary_model:
        return False
    primary_provider = infer_provider_from_model(primary_model)
    effective_observed_provider = observed_provider or (
        infer_provider_from_model(observed_model)
        if observed_model and "/" in observed_model
        else None
    )
    if (
        primary_provider is not None
        and effective_observed_provider is not None
        and primary_provider != effective_observed_provider
    ):
        return True
    if not observed_model:
        return False
    primary_norm = primary_model.strip().lower()
    observed_norm = observed_model.strip().lower()
    if observed_norm == primary_norm:
        return False
    primary_bare = _strip_provider_prefix(primary_norm)
    observed_bare = _strip_provider_prefix(observed_norm)
    if observed_bare == primary_bare:
        return False
    # Dated snapshot of the same model (e.g. gpt-4o -> gpt-4o-2024-08-06) is not a fallback
    return not observed_bare.startswith(f"{primary_bare}-20")


def _default_router_factory(
    model_list: list[dict[str, Any]],
    fallbacks: list[dict[str, list[str]]],
) -> Any:
    from litellm.router import Router

    return Router(model_list=model_list, fallbacks=fallbacks)


def litellm_model_for_wire_format(model_id: str, wire_format: str | None) -> str:
    """Resolve the LiteLLM model identifier for a provider-native model ID and wire format."""
    cleaned = model_id.strip()
    if not cleaned or not wire_format:
        return cleaned
    wf = wire_format.strip().lower()
    if wf == "openai_compatible":
        if cleaned.startswith("openai/"):
            return cleaned
        return f"openai/{cleaned}"
    if wf == "anthropic":
        if cleaned.startswith("anthropic/"):
            return cleaned
        return f"anthropic/{cleaned}"
    if wf == "gemini":
        if cleaned.startswith("gemini/"):
            return cleaned
        if cleaned.startswith("models/"):
            cleaned = cleaned.removeprefix("models/")
        return f"gemini/{cleaned}"
    if wf == "openrouter":
        if cleaned.startswith("openrouter/"):
            return cleaned
        return f"openrouter/{cleaned}"
    if wf == "ollama":
        if cleaned.startswith(("ollama/", "ollama_chat/")):
            return cleaned
        return f"ollama/{cleaned}"
    return cleaned


def _build_litellm_params(
    model_id: str,
    api_keys: Mapping[str, str],
    base_urls: Mapping[str, str],
    *,
    provider_instance_id: str | None = None,
    instance_api_keys: Mapping[str, str] = {},
    instance_base_urls: Mapping[str, str] = {},
    instance_wire_formats: Mapping[str, str] = {},
    instance_extra_headers: Mapping[str, Mapping[str, str]] = {},
) -> dict[str, Any]:
    wire_format = instance_wire_formats.get(provider_instance_id) if provider_instance_id else None
    resolved_model = litellm_model_for_wire_format(model_id, wire_format)
    params: dict[str, Any] = {"model": resolved_model}
    if provider_instance_id:
        inst_key = instance_api_keys.get(provider_instance_id)
        if inst_key:
            params["api_key"] = inst_key
        inst_url = instance_base_urls.get(provider_instance_id)
        if inst_url:
            params["api_base"] = inst_url
        inst_headers = instance_extra_headers.get(provider_instance_id)
        if inst_headers:
            params["extra_headers"] = dict(inst_headers)
        # Keyless OpenAI-compatible local/custom servers still require a non-empty api_key
        # string for the underlying OpenAI SDK client when api_base is configured.
        if wire_format == "openai_compatible" and "api_base" in params and "api_key" not in params:
            params["api_key"] = "purrcy-no-key"
        if "api_key" in params or "api_base" in params or "extra_headers" in params or wire_format:
            return params

    provider = infer_provider_from_model(model_id)
    if provider is not None:
        api_key = api_keys.get(provider)
        if api_key:
            params["api_key"] = api_key
        base_url = base_urls.get(provider)
        if base_url:
            params["api_base"] = base_url
    return params


class LiteLLMRouter:
    """In-process LiteLLM Router implementing the Host Node LLMRouter protocol.

    Supports atomic hot-rebuilding via ``configure(...)``. Active ``complete`` and
    ``stream_complete`` calls pin the snapshot captured at Turn start so changes
    always take effect on the next Turn and never mid-Turn.
    """

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        config: HostConfig | None = None,
        router_factory: RouterFactory | None = None,
    ) -> None:
        self._env = env
        self._config = config
        self._router_factory: RouterFactory = router_factory or _default_router_factory
        self._configured: RouterConfig | None = None
        self._snapshot: _RouterSnapshot | None = None
        self._capability_prober: VisionCapabilityProber | None = None
        self._probed_models: set[str] = set()

    def _resolve_boot_config(self) -> HostConfig:
        if self._config is not None:
            return self._config
        paths = resolve_paths(self._env)
        return load_config_readonly(paths.config_file, env=self._env)

    def configure(self, router_config: RouterConfig) -> None:
        """Atomically rebuild and swap the active router snapshot for subsequent Turns."""
        self._configured = router_config
        chat_model = router_config.roles.get("chat", "").strip()
        if not chat_model:
            self._snapshot = None
            return
        self._snapshot = self._build_snapshot(router_config)

    def _build_snapshot(self, cfg: RouterConfig) -> _RouterSnapshot:
        primary = cfg.roles.get("chat", "").strip()
        if not primary:
            raise RuntimeError(
                "No LLM model is configured. Configure a provider and default chat model "
                "in Settings."
            )

        all_roles: list[str] = list(MODEL_ROLES)
        for extra_role in cfg.roles:
            if extra_role not in all_roles:
                all_roles.append(extra_role)

        effective_roles: dict[str, str] = {}
        model_list: list[dict[str, Any]] = []
        chat_instance_id = cfg.role_providers.get("chat")
        for role in all_roles:
            override = cfg.roles.get(role, "").strip()
            resolved = override or primary
            effective_roles[role] = resolved
            role_instance_id = cfg.role_providers.get(role) if override else chat_instance_id
            model_list.append(
                {
                    "model_name": role,
                    "litellm_params": _build_litellm_params(
                        resolved,
                        cfg.api_keys,
                        cfg.base_urls,
                        provider_instance_id=role_instance_id,
                        instance_api_keys=cfg.instance_api_keys,
                        instance_base_urls=cfg.instance_base_urls,
                        instance_wire_formats=cfg.instance_wire_formats,
                        instance_extra_headers=cfg.instance_extra_headers,
                    ),
                }
            )

        fallback_names: list[str] = []
        for idx, fb_model in enumerate(cfg.fallback_models):
            cleaned_fb = fb_model.strip()
            if not cleaned_fb:
                continue
            fb_name = f"fallback_{idx}"
            fb_instance_id = (
                cfg.fallback_providers[idx] if idx < len(cfg.fallback_providers) else None
            )
            model_list.append(
                {
                    "model_name": fb_name,
                    "litellm_params": _build_litellm_params(
                        cleaned_fb,
                        cfg.api_keys,
                        cfg.base_urls,
                        provider_instance_id=fb_instance_id,
                        instance_api_keys=cfg.instance_api_keys,
                        instance_base_urls=cfg.instance_base_urls,
                        instance_wire_formats=cfg.instance_wire_formats,
                        instance_extra_headers=cfg.instance_extra_headers,
                    ),
                }
            )
            fallback_names.append(fb_name)

        fallback_specs: list[dict[str, list[str]]] = []
        if fallback_names:
            for role in all_roles:
                fallback_specs.append({role: list(fallback_names)})

        router = self._router_factory(model_list, fallback_specs)
        return _RouterSnapshot(
            config=cfg,
            router=router,
            effective_roles=effective_roles,
        )

    def _acquire_snapshot(self) -> _RouterSnapshot:
        if self._snapshot is not None:
            return self._snapshot
        if self._configured is not None:
            return self._build_snapshot(self._configured)

        boot = self._resolve_boot_config()
        fallback_cfg = RouterConfig(
            roles={"chat": boot.llm.default_chat_model.strip()},
            fallback_models=tuple(m.strip() for m in boot.llm.fallback_models if m.strip()),
        )
        snapshot = self._build_snapshot(fallback_cfg)
        self._snapshot = snapshot
        return snapshot

    def _resolve_role_name(self, role: str, snapshot: _RouterSnapshot) -> str:
        return role if role in snapshot.effective_roles else "chat"

    def effective_model_for_role(self, role: str) -> str | None:
        """Return the resolved model ID for a role (inheriting chat when unset), or None."""
        try:
            snapshot = self._acquire_snapshot()
        except Exception:
            return None
        resolved_role = self._resolve_role_name(role, snapshot)
        model = snapshot.effective_roles.get(resolved_role, "").strip()
        return model or None

    def has_explicit_role_override(self, role: str) -> bool:
        """Return True when the given role has an explicit non-empty model override configured."""
        if self._configured is not None:
            raw = self._configured.roles.get(role, "")
            return bool(raw.strip())
        if self._snapshot is not None:
            raw = self._snapshot.config.roles.get(role, "")
            return bool(raw.strip())
        return False

    def _reported_vision_capabilities(self) -> Mapping[str, bool]:
        if self._configured is not None:
            return self._configured.vision_capabilities
        if self._snapshot is not None:
            return self._snapshot.config.vision_capabilities
        return {}

    def _reported_pdf_capabilities(self) -> Mapping[str, bool]:
        if self._configured is not None:
            return self._configured.pdf_capabilities
        if self._snapshot is not None:
            return self._snapshot.config.pdf_capabilities
        return {}

    def supports_pdf(self, model_id: str | None) -> bool:
        """Return True when the model is known to accept native PDF file inputs."""
        return resolve_pdf_capability(model_id, self._reported_pdf_capabilities())

    def vision_capability(self, model_id: str | None) -> bool | None:
        """Tri-state vision capability of a model: True, False, or None when unknown.

        Provider-reported capabilities win over LiteLLM's registry, which does
        not know newer or provider-specific model IDs (e.g. an OpenRouter model
        that has been released after the installed LiteLLM version).
        """
        return resolve_vision_capability(model_id, self._reported_vision_capabilities())

    def supports_vision(self, model_id: str | None) -> bool:
        """Return True only when the model is known to accept image inputs."""
        return self.vision_capability(model_id) is True

    def set_vision_capability_prober(self, prober: VisionCapabilityProber | None) -> None:
        """Register an async hook that learns provider-reported capabilities."""
        self._capability_prober = prober

    async def ensure_vision_capability(self, model_ids: Sequence[str]) -> None:
        """Learn provider-reported vision capabilities for models without provider data."""
        if self._capability_prober is None:
            return
        reported = self._reported_vision_capabilities()
        candidates = [
            model_id
            for model_id in dict.fromkeys(m for m in model_ids if m)
            if model_id not in reported and model_id not in self._probed_models
        ]
        if not candidates:
            return
        try:
            probed = await self._capability_prober(candidates)
        except Exception:
            return
        if not probed:
            return
        self._probed_models.update(probed.keys())
        merged = {**reported, **probed}
        if self._configured is not None:
            self.configure(replace(self._configured, vision_capabilities=merged))

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        snapshot = self._acquire_snapshot()
        model_name = self._resolve_role_name(role, snapshot)
        response = await snapshot.router.acompletion(
            model=model_name,
            messages=messages,
            stream=False,
        )
        return _extract_choice_content(response, "message")

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        snapshot = self._acquire_snapshot()
        model_name = self._resolve_role_name(role, snapshot)
        stream = await snapshot.router.acompletion(
            model=model_name,
            messages=messages,
            stream=True,
        )
        async for chunk in cast(AsyncIterator[Any], stream):
            delta = _extract_choice_content(chunk, "delta")
            if delta:
                yield delta

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        snapshot = self._acquire_snapshot()
        model_name = self._resolve_role_name(role, snapshot)
        primary_model = snapshot.effective_roles.get(model_name, "")
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = tools
        stream = await snapshot.router.acompletion(**kwargs)

        pending_calls: dict[int, dict[str, str]] = {}
        observed_model: str | None = None
        observed_provider: str | None = None
        prompt_tokens: int | None = None
        completion_tokens: int | None = None

        async for chunk in cast(AsyncIterator[Any], stream):
            chunk_model = _field(chunk, "model")
            if isinstance(chunk_model, str) and chunk_model.strip():
                observed_model = chunk_model.strip()

            hidden = _field(chunk, "_hidden_params")
            if hidden is not None:
                hidden_provider = _field(hidden, "custom_llm_provider")
                if isinstance(hidden_provider, str) and hidden_provider.strip():
                    observed_provider = hidden_provider.strip().lower()

            usage = _field(chunk, "usage")
            if usage is not None:
                pt = _field(usage, "prompt_tokens")
                ct = _field(usage, "completion_tokens")
                if isinstance(pt, int):
                    prompt_tokens = pt
                if isinstance(ct, int):
                    completion_tokens = ct

            delta_text = _extract_choice_content(chunk, "delta")
            if delta_text:
                yield LLMTextDelta(delta=delta_text)

            for tc in _extract_delta_tool_calls(chunk):
                raw_index = _field(tc, "index")
                idx = int(raw_index) if isinstance(raw_index, int) else len(pending_calls)
                entry = pending_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                tc_id = _field(tc, "id")
                if isinstance(tc_id, str) and tc_id:
                    entry["id"] = tc_id
                fn = _field(tc, "function")
                if fn is not None:
                    fn_name = _field(fn, "name")
                    if isinstance(fn_name, str) and fn_name:
                        entry["name"] += fn_name
                    fn_args = _field(fn, "arguments")
                    if isinstance(fn_args, str) and fn_args:
                        entry["arguments"] += fn_args

        for idx in sorted(pending_calls):
            entry = pending_calls[idx]
            if not entry["name"]:
                continue
            call_id = entry["id"] or f"call_{idx}"
            yield LLMToolCall(
                call_id=call_id,
                name=entry["name"],
                arguments=entry["arguments"] or "{}",
            )

        resolved_model = observed_model or primary_model or None
        fallback_used = _is_fallback_model(
            primary_model,
            observed_model,
            observed_provider=observed_provider,
        )
        resolved_provider = observed_provider or (
            infer_provider_from_model(resolved_model) if resolved_model else None
        )
        yield LLMStepMetadata(
            model_provider=resolved_provider,
            model_id=resolved_model,
            fallback_used=fallback_used,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
