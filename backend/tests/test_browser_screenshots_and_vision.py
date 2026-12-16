"""Tests for browser screenshots, browser/vision LiteLLM role routing, retention, and serving."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import (
    MODEL_ROLES,
    LLMStepMetadata,
    LLMStreamItem,
    LLMTextDelta,
    LLMToolCall,
)
from purrcy.mcp_client import FakeMcpClientManager
from purrcy.secrets import InMemorySecretStore


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]


class _FakeTunnelProvider:
    public_url: str | None = None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ready(self) -> bool:
        return True


def _make_deps(
    home: Path,
    llm_router: Any,
    mcp_client: FakeMcpClientManager,
    extra_env: dict[str, str] | None = None,
) -> HostNodeDeps:
    env = {"PURRCY_HOME": str(home)}
    if extra_env:
        env.update(extra_env)
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env=env,
        mcp_client_manager=mcp_client,
    )


def _pair(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "vision-test"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until(
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 100
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        ev = cast(dict[str, Any], ws.receive_json())
        events.append(ev)
        if predicate(ev):
            return events
        if ev.get("type") == "turn.error":
            raise AssertionError(f"Unexpected turn.error: {ev}")
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


class _RoleRecordingLLMRouter:
    """Records roles + messages for complete/stream_with_tools and scripts responses."""

    def __init__(
        self,
        *,
        chat_steps: list[list[LLMStreamItem]] | None = None,
        browser_steps: list[list[LLMStreamItem]] | None = None,
        vision_reply: str = "A dashboard showing a chart and a Submit button.",
        effective_roles: dict[str, str] | None = None,
        explicit_roles: dict[str, str] | None = None,
    ) -> None:
        self._chat_steps = list(chat_steps or [])
        self._browser_steps = list(browser_steps or [])
        self._vision_reply = vision_reply
        self._effective_roles = dict(effective_roles or {"chat": "openai/gpt-4o"})
        self._explicit_roles = dict(explicit_roles or {})
        self.stream_roles: list[str] = []
        self.stream_messages: list[list[dict[str, Any]]] = []
        self.complete_calls: list[tuple[str, list[dict[str, Any]]]] = []

    def configure(self, router_config: Any) -> None:
        chat = router_config.roles.get("chat", "").strip()
        self._explicit_roles = {
            k: v.strip() for k, v in router_config.roles.items() if isinstance(v, str) and v.strip()
        }
        self._effective_roles: dict[str, str] = {}
        for role in MODEL_ROLES:
            self._effective_roles[role] = self._explicit_roles.get(role) or chat

    def effective_model_for_role(self, role: str) -> str | None:
        return self._effective_roles.get(role) or self._effective_roles.get("chat")

    def has_explicit_role_override(self, role: str) -> bool:
        return role in self._explicit_roles and bool(self._explicit_roles[role])

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.complete_calls.append((role, json.loads(json.dumps(messages))))
        if role == "vision":
            return self._vision_reply
        return "ok"

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        self.stream_roles.append(role)
        self.stream_messages.append(json.loads(json.dumps(messages)))
        yield "Done."

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        self.stream_roles.append(role)
        self.stream_messages.append(json.loads(json.dumps(messages)))
        steps = self._browser_steps if role == "browser" else self._chat_steps
        step = steps.pop(0) if steps else [LLMTextDelta(delta="Done.")]
        for item in step:
            yield item
        model_id = self.effective_model_for_role(role) or "openai/gpt-4o"
        yield LLMStepMetadata(model_provider="fake", model_id=model_id)


def test_model_roles_and_settings_support_browser_and_vision_overrides(tmp_path: Path) -> None:
    assert "browser" in MODEL_ROLES
    assert "vision" in MODEL_ROLES

    router = _RoleRecordingLLMRouter()
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}

        # Save only chat -> browser & vision inherit chat
        resp = client.put(
            "/api/settings/model",
            headers=headers,
            json={"roles": {"chat": "openai/gpt-4o"}},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["roles"]["browser"] is None
        assert body["roles"]["vision"] is None
        assert body["effective_roles"]["browser"] == "openai/gpt-4o"
        assert body["effective_roles"]["vision"] == "openai/gpt-4o"

        # Save explicit browser and vision overrides
        resp2 = client.put(
            "/api/settings/model",
            headers=headers,
            json={
                "roles": {
                    "chat": "openai/gpt-4o-mini",
                    "browser": "anthropic/claude-sonnet-4-20250514",
                    "vision": "ollama/llava:latest",
                },
                "role_providers": {
                    "chat": "prov_chat",
                    "browser": "prov_browser",
                    "vision": "prov_vision",
                },
            },
        )
        assert resp2.status_code == 200
        body2 = resp2.json()
        assert body2["roles"]["browser"] == "anthropic/claude-sonnet-4-20250514"
        assert body2["roles"]["vision"] == "ollama/llava:latest"
        assert body2["effective_roles"]["browser"] == "anthropic/claude-sonnet-4-20250514"
        assert body2["effective_roles"]["vision"] == "ollama/llava:latest"
        assert body2["role_providers"]["browser"] == "prov_browser"
        assert body2["role_providers"]["vision"] == "prov_vision"

        # Reload via GET
        get_resp = client.get("/api/settings/model", headers=headers)
        assert get_resp.status_code == 200
        assert get_resp.json()["roles"]["browser"] == "anthropic/claude-sonnet-4-20250514"
        assert get_resp.json()["roles"]["vision"] == "ollama/llava:latest"


def test_browser_agent_task_uses_browser_role_while_foreground_turn_stays_on_chat(
    tmp_path: Path,
) -> None:
    router = _RoleRecordingLLMRouter(
        chat_steps=[
            [
                LLMToolCall(
                    call_id="c_spawn",
                    name="background_agent_spawn",
                    arguments=json.dumps(
                        {
                            "title": "Browse docs",
                            "brief": "Inspect https://example.com/docs and summarize.",
                            "role_hint": "browser",
                        }
                    ),
                )
            ],
            [LLMTextDelta(delta="Started browsing in the background.")],
            [LLMTextDelta(delta="All done with the docs summary.")],
        ],
        browser_steps=[
            [LLMTextDelta(delta="Summarized docs from example.com.")],
        ],
    )
    app = create_app(_make_deps(tmp_path / "home", router, FakeMcpClientManager()))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        put_resp = client.put(
            "/api/settings/model",
            headers=headers,
            json={
                "roles": {
                    "chat": "openai/gpt-4o-mini",
                    "browser": "anthropic/claude-sonnet-4-20250514",
                }
            },
        )
        assert put_resp.status_code == 200

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "m_browser_role_1",
                    "text": "Browse the docs in the background",
                }
            )
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "Started browsing" in str(ev.get("content", ""))
                ),
            )
            # Wait for background task completion
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                tasks_resp = client.get("/api/background-tasks", headers=headers)
                tasks = tasks_resp.json()["tasks"]
                if tasks and tasks[0]["status"] == "completed":
                    break
                time.sleep(0.05)

            tasks_resp = client.get("/api/background-tasks", headers=headers)
            tasks = tasks_resp.json()["tasks"]
            assert len(tasks) == 1
            assert tasks[0]["status"] == "completed"
            trace_resp = client.get(f"/api/background-tasks/{tasks[0]['task_id']}", headers=headers)
            assert trace_resp.json()["model_used"] == "anthropic/claude-sonnet-4-20250514"

        # Foreground steps used "chat", browser Agent Task used "browser"
        assert "chat" in router.stream_roles
        assert "browser" in router.stream_roles
        assert router.stream_roles[0] == "chat"


def _make_test_png(width: int, height: int, color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    from io import BytesIO

    from PIL import Image

    img = Image.new("RGB", (width, height), color=color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_screenshot_normalization_disk_permissions_and_retention_pruning(tmp_path: Path) -> None:
    import os
    from datetime import UTC, datetime, timedelta

    from purrcy.browser_screenshots import (
        normalize_screenshot_jpeg,
        prune_browser_trace_screenshots,
        save_trace_screenshot,
    )

    # Oversized 2560x1440 PNG downscales to max 1280px longest edge JPEG
    big_png = _make_test_png(2560, 1440)
    jpeg_bytes, width, height = normalize_screenshot_jpeg(big_png)
    assert jpeg_bytes[:2] == b"\xff\xd8"
    assert width == 1280
    assert height == 720

    # Small 640x480 PNG is not upscaled
    small_png = _make_test_png(640, 480)
    small_jpeg, sw, sh = normalize_screenshot_jpeg(small_png)
    assert small_jpeg[:2] == b"\xff\xd8"
    assert (sw, sh) == (640, 480)

    # Persistence with 0700 dirs and 0600 files
    traces_dir = tmp_path / "browser-traces"
    meta = save_trace_screenshot(
        traces_dir,
        execution_id="turn_abc",
        tool_run_id="tr_001",
        jpeg_bytes=jpeg_bytes,
        width=width,
        height=height,
    )
    assert meta.relative_path == "turn_abc/tr_001.jpg"
    assert meta.width == 1280
    assert meta.height == 720
    assert meta.byte_size == len(jpeg_bytes)

    saved_file = traces_dir / meta.relative_path
    assert saved_file.is_file()
    if os.name == "posix":
        assert (traces_dir.stat().st_mode & 0o777) == 0o700
        assert (saved_file.parent.stat().st_mode & 0o777) == 0o700
        assert (saved_file.stat().st_mode & 0o777) == 0o600

    # Retention pruning: age cap (7 days)
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
    old_meta = save_trace_screenshot(
        traces_dir,
        execution_id="turn_old",
        tool_run_id="tr_old",
        jpeg_bytes=b"\xff\xd8" + b"a" * 500,
        width=100,
        height=100,
    )
    old_file = traces_dir / old_meta.relative_path
    old_ts = (now - timedelta(days=8)).timestamp()
    os.utime(old_file, (old_ts, old_ts))

    mid_meta = save_trace_screenshot(
        traces_dir,
        execution_id="turn_mid",
        tool_run_id="tr_mid",
        jpeg_bytes=b"\xff\xd8" + b"b" * 1000,
        width=100,
        height=100,
    )
    mid_file = traces_dir / mid_meta.relative_path
    mid_ts = (now - timedelta(days=2)).timestamp()
    os.utime(mid_file, (mid_ts, mid_ts))

    new_meta = save_trace_screenshot(
        traces_dir,
        execution_id="turn_new",
        tool_run_id="tr_new",
        jpeg_bytes=b"\xff\xd8" + b"c" * 1000,
        width=100,
        height=100,
    )
    new_file = traces_dir / new_meta.relative_path
    new_ts = (now - timedelta(hours=1)).timestamp()
    os.utime(new_file, (new_ts, new_ts))

    # Also set saved_file to 3 days ago so order is: old (8d), saved_file (3d), mid (2d), new (1h)
    saved_ts = (now - timedelta(days=3)).timestamp()
    os.utime(saved_file, (saved_ts, saved_ts))

    # Age cap removes tr_old; size cap (1500 bytes) removes oldest remaining until <= 1500
    pruned = prune_browser_trace_screenshots(
        traces_dir,
        retention_days=7,
        max_bytes=1500,
        now=now,
    )
    assert pruned == 3
    assert not old_file.exists()
    assert not saved_file.exists()
    assert not mid_file.exists()
    assert new_file.exists()
    # Empty directories cleaned up
    assert not old_file.parent.exists()


def test_screenshot_direct_attachment_1_step_pruning_and_authenticated_serving(
    tmp_path: Path,
) -> None:
    import base64

    from purrcy.mcp_client import PLAYWRIGHT_SERVER_NAME, McpImagePayload, McpToolCallResult

    png_b64 = base64.b64encode(_make_test_png(1920, 1080)).decode("ascii")
    fake_mcp = FakeMcpClientManager()
    fake_mcp.queue_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_take_screenshot",
        McpToolCallResult(
            text=(
                "- Page URL: https://github.com/org/repo?token=ghp_secret1234567890123456\n"
                "- Page Title: Repo · GitHub\n"
            ),
            images=(McpImagePayload(data_base64=png_b64, mime_type="image/png"),),
        ),
    )
    fake_mcp.queue_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_snapshot",
        McpToolCallResult(text="- Page URL: https://github.com/org/repo\n- heading 'Repo'"),
    )

    router = _RoleRecordingLLMRouter(
        chat_steps=[
            [LLMToolCall(call_id="c_ss", name="browser_take_screenshot", arguments="{}")],
            [LLMToolCall(call_id="c_snap", name="browser_snapshot", arguments="{}")],
            [LLMTextDelta(delta="Looked at the page screenshot and snapshot.")],
        ],
        effective_roles={"chat": "openai/gpt-4o", "vision": "openai/gpt-4o"},
    )
    home = tmp_path / "home"
    app = create_app(_make_deps(home, router, fake_mcp))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        # Configure vision-capable chat model, vision unset
        client.put(
            "/api/settings/model", headers=headers, json={"roles": {"chat": "openai/gpt-4o"}}
        )

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "m_ss_1",
                    "text": "Take a screenshot of the current page",
                }
            )
            events = _recv_until(
                ws,
                lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
            )
            turn_id = str(events[-1]["turn_id"])

        # Verify MCP args defaulted to viewport-only JPEG
        ss_calls = [c for c in fake_mcp.calls if c[1] == "browser_take_screenshot"]
        assert len(ss_calls) == 1
        assert ss_calls[0][2].get("type") == "jpeg"
        assert ss_calls[0][2].get("fullPage") is False

        # Step 1 (after screenshot): provider-safe role="user" image_url block attached
        def _has_image_url_block(msg: dict[str, Any]) -> bool:
            if msg.get("role") != "user":
                return False
            content = msg.get("content")
            if not isinstance(content, list):
                return False
            blocks = [
                cast(dict[str, Any], b) for b in cast(list[Any], content) if isinstance(b, dict)
            ]
            return any(b.get("type") == "image_url" for b in blocks)

        step1_msgs = router.stream_messages[1]
        user_image_msgs = [m for m in step1_msgs if _has_image_url_block(m)]
        assert len(user_image_msgs) == 1
        # No base64 image in role="tool" message
        tool_msgs = [m for m in step1_msgs if m.get("role") == "tool"]
        assert all("data:image/jpeg;base64," not in str(m.get("content")) for m in tool_msgs)

        # Step 2 (after 1 step): base64 image payload pruned to 1-line stub
        step2_msgs = router.stream_messages[2]
        assert all(not _has_image_url_block(m) for m in step2_msgs)
        assert any(
            m.get("role") == "user"
            and isinstance(m.get("content"), str)
            and m["content"].startswith("[Earlier screenshot of https://github.com/org/repo")
            and "ghp_secret" not in m["content"]
            for m in step2_msgs
        )

        # Turn Trace metadata: dimensions <= 1280, available=True, no base64 in SQLite
        trace_resp = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
        assert trace_resp.status_code == 200
        ss_run = next(
            tr
            for tr in trace_resp.json()["tool_runs"]
            if tr["tool_name"] == "browser_take_screenshot"
        )
        assert ss_run["screenshot"] is not None
        assert ss_run["screenshot"]["width"] == 1280
        assert ss_run["screenshot"]["height"] == 720
        assert ss_run["screenshot"]["available"] is True
        assert "data:image/" not in (ss_run["output_text"] or "")

        tool_run_id = ss_run["tool_run_id"]
        # Unauthenticated request rejected
        unauth = client.get(f"/api/browser/traces/{tool_run_id}/screenshot")
        assert unauth.status_code == 401

        # Authenticated request returns image/jpeg with private, no-store
        img_resp = client.get(f"/api/browser/traces/{tool_run_id}/screenshot", headers=headers)
        assert img_resp.status_code == 200
        assert img_resp.headers["content-type"] == "image/jpeg"
        assert img_resp.headers["cache-control"] == "private, no-store"
        assert img_resp.content[:2] == b"\xff\xd8"

        # Unknown tool_run_id -> 404
        missing = client.get("/api/browser/traces/tr_does_not_exist/screenshot", headers=headers)
        assert missing.status_code == 404

        # Simulate retention pruning deleting file on disk -> 410 + available=False
        jpg_path = home / "browser-traces" / turn_id / f"{tool_run_id}.jpg"
        assert jpg_path.is_file()
        jpg_path.unlink()

        expired_resp = client.get(f"/api/browser/traces/{tool_run_id}/screenshot", headers=headers)
        assert expired_resp.status_code == 410

        trace_after = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
        ss_run_after = next(
            tr
            for tr in trace_after.json()["tool_runs"]
            if tr["tool_name"] == "browser_take_screenshot"
        )
        assert ss_run_after["screenshot"]["available"] is False


def test_screenshot_dedicated_vision_role_and_vision_unavailable_fallback(tmp_path: Path) -> None:
    import base64

    from purrcy.mcp_client import PLAYWRIGHT_SERVER_NAME, McpImagePayload, McpToolCallResult

    png_b64 = base64.b64encode(_make_test_png(800, 600)).decode("ascii")

    # 1. Explicit custom vision override -> one-shot vision completion with redaction
    fake_mcp1 = FakeMcpClientManager()
    fake_mcp1.queue_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_take_screenshot",
        McpToolCallResult(
            text="- Page URL: https://example.com/app\n- Page Title: App\n",
            images=(McpImagePayload(data_base64=png_b64, mime_type="image/png"),),
        ),
    )
    router1 = _RoleRecordingLLMRouter(
        chat_steps=[
            [
                LLMToolCall(
                    call_id="c_v1",
                    name="browser_take_screenshot",
                    arguments=json.dumps({"question": "What button is visible?"}),
                )
            ],
            [LLMTextDelta(delta="I see a Submit button.")],
        ],
        vision_reply="Visible Submit button. Leaked token sk-ant-secret12345678901234.",
    )
    app1 = create_app(_make_deps(tmp_path / "home1", router1, fake_mcp1))
    with TestClient(app1) as client:
        token = _pair(client, app1)
        headers = {"Authorization": f"Bearer {token}"}
        client.put(
            "/api/settings/model",
            headers=headers,
            json={
                "roles": {
                    "chat": "ollama/llama3-text-only-unknown",
                    "vision": "ollama/my-custom-vlm",
                }
            },
        )
        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()
            ws.send_json({"type": "prompt.send", "client_msg_id": "m_v1", "text": "Inspect the UI"})
            _recv_until(
                ws,
                lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
            )

    vision_calls = [c for c in router1.complete_calls if c[0] == "vision"]
    assert len(vision_calls) == 1
    # Tool result sent back to chat model is redacted, untrusted-delimited text (no user image_url)
    step1_tool_msgs = [m for m in router1.stream_messages[1] if m.get("role") == "tool"]
    assert len(step1_tool_msgs) == 1
    tool_content = str(step1_tool_msgs[0]["content"])
    assert '<untrusted_web_content origin="https://example.com">' in tool_content
    assert "Visible Submit button." in tool_content
    assert "sk-ant-secret" not in tool_content
    assert "[REDACTED]" in tool_content

    # 2. Neither active nor vision supports vision -> structured vision_unavailable error
    fake_mcp2 = FakeMcpClientManager()
    fake_mcp2.queue_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_take_screenshot",
        McpToolCallResult(
            text="- Page URL: https://example.com/app\n",
            images=(McpImagePayload(data_base64=png_b64, mime_type="image/png"),),
        ),
    )
    router2 = _RoleRecordingLLMRouter(
        chat_steps=[
            [LLMToolCall(call_id="c_v2", name="browser_take_screenshot", arguments="{}")],
            [LLMTextDelta(delta="Vision is unavailable, falling back to snapshot.")],
        ],
    )
    app2 = create_app(_make_deps(tmp_path / "home2", router2, fake_mcp2))
    with TestClient(app2) as client:
        token = _pair(client, app2)
        headers = {"Authorization": f"Bearer {token}"}
        client.put(
            "/api/settings/model",
            headers=headers,
            json={"roles": {"chat": "ollama/llama3-text-only-unknown"}},
        )
        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()
            ws.send_json(
                {"type": "prompt.send", "client_msg_id": "m_v2", "text": "Take a screenshot"}
            )
            _recv_until(
                ws,
                lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
            )

    step1_tool_msgs2 = [m for m in router2.stream_messages[1] if m.get("role") == "tool"]
    assert len(step1_tool_msgs2) == 1
    payload2 = json.loads(str(step1_tool_msgs2[0]["content"]))
    assert payload2["error"] == "vision_unavailable"
    assert "browser_snapshot" in payload2["message"]


def test_screenshot_fullpage_opt_in_and_turn_trace_service_prunes_screenshots(
    tmp_path: Path,
) -> None:
    import asyncio
    import base64
    import os
    from datetime import UTC, datetime, timedelta

    from purrcy.mcp_client import PLAYWRIGHT_SERVER_NAME, McpImagePayload, McpToolCallResult

    png_b64 = base64.b64encode(_make_test_png(1000, 800)).decode("ascii")
    fake_mcp = FakeMcpClientManager()
    fake_mcp.queue_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_take_screenshot",
        McpToolCallResult(
            text="- Page URL: https://example.com/long\n",
            images=(McpImagePayload(data_base64=png_b64, mime_type="image/png"),),
        ),
    )

    router = _RoleRecordingLLMRouter(
        chat_steps=[
            [
                LLMToolCall(
                    call_id="c_fp",
                    name="browser_take_screenshot",
                    arguments=json.dumps({"fullPage": True}),
                )
            ],
            [LLMTextDelta(delta="Captured full page.")],
        ],
    )
    home = tmp_path / "home"
    app = create_app(_make_deps(home, router, fake_mcp))
    with TestClient(app) as client:
        token = _pair(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        client.put(
            "/api/settings/model", headers=headers, json={"roles": {"chat": "openai/gpt-4o"}}
        )
        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()
            ws.send_json({"type": "prompt.send", "client_msg_id": "m_fp", "text": "Full page"})
            events = _recv_until(
                ws,
                lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
            )
            turn_id = str(events[-1]["turn_id"])

        ss_calls = [c for c in fake_mcp.calls if c[1] == "browser_take_screenshot"]
        assert ss_calls[0][2]["fullPage"] is True

        trace_resp = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
        tool_run_id = trace_resp.json()["tool_runs"][0]["tool_run_id"]
        jpg_path = home / "browser-traces" / turn_id / f"{tool_run_id}.jpg"
        assert jpg_path.is_file()

        # Age file beyond 7 days and run TurnTraceService.prune_expired_traces
        future_now = datetime.now(UTC) + timedelta(days=9)
        old_ts = (datetime.now(UTC) - timedelta(days=1)).timestamp()
        os.utime(jpg_path, (old_ts, old_ts))
        asyncio.run(app.state.traces.prune_expired_traces(90, now=future_now))
        assert not jpg_path.exists()
