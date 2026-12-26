"""Tests for create_app(deps=...) seam, GET /api/health, and deterministic contract export."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from asgi_lifespan import LifespanManager

from purrcy import PROTOCOL_VERSION, __version__
from purrcy.app import create_app
from purrcy.contracts import (
    ClientEvent,
    MascotState,
    ServerEvent,
    export_contracts,
    validate_mascot_manifest,
)
from purrcy.deps import (
    HostNodeDeps,
    ProductionEmbedder,
    ProductionLLMRouter,
    ProductionSecretStore,
    ProductionTunnelProvider,
    build_production_deps,
)
from purrcy.lock import InstanceLockError


class FakeLLMRouter:
    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return f"fake:{role}:{len(messages)}"

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield f"fake:{role}:{len(messages)}"


class FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0, 0.0, 0.0] for _ in texts]


class InMemorySecretStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


class FakeTunnelProvider:
    public_url: str | None = None

    async def start(self) -> None:
        self.public_url = "https://fake.trycloudflare.com"

    async def stop(self) -> None:
        self.public_url = None

    async def ready(self) -> bool:
        return self.public_url is not None


def _fake_deps(home: Path) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=FakeLLMRouter(),
        embedder=FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=FakeTunnelProvider(),
        env={"PURRCY_HOME": str(home)},
    )


class TestHostNodeAppFactory:
    async def test_health_endpoint_unauthenticated_and_minimal(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        app = create_app(deps=_fake_deps(home))

        async with LifespanManager(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/api/health")

        assert response.status_code == 200
        payload = response.json()
        assert payload == {
            "status": "ok",
            "version": __version__,
            "protocol_version": PROTOCOL_VERSION,
        }
        assert (home / "config.toml").exists()
        assert (home / "purrcy.db").exists()

    async def test_concurrent_host_node_startup_fails_fast_on_lock(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        app1 = create_app(deps=_fake_deps(home))
        app2 = create_app(deps=_fake_deps(home))

        async with LifespanManager(app1):
            with pytest.raises(InstanceLockError):
                async with LifespanManager(app2):
                    pass

    def test_production_deps_wire_real_implementations_and_ignore_fake_env_toggle(
        self, tmp_path: Path
    ) -> None:
        deps = build_production_deps(
            env={
                "PURRCY_HOME": str(tmp_path / "home"),
                "PURRCY_FAKE_LLM": "1",
                "FAKE_LLM": "true",
            }
        )
        assert isinstance(deps.llm_router, ProductionLLMRouter)
        assert isinstance(deps.embedder, ProductionEmbedder)
        assert isinstance(deps.secret_store, ProductionSecretStore)
        assert isinstance(deps.tunnel_provider, ProductionTunnelProvider)


class TestContractExport:
    def test_exports_deterministic_openapi_and_ws_schemas(self, tmp_path: Path) -> None:
        out_a = tmp_path / "a"
        out_b = tmp_path / "b"

        export_contracts(out_a)
        export_contracts(out_b)

        openapi_a = (out_a / "openapi.json").read_text(encoding="utf-8")
        openapi_b = (out_b / "openapi.json").read_text(encoding="utf-8")
        ws_a = (out_a / "ws-events.schema.json").read_text(encoding="utf-8")
        ws_b = (out_b / "ws-events.schema.json").read_text(encoding="utf-8")

        assert openapi_a == openapi_b
        assert ws_a == ws_b

        openapi = json.loads(openapi_a)
        assert openapi["openapi"].startswith("3.1")
        assert "/api/health" in openapi["paths"]

        schemas = openapi["components"]["schemas"]
        assert "MascotState" in schemas
        assert "ClientEvent" in schemas
        assert "ServerEvent" in schemas
        assert set(schemas["MascotState"]["enum"]) == {state.value for state in MascotState}
        assert set(schemas["MascotState"]["enum"]) == {
            "greeting",
            "thinking",
            "executing",
            "alert",
            "completed",
            "dozing",
            "embarrassed",
        }

        ws_schema = json.loads(ws_a)
        assert "$defs" in ws_schema
        ws_text = json.dumps(ws_schema)
        for event_type in (
            "auth.hello",
            "prompt.send",
            "turn.cancel",
            "approval.respond",
            "handoff.action",
            "ping",
            "session.snapshot",
            "status.update",
            "token.delta",
            "timeline.message",
            "approval.request",
            "approval.resolved",
            "turn.error",
            "pong",
            "notification.deliver",
        ):
            assert event_type in ws_text

        approval_props = schemas["PendingApprovalSnapshot"]["properties"]
        assert "kind" in approval_props
        assert "handoff_state" in approval_props
        assert "handoff_error" in approval_props
        assert "HandoffActionEvent" in schemas

        # Sanity-check discriminated unions are importable and usable
        assert ClientEvent is not None
        assert ServerEvent is not None


class TestMascotManifestValidation:
    def test_validates_committed_mascot_manifest(self) -> None:
        manifest_path = (
            Path(__file__).resolve().parents[2] / "assets" / "mascot" / "exported" / "manifest.json"
        )
        validate_mascot_manifest(manifest_path)

    def test_rejects_missing_or_empty_mascot_asset(self, tmp_path: Path) -> None:
        states: dict[str, dict[str, str]] = {}
        for state in MascotState:
            webp = f"{state.value}.webp"
            png = f"{state.value}.png"
            (tmp_path / webp).write_bytes(b"RIFF")
            (tmp_path / png).write_bytes(b"\x89PNG")
            states[state.value] = {"webp": webp, "png": png}

        # Truncate one asset to 0 bytes
        (tmp_path / "greeting.webp").write_bytes(b"")
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(json.dumps({"states": states}), encoding="utf-8")

        with pytest.raises(ValueError, match="Missing or empty mascot asset"):
            validate_mascot_manifest(manifest_path)
