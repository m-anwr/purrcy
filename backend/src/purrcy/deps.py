"""Injectable Host Node dependency protocols and production wiring."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class LLMRouter(Protocol):
    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str: ...

    def stream_complete(self, role: str, messages: list[dict[str, Any]]) -> AsyncIterator[str]: ...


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
    public_url: str | None

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def ready(self) -> bool: ...


class ProductionLLMRouter:
    """Production in-process LiteLLM router seam."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        from purrcy.llm import LiteLLMRouter

        self._delegate = LiteLLMRouter(env=env)

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return await self._delegate.complete(role, messages)

    def stream_complete(self, role: str, messages: list[dict[str, Any]]) -> AsyncIterator[str]:
        return self._delegate.stream_complete(role, messages)


class ProductionEmbedder:
    """Production local embedder seam (wired to fastembed in Issue 18)."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError("Local fastembed embedder is not yet initialized")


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
    """Production tunnel supervision seam (local-only until Issue 19 adapters)."""

    public_url: str | None = None

    async def start(self) -> None:
        self.public_url = None

    async def stop(self) -> None:
        self.public_url = None

    async def ready(self) -> bool:
        return True


@dataclass(slots=True)
class HostNodeDeps:
    llm_router: LLMRouter
    embedder: Embedder
    secret_store: SecretStore
    tunnel_provider: TunnelProvider
    env: Mapping[str, str] | None = None


def build_production_deps(env: Mapping[str, str] | None = None) -> HostNodeDeps:
    """Wire real production implementations; never accepts a fake-LLM env toggle."""
    resolved_env = os.environ if env is None else env
    return HostNodeDeps(
        llm_router=ProductionLLMRouter(env=resolved_env),
        embedder=ProductionEmbedder(),
        secret_store=ProductionSecretStore(env=resolved_env),
        tunnel_provider=ProductionTunnelProvider(),
        env=resolved_env,
    )
