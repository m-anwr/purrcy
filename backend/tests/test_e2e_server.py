"""Unit tests for the dedicated Playwright E2E server launcher."""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from e2e_server import create_e2e_app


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
