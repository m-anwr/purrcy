"""Opt-in live smoke tests for real LLM providers and passive Tailscale discovery.

Run manually with:
    uv run pytest -m live

Skipped automatically in offline CI unless explicitly selected with ``-m live``.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

import pytest

from purrcy.config import HostConfig
from purrcy.ingress import discover_ingress


@pytest.mark.live
async def test_live_tailscale_ingress_discovery() -> None:
    """Verify passive Tailscale inspection reports a valid ts.net DNS name when opted in."""
    if shutil.which("tailscale") is None or os.environ.get("PURRCY_LIVE_TAILSCALE") != "1":
        pytest.skip("Set PURRCY_LIVE_TAILSCALE=1 with tailscale installed to run")

    ingress = await discover_ingress(HostConfig())
    assert ingress.tailscale_status in ("running", "serving", "funneling")
    assert ingress.tailscale_dns_name is not None
    assert ".ts.net" in ingress.tailscale_dns_name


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
