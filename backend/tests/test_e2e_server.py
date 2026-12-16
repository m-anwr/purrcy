"""Unit tests for the dedicated Playwright E2E server launcher."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

from starlette.testclient import TestClient

from e2e_server import create_e2e_app
from purrcy.llm import LLMStreamItem, LLMTextDelta


def test_e2e_app_serves_health_and_test_hooks_excluded_from_openapi(tmp_path: Path) -> None:
    app = create_e2e_app(
        purrcy_home=tmp_path / "home",
        workspace_dir=tmp_path / "workspace",
    )

    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        # Test-only /_e2e routes must never pollute the OpenAPI contract
        openapi = client.get("/openapi.json")
        assert openapi.status_code == 200
        paths = openapi.json()["paths"]
        assert not any(path.startswith("/_e2e") for path in paths)

        # Generate a pairing code and pair a device over the real endpoint
        code_resp = client.post("/_e2e/pair-code")
        assert code_resp.status_code == 200
        code = code_resp.json()["code"]

        pair_resp = client.post(
            "/api/auth/pair",
            json={"code": code, "device_name": "E2E Sanity"},
        )
        assert pair_resp.status_code == 200
        token = pair_resp.json()["access_token"]

        # Adjust approval timeout cleanly
        timeout_resp = client.post("/_e2e/approval-timeout", json={"seconds": 1.5})
        assert timeout_resp.status_code == 200
        assert timeout_resp.json()["approval_timeout_seconds"] == 1.5

        # Workspace file inspection rejects traversal and reports missing files
        missing = client.get("/_e2e/workspace-file", params={"path": "nope.txt"})
        assert missing.status_code == 200
        assert missing.json() == {"exists": False, "content": None}

        traversal = client.get("/_e2e/workspace-file", params={"path": "../escape.txt"})
        assert traversal.status_code == 400

        # Provider creation & offline verification work with FakeProviderDiscoveryClient
        create_prov = client.post(
            "/api/providers",
            headers={"Authorization": f"Bearer {token}"},
            json={"provider_type": "openai", "name": "OpenAI E2E", "api_key": "sk-e2e-test-1234"},
        )
        assert create_prov.status_code == 200
        provider_id = create_prov.json()["id"]

        verify = client.post(
            f"/api/providers/{provider_id}/verify",
            headers={"Authorization": f"Bearer {token}"},
            json={},
        )
        assert verify.status_code == 200
        assert verify.json()["ok"] is True

        # Gate release hook creates workspace gate file and rejects invalid names
        gate_resp = client.post("/_e2e/gate/test-shell-1")
        assert gate_resp.status_code == 200
        assert gate_resp.json() == {"gate": "test-shell-1", "released": True}
        gate_file = client.get("/_e2e/workspace-file", params={"path": "test-shell-1.gate"})
        assert gate_file.status_code == 200
        assert gate_file.json()["exists"] is True

        bad_gate = client.post("/_e2e/gate/..bad")
        assert bad_gate.status_code == 400


async def test_fake_llm_router_background_task_scenarios() -> None:
    import asyncio
    import json

    from e2e_server import FakeLLMRouter
    from purrcy.llm import LLMTextDelta, LLMToolCall

    router = FakeLLMRouter()

    # 1. Shell Task spawn scenario
    shell_items = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "[BG_SHELL_SPAWN:gate=sh1,title=Run build]"}],
            [],
        )
    ]
    shell_calls = [i for i in shell_items if isinstance(i, LLMToolCall)]
    assert len(shell_calls) == 1
    assert shell_calls[0].name == "background_shell_spawn"
    shell_args = json.loads(shell_calls[0].arguments)
    assert shell_args["title"] == "Run build"
    assert "sh1.gate" in shell_args["command"]

    # 2. Agent Task with mid-flight Approval Gate scenario
    agent_items = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "[BG_AGENT_APPROVAL:title=Audit writer]"}],
            [],
        )
    ]
    agent_calls = [i for i in agent_items if isinstance(i, LLMToolCall)]
    assert len(agent_calls) == 1
    assert agent_calls[0].name == "background_agent_spawn"
    agent_args = json.loads(agent_calls[0].arguments)
    assert agent_args["title"] == "Audit writer"

    brief_items = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": agent_args["brief"]}],
            [],
        )
    ]
    brief_calls = [i for i in brief_items if isinstance(i, LLMToolCall)]
    assert len(brief_calls) == 1
    assert brief_calls[0].name == "file_write"

    # 3. Coalesce spawn emits two Agent Tasks
    coalesce_items = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "[BG_COALESCE_SPAWN]"}],
            [],
        )
    ]
    coalesce_calls = [i for i in coalesce_items if isinstance(i, LLMToolCall)]
    assert len(coalesce_calls) == 2
    assert all(c.name == "background_agent_spawn" for c in coalesce_calls)

    # 4. Stream-gated scenario emits initial delta before awaiting gate
    stream_gen = router.stream_with_tools(
        "chat",
        [{"role": "user", "content": "[STREAM_GATED:gate=st1] test"}],
        [],
    )
    first_deltas: list[str] = []
    async for item in stream_gen:
        if isinstance(item, LLMTextDelta):
            first_deltas.append(item.delta)
            router.release_gate("st1")
    assert len(first_deltas) == 2

    # 5. Promote-gated scenario waits for gate before emitting any delta
    promote_task = asyncio.create_task(
        _collect_deltas(
            router.stream_with_tools(
                "chat",
                [{"role": "user", "content": "[PROMOTE_GATED:gate=pr1] deep research"}],
                [],
            )
        )
    )
    await asyncio.sleep(0.05)
    assert not promote_task.done()
    router.release_gate("pr1")
    promote_text = await promote_task
    assert "Promoted background task finished" in promote_text

    # 6. Reactive follow-up update synthesizes all completed task titles
    followup_text = await _collect_deltas(
        router.stream_with_tools(
            "chat",
            [
                {
                    "role": "user",
                    "content": (
                        "[Background Task Completion Update]\n"
                        "- Task: Coalesce Task Alpha (id=bgt_1, kind=agent, status=completed)\n"
                        "  Summary: Finished Coalesce Task Alpha\n\n"
                        "- Task: Coalesce Task Beta (id=bgt_2, kind=agent, status=completed)\n"
                        "  Summary: Finished Coalesce Task Beta\n"
                    ),
                }
            ],
            [],
        )
    )
    assert "Coalesce Task Alpha" in followup_text
    assert "Coalesce Task Beta" in followup_text


async def _collect_deltas(stream: AsyncIterator[LLMStreamItem]) -> str:
    parts: list[str] = []
    async for item in stream:
        if isinstance(item, LLMTextDelta):
            parts.append(item.delta)
    return "".join(parts)


async def test_fake_llm_router_browser_scenarios() -> None:
    import json

    from e2e_server import FakeLLMRouter
    from purrcy.llm import LLMToolCall

    router = FakeLLMRouter()

    # 1. Task-scoped site approval flow: navigate -> click 1 -> click 2 -> reply
    step1 = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "[BROWSER_SITE_APPROVAL] click buttons on docs"}],
            [],
        )
    ]
    calls1 = [i for i in step1 if isinstance(i, LLMToolCall)]
    assert len(calls1) == 1
    assert calls1[0].name == "browser_navigate"
    assert "docs.example.com" in json.loads(calls1[0].arguments)["url"]

    step2 = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [
                {"role": "user", "content": "[BROWSER_SITE_APPROVAL] click buttons on docs"},
                {"role": "tool", "tool_call_id": calls1[0].call_id, "content": '{"status":"ok"}'},
            ],
            [],
        )
    ]
    calls2 = [i for i in step2 if isinstance(i, LLMToolCall)]
    assert len(calls2) == 1
    assert calls2[0].name == "browser_click"

    step3 = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [
                {"role": "user", "content": "[BROWSER_SITE_APPROVAL] click buttons on docs"},
                {"role": "tool", "tool_call_id": calls1[0].call_id, "content": '{"status":"ok"}'},
                {"role": "tool", "tool_call_id": calls2[0].call_id, "content": '{"status":"ok"}'},
            ],
            [],
        )
    ]
    calls3 = [i for i in step3 if isinstance(i, LLMToolCall)]
    assert len(calls3) == 1
    assert calls3[0].name == "browser_click"

    # 2. Browser Handoff flow: browser_request_handoff -> reply
    handoff_step = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "[BROWSER_HANDOFF] sign in to portal"}],
            [],
        )
    ]
    handoff_calls = [i for i in handoff_step if isinstance(i, LLMToolCall)]
    assert len(handoff_calls) == 1
    assert handoff_calls[0].name == "browser_request_handoff"

    # 3. Screenshot flow: navigate -> browser_take_screenshot -> reply
    ss_step1 = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "[BROWSER_SCREENSHOT] capture dashboard"}],
            [],
        )
    ]
    ss_calls1 = [i for i in ss_step1 if isinstance(i, LLMToolCall)]
    assert len(ss_calls1) == 1
    assert ss_calls1[0].name == "browser_navigate"

    ss_step2 = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [
                {"role": "user", "content": "[BROWSER_SCREENSHOT] capture dashboard"},
                {
                    "role": "tool",
                    "tool_call_id": ss_calls1[0].call_id,
                    "content": '{"status":"ok"}',
                },
            ],
            [],
        )
    ]
    ss_calls2 = [i for i in ss_step2 if isinstance(i, LLMToolCall)]
    assert len(ss_calls2) == 1
    assert ss_calls2[0].name == "browser_take_screenshot"


def test_e2e_app_wires_fake_browser_deps(tmp_path: Path) -> None:
    from purrcy.browser_handoff import FakeHeadedBrowserLauncher
    from purrcy.mcp_client import FakeMcpClientManager

    app = create_e2e_app(
        purrcy_home=tmp_path / "home",
        workspace_dir=tmp_path / "workspace",
    )
    with TestClient(app):
        assert isinstance(app.state.mcp_client, FakeMcpClientManager)
        assert isinstance(app.state.deps.headed_browser_launcher, FakeHeadedBrowserLauncher)
