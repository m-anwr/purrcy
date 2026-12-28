"""Tests for Sandboxed Pinnable Mini-Apps (ADR-0018)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from asgi_lifespan import LifespanManager
from fastapi.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.mini_apps import MAX_HTML_BYTES, MAX_STATE_BYTES
from purrcy.secrets import InMemorySecretStore


class _DummyEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _ScriptedToolRouter:
    def __init__(self, steps: list[list[LLMToolCall] | str]) -> None:
        self._steps = list(steps)

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return "ok"

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield "ok"

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMTextDelta | LLMToolCall | LLMStepMetadata]:
        step = self._steps.pop(0) if self._steps else "Done."
        if isinstance(step, str):
            yield LLMTextDelta(delta=step)
        else:
            for call in step:
                yield call
        yield LLMStepMetadata(model_provider="fake", model_id="fake-model")


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    return {
        "PURRCY_CONFIG_DIR": str(tmp_path / "config"),
        "PURRCY_DATA_DIR": str(tmp_path / "data"),
        "PURRCY_STATE_DIR": str(tmp_path / "state"),
        "PURRCY_CACHE_DIR": str(tmp_path / "cache"),
        "PURRCY_RUNTIME_DIR": str(tmp_path / "runtime"),
    }


async def _pair_device(app: Any, client: httpx.AsyncClient) -> dict[str, str]:
    code = app.state.auth.create_pairing_code()
    resp = await client.post(
        "/api/auth/pair",
        json={"code": code.code, "device_name": "test-device"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.mark.asyncio
async def test_mini_apps_rest_crud_state_update_undo_and_caps(tmp_path: Path) -> None:
    deps = HostNodeDeps(
        llm_router=_ScriptedToolRouter([]),
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = await _pair_device(app, client)

            # Create
            created = await client.post(
                "/api/mini-apps",
                headers=headers,
                json={
                    "title": "Tokyo Packing List",
                    "description": "Checklist for trip",
                    "icon": "plane",
                    "html": "<html><body><h1>v1</h1></body></html>",
                    "state": {"items": [{"name": "Passport", "done": False}]},
                    "pinned": True,
                },
            )
            assert created.status_code == 201
            app1 = created.json()
            assert app1["id"].startswith("app_")
            assert app1["version"] == 1
            assert app1["pinned"] is True
            assert app1["has_previous_version"] is False

            # Update HTML in place -> preserves state, bumps version, enables 1-click undo
            updated = await client.patch(
                f"/api/mini-apps/{app1['id']}",
                headers=headers,
                json={"html": "<html><body><h1>v2</h1></body></html>"},
            )
            assert updated.status_code == 200
            up_data = updated.json()
            assert up_data["version"] == 2
            assert up_data["has_previous_version"] is True
            assert up_data["state"] == {"items": [{"name": "Passport", "done": False}]}

            # Undo restores v1 and clears has_previous_version
            undone = await client.post(f"/api/mini-apps/{app1['id']}/undo", headers=headers)
            assert undone.status_code == 200
            undo_data = undone.json()
            assert undo_data["html"] == "<html><body><h1>v1</h1></body></html>"
            assert undo_data["has_previous_version"] is False
            assert undo_data["version"] == 3

            # Second undo fails cleanly (400)
            undone2 = await client.post(f"/api/mini-apps/{app1['id']}/undo", headers=headers)
            assert undone2.status_code == 400

            # Replace state
            st = await client.put(
                f"/api/mini-apps/{app1['id']}/state",
                headers=headers,
                json={"state": {"items": [{"name": "Passport", "done": True}]}},
            )
            assert st.status_code == 200
            assert st.json()["state"]["items"][0]["done"] is True

            # List returns summary without html/state bloat
            listed = await client.get("/api/mini-apps", headers=headers)
            assert listed.status_code == 200
            assert len(listed.json()["apps"]) == 1
            assert "html" not in listed.json()["apps"][0]

            # Size caps rejected (400)
            too_big_html = await client.post(
                "/api/mini-apps",
                headers=headers,
                json={"title": "Huge", "html": "a" * (MAX_HTML_BYTES + 10)},
            )
            assert too_big_html.status_code == 400

            too_big_state = await client.put(
                f"/api/mini-apps/{app1['id']}/state",
                headers=headers,
                json={"state": {"blob": "x" * (MAX_STATE_BYTES + 10)}},
            )
            assert too_big_state.status_code == 400

            # Delete
            deleted = await client.delete(f"/api/mini-apps/{app1['id']}", headers=headers)
            assert deleted.status_code == 200
            assert deleted.json()["deleted"] is True


def test_interactive_mini_app_tools_no_gate_and_timeline_cards(tmp_path: Path) -> None:
    router = _ScriptedToolRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="ma_1",
                    name="mini_app_create",
                    arguments=json.dumps(
                        {
                            "title": "Tip Calculator",
                            "html": "<html><body>Tip calc</body></html>",
                            "initial_state": {"tipPercent": 18},
                            "pinned": True,
                        }
                    ),
                )
            ],
            "I built a pinned Tip Calculator mini-app for you.",
        ]
    )
    deps = HostNodeDeps(
        llm_router=router,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
    )
    app = create_app(deps=deps)
    with TestClient(app) as client:
        code = app.state.auth.create_pairing_code()
        pair = client.post(
            "/api/auth/pair",
            json={"code": code.code, "device_name": "ws-device"},
        ).json()
        token = pair["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            snap = ws.receive_json()
            assert snap["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "cmsg-app-1",
                    "text": "Build me a tip calculator mini-app",
                }
            )
            assistant_event: dict[str, Any] | None = None
            for _ in range(30):
                evt = ws.receive_json()
                assert evt["type"] != "approval.request"
                if evt["type"] == "timeline.message" and evt["role"] == "assistant":
                    assistant_event = evt
                    break
            assert assistant_event is not None
            cards = assistant_event["mini_app_cards"]
            assert len(cards) == 1
            assert cards[0]["action"] == "created"
            assert cards[0]["title"] == "Tip Calculator"
            app_id = cards[0]["app_id"]

        # Persisted in GET /api/timeline and GET /api/mini-apps/{app_id}
        tl = client.get("/api/timeline", headers=headers).json()
        assistants = [m for m in tl["messages"] if m["role"] == "assistant"]
        assert len(assistants[-1]["mini_app_cards"]) == 1

        fetched = client.get(f"/api/mini-apps/{app_id}", headers=headers).json()
        assert fetched["state"] == {"tipPercent": 18}


def test_background_agent_task_and_reactive_wakeup_expose_mini_app_tools(tmp_path: Path) -> None:
    """Promoted/background Agent Tasks and reactive wakeup Turns can create Mini-Apps."""
    router = _ScriptedToolRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="bg_ma_1",
                    name="mini_app_create",
                    arguments=json.dumps(
                        {
                            "title": "German Vocab Trainer",
                            "html": "<html><body>Hallo!</body></html>",
                            "initial_state": {"score": 0},
                            "pinned": True,
                        }
                    ),
                )
            ],
            "Created the German Vocab Trainer mini-app in the background.",
            "Your German Vocab Trainer mini-app is ready!",
        ]
    )
    deps = HostNodeDeps(
        llm_router=router,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
    )
    app = create_app(deps=deps)
    with TestClient(app) as client:
        code = app.state.auth.create_pairing_code()
        pair = client.post(
            "/api/auth/pair",
            json={"code": code.code, "device_name": "bg-device"},
        ).json()
        headers = {"Authorization": f"Bearer {pair['access_token']}"}

        # Reactive wakeup Turns (interactive=False) still expose mini_app_* schemas
        wakeup_tool_names = {
            s["function"]["name"]
            for s in app.state.turns._active_tool_schemas(interactive=False)  # noqa: SLF001
        }
        assert "mini_app_create" in wakeup_tool_names
        assert "mini_app_update" in wakeup_tool_names

        # Spawn a non-routine background Agent Task on TestClient's event loop and verify Mini-App creation
        import time

        assert client.portal is not None
        snap = client.portal.call(
            lambda: app.state.background_tasks.spawn_agent_task(
                title="Build German exam trainer",
                brief="Create a German vocab trainer mini-app.",
                origin_turn_id=None,
            )
        )
        found = False
        for _ in range(100):
            listed = client.get("/api/mini-apps", headers=headers).json()
            if any(a["title"] == "German Vocab Trainer" for a in listed["apps"]):
                found = True
                break
            time.sleep(0.05)
        assert found, "Background Agent Task did not create the Mini-App"

