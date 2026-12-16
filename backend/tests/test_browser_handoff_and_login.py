"""Tests for purrcy browser login, headed launcher seam, and mid-task Browser Handoff."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

import pytest

from purrcy.browser_handoff import (
    DisplayUnavailableError,
    FakeHeadedBrowserLauncher,
    ProductionHeadedBrowserLauncher,
    run_browser_login,
)
from purrcy.config import load_config_readonly
from purrcy.llm import LLMStepMetadata, LLMStreamItem, LLMTextDelta
from purrcy.paths import resolve_paths


class _LocalFakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]


class _LocalFakeTunnelProvider:
    public_url: str | None = None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ready(self) -> bool:
        return True


def _pair_device(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "handoff-test"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until_match(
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


class _LocalScriptedLLMRouter:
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
        del tools
        self.recorded_messages.append(json.loads(json.dumps(messages)))
        step = self._steps.pop(0) if self._steps else [LLMTextDelta(delta="Done.")]
        for item in step:
            yield item
        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")


class TestHeadedLauncherAndBrowserLogin:
    async def test_production_launcher_raises_display_unavailable_on_headless_linux(
        self, tmp_path: Path
    ) -> None:
        launcher = ProductionHeadedBrowserLauncher(platform_name="linux")
        with pytest.raises(DisplayUnavailableError, match="display"):
            await launcher.launch(
                profile_dir=tmp_path / "profile",
                url="https://github.com/login",
                channel="chromium",
                browsers_dir=tmp_path / "browsers",
                env={"PATH": "/usr/bin"},
            )

    async def test_browser_login_acquires_lease_opens_profile_and_releases_on_close(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        paths = resolve_paths({"PURRCY_HOME": str(home)})
        cfg = load_config_readonly(paths.config_file, env={})
        paths.admin_sock.parent.mkdir(parents=True, exist_ok=True)
        paths.admin_sock.write_text("", encoding="utf-8")

        admin_calls: list[dict[str, Any]] = []

        def fake_admin_request(_sock: Path, payload: dict[str, Any]) -> dict[str, Any]:
            admin_calls.append(dict(payload))
            if payload.get("action") == "browser.lease.acquire":
                return {"ok": True, "owner": payload["owner"]}
            if payload.get("action") == "browser.lease.release":
                return {"ok": True, "released": True}
            return {"ok": False, "error": "unexpected"}

        launcher = FakeHeadedBrowserLauncher(auto_close_after_seconds=0.01)
        result = await run_browser_login(
            paths,
            cfg,
            url="https://github.com/login",
            launcher=launcher,
            admin_request_fn=fake_admin_request,
        )

        assert result.ok is True
        assert len(launcher.launches) == 1
        assert launcher.launches[0].profile_dir == paths.browser_profile_dir
        assert launcher.launches[0].url == "https://github.com/login"
        assert launcher.launches[0].channel == "chromium"
        assert [c["action"] for c in admin_calls] == [
            "browser.lease.acquire",
            "browser.lease.release",
        ]
        assert admin_calls[0]["owner"] == "cli:login"
        assert admin_calls[0]["stop_headless"] is True
        assert admin_calls[1]["owner"] == "cli:login"

    async def test_browser_login_refuses_when_active_turn_or_task_holds_lease(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        paths = resolve_paths({"PURRCY_HOME": str(home)})
        cfg = load_config_readonly(paths.config_file, env={})
        paths.admin_sock.parent.mkdir(parents=True, exist_ok=True)
        paths.admin_sock.write_text("", encoding="utf-8")

        def fake_admin_request(_sock: Path, payload: dict[str, Any]) -> dict[str, Any]:
            if payload.get("action") == "browser.lease.acquire":
                return {
                    "ok": False,
                    "error": "Browser is currently in use by 'task:bg_123'.",
                    "active_owner": "task:bg_123",
                }
            return {"ok": True}

        launcher = FakeHeadedBrowserLauncher()
        result = await run_browser_login(
            paths,
            cfg,
            url="https://github.com/login",
            launcher=launcher,
            admin_request_fn=fake_admin_request,
        )

        assert result.ok is False
        assert "task:bg_123" in result.message
        assert launcher.launches == []

    async def test_browser_login_releases_lease_even_when_launch_fails(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        paths = resolve_paths({"PURRCY_HOME": str(home)})
        cfg = load_config_readonly(paths.config_file, env={})
        paths.admin_sock.parent.mkdir(parents=True, exist_ok=True)
        paths.admin_sock.write_text("", encoding="utf-8")

        admin_calls: list[dict[str, Any]] = []

        def fake_admin_request(_sock: Path, payload: dict[str, Any]) -> dict[str, Any]:
            admin_calls.append(dict(payload))
            return {"ok": True}

        launcher = FakeHeadedBrowserLauncher(fail_with_error="No graphical display available")
        result = await run_browser_login(
            paths,
            cfg,
            url="https://github.com/login",
            launcher=launcher,
            admin_request_fn=fake_admin_request,
        )

        assert result.ok is False
        assert "display" in result.message.lower()
        assert [c["action"] for c in admin_calls] == [
            "browser.lease.acquire",
            "browser.lease.release",
        ]
        # Ensure event loop remains healthy
        await asyncio.sleep(0)

    async def test_browser_login_against_live_host_admin_socket_stops_headless_and_enforces_lease(
        self, tmp_path: Path
    ) -> None:
        from asgi_lifespan import LifespanManager

        from purrcy.app import create_app
        from purrcy.deps import HostNodeDeps
        from purrcy.mcp_client import PLAYWRIGHT_SERVER_NAME, FakeMcpClientManager
        from test_app_and_contracts import (
            FakeEmbedder,
            FakeLLMRouter,
            FakeTunnelProvider,
            InMemorySecretStore,
        )

        home = tmp_path / "home"
        fake_mcp = FakeMcpClientManager()
        # Simulate an idle running headless @playwright/mcp subprocess
        await fake_mcp.call_tool(PLAYWRIGHT_SERVER_NAME, "browser_snapshot", {})
        assert fake_mcp.is_running(PLAYWRIGHT_SERVER_NAME) is True

        deps = HostNodeDeps(
            llm_router=FakeLLMRouter(),
            embedder=FakeEmbedder(),
            secret_store=InMemorySecretStore(),
            tunnel_provider=FakeTunnelProvider(),
            env={"PURRCY_HOME": str(home)},
            mcp_client_manager=fake_mcp,
        )
        app = create_app(deps=deps)

        async with LifespanManager(app):
            paths = app.state.paths
            cfg = app.state.config

            # 1. Refuses clearly when an active Turn holds the lease
            assert app.state.browser_lease.acquire("turn:active_1") is True
            busy_res = await run_browser_login(
                paths,
                cfg,
                url="https://github.com/login",
                launcher=FakeHeadedBrowserLauncher(),
            )
            assert busy_res.ok is False
            assert "turn:active_1" in busy_res.message
            assert fake_mcp.is_running(PLAYWRIGHT_SERVER_NAME) is True
            app.state.browser_lease.release("turn:active_1")

            # 2. Acquire lease, stop headless MCP, open headed, release on close
            launcher = FakeHeadedBrowserLauncher()
            login_task = asyncio.create_task(
                run_browser_login(
                    paths,
                    cfg,
                    url="https://github.com/login",
                    launcher=launcher,
                )
            )
            # Wait for headed process to spawn
            for _ in range(50):
                if launcher.latest_process is not None:
                    break
                await asyncio.sleep(0.01)

            assert launcher.latest_process is not None
            assert app.state.browser_lease.active_owner == "cli:login"
            assert fake_mcp.is_running(PLAYWRIGHT_SERVER_NAME) is False

            # Close headed window -> lease releases cleanly
            launcher.latest_process.close_window()
            login_res = await login_task
            assert login_res.ok is True
            assert app.state.browser_lease.active_owner is None

    def test_cli_browser_login_dispatches_and_returns_exit_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from purrcy import cli
        from purrcy.browser_handoff import BrowserLoginResult

        home = tmp_path / "home"
        monkeypatch.setenv("PURRCY_HOME", str(home))
        captured_urls: list[str | None] = []

        async def fake_login(
            paths: Any,
            cfg: Any,
            *,
            url: str | None = None,
            **_kwargs: Any,
        ) -> BrowserLoginResult:
            del cfg
            captured_urls.append(url)
            return BrowserLoginResult(
                ok=True,
                profile_dir=paths.browser_profile_dir,
                message="Login complete",
            )

        monkeypatch.setattr(cli, "run_browser_login", fake_login)
        exit_code = cli.main(["browser", "login", "https://example.com/signin"])
        assert exit_code == 0
        assert captured_urls == ["https://example.com/signin"]
        assert "Login complete" in capsys.readouterr().out


class _FakeWsManager:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        self.events.append(dict(payload))


class TestApprovalCoordinatorBrowserHandoff:
    async def test_display_error_stays_waiting_retry_pauses_expiry_and_resume_terminates(
        self, tmp_path: Path
    ) -> None:
        from purrcy.approvals import ApprovalCoordinator

        ws = _FakeWsManager()
        coordinator = ApprovalCoordinator(
            ws_manager=cast(Any, ws), default_turn_timeout_seconds=0.05
        )
        launcher = FakeHeadedBrowserLauncher()
        launcher.queue_error("No graphical display available")

        async def _open() -> Any:
            return await launcher.launch(
                profile_dir=tmp_path / "profile",
                url="https://github.com/login",
                channel="chromium",
                browsers_dir=tmp_path / "browsers",
            )

        handoff_task = asyncio.create_task(
            coordinator.request_browser_handoff(
                source="turn",
                turn_id="turn_1",
                reason="Complete 2FA login",
                redacted_url="https://github.com/login",
                on_open_workstation=_open,
                timeout_seconds=0.08,
            )
        )
        await asyncio.sleep(0.01)

        pending = coordinator.pending_snapshots()
        assert len(pending) == 1
        snap = pending[0]
        assert snap.kind == "browser_handoff"
        assert snap.handoff_state == "waiting"
        assert snap.handoff_error is None
        assert snap.expires_at is not None

        # First open attempt fails with DisplayUnavailableError -> stays waiting with handoff_error
        ok = await coordinator.handle_handoff_action(
            approval_id=snap.approval_id,
            action="open_workstation",
        )
        assert ok is True
        pending = coordinator.pending_snapshots()
        assert len(pending) == 1
        assert pending[0].handoff_state == "waiting"
        assert pending[0].handoff_error == "No graphical display available"
        assert coordinator.has_active_headed_handoff is False

        # Retry open succeeds -> enters handed_off and pauses/clears expiry timer
        ok = await coordinator.handle_handoff_action(
            approval_id=snap.approval_id,
            action="open_workstation",
        )
        assert ok is True
        pending = coordinator.pending_snapshots()
        assert len(pending) == 1
        assert pending[0].handoff_state == "handed_off"
        assert pending[0].handoff_error is None
        assert pending[0].expires_at is None
        assert coordinator.has_active_headed_handoff is True

        # Wait longer than the original 0.08s foreground timeout -> must NOT expire!
        await asyncio.sleep(0.12)
        assert not handoff_task.done()

        # Click Resume -> terminates headed process and resolves as approve
        proc = launcher.latest_process
        assert proc is not None
        ok = await coordinator.handle_handoff_action(
            approval_id=snap.approval_id,
            action="resume",
        )
        assert ok is True
        approval_id, decision = await handoff_task
        assert approval_id == snap.approval_id
        assert decision == "approve"
        assert proc.terminated is True
        assert coordinator.has_active_headed_handoff is False
        assert coordinator.pending_snapshots() == []
        assert ws.events[-1]["type"] == "approval.resolved"
        assert ws.events[-1]["decision"] == "approve"

    async def test_closing_headed_window_auto_resumes_handoff(self, tmp_path: Path) -> None:
        from purrcy.approvals import ApprovalCoordinator

        ws = _FakeWsManager()
        coordinator = ApprovalCoordinator(ws_manager=cast(Any, ws))
        launcher = FakeHeadedBrowserLauncher()

        async def _open() -> Any:
            return await launcher.launch(
                profile_dir=tmp_path / "profile",
                url="https://example.com/auth",
                channel="chromium",
                browsers_dir=tmp_path / "browsers",
            )

        handoff_task = asyncio.create_task(
            coordinator.request_browser_handoff(
                source="turn",
                turn_id="turn_2",
                reason="Solve CAPTCHA",
                redacted_url="https://example.com/auth",
                on_open_workstation=_open,
            )
        )
        await asyncio.sleep(0.01)
        snap = coordinator.pending_snapshots()[0]

        await coordinator.handle_handoff_action(
            approval_id=snap.approval_id,
            action="open_workstation",
        )
        assert launcher.latest_process is not None
        launcher.latest_process.close_window()

        _approval_id, decision = await handoff_task
        assert decision == "approve"
        assert coordinator.pending_snapshots() == []

    async def test_cancel_while_handed_off_terminates_process_and_resolves_reject(
        self, tmp_path: Path
    ) -> None:
        from purrcy.approvals import ApprovalCoordinator

        ws = _FakeWsManager()
        coordinator = ApprovalCoordinator(ws_manager=cast(Any, ws))
        launcher = FakeHeadedBrowserLauncher()

        async def _open() -> Any:
            return await launcher.launch(
                profile_dir=tmp_path / "profile",
                url="https://example.com/auth",
                channel="chromium",
                browsers_dir=tmp_path / "browsers",
            )

        handoff_task = asyncio.create_task(
            coordinator.request_browser_handoff(
                source="background_task",
                background_task_id="bg_1",
                background_task_title="Check billing",
                reason="Sign in to billing portal",
                redacted_url="https://example.com/auth",
                on_open_workstation=_open,
                timeout_seconds=None,
            )
        )
        await asyncio.sleep(0.01)
        snap = coordinator.pending_snapshots()[0]
        assert snap.expires_at is None

        await coordinator.handle_handoff_action(
            approval_id=snap.approval_id,
            action="open_workstation",
        )
        proc = launcher.latest_process
        assert proc is not None

        await coordinator.handle_handoff_action(
            approval_id=snap.approval_id,
            action="cancel",
        )
        _approval_id, decision = await handoff_task
        assert decision == "reject"
        assert proc.terminated is True
        assert coordinator.pending_snapshots() == []


class TestEndToEndBrowserHandoff:
    def test_foreground_handoff_error_retry_open_resume_and_diagnostics(
        self, tmp_path: Path
    ) -> None:
        from starlette.testclient import TestClient

        from purrcy.app import create_app
        from purrcy.deps import HostNodeDeps
        from purrcy.llm import LLMToolCall
        from purrcy.mcp_client import (
            PLAYWRIGHT_SERVER_NAME,
            FakeMcpClientManager,
            McpToolCallResult,
        )
        from purrcy.secrets import InMemorySecretStore

        fake_mcp = FakeMcpClientManager()
        fake_mcp.queue_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_snapshot",
            McpToolCallResult(
                text=(
                    "- Page URL: https://github.com/login?token=secret123\n"
                    "- Page Title: Sign in to GitHub\n"
                    "- heading 'Sign in'"
                )
            ),
        )
        fake_mcp.set_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_navigate",
            McpToolCallResult(text="Navigated to https://github.com/login"),
        )
        fake_mcp.queue_tool_result(
            PLAYWRIGHT_SERVER_NAME,
            "browser_snapshot",
            McpToolCallResult(
                text=(
                    "- Page URL: https://github.com/dashboard?session=tok999\n"
                    "- Page Title: GitHub Dashboard\n"
                    "- heading 'Welcome back'"
                )
            ),
        )

        launcher = FakeHeadedBrowserLauncher()
        launcher.queue_error("No graphical display available")

        router = _LocalScriptedLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="tc_1",
                        name="browser_snapshot",
                        arguments="{}",
                    )
                ],
                [
                    LLMToolCall(
                        call_id="tc_2",
                        name="browser_request_handoff",
                        arguments=json.dumps(
                            {
                                "reason": "Complete GitHub 2FA sign-in",
                                "url": "https://github.com/login?token=secret123",
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="You are signed in and on your GitHub Dashboard.")],
            ]
        )

        deps = HostNodeDeps(
            llm_router=router,
            embedder=_LocalFakeEmbedder(),
            secret_store=InMemorySecretStore(),
            tunnel_provider=_LocalFakeTunnelProvider(),
            env={"PURRCY_HOME": str(tmp_path / "home")},
            mcp_client_manager=fake_mcp,
            headed_browser_launcher=launcher,
        )
        app = create_app(deps=deps)

        with TestClient(app) as client:
            token = _pair_device(client, app)
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                snap_ev = ws.receive_json()
                assert snap_ev["type"] == "session.snapshot"

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_handoff_1",
                        "text": "Sign into GitHub for me",
                    }
                )

                events = _recv_until_match(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request" and ev.get("kind") == "browser_handoff"
                    ),
                )
                req = events[-1]
                approval_id = req["approval_id"]
                assert req["kind"] == "browser_handoff"
                assert req["handoff_state"] == "waiting"
                assert req["handoff_error"] is None
                assert req["action_summary"] == "Complete GitHub 2FA sign-in"
                assert "secret123" not in req["detail"]
                assert "github.com/login" in req["detail"]
                assert req["expires_at"] is not None
                assert fake_mcp.is_running(PLAYWRIGHT_SERVER_NAME) is True
                lease_owner = app.state.browser_lease.active_owner
                assert lease_owner is not None and lease_owner.startswith("turn:")

                # 1. Open fails when no graphical display -> stays waiting with handoff_error
                ws.send_json(
                    {
                        "type": "handoff.action",
                        "approval_id": approval_id,
                        "action": "open_workstation",
                    }
                )
                err_events = _recv_until_match(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request"
                        and ev.get("approval_id") == approval_id
                        and ev.get("handoff_error") is not None
                    ),
                )
                assert err_events[-1]["handoff_state"] == "waiting"
                assert "display" in err_events[-1]["handoff_error"].lower()

                # 2. Retry open succeeds -> stops headless MCP, keeps lease, pauses expiry
                ws.send_json(
                    {
                        "type": "handoff.action",
                        "approval_id": approval_id,
                        "action": "open_workstation",
                    }
                )
                handed_events = _recv_until_match(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request"
                        and ev.get("approval_id") == approval_id
                        and ev.get("handoff_state") == "handed_off"
                    ),
                )
                assert handed_events[-1]["handoff_error"] is None
                assert handed_events[-1]["expires_at"] is None
                assert fake_mcp.is_running(PLAYWRIGHT_SERVER_NAME) is False
                assert app.state.browser_lease.active_owner == lease_owner

                diag_resp = client.get(
                    "/api/diagnostics",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert diag_resp.status_code == 200
                assert diag_resp.json()["browser"]["status"] == "handed_off"

                # 3. Resume -> terminates headed, restarts headless, reloads URL, returns snapshot
                proc = launcher.latest_process
                assert proc is not None
                ws.send_json(
                    {
                        "type": "handoff.action",
                        "approval_id": approval_id,
                        "action": "resume",
                    }
                )
                final_events = _recv_until_match(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and ev.get("is_final") is True
                    ),
                )
                assert proc.terminated is True
                assert any(
                    ev.get("type") == "approval.resolved" and ev.get("decision") == "approve"
                    for ev in final_events
                )
                assert "GitHub Dashboard" in final_events[-1]["content"]

                # Verify headless restarted and reloaded the paused URL + took snapshot
                called_tools = [name for _srv, name, _args in fake_mcp.calls]
                assert "browser_navigate" in called_tools
                assert called_tools.count("browser_snapshot") >= 2

                # Verify LLM received redacted post-handoff snapshot without raw secret
                last_messages = router.recorded_messages[-1]
                tool_msgs = [m for m in last_messages if m.get("role") == "tool"]
                assert "tok999" not in tool_msgs[-1]["content"]
                assert "Welcome back" in tool_msgs[-1]["content"]

    def test_foreground_handoff_cancel_and_move_to_background(self, tmp_path: Path) -> None:
        from starlette.testclient import TestClient

        from purrcy.app import create_app
        from purrcy.deps import HostNodeDeps
        from purrcy.llm import LLMToolCall
        from purrcy.mcp_client import FakeMcpClientManager
        from purrcy.secrets import InMemorySecretStore

        fake_mcp = FakeMcpClientManager()
        launcher = FakeHeadedBrowserLauncher()
        router = _LocalScriptedLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="tc_cancel",
                        name="browser_request_handoff",
                        arguments=json.dumps(
                            {
                                "reason": "Solve CAPTCHA",
                                "url": "https://example.com/captcha",
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Understood, I cancelled the sign-in.")],
            ]
        )
        deps = HostNodeDeps(
            llm_router=router,
            embedder=_LocalFakeEmbedder(),
            secret_store=InMemorySecretStore(),
            tunnel_provider=_LocalFakeTunnelProvider(),
            env={"PURRCY_HOME": str(tmp_path / "home")},
            mcp_client_manager=fake_mcp,
            headed_browser_launcher=launcher,
        )
        app = create_app(deps=deps)

        with TestClient(app) as client:
            token = _pair_device(client, app)
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_handoff_cancel",
                        "text": "Check example.com",
                    }
                )
                events = _recv_until_match(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request" and ev.get("kind") == "browser_handoff"
                    ),
                )
                req = events[-1]
                approval_id = req["approval_id"]
                turn_id = req["turn_id"]

                # Move to background while handoff is waiting -> preserves kind & clears expires_at
                ws.send_json({"type": "turn.background", "turn_id": turn_id})
                promoted_events = _recv_until_match(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request"
                        and ev.get("approval_id") == approval_id
                        and ev.get("source") == "background_task"
                    ),
                )
                assert promoted_events[-1]["kind"] == "browser_handoff"
                assert promoted_events[-1]["expires_at"] is None
                assert app.state.browser_lease.active_owner == (
                    f"task:{promoted_events[-1]['background_task_id']}"
                )

                # Cancel the promoted handoff
                ws.send_json(
                    {
                        "type": "handoff.action",
                        "approval_id": approval_id,
                        "action": "cancel",
                    }
                )
                resolved = _recv_until_match(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.resolved"
                        and ev.get("approval_id") == approval_id
                    ),
                )
                assert resolved[-1]["decision"] == "reject"

    async def test_resume_after_browser_handoff_redacts_embedded_urls_and_secret_patterns(
        self, tmp_path: Path
    ) -> None:
        import time

        from purrcy.config import BrowserConfig, ToolsConfig
        from purrcy.db import Database
        from purrcy.mcp_client import (
            PLAYWRIGHT_SERVER_NAME,
            BrowserLeaseManager,
            FakeMcpClientManager,
            McpToolCallResult,
        )
        from purrcy.tools import LocalToolRunner

        db = Database(tmp_path / "test.db")
        await db.open()
        try:
            fake_mcp = FakeMcpClientManager()
            lease = BrowserLeaseManager()
            fake_mcp.set_tool_result(
                PLAYWRIGHT_SERVER_NAME,
                "browser_snapshot",
                McpToolCallResult(
                    text=(
                        "- Page URL: https://app.example.com/callback?access_token=oauth_topsecret_1\n"
                        "- Page Title: Authenticated App\n"
                        "- Page Snapshot:\n"
                        '  - link "API Docs": https://app.example.com/docs?tab=1&api_key=key_secret_999\n'
                        "  - text: OpenAI key sk-1234567890abcdefghijklmnop123456\n"
                        "  - text: GitHub token ghp_1234567890abcdef1234567890abcdef1234\n"
                        "  - text: Welcome back, Alice\n"
                    )
                ),
            )
            runner = LocalToolRunner(
                db=db,
                config=ToolsConfig(),
                mcp_client=fake_mcp,
                browser_lease=lease,
                browser_config=BrowserConfig(),
            )
            res = await runner.resume_after_browser_handoff(
                "https://app.example.com/callback?access_token=oauth_topsecret_1",
                lease_owner="turn:t_resume",
                started=time.monotonic(),
            )
            assert res.ok
            for surface in (res.llm_output, res.db_output):
                assert "oauth_topsecret_1" not in surface
                assert "key_secret_999" not in surface
                assert "sk-1234567890abcdefghijklmnop123456" not in surface
                assert "ghp_1234567890abcdef1234567890abcdef1234" not in surface
                assert "Welcome back, Alice" in surface
                assert "tab=1" in surface
        finally:
            await db.close()


@pytest.mark.live
class TestLiveHeadedBrowserHandoffSmoke:
    async def test_live_headed_browser_handoff_launch_and_terminate(
        self, tmp_path: Path
    ) -> None:
        """Opt-in live workstation smoke test for ProductionHeadedBrowserLauncher.

        Run manually on a workstation with an active display (KDE Plasma Wayland / X11 /
        macOS / Windows) via: pytest -m live -k handoff
        """
        import os

        from purrcy.paths import resolve_paths

        paths = resolve_paths(os.environ)
        launcher = ProductionHeadedBrowserLauncher()
        profile_dir = tmp_path / "live-handoff-profile"
        proc = await launcher.launch(
            profile_dir=profile_dir,
            url="about:blank",
            channel="chromium",
            browsers_dir=paths.playwright_browsers_dir,
        )
        try:
            assert proc.is_running is True
            await asyncio.sleep(0.5)
        finally:
            await proc.terminate()
        assert proc.is_running is False
