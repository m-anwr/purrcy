"""Injectable Host Node dependency protocols and production wiring."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from purrcy.browser_handoff import HeadedBrowserLauncher
from purrcy.llm import LiteLLMRouter, LLMStreamItem
from purrcy.mcp_client import McpClientManagerProtocol
from purrcy.providers import HttpProviderDiscoveryClient, ProviderDiscoveryClient
from purrcy.push import NotificationTransport


@runtime_checkable
class LLMRouter(Protocol):
    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str: ...

    def stream_complete(self, role: str, messages: list[dict[str, Any]]) -> AsyncIterator[str]: ...


@runtime_checkable
class ToolCapableLLMRouter(Protocol):
    def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]: ...


@runtime_checkable
class Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


@runtime_checkable
class SecretStore(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> None: ...


@runtime_checkable
class TunnelProvider(Protocol):
    @property
    def public_url(self) -> str | None: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def ready(self) -> bool: ...


class ProductionLLMRouter(LiteLLMRouter):
    """Production in-process LiteLLM router seam."""


class ProductionEmbedder:
    """Production embedder delegating to local CPU fastembed or pinned LiteLLM aembedding."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        self._env = os.environ if env is None else env
        self._secret_store = secret_store
        self._delegate: Any = None

    def _resolve(self) -> Any:
        if self._delegate is not None:
            return self._delegate
        from purrcy.config import load_config_readonly
        from purrcy.llm import infer_provider_from_model
        from purrcy.paths import resolve_paths
        from purrcy.tier2_memory import (
            FastEmbedEmbedder,
            LiteLLMEmbedder,
            resolve_embedding_provider,
        )

        paths = resolve_paths(self._env)
        config = load_config_readonly(paths.config_file, env=self._env)
        provider = resolve_embedding_provider(
            config.memory.embedding_model,
            config.memory.embedding_provider,
        )
        if provider == "litellm":
            api_key: str | None = None
            if self._secret_store is not None:
                inferred = infer_provider_from_model(config.memory.embedding_model)
                if inferred is not None:
                    api_key = self._secret_store.get(f"provider:{inferred}:api_key")
            self._delegate = LiteLLMEmbedder(
                model_name=config.memory.embedding_model,
                api_key=api_key,
            )
        else:
            self._delegate = FastEmbedEmbedder(
                model_name=config.memory.embedding_model,
                cache_dir=paths.fastembed_cache_dir,
            )
        return self._delegate

    @property
    def model_name(self) -> str:
        return str(self._resolve().model_name)

    @property
    def dimension(self) -> int | None:
        raw = getattr(self._resolve(), "dimension", None)
        return int(raw) if isinstance(raw, int) else None

    @property
    def ready(self) -> bool:
        return bool(getattr(self._resolve(), "ready", False))

    async def warmup(self) -> None:
        await self._resolve().warmup()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        result: list[list[float]] = await self._resolve().embed(texts)
        return result


class ProductionSecretStore:
    """Production Linux SecretStore delegating to keyring or encrypted 0600 vault."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = os.environ if env is None else env
        self._delegate: SecretStore | None = None

    def _resolve(self) -> SecretStore:
        if self._delegate is not None:
            return self._delegate
        from purrcy.config import load_config_readonly
        from purrcy.paths import resolve_paths
        from purrcy.secrets import EncryptedVaultSecretStore, KeyringSecretStore

        paths = resolve_paths(self._env)
        config = load_config_readonly(paths.config_file, env=self._env)
        if config.security.secret_store == "vault":
            self._delegate = EncryptedVaultSecretStore(
                vault_path=paths.data_dir / "vault.enc",
                env=self._env,
            )
        else:
            self._delegate = KeyringSecretStore()
        return self._delegate

    def get(self, key: str) -> str | None:
        return self._resolve().get(key)

    def set(self, key: str, value: str) -> None:
        self._resolve().set(key, value)

    def delete(self, key: str) -> None:
        self._resolve().delete(key)


class ProductionTunnelProvider:
    """Production tunnel provider delegating to the configured v1 TunnelProvider adapter."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        self._env = os.environ if env is None else env
        self._secret_store = secret_store
        self._delegate: TunnelProvider | None = None

    def _resolve(self) -> TunnelProvider:
        if self._delegate is not None:
            return self._delegate
        from purrcy.config import load_config_readonly
        from purrcy.paths import resolve_paths
        from purrcy.tunnels import (
            CloudflaredNamedTunnelProvider,
            CloudflaredQuickTunnelProvider,
            NoneTunnelProvider,
            TailscaleFunnelTunnelProvider,
        )

        paths = resolve_paths(self._env)
        config = load_config_readonly(paths.config_file, env=self._env)
        provider_name = config.tunnel.provider
        if provider_name == "cloudflared_named":
            self._delegate = CloudflaredNamedTunnelProvider(
                secret_store=self._secret_store,
                env=self._env,
                public_url=config.tunnel.public_url or None,
            )
        elif provider_name == "cloudflared_quick":
            target_url = f"http://{config.server.host}:{config.server.port}"
            self._delegate = CloudflaredQuickTunnelProvider(
                target_url=target_url,
                env=self._env,
            )
        elif provider_name == "tailscale_funnel":
            self._delegate = TailscaleFunnelTunnelProvider(
                local_port=config.server.port,
                env=self._env,
            )
        else:
            self._delegate = NoneTunnelProvider()
        return self._delegate

    @property
    def public_url(self) -> str | None:
        if self._delegate is None:
            return None
        return self._delegate.public_url

    async def start(self) -> None:
        await self._resolve().start()

    async def stop(self) -> None:
        if self._delegate is not None:
            await self._delegate.stop()

    async def ready(self) -> bool:
        if self._delegate is None:
            return False
        return await self._delegate.ready()


@dataclass(slots=True)
class HostNodeDeps:
    llm_router: LLMRouter
    embedder: Embedder
    secret_store: SecretStore
    tunnel_provider: TunnelProvider
    env: Mapping[str, str] | None = None
    provider_discovery: ProviderDiscoveryClient | None = None
    approval_timeout_seconds: float = 300.0
    mcp_client_manager: McpClientManagerProtocol | None = None
    headed_browser_launcher: HeadedBrowserLauncher | None = None
    push_transport: NotificationTransport | None = None
    routine_clock: Callable[[], datetime] | None = None
    reminder_clock: Callable[[], datetime] | None = None


def build_production_deps(env: Mapping[str, str] | None = None) -> HostNodeDeps:
    """Wire real production implementations; never accepts a fake-LLM env toggle."""
    resolved_env = os.environ if env is None else env
    secret_store = ProductionSecretStore(env=resolved_env)
    return HostNodeDeps(
        llm_router=ProductionLLMRouter(env=resolved_env),
        embedder=ProductionEmbedder(env=resolved_env, secret_store=secret_store),
        secret_store=secret_store,
        tunnel_provider=ProductionTunnelProvider(env=resolved_env, secret_store=secret_store),
        env=resolved_env,
        provider_discovery=HttpProviderDiscoveryClient(),
    )
