"""REST tests for the Extensions manage-only endpoints (ADR-0010, issue 05)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.db import Database
from purrcy.mcp_client import FakeMcpClientManager
from test_browser_screenshots_and_vision import (
    _make_deps,  # pyright: ignore[reportPrivateUsage]
    _pair,  # pyright: ignore[reportPrivateUsage]
    _RoleRecordingLLMRouter,  # pyright: ignore[reportPrivateUsage]
)


def _seed_skill(home: Path, name: str) -> None:
    directory = home / "skills" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: A demo skill.\n---\nBody.\n", encoding="utf-8"
    )


def _seed_mcp(home: Path, name: str = "demo-server") -> None:
    async def _insert() -> None:
        db = Database(home / "purrcy.db")
        await db.open()
        await db.connection.execute(
            """
            INSERT INTO mcp_servers (
                name, registry_name, description, version, transport, command,
                args_json, url, env_json, tools_json, enabled, auto_approve_readonly,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                f"io.example/{name}",
                "Demo MCP server.",
                "1.0.0",
                "stdio",
                "npx",
                json.dumps(["-y", "@example/demo@1.0.0"]),
                "",
                json.dumps([{"name": "DEMO_KEY", "required": True, "secret": True}]),
                json.dumps(
                    [
                        {
                            "name": "demo_search",
                            "description": "search",
                            "input_schema": {"type": "object", "properties": {}},
                            "read_only_hint": True,
                        }
                    ]
                ),
                1,
                0,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        await db.connection.commit()
        await db.close()

    asyncio.run(_insert())


def _client(tmp_path: Path, *, seed_skill: bool = False, seed_mcp: bool = False) -> Any:
    home = tmp_path / "home"
    if seed_skill:
        _seed_skill(home, "demo-skill")
    if seed_mcp:
        _seed_mcp(home)
    app = create_app(
        _make_deps(home, _RoleRecordingLLMRouter(), FakeMcpClientManager())
    )
    client = TestClient(app)
    client.__enter__()
    headers = {"Authorization": f"Bearer {_pair(client, app)}"}
    return client, headers, app


def test_list_extensions_seeds_bundled_skill(tmp_path: Path) -> None:
    client, headers, _app = _client(tmp_path)
    try:
        assert client.get("/api/extensions").status_code in (401, 403)
        resp = client.get("/api/extensions", headers=headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        names = [item["name"] for item in body["skills"]]
        assert "find-skills" in names
        bundled = next(item for item in body["skills"] if item["name"] == "find-skills")
        assert bundled["bundled"] is True
        assert bundled["disabled"] is False
        assert body["mcp_servers"] == []
    finally:
        client.__exit__(None, None, None)


def test_skill_disable_enable_and_remove(tmp_path: Path) -> None:
    client, headers, app = _client(tmp_path, seed_skill=True)
    try:
        manager = app.state.skill_manager
        resp = client.post(
            "/api/extensions/skills/demo-skill/disabled",
            headers=headers,
            json={"disabled": True},
        )
        assert resp.status_code == 200, resp.text
        assert "demo-skill" in manager.disabled_names()
        assert "demo-skill" not in manager.catalog_text()
        resp = client.post(
            "/api/extensions/skills/demo-skill/disabled",
            headers=headers,
            json={"disabled": False},
        )
        assert resp.status_code == 200
        assert "demo-skill" not in manager.disabled_names()
        # Bundled skill cannot be removed.
        resp = client.delete("/api/extensions/skills/find-skills", headers=headers)
        assert resp.status_code == 409
        # Installed skill can be removed.
        resp = client.delete("/api/extensions/skills/demo-skill", headers=headers)
        assert resp.status_code == 204
        assert all(item["name"] != "demo-skill" for item in manager.snapshot())
        # Removing / disabling a missing skill is 404.
        resp = client.delete("/api/extensions/skills/demo-skill", headers=headers)
        assert resp.status_code == 404
        resp = client.post(
            "/api/extensions/skills/demo-skill/disabled",
            headers=headers,
            json={"disabled": True},
        )
        assert resp.status_code == 404
    finally:
        client.__exit__(None, None, None)


def test_mcp_management_endpoints(tmp_path: Path) -> None:
    client, headers, app = _client(tmp_path, seed_mcp=True)
    try:
        service = app.state.mcp_servers
        resp = client.get("/api/extensions", headers=headers)
        assert resp.status_code == 200
        servers = resp.json()["mcp_servers"]
        assert len(servers) == 1
        server = servers[0]
        assert server["name"] == "demo-server"
        assert server["tool_count"] == 1
        assert server["env_vars"][0]["secret_set"] is False
        # Toggle auto-approve.
        resp = client.post(
            "/api/extensions/mcp/demo-server/auto-approve",
            headers=headers,
            json={"auto_approve_readonly": True},
        )
        assert resp.status_code == 200
        record = service.server_record("demo-server")
        assert record is not None and record["auto_approve_readonly"] == 1
        # Set the required secret.
        resp = client.post(
            "/api/extensions/mcp/demo-server/secrets",
            headers=headers,
            json={"env_name": "DEMO_KEY", "value": "sk-test"},
        )
        assert resp.status_code == 200
        resp = client.get("/api/extensions", headers=headers)
        assert resp.json()["mcp_servers"][0]["env_vars"][0]["secret_set"] is True
        # Unknown env var rejected.
        resp = client.post(
            "/api/extensions/mcp/demo-server/secrets",
            headers=headers,
            json={"env_name": "NOT_REQUESTED", "value": "x"},
        )
        assert resp.status_code == 400
        # Disable hides tools; enable restores.
        resp = client.post(
            "/api/extensions/mcp/demo-server/enabled",
            headers=headers,
            json={"enabled": False},
        )
        assert resp.status_code == 200
        assert service.tool_schemas() == []
        resp = client.post(
            "/api/extensions/mcp/demo-server/enabled",
            headers=headers,
            json={"enabled": True},
        )
        assert resp.status_code == 200
        assert len(service.tool_schemas()) == 1
        # Remove.
        resp = client.delete("/api/extensions/mcp/demo-server", headers=headers)
        assert resp.status_code == 204
        assert service.server_record("demo-server") is None
        # Missing server operations are 404.
        resp = client.delete("/api/extensions/mcp/demo-server", headers=headers)
        assert resp.status_code == 404
        resp = client.post(
            "/api/extensions/mcp/demo-server/enabled",
            headers=headers,
            json={"enabled": True},
        )
        assert resp.status_code == 404
    finally:
        client.__exit__(None, None, None)