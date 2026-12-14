"""In-process LiteLLM router behind the injectable LLMRouter protocol."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any, cast

from purrcy.config import HostConfig, load_config_readonly
from purrcy.paths import resolve_paths


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        mapping = cast(Mapping[str, Any], obj)
        return mapping.get(name)
    return getattr(obj, name, None)


def _extract_chunk_delta(chunk: Any) -> str:
    """Extract text delta from a LiteLLM streaming chunk object or dict."""
    choices = _field(chunk, "choices")
    if not isinstance(choices, list) or not choices:
        return ""
    typed_choices = cast(list[Any], choices)
    delta = _field(typed_choices[0], "delta")
    if delta is None:
        return ""
    content = _field(delta, "content")
    return content if isinstance(content, str) else ""


def _extract_completion_text(response: Any) -> str:
    """Extract text content from a non-streaming LiteLLM completion response."""
    choices = _field(response, "choices")
    if not isinstance(choices, list) or not choices:
        return ""
    typed_choices = cast(list[Any], choices)
    message = _field(typed_choices[0], "message")
    if message is None:
        return ""
    content = _field(message, "content")
    return content if isinstance(content, str) else ""


class LiteLLMRouter:
    """In-process LiteLLM Router implementing the Host Node LLMRouter protocol."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        config: HostConfig | None = None,
    ) -> None:
        self._env = env
        self._config = config
        self._router: Any | None = None
        self._configured_signature: tuple[str, tuple[str, ...]] | None = None

    def _resolve_config(self) -> HostConfig:
        if self._config is not None:
            return self._config
        paths = resolve_paths(self._env)
        return load_config_readonly(paths.config_file, env=self._env)

    def _ensure_router(self) -> tuple[Any, str]:
        cfg = self._resolve_config()
        primary = cfg.llm.default_chat_model.strip()
        fallbacks = tuple(m.strip() for m in cfg.llm.fallback_models if m.strip())
        if not primary:
            raise RuntimeError(
                "No LLM model is configured. Configure a provider and default chat model "
                "in Settings."
            )

        signature = (primary, fallbacks)
        if self._router is None or self._configured_signature != signature:
            from litellm.router import Router

            model_list: list[dict[str, Any]] = [
                {
                    "model_name": "chat",
                    "litellm_params": {"model": primary},
                }
            ]
            fallback_specs: list[dict[str, list[str]]] = []
            fallback_names: list[str] = []
            for idx, fb_model in enumerate(fallbacks):
                fb_name = f"fallback_{idx}"
                model_list.append(
                    {
                        "model_name": fb_name,
                        "litellm_params": {"model": fb_model},
                    }
                )
                fallback_names.append(fb_name)
            if fallback_names:
                fallback_specs.append({"chat": fallback_names})

            self._router = Router(
                model_list=model_list,
                fallbacks=fallback_specs,
            )
            self._configured_signature = signature

        return self._router, "chat"

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        router, model_name = self._ensure_router()
        _ = role
        response = await router.acompletion(
            model=model_name,
            messages=messages,
            stream=False,
        )
        return _extract_completion_text(response)

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        router, model_name = self._ensure_router()
        _ = role
        stream = await router.acompletion(
            model=model_name,
            messages=messages,
            stream=True,
        )
        async for chunk in cast(AsyncIterator[Any], stream):
            delta = _extract_chunk_delta(chunk)
            if delta:
                yield delta
