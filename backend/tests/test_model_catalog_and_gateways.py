"""Tests for models.dev catalog, wire-format gateways, custom headers, and deletion safety."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.contracts import ModelOption, WireFormat
from purrcy.deps import HostNodeDeps
from purrcy.llm import LiteLLMRouter, litellm_model_for_wire_format
from purrcy.model_catalog import ModelCatalog
from purrcy.providers import HttpProviderDiscoveryClient
from purrcy.secrets import InMemorySecretStore


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _HeaderAwareDiscovery:
    def __init__(
        self,
        *,
        models: dict[str, list[ModelOption]] | None = None,
        verify_result: tuple[bool, str, int | None, bool] = (True, "Verified.", 1, False),
    ) -> None:
        self.models = models or {}
        self.verify_result = verify_result
        self.verify_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []

    async def list_models(
        self,
        provider_id: str,
        *,
        api_key: str | None,
        base_url: str | None,
        wire_format: WireFormat | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> list[ModelOption]:
        self.list_calls.append(
            {
                "provider_id": provider_id,
                "api_key": api_key,
                "base_url": base_url,
                "wire_format": wire_format,
                "extra_headers": dict(extra_headers or {}),
            }
        )
        return list(self.models.get(provider_id, []))

    async def verify(
        self,
        provider_id: str,
        *,
        api_key: str | None,
        base_url: str | None,
        wire_format: WireFormat | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> tuple[bool, str, int | None, bool]:
        self.verify_calls.append(
            {
                "provider_id": provider_id,
                "api_key": api_key,
                "base_url": base_url,
                "wire_format": wire_format,
                "extra_headers": dict(extra_headers or {}),
            }
        )
        return self.verify_result


def _pair(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "gateway-test"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestModelCatalog:
    def test_bundled_snapshot_loads_tier1_and_filters_tier2_tier3(self) -> None:
        cat = ModelCatalog(refresh_enabled=False)
        assert cat.source == "bundled"
        providers = cat.list_providers()
        ids = [p.id for p in providers]
        assert len(providers) >= 100
        # Core & custom entries are pinned at the top
        assert ids[:6] == [
            "openai",
            "anthropic",
            "gemini",
            "openrouter",
            "ollama",
            "custom_openai",
        ]
        # Tier 1 catalog providers are present with expected wire formats
        groq = cat.get_provider("groq")
        assert groq is not None
        assert groq.wire_format == "openai_compatible"
        assert groq.default_base_url == "https://api.groq.com/openai/v1"
        assert groq.requires_api_key is True

        opencode = cat.get_provider("opencode")
        assert opencode is not None
        assert opencode.wire_format == "openai_compatible"
        assert opencode.default_base_url == "https://opencode.ai/inference/openai/v1"

        lmstudio = cat.get_provider("lmstudio")
        assert lmstudio is not None
        assert lmstudio.is_local is True
        assert lmstudio.requires_api_key is False

        # Tier 2 (cloud IAM) & Tier 3 (OAuth) are excluded
        for excluded in ("amazon-bedrock", "google-vertex", "azure", "github-copilot"):
            assert cat.get_provider(excluded) is None

    @pytest.mark.asyncio
    async def test_refresh_persists_pruned_cache_and_reloads(self, tmp_path: Path) -> None:
        cache_file = tmp_path / "models-catalog.json"

        async def _fake_fetch() -> dict[str, Any]:
            return {
                "acme-gw": {
                    "id": "acme-gw",
                    "name": "Acme Gateway",
                    "npm": "@ai-sdk/openai-compatible",
                    "api": "https://gw.acme.test/v1",
                    "env": ["ACME_API_KEY"],
                    "models": {
                        "acme-vision-1": {
                            "id": "acme-vision-1",
                            "name": "Acme Vision 1",
                            "modalities": {"input": ["text", "image", "pdf"], "output": ["text"]},
                            "limit": {"context": 128000, "output": 8192},
                            "tool_call": True,
                        }
                    },
                }
            }

        cat = ModelCatalog(cache_path=cache_file, refresh_enabled=True, fetcher=_fake_fetch)
        assert await cat.refresh(force=True) is True
        assert cat.source == "live"
        assert cache_file.is_file()

        acme = cat.get_provider("acme-gw")
        assert acme is not None
        assert acme.wire_format == "openai_compatible"
        model = cat.get_model("acme-gw", "acme-vision-1")
        assert model is not None
        assert model.supports_vision is True
        assert model.supports_pdf is True

        # New catalog instance loads from disk cache immediately
        reloaded = ModelCatalog(cache_path=cache_file, refresh_enabled=False)
        assert reloaded.source == "cache"
        assert reloaded.get_provider("acme-gw") is not None


class TestWireFormatRoutingAndCustomGateways:
    def test_litellm_wire_format_prefixing(self) -> None:
        assert litellm_model_for_wire_format("gpt-4o", "openai_compatible") == "openai/gpt-4o"
        assert (
            litellm_model_for_wire_format("openai/gpt-4o", "openai_compatible") == "openai/gpt-4o"
        )
        assert (
            litellm_model_for_wire_format("meta-llama/llama-3.3-70b", "openai_compatible")
            == "openai/meta-llama/llama-3.3-70b"
        )
        assert (
            litellm_model_for_wire_format("claude-sonnet-4-5", "anthropic")
            == "anthropic/claude-sonnet-4-5"
        )
        assert (
            litellm_model_for_wire_format("anthropic/claude-sonnet-4-5", "openrouter")
            == "openrouter/anthropic/claude-sonnet-4-5"
        )
        assert (
            litellm_model_for_wire_format("openrouter/anthropic/claude-sonnet-4-5", "openrouter")
            == "openrouter/anthropic/claude-sonnet-4-5"
        )
        assert litellm_model_for_wire_format("models/gemini-2.5-pro", "gemini") == (
            "gemini/gemini-2.5-pro"
        )
        assert litellm_model_for_wire_format("llama3.2", "ollama") == "ollama/llama3.2"

    def test_custom_gateway_headers_optional_key_router_params_and_delete_guard(
        self, tmp_path: Path
    ) -> None:
        captured: list[list[dict[str, Any]]] = []

        def _fake_router_factory(
            model_list: list[dict[str, Any]],
            fallbacks: list[dict[str, list[str]]],
        ) -> Any:
            captured.append(model_list)
            return object()

        secret_store = InMemorySecretStore()
        discovery = _HeaderAwareDiscovery(
            verify_result=(
                True,
                "Endpoint reached, but /models listing is not supported — "
                "you can still save and enter model IDs manually.",
                None,
                True,
            )
        )
        env = {
            "PURRCY_HOME": str(tmp_path / "home"),
            "PURRCY_LLM_CATALOG_REFRESH_ENABLED": "false",
        }
        router = LiteLLMRouter(env=env, router_factory=_fake_router_factory)
        deps = HostNodeDeps(
            llm_router=router,
            embedder=_FakeEmbedder(),
            secret_store=secret_store,
            provider_discovery=discovery,
            env=env,
        )
        app = create_app(deps=deps)

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair(client, app)

            # Verify draft on custom OpenAI-compatible gateway without API key + custom headers
            verify_resp = client.post(
                "/api/providers/verify",
                headers=_auth(token),
                json={
                    "provider_type": "custom_openai",
                    "base_url": "https://gateway.corp.internal/v1",
                    "custom_headers": {"cf-aig-authorization": "Bearer cf-secret-9876"},
                },
            )
            assert verify_resp.status_code == 200
            assert verify_resp.json()["ok"] is True
            assert verify_resp.json()["warning"] is True
            assert discovery.verify_calls[-1]["wire_format"] == "openai_compatible"
            assert discovery.verify_calls[-1]["extra_headers"] == {
                "cf-aig-authorization": "Bearer cf-secret-9876"
            }

            # Create custom gateway (keyless, authenticated via write-only custom header)
            create_resp = client.post(
                "/api/providers",
                headers=_auth(token),
                json={
                    "provider_type": "custom_openai",
                    "name": "Corp AI Gateway",
                    "base_url": "https://gateway.corp.internal/v1",
                    "custom_headers": {"cf-aig-authorization": "Bearer cf-secret-9876"},
                },
            )
            assert create_resp.status_code == 200
            gw = create_resp.json()
            gw_id = gw["id"]
            assert gw["wire_format"] == "openai_compatible"
            assert gw["configured"] is True
            assert "cf-secret-9876" not in create_resp.text
            assert gw["custom_headers"] == [
                {"name": "cf-aig-authorization", "masked_value": "••••9876"}
            ]

            # Assign a provider-native model ID to chat role bound to this gateway
            model_resp = client.put(
                "/api/settings/model",
                headers=_auth(token),
                json={
                    "roles": {"chat": "team/custom-qwen-72b"},
                    "role_providers": {"chat": gw_id},
                    "fallback_models": [],
                    "fallback_providers": [],
                },
            )
            assert model_resp.status_code == 200

            # Router receives openai/<model>, api_base, dummy keyless api_key, and extra_headers
            latest_models = captured[-1]
            chat_entry = next(m for m in latest_models if m["model_name"] == "chat")
            params = chat_entry["litellm_params"]
            assert params["model"] == "openai/team/custom-qwen-72b"
            assert params["api_base"] == "https://gateway.corp.internal/v1"
            assert params["api_key"] == "purrcy-no-key"
            assert params["extra_headers"] == {"cf-aig-authorization": "Bearer cf-secret-9876"}

            # Deleting an in-use Model Provider is rejected with HTTP 409
            del_blocked = client.delete(f"/api/providers/{gw_id}/key", headers=_auth(token))
            assert del_blocked.status_code == 409
            assert "chat" in del_blocked.json()["detail"]

            # Create a second provider (Groq from catalog) and reassign chat
            groq_resp = client.post(
                "/api/providers",
                headers=_auth(token),
                json={
                    "provider_type": "groq",
                    "name": "Groq",
                    "api_key": "gsk_test_1234",
                },
            )
            assert groq_resp.status_code == 200
            groq_id = groq_resp.json()["id"]

            reassign = client.put(
                "/api/settings/model",
                headers=_auth(token),
                json={
                    "roles": {"chat": "llama-3.3-70b-versatile"},
                    "role_providers": {"chat": groq_id},
                    "fallback_models": [],
                    "fallback_providers": [],
                },
            )
            assert reassign.status_code == 200
            groq_chat = next(m for m in captured[-1] if m["model_name"] == "chat")
            assert groq_chat["litellm_params"]["model"] == "openai/llama-3.3-70b-versatile"
            assert groq_chat["litellm_params"]["api_base"] == "https://api.groq.com/openai/v1"
            assert groq_chat["litellm_params"]["api_key"] == "gsk_test_1234"

            # Now deleting the unassigned gateway succeeds and clears secrets
            del_ok = client.delete(f"/api/providers/{gw_id}/key", headers=_auth(token))
            assert del_ok.status_code == 200
            assert secret_store.get(f"provider:{gw_id}:headers") is None

    @pytest.mark.asyncio
    async def test_http_discovery_verify_soft_warns_on_404(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _fake_get(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
            req = httpx.Request("GET", url)
            return httpx.Response(404, request=req)

        monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)
        client = HttpProviderDiscoveryClient()
        ok, msg, count, warning = await client.verify(
            "custom_openai",
            api_key=None,
            base_url="https://minimal-gateway.test/v1",
            wire_format="openai_compatible",
        )
        assert ok is True
        assert warning is True
        assert count is None
        assert "/models" in msg
