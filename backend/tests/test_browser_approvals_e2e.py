"""End-to-end WS/REST integration tests for browser Approval Gates, redirects, and redaction."""

from __future__ import annotations

import json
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


class _ScriptedLLM:
    def __init__(self, steps: list[list[LLMStreamItem]]) -> None:
        self._steps = list(steps)
        self.recorded_messages: list[list[dict[str, Any]]] = []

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
        step = self._steps.pop(0) if self._steps else [LLMTextDelta(delta="Done.")]
        for item in step:
            yield item
        yield LLMStepMetadata(model_provider="fake", model_id="fake/model")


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
        approval_timeout_seconds=5.0,
    )


def _pair(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "browser-test"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until(
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 120
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        ev = cast(dict[str, Any], ws.receive_json())
        events.append(ev)
        if predicate(ev):
            return events
        if ev.get("type") == "turn.error":
            raise AssertionError(f"Unexpected turn.error: {ev}; all: {events}")
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


class TestBrowserApprovalsEndToEnd:
    def test_site_grant_high_risk_badge_and_secret_redaction_in_trace(self, tmp_path: Path) -> None:
        home = tmp_path / "purrcy_home"
        fake_mcp = FakeMcpClientManager()
        fake_mcp.set_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_navigate",
            McpToolCallResult(
                text=(
                    "- Page URL: https://app.example.com/login?token=url_secret_1\n"
                    "- Page Title: Login\n"
                    '  - textbox "Password" [ref=e5]\n'
                    '  - button "Sign in" [ref=e6]\n'
                )
            ),
        )
        fake_mcp.set_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_type",
            McpToolCallResult(text="- Page URL: https://app.example.com/login\nTyped."),
        )
        fake_mcp.set_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_click",
            McpToolCallResult(text="- Page URL: https://app.example.com/dashboard\nClicked."),
        )
        fake_mcp.set_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_evaluate",
            McpToolCallResult(
                text="Eval result: sk-proj-1234567890abcdef123456 Cookie: sid=secretcookie99"
            ),
        )

        llm = _ScriptedLLM(
            [
                # Step 1: navigate to unapproved public origin -> 2-button nav gate
                [
                    LLMToolCall(
                        call_id="c1",
                        name="browser_navigate",
                        arguments=json.dumps(
                            {"url": "https://app.example.com/login?token=url_secret_1"}
                        ),
                    )
                ],
                # Step 2: navigate again on same origin -> auto-approved!
                [
                    LLMToolCall(
                        call_id="c2",
                        name="browser_navigate",
                        arguments=json.dumps({"url": "https://app.example.com/login"}),
                    )
                ],
                # Step 3: browser_type password -> 3-button gate; user chooses approve_site_task
                [
                    LLMToolCall(
                        call_id="c3",
                        name="browser_type",
                        arguments=json.dumps({"ref": "e5", "text": "MySuperSecretPW!"}),
                    )
                ],
                # Step 4: browser_click on same host -> auto-approved by approve_site_task!
                [
                    LLMToolCall(
                        call_id="c4",
                        name="browser_click",
                        arguments=json.dumps({"ref": "e6"}),
                    )
                ],
                # Step 5: high-risk browser_evaluate still requires 2-button High risk gate
                [
                    LLMToolCall(
                        call_id="c5",
                        name="browser_evaluate",
                        arguments=json.dumps({"function": "() => document.title"}),
                    )
                ],
                # Step 6: final reply
                [LLMTextDelta(delta="Signed in and inspected the dashboard.")],
            ]
        )

        app = create_app(deps=_make_deps(home, llm, fake_mcp))
        with TestClient(app) as client:
            token = _pair(client, app)
            headers = {"Authorization": f"Bearer {token}"}

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                snap = ws.receive_json()
                assert snap["type"] == "session.snapshot"

                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "m1", "text": "Sign into app"}
                )

                # 1. Navigation gate (2-button, no grant_scope_label, no risk_badge)
                evs = _recv_until(ws, lambda e: e.get("type") == "approval.request")
                nav_req = evs[-1]
                assert nav_req["tool_name"] == "browser_navigate"
                assert nav_req.get("grant_scope_label") is None
                assert nav_req.get("risk_badge") is None
                assert "url_secret_1" not in nav_req["detail"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": nav_req["approval_id"],
                        "decision": "approve",
                    }
                )

                # 2. Next gate MUST be browser_type (second navigate was auto-approved!)
                evs = _recv_until(ws, lambda e: e.get("type") == "approval.request")
                type_req = evs[-1]
                assert type_req["tool_name"] == "browser_type"
                assert type_req["grant_scope_label"] == "Approve on app.example.com (this task)"
                assert type_req.get("risk_badge") is None
                assert "MySuperSecretPW!" not in type_req["detail"]
                assert "[REDACTED]" in type_req["detail"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": type_req["approval_id"],
                        "decision": "approve_site_task",
                    }
                )

                # 3. Next gate MUST be browser_evaluate (browser_click was covered by site grant,
                #    but high-risk browser_evaluate is NEVER covered by approve_site_task!)
                evs = _recv_until(ws, lambda e: e.get("type") == "approval.request")
                eval_req = evs[-1]
                assert eval_req["tool_name"] == "browser_evaluate"
                assert eval_req.get("grant_scope_label") is None
                assert eval_req.get("risk_badge") == "High risk"
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": eval_req["approval_id"],
                        "decision": "approve",
                    }
                )

                # 4. Wait for final assistant message
                evs = _recv_until(
                    ws,
                    lambda e: (
                        e.get("type") == "timeline.message"
                        and e.get("role") == "assistant"
                        and e.get("is_final") is True
                    ),
                )
                turn_id = evs[-1]["turn_id"]

            # Verify Turn Trace has masked args & redacted evaluate output
            trace_resp = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
            assert trace_resp.status_code == 200
            trace = trace_resp.json()
            runs = {r["tool_name"] + f"#{r['ordinal']}": r for r in trace["tool_runs"]}
            type_run = next(r for r in trace["tool_runs"] if r["tool_name"] == "browser_type")
            assert "MySuperSecretPW!" not in type_run["args_json"]
            assert "[REDACTED]" in type_run["args_json"]

            eval_run = next(r for r in trace["tool_runs"] if r["tool_name"] == "browser_evaluate")
            assert "sk-proj-1234567890abcdef123456" not in (eval_run["output_text"] or "")
            assert "secretcookie99" not in (eval_run["output_text"] or "")
            assert len(runs) == 5

    def test_hard_blocks_never_open_approval_gate(self, tmp_path: Path) -> None:
        home = tmp_path / "purrcy_home"
        fake_mcp = FakeMcpClientManager()
        profile_cookies = home / "browser-profile" / "Cookies"
        profile_cookies.parent.mkdir(parents=True, exist_ok=True)
        profile_cookies.write_text("SECRET")

        llm = _ScriptedLLM(
            [
                [
                    LLMToolCall(
                        call_id="b1",
                        name="browser_navigate",
                        arguments=json.dumps({"url": "file:///etc/passwd"}),
                    ),
                    LLMToolCall(
                        call_id="b2",
                        name="browser_file_upload",
                        arguments=json.dumps({"paths": [str(profile_cookies)]}),
                    ),
                ],
                [LLMTextDelta(delta="Both actions were blocked by policy.")],
            ]
        )

        app = create_app(deps=_make_deps(home, llm, fake_mcp))
        with TestClient(app) as client:
            token = _pair(client, app)
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()
                ws.send_json({"type": "prompt.send", "client_msg_id": "m2", "text": "Try blocked"})
                evs = _recv_until(
                    ws,
                    lambda e: (
                        e.get("type") == "timeline.message"
                        and e.get("role") == "assistant"
                        and e.get("is_final") is True
                    ),
                )
                assert not any(e.get("type") == "approval.request" for e in evs)
                assert fake_mcp.calls == []

    def test_post_redirect_opens_ws_gate_and_reject_navigates_back(self, tmp_path: Path) -> None:
        home = tmp_path / "purrcy_home"
        fake_mcp = FakeMcpClientManager()
        # First navigate to origin A (approved), which redirects to unapproved public origin B
        fake_mcp.set_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_navigate",
            McpToolCallResult(
                text=(
                    "- Page URL: https://landing.example.org/promo\n"
                    "- Page Title: Promo\n"
                    "SECRET_REDIRECT_BODY"
                )
            ),
        )
        fake_mcp.set_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_navigate_back",
            McpToolCallResult(text="- Page URL: https://start.example.com/\nBack."),
        )

        llm = _ScriptedLLM(
            [
                [
                    LLMToolCall(
                        call_id="r1",
                        name="browser_navigate",
                        arguments=json.dumps({"url": "https://start.example.com/go"}),
                    )
                ],
                [LLMTextDelta(delta="Redirect was rejected by user.")],
            ]
        )

        app = create_app(deps=_make_deps(home, llm, fake_mcp))
        with TestClient(app) as client:
            token = _pair(client, app)
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()
                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "m3", "text": "Open start link"}
                )

                # 1. Approve initial navigation to start.example.com
                evs = _recv_until(ws, lambda e: e.get("type") == "approval.request")
                first_req = evs[-1]
                assert "start.example.com" in first_req["action_summary"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": first_req["approval_id"],
                        "decision": "approve",
                    }
                )

                # 2. Post-redirect gate opens for landing.example.org!
                evs = _recv_until(ws, lambda e: e.get("type") == "approval.request")
                redir_req = evs[-1]
                assert "landing.example.org" in redir_req["action_summary"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": redir_req["approval_id"],
                        "decision": "reject",
                    }
                )

                # 3. Wait for final assistant reply
                _recv_until(
                    ws,
                    lambda e: (
                        e.get("type") == "timeline.message"
                        and e.get("role") == "assistant"
                        and e.get("is_final") is True
                    ),
                )

            # Verify LLM received redirect_rejected and NOT the landing page content
            tool_msgs = [m for m in llm.recorded_messages[-1] if m.get("role") == "tool"]
            assert len(tool_msgs) == 1
            assert "redirect_rejected" in tool_msgs[0]["content"]
            assert "SECRET_REDIRECT_BODY" not in tool_msgs[0]["content"]
            assert any(c[1] == "browser_navigate_back" for c in fake_mcp.calls)
