"""Tests for image Attachments: upload, Timeline linking, vision routing, history placeholder."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from typing import Any, cast

from PIL import Image
from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.browser_policy import BrowserExecutionContext
from purrcy.config import BrowserConfig, ToolsConfig
from purrcy.db import Database
from purrcy.llm import LLMStreamItem, LLMTextDelta, LLMToolCall
from purrcy.mcp_client import (
    PLAYWRIGHT_SERVER_NAME,
    FakeMcpClientManager,
    McpImagePayload,
    McpToolCallResult,
)
from purrcy.paths import resolve_paths
from purrcy.timestamps import TIMESTAMP_PREFIX_RE, strip_leading_timestamp
from purrcy.tools import LocalToolRunner, tool_stage_label
from purrcy.turns import TurnOrchestrator
from purrcy.ws import ConnectionManager
from test_browser_screenshots_and_vision import (
    _make_deps,  # pyright: ignore[reportPrivateUsage]
    _pair,  # pyright: ignore[reportPrivateUsage]
    _RoleRecordingLLMRouter,  # pyright: ignore[reportPrivateUsage]
)

ORIGIN = {"Origin": "https://app.purrcy.ai"}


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
        assert client.post("/api/attachments", headers=headers, content=b"").status_code == 400

        # Cross-origin CORS preflight must allow X-Attachment-Filename.
        preflight = client.options(
            "/api/attachments",
            headers={
                **ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": (
                    "authorization, content-type, x-attachment-filename"
                ),
            },
        )
        assert preflight.status_code == 200
        assert (
            "x-attachment-filename"
            in preflight.headers.get("access-control-allow-headers", "").lower()
        )

        # Non-image file upload is accepted as kind="file" and served with download headers.
        file_resp = client.post(
            "/api/attachments",
            headers={
                **headers,
                "Content-Type": "text/plain",
                "X-Attachment-Filename": "notes.txt",
            },
            content=b"hello world",
        )
        assert file_resp.status_code == 201
        file_item = file_resp.json()
        assert file_item["kind"] == "file"
        assert file_item["filename"] == "notes.txt"
        assert file_item["mime_type"] == "text/plain"
        assert file_item["byte_size"] == 11
        assert file_item["width"] is None and file_item["height"] is None
        got_file = client.get(f"/api/attachments/{file_item['attachment_id']}", headers=headers)
        assert got_file.status_code == 200
        assert got_file.content == b"hello world"
        assert got_file.headers["x-content-type-options"] == "nosniff"
        assert "attachment;" in got_file.headers["content-disposition"]
        assert (
            client.delete(
                f"/api/attachments/{file_item['attachment_id']}", headers=headers
            ).status_code
            == 204
        )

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


def test_history_placeholder_for_assistant_message_with_text_and_attachment(
    tmp_path: Path,
) -> None:
    """An assistant message with text and an attachment keeps both in later Turn history."""
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "plot.png").write_bytes(_png((64, 32)))

    router = _RoleRecordingLLMRouter(
        chat_steps=[
            [
                LLMToolCall(
                    call_id="call_attach_hist",
                    name="attach_image",
                    arguments=json.dumps({"path": "plot.png"}),
                )
            ],
            [LLMTextDelta(delta="Here is your chart!")],
        ]
    )
    app = create_app(
        _make_deps(
            tmp_path / "home",
            router,
            FakeMcpClientManager(),
            extra_env={"PURRCY_TOOLS_DEFAULT_WORKING_DIR": str(work_dir)},
        )
    )
    with TestClient(app) as client:
        token = _pair(client, app)
        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            _send(ws, "hist-1", "Show me plot.png", [])
            _send(ws, "hist-2", "What did you show?", [])

    second_turn_assistants = [m for m in router.stream_messages[-1] if m["role"] == "assistant"]
    assert not TIMESTAMP_PREFIX_RE.match(second_turn_assistants[0]["content"])
    assert second_turn_assistants[0]["content"] == (
        "Here is your chart! [1 image attachment(s) omitted]"
    )


def test_explicit_vision_override_is_preferred_over_vision_capable_chat(tmp_path: Path) -> None:
    """An explicitly configured vision role wins over a vision-capable chat model."""
    router = _RoleRecordingLLMRouter(
        effective_roles={"chat": "openai/gpt-4o", "vision": "openai/gpt-4.1"},
        explicit_roles={"chat": "openai/gpt-4o", "vision": "openai/gpt-4.1"},
    )
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(
            client,
            headers,
            {"chat": "openai/gpt-4o", "vision": "openai/gpt-4.1"},
        )
        att = client.post("/api/attachments", headers=headers, content=_png()).json()
        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            _send(ws, "v3", "look", [att["attachment_id"]])
    assert router.stream_roles[0] == "vision"


def test_attach_image_tool_exposed_without_background_tasks(tmp_path: Path) -> None:
    """attach_image stays available even when Background Tasks are disabled."""
    paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "purrcy_home")})
    db = Database(paths.db_file)
    router = _RoleRecordingLLMRouter()
    orchestrator = TurnOrchestrator(
        db=db,
        llm_router=cast(Any, router),
        ws_manager=ConnectionManager(),
        background_tasks=None,
    )
    names = [
        s["function"]["name"]
        for s in orchestrator._active_tool_schemas()  # pyright: ignore[reportPrivateUsage]
    ]
    assert "attach_image" in names
    assert "background_agent_spawn" not in names


def test_attach_image_tool_schema_and_security_policy(tmp_path: Path) -> None:
    paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "purrcy_home")})
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    runner = LocalToolRunner(
        db=Database(paths.db_file),
        config=ToolsConfig(default_working_dir=str(work_dir)),
        browser_config=BrowserConfig(enabled=True),
        browser_traces_dir=paths.browser_traces_dir,
        paths=paths,
    )

    fg_names = [s["function"]["name"] for s in runner.get_foreground_tool_schemas()]
    agent_names = [s["function"]["name"] for s in runner.get_agent_task_tool_schemas()]
    assert "attach_image" in fg_names
    assert "attach_image" not in agent_names
    assert tool_stage_label("attach_image") == "Attaching image..."

    # Credential paths are unconditionally blocked before approval.
    cred_block = runner.check_pre_approval_block("attach_image", {"path": "~/.ssh/id_rsa"})
    assert cred_block is not None
    assert "blocked_credential_path" in cred_block

    # Leading/trailing whitespace must not bypass the credential-path block.
    padded_block = runner.check_pre_approval_block("attach_image", {"path": "  ~/.ssh/id_rsa\n"})
    assert padded_block is not None
    assert "blocked_credential_path" in padded_block

    # Normal local image is not blocked and does not require approval when not web-tainted.
    normal_img = work_dir / "chart.png"
    assert runner.check_pre_approval_block("attach_image", {"path": str(normal_img)}) is None
    assert runner.needs_approval("attach_image", {"path": str(normal_img)}) is False

    # Web-tainted context escalates local-path attach_image to require approval...
    tainted = BrowserExecutionContext(web_tainted=True)
    assert (
        runner.needs_approval("attach_image", {"path": str(normal_img)}, browser_context=tainted)
        is True
    )
    # ...but exempts browser downloads, browser trace screenshots, and screenshot sources.
    dl_file = paths.browser_downloads_dir / "dl.png"
    ss_file = paths.browser_traces_dir / "turn_1" / "tr_1.jpg"
    assert (
        runner.needs_approval("attach_image", {"path": str(dl_file)}, browser_context=tainted)
        is False
    )
    assert (
        runner.needs_approval("attach_image", {"path": str(ss_file)}, browser_context=tainted)
        is False
    )
    # The browser-managed exemptions are reachable: they are not hard-blocked.
    assert runner.check_pre_approval_block("attach_image", {"path": str(dl_file)}) is None
    assert runner.check_pre_approval_block("attach_image", {"path": str(ss_file)}) is None
    assert (
        runner.needs_approval("attach_image", {"latest_screenshot": True}, browser_context=tainted)
        is False
    )
    assert (
        runner.needs_approval(
            "attach_image", {"screenshot_tool_run_id": "tr_1"}, browser_context=tainted
        )
        is False
    )


def test_attach_image_local_file_and_idempotent_replay(tmp_path: Path) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "plot.png").write_bytes(_png((64, 32)))

    router = _RoleRecordingLLMRouter(
        chat_steps=[
            [
                LLMToolCall(
                    call_id="call_attach_1",
                    name="attach_image",
                    arguments=json.dumps({"path": "plot.png"}),
                )
            ],
            [LLMTextDelta(delta="Here is your chart!")],
        ]
    )
    app = create_app(
        _make_deps(
            tmp_path / "home",
            router,
            FakeMcpClientManager(),
            extra_env={"PURRCY_TOOLS_DEFAULT_WORKING_DIR": str(work_dir)},
        )
    )
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()

            events = _send(ws, "att-local-1", "Show me plot.png", [])
            assistant_ev = next(
                e
                for e in events
                if e["type"] == "timeline.message" and e["role"] == "assistant" and e["is_final"]
            )
            assert assistant_ev["content"] == "Here is your chart!"
            assert len(assistant_ev["attachments"]) == 1
            att = assistant_ev["attachments"][0]
            assert att["width"] == 64 and att["height"] == 32
            attachment_id = att["attachment_id"]

            # Idempotent replay must also include the assistant attachment.
            replay_events = _send(ws, "att-local-1", "Show me plot.png", [])
            replay_assistant = next(
                e
                for e in replay_events
                if e["type"] == "timeline.message" and e["role"] == "assistant" and e["is_final"]
            )
            assert [a["attachment_id"] for a in replay_assistant["attachments"]] == [attachment_id]

        # Timeline REST endpoint includes the assistant attachment.
        timeline = client.get("/api/timeline", headers=headers).json()
        assistant_msg = next(m for m in timeline["messages"] if m["role"] == "assistant")
        assert [a["attachment_id"] for a in assistant_msg["attachments"]] == [attachment_id]

        # Attachment bytes are readable over authenticated HTTP.
        got = client.get(f"/api/attachments/{attachment_id}", headers=headers)
        assert got.status_code == 200
        assert got.headers["content-type"] == "image/jpeg"


def test_attach_image_latest_screenshot_and_by_tool_run_id(tmp_path: Path) -> None:
    home = tmp_path / "home"
    jpeg_buf = BytesIO()
    Image.new("RGB", (120, 80), (30, 120, 220)).save(jpeg_buf, format="JPEG")
    ss_b64 = base64.b64encode(jpeg_buf.getvalue()).decode("ascii")

    fake_mcp = FakeMcpClientManager()
    fake_mcp.set_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_take_screenshot",
        McpToolCallResult(
            text="- Page URL: https://docs.example.com/dashboard\nCaptured screenshot.\n",
            images=(McpImagePayload(data_base64=ss_b64, mime_type="image/jpeg"),),
        ),
    )

    router = _RoleRecordingLLMRouter(
        chat_steps=[
            [
                LLMToolCall(
                    call_id="c_ss_1",
                    name="browser_take_screenshot",
                    arguments=json.dumps({"type": "jpeg"}),
                )
            ],
            [
                LLMToolCall(
                    call_id="c_att_latest",
                    name="attach_image",
                    arguments=json.dumps({"latest_screenshot": True}),
                )
            ],
            [LLMTextDelta(delta="Attached the latest screenshot.")],
        ]
    )
    app = create_app(
        _make_deps(
            home,
            router,
            fake_mcp,
            extra_env={"PURRCY_BROWSER_ENABLED": "true"},
        )
    )
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()

            events = _send(ws, "ss-latest-1", "Take and attach a screenshot", [])
            assistant_ev = next(
                e
                for e in events
                if e["type"] == "timeline.message" and e["role"] == "assistant" and e["is_final"]
            )
            assert len(assistant_ev["attachments"]) == 1
            att = assistant_ev["attachments"][0]
            assert att["width"] == 120 and att["height"] == 80
            latest_att_id = att["attachment_id"]

        # Prune trace screenshots on disk; Timeline attachment remains readable.
        traces_dir = resolve_paths({"PURRCY_HOME": str(home)}).browser_traces_dir
        for jpg in traces_dir.rglob("*.jpg"):
            jpg.unlink()
        got = client.get(f"/api/attachments/{latest_att_id}", headers=headers)
        assert got.status_code == 200
        assert got.headers["content-type"] == "image/jpeg"

        # Now test attaching by explicit screenshot_tool_run_id in a fresh Turn.
        trace_resp = client.get(
            f"/api/turns/{assistant_ev['turn_id']}/trace", headers=headers
        ).json()
        prev_turn_run_id = next(
            r["tool_run_id"]
            for r in trace_resp["tool_runs"]
            if r["tool_name"] == "browser_take_screenshot"
        )

        captured_run_id: list[str] = []

        class _ByIdRouter(_RoleRecordingLLMRouter):
            async def stream_with_tools(
                self,
                role: str,
                messages: list[dict[str, Any]],
                tools: list[dict[str, Any]],
                *,
                metadata_out: Any = None,
            ) -> AsyncIterator[LLMStreamItem]:
                tool_msgs = [m for m in messages if m.get("role") == "tool"]
                if len(tool_msgs) == 0:
                    yield LLMToolCall(
                        call_id="c_ss_2",
                        name="browser_take_screenshot",
                        arguments=json.dumps({"type": "jpeg"}),
                    )
                    return
                if len(tool_msgs) == 1:
                    # Find the tool_run_id just persisted for the current Turn
                    cursor = await app.state.db.connection.execute(
                        "SELECT tool_run_id FROM tool_runs "
                        "WHERE tool_name = 'browser_take_screenshot' "
                        "ORDER BY created_at DESC LIMIT 1"
                    )
                    row = await cursor.fetchone()
                    await cursor.close()
                    assert row is not None
                    captured_run_id.append(str(row["tool_run_id"]))
                    # First try a tool_run_id from a previous Turn (must fail),
                    # then attach the current Turn's screenshot_tool_run_id (must succeed).
                    yield LLMToolCall(
                        call_id="c_att_wrong_turn",
                        name="attach_image",
                        arguments=json.dumps({"screenshot_tool_run_id": prev_turn_run_id}),
                    )
                    yield LLMToolCall(
                        call_id="c_att_by_id",
                        name="attach_image",
                        arguments=json.dumps({"screenshot_tool_run_id": captured_run_id[0]}),
                    )
                    return
                self.stream_messages.append(messages)
                yield LLMTextDelta(delta="Attached by tool_run_id.")

        app.state.turns._llm_router = _ByIdRouter()
        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            events = _send(ws, "ss-by-id-1", "Attach specific screenshot", [])
            assistant_ev = next(
                e
                for e in events
                if e["type"] == "timeline.message" and e["role"] == "assistant" and e["is_final"]
            )
            assert len(assistant_ev["attachments"]) == 1
            by_id_att = assistant_ev["attachments"][0]
            assert by_id_att["width"] == 120 and by_id_att["height"] == 80

        last_msgs = app.state.turns._llm_router.stream_messages[-1]
        tool_outputs = {
            m["tool_call_id"]: m["content"] for m in last_msgs if m.get("role") == "tool"
        }
        assert "Error:" in tool_outputs["c_att_wrong_turn"]
        assert json.loads(tool_outputs["c_att_by_id"])["status"] == "ok"


def test_attach_image_validation_and_max_limit(tmp_path: Path) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    for i in range(11):
        (work_dir / f"img_{i}.png").write_bytes(_png((40, 30)))
    (work_dir / "not_an_image.txt").write_text("hello world", encoding="utf-8")

    router = _RoleRecordingLLMRouter(
        chat_steps=[
            [
                LLMToolCall(call_id="e_none", name="attach_image", arguments=json.dumps({})),
                LLMToolCall(
                    call_id="e_both",
                    name="attach_image",
                    arguments=json.dumps({"path": "img_0.png", "latest_screenshot": True}),
                ),
                LLMToolCall(
                    call_id="e_missing",
                    name="attach_image",
                    arguments=json.dumps({"path": "missing.png"}),
                ),
                LLMToolCall(
                    call_id="e_invalid",
                    name="attach_image",
                    arguments=json.dumps({"path": "not_an_image.txt"}),
                ),
                *[
                    LLMToolCall(
                        call_id=f"ok_{i}",
                        name="attach_image",
                        arguments=json.dumps({"path": f"img_{i}.png"}),
                    )
                    for i in range(10)
                ],
                LLMToolCall(
                    call_id="e_eleventh",
                    name="attach_image",
                    arguments=json.dumps({"path": "img_10.png"}),
                ),
            ],
            [LLMTextDelta(delta="Attached 10 images.")],
        ]
    )
    app = create_app(
        _make_deps(
            tmp_path / "home",
            router,
            FakeMcpClientManager(),
            extra_env={"PURRCY_TOOLS_DEFAULT_WORKING_DIR": str(work_dir)},
        )
    )
    with TestClient(app) as client:
        token = _pair(client, app)
        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            events = _send(ws, "att-limit-1", "Attach many images", [])
            assistant_ev = next(
                e
                for e in events
                if e["type"] == "timeline.message" and e["role"] == "assistant" and e["is_final"]
            )
            assert len(assistant_ev["attachments"]) == 10

        tool_outputs = {
            m["tool_call_id"]: m["content"]
            for m in router.stream_messages[-1]
            if m.get("role") == "tool"
        }
        for bad_id in ("e_none", "e_both", "e_missing", "e_invalid", "e_eleventh"):
            assert "Error:" in tool_outputs[bad_id], (bad_id, tool_outputs[bad_id])
        assert "At most 10" in tool_outputs["e_eleventh"]
        for i in range(10):
            assert json.loads(tool_outputs[f"ok_{i}"])["status"] == "ok"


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

        # Turn 2: history for Turn 1 has clean placeholder with NO extra leading space after stamp
        turn2_users = [m for m in router.stream_messages[1] if m["role"] == "user"]
        assert TIMESTAMP_PREFIX_RE.match(turn2_users[0]["content"])
        assert strip_leading_timestamp(turn2_users[0]["content"]) == (
            "[1 image attachment(s) omitted]"
        )

        # Turn 3 (follow-up image-only): images MUST be on a fresh user message, NOT on Turn 2's
        turn3_users = [m for m in router.stream_messages[2] if m["role"] == "user"]
        assert len(turn3_users) == 3
        assert TIMESTAMP_PREFIX_RE.match(turn3_users[1]["content"])
        assert strip_leading_timestamp(turn3_users[1]["content"]) == "Thanks, next question."
        assert isinstance(turn3_users[2]["content"], list)
        turn3_parts = cast(list[dict[str, Any]], turn3_users[2]["content"])
        assert turn3_parts[0]["type"] == "text"
        assert str(turn3_parts[0]["text"]).strip() != ""
        assert str(turn3_parts[1]["image_url"]["url"]).startswith("data:image/jpeg;base64,")

        # Turn 4: both image-only Turns appear cleanly in history without extra leading spaces
        turn4_users = [m for m in router.stream_messages[3] if m["role"] == "user"]
        assert TIMESTAMP_PREFIX_RE.match(turn4_users[0]["content"])
        assert strip_leading_timestamp(turn4_users[0]["content"]) == (
            "[1 image attachment(s) omitted]"
        )
        assert TIMESTAMP_PREFIX_RE.match(turn4_users[2]["content"])
        assert strip_leading_timestamp(turn4_users[2]["content"]) == (
            "[1 image attachment(s) omitted]"
        )

        # Timeline persistence stores content == "" for image-only user messages
        timeline = client.get("/api/timeline", headers=headers).json()
        user_msgs = [m for m in timeline["messages"] if m["role"] == "user"]
        assert user_msgs[0]["content"] == ""
        assert user_msgs[0]["attachments"][0]["attachment_id"] == att1["attachment_id"]
        assert user_msgs[2]["content"] == ""
        assert user_msgs[2]["attachments"][0]["attachment_id"] == att2["attachment_id"]


def test_file_attachment_hybrid_delivery_and_prior_turn_placeholder(tmp_path: Path) -> None:
    # Text-only model should still accept non-image file attachments without vision_unavailable.
    router = _RoleRecordingLLMRouter(effective_roles={"chat": "ollama/llama3.2"})
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(client, headers, {"chat": "ollama/llama3.2"})

        att = client.post(
            "/api/attachments",
            headers={
                **headers,
                "Content-Type": "text/x-python",
                "X-Attachment-Filename": "script.py",
            },
            content=b"def add(a, b):\n    return a + b\n",
        ).json()
        assert att["kind"] == "file"

        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            _send(ws, "file-m1", "Review this script", [att["attachment_id"]])
            _send(ws, "file-m2", "What did it return?", [])

        turn1_user = [m for m in router.stream_messages[0] if m["role"] == "user"][-1]
        assert isinstance(turn1_user["content"], str)
        assert "Review this script" in turn1_user["content"]
        assert "def add(a, b):" in turn1_user["content"]
        assert "script.py" in turn1_user["content"]
        assert att["attachment_id"] in turn1_user["content"]

        # Prior Turn placeholder preserves filename + path without re-sending full file contents.
        turn2_users = [m for m in router.stream_messages[1] if m["role"] == "user"]
        assert "[Attached file: script.py" in turn2_users[0]["content"]
        assert "def add(a, b):" not in turn2_users[0]["content"]


def test_pdf_attachment_native_and_fallback_plus_markitdown_html(tmp_path: Path) -> None:
    router = _RoleRecordingLLMRouter(effective_roles={"chat": "openai/gpt-4o"})
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        _set_roles(client, headers, {"chat": "openai/gpt-4o"})

        pdf_att = client.post(
            "/api/attachments",
            headers={
                **headers,
                "Content-Type": "application/pdf",
                "X-Attachment-Filename": "report.pdf",
            },
            content=b"%PDF-1.4\n%fake\n",
        ).json()
        html_att = client.post(
            "/api/attachments",
            headers={
                **headers,
                "Content-Type": "text/html",
                "X-Attachment-Filename": "summary.html",
            },
            content=b"<html><body><h1>Quarterly Report</h1><p>Revenue grew 20%.</p></body></html>",
        ).json()

        with client.websocket_connect("/ws/agent", headers=ORIGIN) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            _send(ws, "pdf-m1", "Summarize", [pdf_att["attachment_id"], html_att["attachment_id"]])

        turn1_user = [m for m in router.stream_messages[0] if m["role"] == "user"][-1]
        assert isinstance(turn1_user["content"], list)
        parts = cast(list[dict[str, Any]], turn1_user["content"])
        text_part = str(parts[0]["text"])
        assert "Quarterly Report" in text_part
        assert "Revenue grew 20%." in text_part
        file_parts = [p for p in parts if p.get("type") == "file"]
        assert len(file_parts) == 1
        assert file_parts[0]["file"]["filename"] == "report.pdf"
        assert str(file_parts[0]["file"]["file_data"]).startswith("data:application/pdf;base64,")


def test_attachments_dir_classified_as_purrcy_readable(tmp_path: Path) -> None:
    from purrcy.autonomy import classify_path
    from purrcy.paths import HostPaths

    home = (tmp_path / "home").resolve()
    paths = HostPaths(
        config_dir=home / "config",
        data_dir=home / "data",
        state_dir=home / "state",
        cache_dir=home / "cache",
        runtime_dir=None,
    )
    scratch = (tmp_path / "scratch").resolve()
    sample = (paths.attachments_dir / "att_deadbeef.pdf").resolve()
    assert classify_path(sample, scratch_dir=scratch, host_paths=paths) == "purrcy_readable"
