"""End-to-end Host Node integration tests for read-only browser tools, lease, and traces."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMStreamItem, LLMTextDelta, LLMToolCall
from purrcy.mcp_client import (
    PLAYWRIGHT_SERVER_NAME,
    FakeMcpClientManager,
    McpToolCallResult,
)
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
) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env={"PURRCY_HOME": str(home)},
        mcp_client_manager=mcp_client,
    )


def _pair(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "browser-test"})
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
            raise AssertionError(f"Received unexpected turn.error: {ev}; all events: {events}")
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


class _ScriptedBrowserLLMRouter:
    """Scripts sequential tool-call steps and records every messages snapshot sent to the LLM."""

    def __init__(self, steps: list[list[LLMStreamItem]]) -> None:
        self._steps = list(steps)
        self.recorded_messages: list[list[dict[str, Any]]] = []
        self.recorded_tools: list[list[dict[str, Any]]] = []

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
    ) -> AsyncIterator[LLMStreamItem]:
        self.recorded_messages.append(json.loads(json.dumps(messages)))
        self.recorded_tools.append(list(tools))
        step = self._steps.pop(0) if self._steps else [LLMTextDelta(delta="Done.")]
        for item in step:
            yield item
        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")


def test_foreground_turn_lazy_mcp_redacted_stage_trace_and_system_prompt(tmp_path: Path) -> None:
    fake_mcp = FakeMcpClientManager()
    fake_mcp.queue_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_snapshot",
        McpToolCallResult(
            text=(
                "- Page URL: https://github.com/org/private-repo?token=ghp_secret123&tab=code\n"
                "- Page Title: Private Repo · GitHub\n"
                "- heading 'Overview' [ref=e1]"
            )
        ),
    )
    fake_mcp.queue_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_find",
        McpToolCallResult(
            text=(
                "- Page URL: https://github.com/org/private-repo?token=ghp_secret123&tab=code\n"
                "- Page Title: Private Repo · GitHub\n"
                "- link 'README.md' [ref=e2]"
            )
        ),
    )

    router = _ScriptedBrowserLLMRouter(
        [
            [LLMToolCall(call_id="c1", name="browser_snapshot", arguments="{}")],
            [
                LLMToolCall(
                    call_id="c2",
                    name="browser_find",
                    arguments=json.dumps({"text": "secret-query-text"}),
                )
            ],
            [LLMTextDelta(delta="Found README.md on the repository page.")],
        ]
    )

    app = create_app(_make_deps(tmp_path / "home", router, fake_mcp))
    with TestClient(app) as client:
        # Lazy startup: zero MCP subprocess started on Host Node boot
        assert fake_mcp.start_count(PLAYWRIGHT_SERVER_NAME) == 0
        assert not fake_mcp.is_running(PLAYWRIGHT_SERVER_NAME)

        token = _pair(client, app)
        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()  # session.snapshot

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-browser-1",
                    "text": "Check the open GitHub tab",
                }
            )
            events = _recv_until(
                ws,
                lambda e: e.get("type") == "timeline.message" and e.get("role") == "assistant",
            )

        # Lazy launch happened exactly once
        assert fake_mcp.start_count(PLAYWRIGHT_SERVER_NAME) == 1
        # Lease released cleanly after turn completion
        assert app.state.browser_lease.active_owner is None

        # Verify system prompt guidance
        system_prompt = str(router.recorded_messages[0][0]["content"])
        assert "background_agent_spawn" in system_prompt
        assert "untrusted_web_content" in system_prompt

        # Verify Floating Status Stage status.update events use executing + redacted labels
        exec_stages = [
            str(e.get("stage_text", ""))
            for e in events
            if e.get("type") == "status.update" and e.get("mascot_state") == "executing"
        ]
        assert "Browsing…" in exec_stages
        assert "Searching github.com…" in exec_stages
        for stage in exec_stages:
            assert "private-repo" not in stage
            assert "ghp_secret123" not in stage
            assert "secret-query-text" not in stage

        # Verify Turn Trace API returns structured redacted browser_meta
        assistant_ev = next(
            e
            for e in events
            if e.get("type") == "timeline.message" and e.get("role") == "assistant"
        )
        turn_id = str(assistant_ev["turn_id"])
        trace_resp = client.get(
            f"/api/turns/{turn_id}/trace",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert trace_resp.status_code == 200
        trace = trace_resp.json()
        assert len(trace["tool_runs"]) == 2

        first_meta = trace["tool_runs"][0]["browser_meta"]
        assert first_meta is not None
        assert "ghp_secret123" not in first_meta["redacted_url"]
        assert "github.com/org/private-repo" in first_meta["redacted_url"]
        assert first_meta["page_title"] == "Private Repo · GitHub"
        assert first_meta["action_label"] == "Reading github.com…"


def test_in_loop_snapshot_pruning_keeps_latest_two_in_turn(tmp_path: Path) -> None:
    fake_mcp = FakeMcpClientManager()
    for i in range(1, 4):
        fake_mcp.queue_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_snapshot",
            McpToolCallResult(
                text=(
                    f"- Page URL: https://page{i}.example.com/view\n"
                    f"- Page Title: Page {i}\n" + (f"content-{i}-" * 300)
                )
            ),
        )

    router = _ScriptedBrowserLLMRouter(
        [
            [LLMToolCall(call_id="s1", name="browser_snapshot", arguments="{}")],
            [LLMToolCall(call_id="s2", name="browser_snapshot", arguments="{}")],
            [LLMToolCall(call_id="s3", name="browser_snapshot", arguments="{}")],
            [LLMTextDelta(delta="Checked all 3 snapshots.")],
        ]
    )

    app = create_app(_make_deps(tmp_path / "home", router, fake_mcp))
    with TestClient(app) as client:
        token = _pair(client, app)
        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-browser-2",
                    "text": "Take 3 snapshots",
                }
            )
            _recv_until(
                ws,
                lambda e: e.get("type") == "timeline.message" and e.get("role") == "assistant",
            )

    # On the 4th LLM call, snapshot 1 must be compacted while snapshots 2 & 3 stay verbatim
    fourth_msgs = router.recorded_messages[3]
    tool_contents = [m["content"] for m in fourth_msgs if m.get("role") == "tool"]
    assert len(tool_contents) == 3
    assert tool_contents[0].startswith(
        "[Earlier snapshot of https://page1.example.com/view omitted"
    )
    assert "content-2-" in tool_contents[1]
    assert "content-3-" in tool_contents[2]


def test_background_agent_task_browser_tools_and_trace_metadata(tmp_path: Path) -> None:
    fake_mcp = FakeMcpClientManager()
    fake_mcp.set_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_snapshot",
        McpToolCallResult(
            text=(
                "- Page URL: https://news.ycombinator.com/item?id=42&session=secret99\n"
                "- Page Title: Hacker News\n"
                "- heading 'Top Story'"
            )
        ),
    )

    router = _ScriptedBrowserLLMRouter(
        [
            # Foreground turn spawns agent task
            [
                LLMToolCall(
                    call_id="spawn1",
                    name="background_agent_spawn",
                    arguments=json.dumps({"title": "Read HN", "brief": "Snapshot the open page"}),
                )
            ],
            # Foreground turn replies after spawn
            [LLMTextDelta(delta="Started background browse.")],
            # Agent task calls browser_snapshot
            [LLMToolCall(call_id="bg_snap", name="browser_snapshot", arguments="{}")],
            # Agent task finishes
            [LLMTextDelta(delta="Top story is visible on Hacker News.")],
            # Reactive follow-up turn
            [LLMTextDelta(delta="The background browse finished: Top story on Hacker News.")],
        ]
    )

    app = create_app(_make_deps(tmp_path / "home", router, fake_mcp))
    with TestClient(app) as client:
        token = _pair(client, app)
        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-browser-3",
                    "text": "Browse HN in background",
                }
            )
            events = _recv_until(
                ws,
                lambda e: (
                    e.get("type") == "background.updated"
                    and isinstance(e.get("task"), dict)
                    and e["task"].get("status") == "completed"
                ),
            )

        bg_ev = next(
            e
            for e in events
            if e.get("type") == "background.updated" and e["task"].get("status") == "completed"
        )
        task_id = str(bg_ev["task"]["task_id"])

        # Lease released cleanly
        assert app.state.browser_lease.active_owner is None

        trace_resp = client.get(
            f"/api/background-tasks/{task_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert trace_resp.status_code == 200
        trace = trace_resp.json()
        assert len(trace["tool_runs"]) == 1
        meta = trace["tool_runs"][0]["browser_meta"]
        assert meta is not None
        assert "secret99" not in meta["redacted_url"]
        assert meta["page_title"] == "Hacker News"
        assert meta["action_label"] == "Reading news.ycombinator.com…"


def test_move_to_background_transfers_browser_lease_seamlessly(tmp_path: Path) -> None:
    fake_mcp = FakeMcpClientManager()
    fake_mcp.set_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_snapshot",
        McpToolCallResult(text="- Page URL: https://docs.python.org/3/\n- Page Title: Python Docs"),
    )

    entered_second_step = threading.Event()
    release_second_step = threading.Event()

    class _PromotingBrowserRouter:
        def __init__(self) -> None:
            self._step = 0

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
        ) -> AsyncIterator[LLMStreamItem]:
            self._step += 1
            if self._step == 1:
                yield LLMToolCall(call_id="c1", name="browser_snapshot", arguments="{}")
                yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
                return
            if self._step == 2:
                entered_second_step.set()
                while not release_second_step.is_set():
                    await asyncio.sleep(0.01)
                yield LLMToolCall(call_id="c2", name="browser_find", arguments='{"text": "Docs"}')
                yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
                return
            yield LLMTextDelta(delta="Promoted browser task complete.")
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")

    app = create_app(_make_deps(tmp_path / "home", _PromotingBrowserRouter(), fake_mcp))
    with TestClient(app) as client:
        token = _pair(client, app)
        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-browser-4",
                    "text": "Inspect Python docs",
                }
            )
            assert entered_second_step.wait(timeout=5.0)

            # Foreground Turn holds the browser lease right now
            initial_owner = app.state.browser_lease.active_owner
            assert initial_owner is not None
            assert initial_owner.startswith("turn:")
            turn_id = initial_owner.removeprefix("turn:")

            # Promote to background
            ws.send_json({"type": "turn.background", "turn_id": turn_id})
            # Wait briefly for lease transfer
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                owner = app.state.browser_lease.active_owner
                if owner is not None and owner.startswith("task:"):
                    break
                time.sleep(0.01)

            transferred_owner = app.state.browser_lease.active_owner
            assert transferred_owner is not None
            assert transferred_owner.startswith("task:")
            # MCP server was NOT restarted on promotion
            assert fake_mcp.start_count(PLAYWRIGHT_SERVER_NAME) == 1

            # Release second step so promoted task finishes its second browser tool call
            release_second_step.set()
            _recv_until(
                ws,
                lambda e: (
                    e.get("type") == "background.updated"
                    and isinstance(e.get("task"), dict)
                    and e["task"].get("status") == "completed"
                ),
            )

        assert fake_mcp.start_count(PLAYWRIGHT_SERVER_NAME) == 1
        assert app.state.browser_lease.active_owner is None
