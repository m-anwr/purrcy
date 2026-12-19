"""Tests for multi-provider setup, write-only keys, model discovery, and role-based routing."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.contracts import ModelOption, ProviderType
from purrcy.deps import HostNodeDeps
from purrcy.llm import LiteLLMRouter, RouterConfig
from purrcy.secrets import InMemorySecretStore, SecretStoreError


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _FakeTunnelProvider:
    public_url: str | None = None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ready(self) -> bool:
        return True


class _LockedKeyringSecretStore:
    """SecretStore fake that permits JWT signing key but raises keyring_locked on provider keys."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        if key.startswith("provider:"):
            raise SecretStoreError(
                code="keyring_locked",
                message="Linux Secret Service keyring is locked.",
            )
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        if key.startswith("provider:"):
            raise SecretStoreError(
                code="keyring_locked",
                message="Linux Secret Service keyring is locked.",
            )
        self._data[key] = value

    def delete(self, key: str) -> None:
        if key.startswith("provider:"):
            raise SecretStoreError(
                code="keyring_locked",
                message="Linux Secret Service keyring is locked.",
            )
        self._data.pop(key, None)


class _FakeProviderDiscovery:
    def __init__(
        self,
        *,
        models_by_provider: dict[str, list[ModelOption]] | None = None,
        fail_providers: set[str] | None = None,
        verify_ok: bool = True,
    ) -> None:
        self.models_by_provider = models_by_provider or {}
        self.fail_providers = fail_providers or set()
        self.verify_ok = verify_ok
        self.list_calls: list[str] = []
        self.verify_calls: list[tuple[str, str | None, str | None]] = []

    async def list_models(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> list[ModelOption]:
        self.list_calls.append(provider_id)
        if provider_id in self.fail_providers:
            raise RuntimeError("Upstream models endpoint unavailable")
        return list(self.models_by_provider.get(provider_id, []))

    async def verify(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> tuple[bool, str, int | None]:
        self.verify_calls.append((provider_id, api_key, base_url))
        if not self.verify_ok:
            return False, "Invalid API key.", None
        models = self.models_by_provider.get(provider_id, [])
        return True, f"Connected to {provider_id}.", len(models)


class _FakeUnderlyingRouter:
    """Captures LiteLLM Router constructor kwargs and simulates streaming/fallbacks."""

    def __init__(
        self,
        *,
        model_list: list[dict[str, Any]],
        fallbacks: list[dict[str, list[str]]],
        chunks: list[str] | None = None,
        gate: asyncio.Event | None = None,
        first_chunk_sent: asyncio.Event | None = None,
    ) -> None:
        self.model_list = model_list
        self.fallbacks = fallbacks
        self.chunks = chunks or ["ok"]
        self.gate = gate
        self.first_chunk_sent = first_chunk_sent
        self.calls: list[tuple[str, bool]] = []

    async def acompletion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        stream: bool = False,
    ) -> Any:
        self.calls.append((model, stream))
        model_map = {
            entry["model_name"]: entry["litellm_params"]["model"] for entry in self.model_list
        }
        resolved = model_map.get(model, model)
        if not stream:
            return {"choices": [{"message": {"content": f"reply:{resolved}"}}]}

        async def _gen() -> AsyncIterator[dict[str, Any]]:
            for idx, chunk in enumerate(self.chunks):
                yield {"choices": [{"delta": {"content": f"{chunk}[{resolved}]"}}]}
                if idx == 0 and self.first_chunk_sent is not None:
                    self.first_chunk_sent.set()
                if idx == 0 and self.gate is not None:
                    await self.gate.wait()

        return _gen()


def _pair_device(client: Any, app: Any, name: str = "Desktop") -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": name})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestProviderKeyManagement:
    def test_write_only_key_crud_verify_and_secret_isolation(self, tmp_path: Path) -> None:
        secret_store = InMemorySecretStore(
            {
                "tunnel_token": "cf-secret-tunnel-token",
            }
        )
        discovery = _FakeProviderDiscovery(
            models_by_provider={
                "openai": [
                    ModelOption(id="openai/gpt-4o", label="gpt-4o"),
                    ModelOption(id="openai/gpt-4o-mini", label="gpt-4o-mini"),
                ]
            }
        )
        deps = HostNodeDeps(
            llm_router=LiteLLMRouter(env={"PURRCY_HOME": str(tmp_path / "home")}),
            embedder=_FakeEmbedder(),
            secret_store=secret_store,
            tunnel_provider=_FakeTunnelProvider(),
            provider_discovery=discovery,
            env={"PURRCY_HOME": str(tmp_path / "home")},
        )
        app = create_app(deps=deps)

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app)

            # Unauthenticated access is rejected
            assert client.get("/api/providers").status_code == 401

            # Initial state: no configured providers
            initial = client.get("/api/providers", headers=_auth_headers(token))
            assert initial.status_code == 200
            initial_body = initial.json()
            assert initial_body["has_configured_provider"] is False
            assert all(not p["configured"] for p in initial_body["providers"])

            # Save OpenAI API key via write-only endpoint
            raw_key = "sk-proj-supersecret-4f9a"
            put_resp = client.put(
                "/api/providers/openai/key",
                headers=_auth_headers(token),
                json={"api_key": raw_key},
            )
            assert put_resp.status_code == 200
            put_body = put_resp.json()
            assert put_body["id"] == "openai"
            assert put_body["configured"] is True
            assert put_body["masked_suffix"] == "••••4f9a"
            assert raw_key not in put_resp.text
            assert secret_store.get("provider:openai:api_key") == raw_key

            # GET /api/providers reflects configured status & masked suffix, never raw key
            listed = client.get("/api/providers", headers=_auth_headers(token))
            assert listed.status_code == 200
            assert raw_key not in listed.text
            assert "cf-secret-tunnel-token" not in listed.text
            assert listed.json()["has_configured_provider"] is True
            openai_info = next(p for p in listed.json()["providers"] if p["id"] == "openai")
            assert openai_info["configured"] is True
            assert openai_info["masked_suffix"] == "••••4f9a"

            # Verify stored key without re-sending raw key
            verify_resp = client.post(
                "/api/providers/openai/verify",
                headers=_auth_headers(token),
                json={},
            )
            assert verify_resp.status_code == 200
            assert verify_resp.json()["ok"] is True
            assert verify_resp.json()["model_count"] == 2
            assert discovery.verify_calls[-1] == ("openai", raw_key, None)

            # Unknown provider / attempt to access tunnel or JWT secrets is rejected with 404
            for forbidden in ("jwt_signing_key", "tunnel_token", "../jwt_signing_key"):
                bad = client.get(
                    f"/api/providers/{forbidden}/models",
                    headers=_auth_headers(token),
                )
                assert bad.status_code in (404, 422)

            # Delete key removes it from SecretStore
            del_resp = client.delete(
                "/api/providers/openai/key",
                headers=_auth_headers(token),
            )
            assert del_resp.status_code == 200
            assert del_resp.json()["configured"] is False
            assert del_resp.json()["masked_suffix"] is None
            assert secret_store.get("provider:openai:api_key") is None

    def test_multiple_named_instances_of_same_provider_route_distinct_keys(
        self, tmp_path: Path
    ) -> None:
        built_routers: list[_FakeUnderlyingRouter] = []

        def _factory(
            model_list: list[dict[str, Any]], fallbacks: list[dict[str, list[str]]]
        ) -> _FakeUnderlyingRouter:
            r = _FakeUnderlyingRouter(model_list=model_list, fallbacks=fallbacks)
            built_routers.append(r)
            return r

        home = tmp_path / "home"
        secret_store = InMemorySecretStore()
        discovery = _FakeProviderDiscovery(
            models_by_provider={
                "openrouter": [
                    ModelOption(
                        id="openrouter/deepseek/deepseek-v4.1-flash", label="deepseek-v4.1"
                    ),
                ]
            }
        )
        deps = HostNodeDeps(
            llm_router=LiteLLMRouter(env={"PURRCY_HOME": str(home)}, router_factory=_factory),
            embedder=_FakeEmbedder(),
            secret_store=secret_store,
            tunnel_provider=_FakeTunnelProvider(),
            provider_discovery=discovery,
            env={"PURRCY_HOME": str(home)},
        )
        app = create_app(deps=deps)

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app)

            # Create two distinct OpenRouter instances with different names and keys
            or1 = client.post(
                "/api/providers",
                headers=_auth_headers(token),
                json={
                    "provider_type": "openrouter",
                    "name": "OpenRouter 1",
                    "api_key": "sk-or-key-1111",
                },
            )
            assert or1.status_code == 200
            or1_id = or1.json()["id"]
            assert or1.json()["name"] == "OpenRouter 1"
            assert or1.json()["provider_type"] == "openrouter"
            assert or1.json()["masked_suffix"] == "••••1111"

            or2 = client.post(
                "/api/providers",
                headers=_auth_headers(token),
                json={
                    "provider_type": "openrouter",
                    "name": "OpenRouter 2",
                    "api_key": "sk-or-key-2222",
                },
            )
            assert or2.status_code == 200
            or2_id = or2.json()["id"]
            assert or2_id != or1_id
            assert or2.json()["masked_suffix"] == "••••2222"

            # Route chat to OpenRouter 1 and fallback to OpenRouter 2
            upd = client.put(
                "/api/settings/model",
                headers=_auth_headers(token),
                json={
                    "roles": {"chat": "openrouter/deepseek/deepseek-v4.1-flash"},
                    "role_providers": {"chat": or1_id},
                    "fallback_models": ["openrouter/anthropic/claude-3.5-sonnet"],
                    "fallback_providers": [or2_id],
                },
            )
            assert upd.status_code == 200
            latest = built_routers[-1]
            entries = {e["model_name"]: e["litellm_params"] for e in latest.model_list}
            assert entries["chat"]["api_key"] == "sk-or-key-1111"
            assert entries["fallback_0"]["api_key"] == "sk-or-key-2222"

    def test_locked_keyring_returns_structured_503(self, tmp_path: Path) -> None:
        deps = HostNodeDeps(
            llm_router=LiteLLMRouter(env={"PURRCY_HOME": str(tmp_path / "home")}),
            embedder=_FakeEmbedder(),
            secret_store=_LockedKeyringSecretStore(),
            tunnel_provider=_FakeTunnelProvider(),
            provider_discovery=_FakeProviderDiscovery(),
            env={"PURRCY_HOME": str(tmp_path / "home")},
        )
        app = create_app(deps=deps)

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app)

            resp = client.put(
                "/api/providers/openai/key",
                headers=_auth_headers(token),
                json={"api_key": "sk-test-1234"},
            )
            assert resp.status_code == 503
            body = resp.json()
            assert body["code"] == "keyring_locked"
            assert "locked" in body["detail"].lower()


class TestModelDiscoveryAndRegistryFallback:
    def test_caches_live_discovery_and_falls_back_to_litellm_registry(self, tmp_path: Path) -> None:
        secret_store = InMemorySecretStore({"provider:openai:api_key": "sk-live-9999"})
        discovery = _FakeProviderDiscovery(
            models_by_provider={
                "openai": [
                    ModelOption(id="openai/gpt-4.1", label="gpt-4.1"),
                ]
            },
            fail_providers={"anthropic"},
        )
        deps = HostNodeDeps(
            llm_router=LiteLLMRouter(env={"PURRCY_HOME": str(tmp_path / "home")}),
            embedder=_FakeEmbedder(),
            secret_store=secret_store,
            tunnel_provider=_FakeTunnelProvider(),
            provider_discovery=discovery,
            env={"PURRCY_HOME": str(tmp_path / "home")},
        )
        app = create_app(deps=deps)

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app)

            # First call queries live provider endpoint
            first = client.get("/api/providers/openai/models", headers=_auth_headers(token))
            assert first.status_code == 200
            assert first.json()["source"] == "live"
            assert first.json()["allows_custom"] is True
            assert [m["id"] for m in first.json()["models"]] == ["openai/gpt-4.1"]
            assert discovery.list_calls == ["openai"]

            # Second call hits cache without re-querying live endpoint
            second = client.get("/api/providers/openai/models", headers=_auth_headers(token))
            assert second.status_code == 200
            assert second.json()["source"] == "cache"
            assert discovery.list_calls == ["openai"]

            # Anthropic live failure falls back to LiteLLM's built-in registry
            fallback = client.get(
                "/api/providers/anthropic/models",
                headers=_auth_headers(token),
            )
            assert fallback.status_code == 200
            fb_body = fallback.json()
            assert fb_body["source"] == "registry"
            assert fb_body["allows_custom"] is True
            assert len(fb_body["models"]) > 0
            assert all(m["id"].startswith("anthropic/") for m in fb_body["models"])


class TestModelRoutingAndHotRebuild:
    def test_seeds_from_toml_persists_role_overrides_and_fallbacks_and_broadcasts(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            "[llm]\n"
            'default_chat_model = "openai/gpt-4o"\n'
            'fallback_models = ["anthropic/claude-3-5-sonnet-20241022"]\n',
            encoding="utf-8",
        )
        built_routers: list[_FakeUnderlyingRouter] = []

        def _factory(
            model_list: list[dict[str, Any]], fallbacks: list[dict[str, list[str]]]
        ) -> _FakeUnderlyingRouter:
            r = _FakeUnderlyingRouter(model_list=model_list, fallbacks=fallbacks)
            built_routers.append(r)
            return r

        secret_store = InMemorySecretStore()
        llm_router = LiteLLMRouter(env={"PURRCY_HOME": str(home)}, router_factory=_factory)
        deps = HostNodeDeps(
            llm_router=llm_router,
            embedder=_FakeEmbedder(),
            secret_store=secret_store,
            tunnel_provider=_FakeTunnelProvider(),
            provider_discovery=_FakeProviderDiscovery(),
            env={"PURRCY_HOME": str(home)},
        )
        app = create_app(deps=deps)

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token_a = _pair_device(client, app, "Laptop")
            token_b = _pair_device(client, app, "Phone")

            assert (
                client.put(
                    "/api/providers/openai/key",
                    headers=_auth_headers(token_a),
                    json={"api_key": "sk-key-1111"},
                ).status_code
                == 200
            )

            # Seeded from static TOML on first boot
            seeded = client.get("/api/settings/model", headers=_auth_headers(token_a))
            assert seeded.status_code == 200
            seeded_body = seeded.json()
            assert seeded_body["roles"]["chat"] == "openai/gpt-4o"
            assert seeded_body["effective_roles"] == {
                "chat": "openai/gpt-4o",
                "utility": "openai/gpt-4o",
                "summarization": "openai/gpt-4o",
                "memory_extraction": "openai/gpt-4o",
                "browser": "openai/gpt-4o",
                "vision": "openai/gpt-4o",
                "approval_judge": "openai/gpt-4o",
            }
            assert seeded_body["fallback_models"] == ["anthropic/claude-3-5-sonnet-20241022"]

            # Connect second device over WS to verify live settings.updated broadcast
            with client.websocket_connect("/ws/agent") as ws_b:
                ws_b.send_json({"type": "auth.hello", "token": token_b})
                assert ws_b.receive_json()["type"] == "session.snapshot"

                # Update chat model, one role override, and fallback chain (including custom ID)
                updated = client.put(
                    "/api/settings/model",
                    headers=_auth_headers(token_a),
                    json={
                        "roles": {
                            "chat": "openai/custom-my-model",
                            "utility": "openai/gpt-4o-mini",
                            "summarization": None,
                            "memory_extraction": "",
                        },
                        "fallback_models": [
                            "anthropic/claude-3-5-sonnet-20241022",
                            "ollama/llama3.2",
                        ],
                    },
                )
                assert updated.status_code == 200
                upd_body = updated.json()
                assert upd_body["roles"]["chat"] == "openai/custom-my-model"
                assert upd_body["roles"]["utility"] == "openai/gpt-4o-mini"
                assert upd_body["roles"]["summarization"] is None
                assert upd_body["roles"]["memory_extraction"] is None
                assert upd_body["effective_roles"] == {
                    "chat": "openai/custom-my-model",
                    "utility": "openai/gpt-4o-mini",
                    "summarization": "openai/custom-my-model",
                    "memory_extraction": "openai/custom-my-model",
                    "browser": "openai/custom-my-model",
                    "vision": "openai/custom-my-model",
                    "approval_judge": "openai/gpt-4o-mini",
                }
                assert upd_body["fallback_models"] == [
                    "anthropic/claude-3-5-sonnet-20241022",
                    "ollama/llama3.2",
                ]

                ws_event = ws_b.receive_json()
                assert ws_event == {"type": "settings.updated", "scope": "model"}

            # Verify rebuilt Router received role mappings, API key injection, and fallbacks
            latest_router = built_routers[-1]
            entries = {e["model_name"]: e["litellm_params"] for e in latest_router.model_list}
            assert entries["chat"]["model"] == "openai/custom-my-model"
            assert entries["chat"]["api_key"] == "sk-key-1111"
            assert entries["utility"]["model"] == "openai/gpt-4o-mini"
            assert entries["summarization"]["model"] == "openai/custom-my-model"
            assert entries["memory_extraction"]["model"] == "openai/custom-my-model"
            assert entries["fallback_0"]["model"] == "anthropic/claude-3-5-sonnet-20241022"
            assert entries["fallback_1"]["model"] == "ollama/llama3.2"
            assert {"chat": ["fallback_0", "fallback_1"]} in latest_router.fallbacks

    async def test_hot_rebuild_takes_effect_on_next_turn_never_mid_turn(self) -> None:
        gate = asyncio.Event()
        first_chunk_sent = asyncio.Event()
        built_count = 0

        def _factory(
            model_list: list[dict[str, Any]], fallbacks: list[dict[str, list[str]]]
        ) -> _FakeUnderlyingRouter:
            nonlocal built_count
            built_count += 1
            if built_count == 1:
                return _FakeUnderlyingRouter(
                    model_list=model_list,
                    fallbacks=fallbacks,
                    chunks=["part1-", "part2"],
                    gate=gate,
                    first_chunk_sent=first_chunk_sent,
                )
            return _FakeUnderlyingRouter(
                model_list=model_list,
                fallbacks=fallbacks,
                chunks=["next"],
            )

        router = LiteLLMRouter(router_factory=_factory)
        router.configure(
            RouterConfig(
                roles={"chat": "openai/model-v1"},
                fallback_models=(),
                api_keys={"openai": "sk-1"},
                base_urls={},
            )
        )

        # Start Turn 1 streaming
        collected_turn_1: list[str] = []

        async def _consume_turn_1() -> None:
            async for delta in router.stream_complete("chat", [{"role": "user", "content": "hi"}]):
                collected_turn_1.append(delta)

        task = asyncio.create_task(_consume_turn_1())
        await first_chunk_sent.wait()

        # Hot-rebuild router mid-Turn to model-v2
        router.configure(
            RouterConfig(
                roles={"chat": "openai/model-v2"},
                fallback_models=(),
                api_keys={"openai": "sk-2"},
                base_urls={},
            )
        )

        # Resume Turn 1: it must finish entirely on model-v1
        gate.set()
        await task
        assert collected_turn_1 == ["part1-[openai/model-v1]", "part2[openai/model-v1]"]

        # Turn 2 uses the newly rebuilt model-v2
        collected_turn_2 = [
            delta
            async for delta in router.stream_complete("chat", [{"role": "user", "content": "hi2"}])
        ]
        assert collected_turn_2 == ["next[openai/model-v2]"]

    async def test_role_inheritance_extensible_roles_and_fallback_failover(self) -> None:
        class _FailoverRouter:
            def __init__(
                self,
                model_list: list[dict[str, Any]],
                fallbacks: list[dict[str, list[str]]],
            ) -> None:
                self.model_map = {e["model_name"]: e["litellm_params"]["model"] for e in model_list}
                self.fallbacks = {k: v for spec in fallbacks for k, v in spec.items()}

            async def acompletion(
                self,
                *,
                model: str,
                messages: list[dict[str, Any]],
                stream: bool = False,
            ) -> Any:
                resolved = self.model_map[model]
                if resolved == "openai/failing-primary":
                    fb_name = self.fallbacks[model][0]
                    resolved = self.model_map[fb_name]
                return {"choices": [{"message": {"content": f"used:{resolved}"}}]}

        router = LiteLLMRouter(router_factory=lambda ml, fb: _FailoverRouter(ml, fb))
        router.configure(
            RouterConfig(
                roles={
                    "chat": "openai/gpt-4o",
                    "utility": "openai/gpt-4o-mini",
                    "coding": "anthropic/claude-3-7-sonnet",
                },
                fallback_models=("anthropic/claude-3-5-sonnet-20241022",),
            )
        )

        # Overridden roles use their configured model; unset & unknown roles inherit chat
        assert await router.complete("utility", []) == "used:openai/gpt-4o-mini"
        assert await router.complete("summarization", []) == "used:openai/gpt-4o"
        assert await router.complete("memory_extraction", []) == "used:openai/gpt-4o"
        assert await router.complete("coding", []) == "used:anthropic/claude-3-7-sonnet"
        assert await router.complete("unknown_role", []) == "used:openai/gpt-4o"

        # Primary failure routes through ordered fallback chain
        router.configure(
            RouterConfig(
                roles={"chat": "openai/failing-primary"},
                fallback_models=("anthropic/claude-3-5-sonnet-20241022",),
            )
        )
        assert await router.complete("chat", []) == "used:anthropic/claude-3-5-sonnet-20241022"
