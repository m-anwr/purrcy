"""Tests for model vision capability resolution (provider metadata + LiteLLM registry)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.contracts import ModelOption, ProviderType
from purrcy.deps import HostNodeDeps
from purrcy.llm import (
    LiteLLMRouter,
    LLMStreamItem,
    LLMTextDelta,
    RouterConfig,
    registry_vision_capability,
    resolve_vision_capability,
)
from purrcy.providers import HttpProviderDiscoveryClient
from purrcy.secrets import InMemorySecretStore

DEEPSEEK_MODEL = "openrouter/deepseek/deepseek-v4.1-flash-1214"
# A model ID that no LiteLLM release knows about, so its capability is unknown
# until the provider reports it.
UNKNOWN_MODEL = "openrouter/vendor/brand-new-vision-model-2099"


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


class _FakeProviderDiscovery:
    def __init__(self, models_by_provider: dict[str, list[ModelOption]] | None = None) -> None:
        self.models_by_provider = models_by_provider or {}
        self.list_calls: list[str] = []

    async def list_models(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> list[ModelOption]:
        self.list_calls.append(provider_id)
        return list(self.models_by_provider.get(provider_id, []))

    async def verify(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> tuple[bool, str, int | None]:
        models = self.models_by_provider.get(provider_id, [])
        return True, f"Connected to {provider_id}.", len(models)


class _CapabilityRouter:
    """Fake router exposing the vision capability API used by Turn routing."""

    def __init__(self, *, capabilities: dict[str, bool] | None = None) -> None:
        self._capabilities = dict(capabilities or {})
        self._effective_roles = {"chat": UNKNOWN_MODEL}
        self._explicit_roles: dict[str, str] = {}
        self.probed_models: list[str] = []
        self.stream_roles: list[str] = []
        self.stream_messages: list[list[dict[str, Any]]] = []

    def configure(self, router_config: Any) -> None:
        chat = router_config.roles.get("chat", "").strip()
        self._explicit_roles = {
            k: v.strip() for k, v in router_config.roles.items() if isinstance(v, str) and v.strip()
        }
        self._effective_roles = {
            role: self._explicit_roles.get(role) or chat for role in ("chat", "vision")
        }

    def effective_model_for_role(self, role: str) -> str | None:
        return self._effective_roles.get(role) or self._effective_roles.get("chat")

    def has_explicit_role_override(self, role: str) -> bool:
        return bool(self._explicit_roles.get(role))

    def vision_capability(self, model_id: str | None) -> bool | None:
        if not model_id:
            return None
        if model_id in self._capabilities:
            return self._capabilities[model_id]
        return None

    async def ensure_vision_capability(self, model_ids: list[str]) -> None:
        unknown = list(dict.fromkeys(m for m in model_ids if m not in self._capabilities))
        if not unknown:
            return
        self.probed_models.extend(unknown)
        for model_id in unknown:
            self._capabilities[model_id] = True

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return "ok"

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        self.stream_roles.append(role)
        self.stream_messages.append(messages)
        yield LLMTextDelta(delta="Done.")


def _pair(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "capability-test"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _png() -> bytes:
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (32, 32), (10, 120, 200)).save(out, format="PNG")
    return out.getvalue()


def _make_deps(home: Path, llm_router: Any, discovery: Any) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        provider_discovery=discovery,
        env={"PURRCY_HOME": str(home)},
    )


class TestRegistryCapability:
    def test_registry_capability_is_tri_state(self) -> None:
        assert registry_vision_capability("openai/gpt-4o") is True
        assert registry_vision_capability("openai/gpt-3.5-turbo") is False
        # A model ID LiteLLM has never heard of stays unknown instead of text-only.
        assert registry_vision_capability(UNKNOWN_MODEL) is None
        assert registry_vision_capability(None) is None

    def test_provider_reported_capability_wins_over_registry(self) -> None:
        reported = {UNKNOWN_MODEL: True}
        assert resolve_vision_capability(UNKNOWN_MODEL, reported) is True
        assert resolve_vision_capability("openai/gpt-4o", reported) is True
        # A provider that reports "text only" is authoritative too.
        assert resolve_vision_capability("openai/gpt-4o", {"openai/gpt-4o": False}) is False

    def test_openrouter_listing_payload_reports_image_modality(self) -> None:
        client = HttpProviderDiscoveryClient()
        options = client._parse_data_list(  # pyright: ignore[reportPrivateUsage]
            "openrouter",
            [
                {
                    "id": "deepseek/deepseek-v4.1-flash-1214",
                    "architecture": {"input_modalities": ["text", "image"]},
                },
                {
                    "id": "deepseek/deepseek-v4.1-flash-text",
                    "architecture": {"input_modalities": ["text"]},
                },
                {"id": "vendor/model-without-architecture"},
            ],
        )
        by_id = {opt.id: opt for opt in options}
        assert by_id["openrouter/deepseek/deepseek-v4.1-flash-1214"].supports_vision is True
        assert by_id["openrouter/deepseek/deepseek-v4.1-flash-text"].supports_vision is False
        assert by_id["openrouter/vendor/model-without-architecture"].supports_vision is None


class TestRouterCapability:
    def test_router_prefers_reported_capability(self) -> None:
        router = LiteLLMRouter(env={"PURRCY_HOME": "/tmp/purrcy-capability-test"})
        router.configure(
            RouterConfig(
                roles={"chat": UNKNOWN_MODEL},
                vision_capabilities={UNKNOWN_MODEL: True},
            )
        )
        assert router.vision_capability(UNKNOWN_MODEL) is True
        assert router.supports_vision(UNKNOWN_MODEL) is True

    async def test_router_probes_unknown_models(self) -> None:
        router = LiteLLMRouter(env={"PURRCY_HOME": "/tmp/purrcy-capability-test"})
        router.configure(RouterConfig(roles={"chat": UNKNOWN_MODEL}))

        probed: list[list[str]] = []

        async def _prober(model_ids: list[str]) -> dict[str, bool]:
            probed.append(list(model_ids))
            return {UNKNOWN_MODEL: True}

        router.set_vision_capability_prober(_prober)  # pyright: ignore[reportArgumentType]
        await router.ensure_vision_capability([UNKNOWN_MODEL])

        assert probed == [[UNKNOWN_MODEL]]
        assert router.vision_capability(UNKNOWN_MODEL) is True
        # Models the provider already answered for are not probed again.
        await router.ensure_vision_capability([UNKNOWN_MODEL])
        assert len(probed) == 1


class TestTurnRouting:
    def test_image_turn_routes_to_chat_when_provider_reports_vision(self, tmp_path: Path) -> None:
        """The chat model is unknown to LiteLLM but the provider reports image support."""
        router = _CapabilityRouter()
        app = create_app(_make_deps(tmp_path / "home", router, _FakeProviderDiscovery()))
        with TestClient(app) as client:
            token = _pair(client, app)
            headers = {"Authorization": f"Bearer {token}"}
            att = client.post("/api/attachments", headers=headers, content=_png()).json()
            routing = client.put(
                "/api/settings/model",
                headers=headers,
                json={"roles": {"chat": UNKNOWN_MODEL}},
            )
            assert routing.status_code == 200

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()
                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "m1",
                        "text": "What is this?",
                        "attachment_ids": [att["attachment_id"]],
                    }
                )
                events: list[dict[str, Any]] = []
                for _ in range(50):
                    ev = cast(dict[str, Any], ws.receive_json())
                    events.append(ev)
                    if ev.get("type") == "turn.error":
                        break
                    if (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and ev.get("is_final")
                    ):
                        break

            assert all(ev.get("type") != "turn.error" for ev in events), events

        assert router.stream_roles[0] == "chat"
        assert router.probed_models == [UNKNOWN_MODEL]


class TestProviderCapabilityLearning:
    def test_openrouter_discovery_records_capabilities_for_the_router(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        discovery = _FakeProviderDiscovery(
            models_by_provider={
                "openrouter": [
                    ModelOption(
                        id=DEEPSEEK_MODEL,
                        label="deepseek-v4.1-flash",
                        supports_vision=True,
                    ),
                    ModelOption(
                        id="openrouter/vendor/text-only",
                        label="text-only",
                        supports_vision=False,
                    ),
                ]
            }
        )
        router = LiteLLMRouter(env={"PURRCY_HOME": str(home)})
        app = create_app(deps=_make_deps(home, router, discovery))

        with TestClient(app) as client:
            token = _pair(client, app)
            headers = {"Authorization": f"Bearer {token}"}

            client.put(
                "/api/providers/openrouter/key",
                headers=headers,
                json={"api_key": "sk-or-v1-secret"},
            )
            models_resp = client.get("/api/providers/openrouter/models", headers=headers)
            assert models_resp.status_code == 200
            listed = {m["id"]: m for m in models_resp.json()["models"]}
            assert listed[DEEPSEEK_MODEL]["supports_vision"] is True

            put = client.put(
                "/api/settings/model",
                headers=headers,
                json={"roles": {"chat": DEEPSEEK_MODEL}},
            )
            assert put.status_code == 200

        # The router now knows the provider-reported capability of the chat model.
        assert router.vision_capability(DEEPSEEK_MODEL) is True
        assert router.supports_vision(DEEPSEEK_MODEL) is True
        assert router.vision_capability("openrouter/vendor/text-only") is False
