"""Tests for image Attachments: upload, Timeline linking, vision routing, history placeholder."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any, cast

from PIL import Image
from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.mcp_client import FakeMcpClientManager
from test_browser_screenshots_and_vision import (
    _make_deps,  # pyright: ignore[reportPrivateUsage]
    _pair,  # pyright: ignore[reportPrivateUsage]
    _RoleRecordingLLMRouter,  # pyright: ignore[reportPrivateUsage]
)

ORIGIN = {"Origin": "http://localhost:3000"}


def _png(size: tuple[int, int] = (64, 32)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, format="PNG")
    return out.getvalue()


def _set_roles(client: TestClient, headers: dict[str, str], roles: dict[str, str]) -> None:
    resp = client.put("/api/settings/model", headers=headers, json={"roles": roles})
    assert resp.status_code == 200, resp.text


def _send(ws: Any, msg_id: str, text: str, attachment_ids: list[str]) -> list[dict[str, Any]]:
    ws.send_json(
        {
            "type": "prompt.send",
            "client_msg_id": msg_id,
            "text": text,
            "attachment_ids": attachment_ids,
        }
    )
    events: list[dict[str, Any]] = []
    for _ in range(100):
        ev = cast(dict[str, Any], ws.receive_json())
        events.append(ev)
        if ev.get("type") == "turn.error":
            return events
        if ev.get("type") == "timeline.message" and ev["role"] == "assistant" and ev["is_final"]:
            return events
    raise AssertionError(events)


def test_upload_serve_delete_and_validation(tmp_path: Path) -> None:
    app = create_app(
        _make_deps(tmp_path / "home", _RoleRecordingLLMRouter(), FakeMcpClientManager())
    )
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {_pair(client, app)}"}

        assert client.post("/api/attachments", content=_png()).status_code in (401, 403)
        assert client.post("/api/attachments", headers=headers, content=b"nope").status_code == 400

        resp = client.post("/api/attachments", headers=headers, content=_png((3000, 1000)))
        assert resp.status_code == 201
        item = resp.json()
        assert item["width"] == 1600 and item["height"] == 533

        diag = client.get("/api/diagnostics", headers=headers).json()
        assert diag["attachments"]["count"] == 1
        assert diag["attachments"]["total_bytes"] > 0

        got = client.get(f"/api/attachments/{item['attachment_id']}", headers=headers)
        assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"

        assert (
            client.delete(f"/api/attachments/{item['attachment_id']}", headers=headers).status_code
            == 204
        )
        assert (
            client.get(f"/api/attachments/{item['attachment_id']}", headers=headers).status_code
            == 404
        )


def test_prompt_with_image_routes_to_chat_when_vision_capable(tmp_path: Path) -> None:
    router = _RoleRecordingLLMRouter(effective_roles={"chat": "openai/gpt-4o"})
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(client, headers, {"chat": "openai/gpt-4o"})
        att = client.post("/api/attachments", headers=headers, content=_png()).json()

        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            events = _send(ws, "m1", "What is this?", [att["attachment_id"]])
            user_ev = next(
                e for e in events if e["type"] == "timeline.message" and e["role"] == "user"
            )
            assert [a["attachment_id"] for a in user_ev["attachments"]] == [att["attachment_id"]]

            # Reusing a linked attachment is rejected.
            again = _send(ws, "m2", "again", [att["attachment_id"]])
            assert again[-1]["code"] == "invalid_attachment"

            # A later Turn only sees a text placeholder, not pixels.
            _send(ws, "m3", "and now?", [])

        assert router.stream_roles[0] == "chat"
        last_user = [m for m in router.stream_messages[0] if m["role"] == "user"][-1]
        assert isinstance(last_user["content"], list)
        last_user_parts = cast(list[dict[str, Any]], last_user["content"])
        assert str(last_user_parts[1]["image_url"]["url"]).startswith("data:image/jpeg;base64,")
        history = [m for m in router.stream_messages[-1] if m["role"] == "user"]
        assert any("image attachment(s) omitted" in str(m["content"]) for m in history)
        assert all(isinstance(m["content"], str) for m in history)

        timeline = client.get("/api/timeline", headers=headers).json()
        first = next(m for m in timeline["messages"] if m["role"] == "user")
        assert first["attachments"][0]["attachment_id"] == att["attachment_id"]


def test_vision_role_used_when_chat_lacks_vision_and_error_when_none(tmp_path: Path) -> None:
    router = _RoleRecordingLLMRouter(
        effective_roles={"chat": "openai/gpt-3.5-turbo", "vision": "openai/gpt-4o"},
        explicit_roles={"vision": "openai/gpt-4o"},
    )
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(client, headers, {"chat": "openai/gpt-3.5-turbo", "vision": "openai/gpt-4o"})
        att = client.post("/api/attachments", headers=headers, content=_png()).json()
        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            _send(ws, "v1", "look", [att["attachment_id"]])
        assert router.stream_roles[0] == "vision"

    no_vision = _RoleRecordingLLMRouter(effective_roles={"chat": "openai/gpt-3.5-turbo"})
    app2 = create_app(_make_deps(tmp_path / "home2", no_vision, FakeMcpClientManager()))
    with TestClient(app2) as client:
        token = _pair(client, app2)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(client, headers, {"chat": "openai/gpt-3.5-turbo"})
        att = client.post("/api/attachments", headers=headers, content=_png()).json()
        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            events = _send(ws, "v2", "look", [att["attachment_id"]])
            assert events[-1]["code"] == "vision_unavailable"
        assert no_vision.stream_roles == []


def test_empty_prompt_without_attachments_is_rejected(tmp_path: Path) -> None:
    router = _RoleRecordingLLMRouter(effective_roles={"chat": "openai/gpt-4o"})
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(client, headers, {"chat": "openai/gpt-4o"})

        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            events = _send(ws, "empty1", "   ", [])
            assert events[-1]["type"] == "turn.error"
            assert events[-1]["code"] == "invalid_prompt"

        assert router.stream_roles == []


def test_image_only_turn_first_and_followup_and_history_placeholder(tmp_path: Path) -> None:
    router = _RoleRecordingLLMRouter(effective_roles={"chat": "openai/gpt-4o"})
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(client, headers, {"chat": "openai/gpt-4o"})

        att1 = client.post("/api/attachments", headers=headers, content=_png()).json()
        att2 = client.post("/api/attachments", headers=headers, content=_png()).json()

        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()

            # 1. Image-only first Turn (whitespace-only text)
            ev1 = _send(ws, "img_only_1", "   ", [att1["attachment_id"]])
            user_ev1 = next(
                e for e in ev1 if e["type"] == "timeline.message" and e["role"] == "user"
            )
            assert user_ev1["content"] == ""
            assert [a["attachment_id"] for a in user_ev1["attachments"]] == [att1["attachment_id"]]

            # 2. Normal text Turn
            _send(ws, "text_2", "Thanks, next question.", [])

            # 3. Follow-up image-only Turn after a prior text Turn
            ev3 = _send(ws, "img_only_3", "", [att2["attachment_id"]])
            user_ev3 = next(
                e for e in ev3 if e["type"] == "timeline.message" and e["role"] == "user"
            )
            assert user_ev3["content"] == ""
            assert [a["attachment_id"] for a in user_ev3["attachments"]] == [att2["attachment_id"]]

            # 4. Later Turn to inspect history placeholder for image-only Turns
            _send(ws, "text_4", "Summarize what we saw.", [])

        # Turn 1: fresh user message with non-empty fallback text + image_url
        turn1_users = [m for m in router.stream_messages[0] if m["role"] == "user"]
        assert len(turn1_users) == 1
        assert isinstance(turn1_users[0]["content"], list)
        turn1_parts = cast(list[dict[str, Any]], turn1_users[0]["content"])
        assert turn1_parts[0]["type"] == "text"
        assert str(turn1_parts[0]["text"]).strip() != ""
        assert str(turn1_parts[1]["image_url"]["url"]).startswith("data:image/jpeg;base64,")

        # Turn 2: history for Turn 1 has clean placeholder with NO leading space
        turn2_users = [m for m in router.stream_messages[1] if m["role"] == "user"]
        assert turn2_users[0]["content"] == "[1 image attachment(s) omitted]"

        # Turn 3 (follow-up image-only): images MUST be on a fresh user message, NOT on Turn 2's
        turn3_users = [m for m in router.stream_messages[2] if m["role"] == "user"]
        assert len(turn3_users) == 3
        assert turn3_users[1]["content"] == "Thanks, next question."
        assert isinstance(turn3_users[2]["content"], list)
        turn3_parts = cast(list[dict[str, Any]], turn3_users[2]["content"])
        assert turn3_parts[0]["type"] == "text"
        assert str(turn3_parts[0]["text"]).strip() != ""
        assert str(turn3_parts[1]["image_url"]["url"]).startswith("data:image/jpeg;base64,")

        # Turn 4: both image-only Turns appear cleanly in history without leading spaces
        turn4_users = [m for m in router.stream_messages[3] if m["role"] == "user"]
        assert turn4_users[0]["content"] == "[1 image attachment(s) omitted]"
        assert turn4_users[2]["content"] == "[1 image attachment(s) omitted]"

        # Timeline persistence stores content == "" for image-only user messages
        timeline = client.get("/api/timeline", headers=headers).json()
        user_msgs = [m for m in timeline["messages"] if m["role"] == "user"]
        assert user_msgs[0]["content"] == ""
        assert user_msgs[0]["attachments"][0]["attachment_id"] == att1["attachment_id"]
        assert user_msgs[2]["content"] == ""
        assert user_msgs[2]["attachments"][0]["attachment_id"] == att2["attachment_id"]
