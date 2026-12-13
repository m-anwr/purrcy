"""Injectable Host Node dependency protocols and production wiring."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class LLMRouter(Protocol):
    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str: ...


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
    """Production LLM router seam (wired to LiteLLM in Issue 14)."""

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        raise NotImplementedError("LLM provider routing is not yet configured")


class ProductionEmbedder:
    """Production local embedder seam (wired to fastembed in Issue 18)."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError("Local fastembed embedder is not yet initialized")


class ProductionSecretStore:
    """Production Linux SecretStore seam (wired to keyring/vault in Issue 11)."""

    def get(self, key: str) -> str | None:
        raise NotImplementedError("Linux SecretStore backend is not yet initialized")

    def set(self, key: str, value: str) -> None:
        raise NotImplementedError("Linux SecretStore backend is not yet initialized")

    def delete(self, key: str) -> None:
        raise NotImplementedError("Linux SecretStore backend is not yet initialized")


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
    return HostNodeDeps(
        llm_router=ProductionLLMRouter(),
        embedder=ProductionEmbedder(),
        secret_store=ProductionSecretStore(),
        tunnel_provider=ProductionTunnelProvider(),
        env=os.environ if env is None else env,
    )
