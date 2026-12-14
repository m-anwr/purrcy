"""Opt-in live smoke tests for real LLM providers and real tunnel adapters.

Run manually with:
    uv run pytest -m live

Skipped automatically in offline CI unless explicitly selected with ``-m live``.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

import pytest

from purrcy.tunnels import (
    CloudflaredQuickTunnelProvider,
    TailscaleFunnelTunnelProvider,
    TunnelSupervisor,
)


@pytest.mark.live
async def test_live_cloudflared_quick_tunnel_readiness() -> None:
    """Verify real cloudflared Quick Tunnel starts and becomes ready within <10s."""
    if shutil.which("cloudflared") is None:
        pytest.skip("cloudflared binary is not installed on PATH")

    provider = CloudflaredQuickTunnelProvider(target_url="http://127.0.0.1:8787")
    supervisor = TunnelSupervisor(
        provider=provider,
        provider_name="cloudflared_quick",
        readiness_timeout_seconds=10.0,
    )
    supervisor.start_background()
    try:
        ready = await supervisor.wait_until_ready(timeout=10.0)
        assert ready is True
        snap = supervisor.snapshot()
        assert snap.public_url is not None
        assert snap.public_url.startswith("https://")
        assert snap.startup_latency_ms is not None
        assert snap.startup_latency_ms < 10_000
    finally:
        await supervisor.stop()


@pytest.mark.live
async def test_live_tailscale_funnel_status() -> None:
    """Verify real tailscale binary reports a valid ts.net DNS name when opted in."""
    if shutil.which("tailscale") is None or os.environ.get("PURRCY_LIVE_TAILSCALE") != "1":
        pytest.skip("Set PURRCY_LIVE_TAILSCALE=1 with tailscale installed to run")

    provider = TailscaleFunnelTunnelProvider(local_port=8787)
    try:
        await provider.start()
        assert await provider.ready() is True
        assert provider.public_url is not None
        assert ".ts.net" in provider.public_url
    finally:
        await provider.stop()


@pytest.mark.live
async def test_live_litellm_provider_smoke() -> None:
    """Verify a real LiteLLM completion when PURRCY_LIVE_MODEL is configured."""
    model = os.environ.get("PURRCY_LIVE_MODEL")
    if not model:
        pytest.skip("Set PURRCY_LIVE_MODEL (and provider API key env var) to run")

    import litellm

    resp: Any = await litellm.acompletion(
        model=model,
        messages=[{"role": "user", "content": "Reply with the single word: pong"}],
        max_tokens=16,
    )
    content = str(resp.choices[0].message.content or "").strip().lower()
    assert "pong" in content
