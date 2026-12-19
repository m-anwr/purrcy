"""Dedicated E2E test server launcher for Playwright Chromium tests.

Instantiates the real Host Node via ``create_app(deps=...)`` with deterministic offline
fakes (FakeLLMRouter, DeterministicHashEmbedder, InMemorySecretStore, NullTunnelProvider,
FakeProviderDiscoveryClient) and an isolated ``PURRCY_HOME``, and optionally serves the
built static Nuxt SPA (``nuxt generate``) alongside it on a separate loopback origin.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import functools
import http.server
import json
import math
import re
import tempfile
import threading
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from PIL import Image
from pydantic import BaseModel

from purrcy.app import create_app
from purrcy.auth import SlidingWindowRateLimiter
from purrcy.browser_handoff import FakeHeadedBrowserLauncher
from purrcy.contracts import ModelOption, ProviderType
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMStreamItem, LLMTextDelta, LLMToolCall, RouterConfig
from purrcy.mcp_client import (
    PLAYWRIGHT_SERVER_NAME,
    FakeMcpClientManager,
    McpImagePayload,
    McpToolCallResult,
)
from purrcy.secrets import InMemorySecretStore

_DELAY_RE = re.compile(r"\[DELAY_MS=(\d+)\]")
_GATE_TAG_RE = re.compile(r"\[GATE=([A-Za-z0-9_-]+)\]")
_BG_SHELL_SPAWN_RE = re.compile(r"\[BG_SHELL_SPAWN:gate=([A-Za-z0-9_-]+),title=([^\]]+)\]")
_BG_AGENT_APPROVAL_RE = re.compile(r"\[BG_AGENT_APPROVAL:title=([^\]]+)\]")
_AGENT_WRITE_APPROVAL_RE = re.compile(r"\[AGENT_WRITE_APPROVAL:title=([^\]]+)\]")
_AGENT_GATED_RE = re.compile(r"\[AGENT_GATED:gate=([A-Za-z0-9_-]+),title=([^\]]+)\]")
_STREAM_GATED_RE = re.compile(r"\[STREAM_GATED:gate=([A-Za-z0-9_-]+)\]")
_PROMOTE_GATED_RE = re.compile(r"\[PROMOTE_GATED:gate=([A-Za-z0-9_-]+)\]")
_GATE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_COMPLETION_TASK_RE = re.compile(r"^- Task: (.+?) \(id=", re.MULTILINE)


class NullTunnelProvider:
    """No-op TunnelProvider for isolated offline E2E runs."""

    public_url: str | None = None

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def ready(self) -> bool:
        return True


class DeterministicHashEmbedder:
    """Fast offline embedder using normalized hashed bag-of-words vectors."""

    def __init__(self, *, model_name: str = "fake/e2e-hash-v1", dim: int = 32) -> None:
        self.model_name = model_name
        self.dimension = dim
        self.ready = True

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dimension
            tokens = re.findall(r"[a-z0-9]+", text.lower())
            if not tokens:
                vec[0] = 1.0
            else:
                for tok in tokens:
                    idx = sum(ord(ch) * (i + 1) for i, ch in enumerate(tok)) % self.dimension
                    vec[idx] += 1.0
                norm = math.sqrt(sum(v * v for v in vec)) or 1.0
                vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors


class FakeProviderDiscoveryClient:
    """Deterministic offline provider verification and model catalog for E2E."""

    _CATALOG: ClassVar[dict[ProviderType, list[tuple[str, str]]]] = {
        "openai": [
            ("openai/gpt-4o-mini", "gpt-4o-mini"),
            ("openai/gpt-4.1", "gpt-4.1"),
        ],
        "anthropic": [
            ("anthropic/claude-3-7-sonnet", "claude-3-7-sonnet"),
            ("anthropic/claude-3-5-haiku", "claude-3-5-haiku"),
        ],
        "gemini": [
            ("gemini/gemini-2.5-flash", "gemini-2.5-flash"),
            ("gemini/gemini-2.5-pro", "gemini-2.5-pro"),
        ],
        "openrouter": [
            ("openrouter/openai/gpt-4o-mini", "openai/gpt-4o-mini"),
            ("openrouter/anthropic/claude-3.7-sonnet", "anthropic/claude-3.7-sonnet"),
        ],
        "ollama": [
            ("ollama/qwen2.5-coder:7b", "qwen2.5-coder:7b"),
            ("ollama/llama3.2:latest", "llama3.2:latest"),
        ],
    }

    async def list_models(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> list[ModelOption]:
        del api_key, base_url
        entries = self._CATALOG.get(provider_id, [])
        return [ModelOption(id=model_id, label=label) for model_id, label in entries]

    async def verify(
        self,
        provider_id: ProviderType,
        *,
        api_key: str | None,
        base_url: str | None,
    ) -> tuple[bool, str, int | None]:
        del base_url
        if provider_id != "ollama" and not (api_key and api_key.strip()):
            return False, "Missing API key.", None
        return True, f"Verified {provider_id} (E2E fake).", len(self._CATALOG.get(provider_id, []))


class FakeLLMRouter:
    """Prompt-driven deterministic ToolCapableLLMRouter for full-stack E2E tests."""

    def __init__(self) -> None:
        self._chat_model = "openai/gpt-4o-mini"
        self._chat_provider = "openai"
        self._gates: dict[str, asyncio.Event] = {}

    def _get_gate(self, name: str) -> asyncio.Event:
        gate = self._gates.get(name)
        if gate is None:
            gate = asyncio.Event()
            self._gates[name] = gate
        return gate

    def release_gate(self, name: str) -> None:
        self._get_gate(name).set()

    async def _wait_gate(self, name: str, timeout: float = 25.0) -> None:
        gate = self._get_gate(name)
        await asyncio.wait_for(gate.wait(), timeout=timeout)

    def reconfigure(self, config: RouterConfig) -> None:
        chat_model = config.roles.get("chat")
        if chat_model:
            self._chat_model = chat_model
            self._chat_provider = chat_model.split("/", 1)[0] if "/" in chat_model else "fake"

    def effective_model_for_role(self, role: str) -> str | None:
        del role
        return self._chat_model

    def has_explicit_role_override(self, role: str) -> bool:
        del role
        return False

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        joined = "\n".join(str(m.get("content", "")) for m in messages)
        if role == "memory_extraction":
            if "[MEMORY_TURN]" in joined or "neovim" in joined.lower():
                return json.dumps(
                    {
                        "operations": [
                            {
                                "op": "ADD",
                                "text": "User prefers Neovim on Linux.",
                                "category": "preference",
                                "reason": "Explicitly stated in E2E Turn",
                            }
                        ]
                    }
                )
            return json.dumps({"operations": []})
        if role == "summarization":
            return "Rolling summary of earlier E2E conversation."
        if role == "vision":
            return "Dashboard viewport showing metrics and status badges."
        return f"Fake completion for {role}."

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield await self.complete(role, messages)

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        del role, tools
        last_user_idx = -1
        last_user_text = ""
        for idx, msg in enumerate(messages):
            if msg.get("role") == "user" and isinstance(msg.get("content"), str):
                last_user_idx = idx
                last_user_text = msg["content"]

        tool_messages_after_user = [
            msg for msg in messages[last_user_idx + 1 :] if msg.get("role") == "tool"
        ]

        yield LLMStepMetadata(
            model_provider=self._chat_provider,
            model_id=self._chat_model,
            fallback_used=False,
            prompt_tokens=48,
            completion_tokens=24,
        )

        delay_match = _DELAY_RE.search(last_user_text)
        if delay_match and not tool_messages_after_user:
            delay_ms = min(int(delay_match.group(1)), 5000)
            await asyncio.sleep(delay_ms / 1000.0)

        if not tool_messages_after_user:
            if last_user_text.startswith("[Background Task Completion Update]"):
                titles = _COMPLETION_TASK_RE.findall(last_user_text)
                title_summary = ", ".join(titles) if titles else "Background task"
                excerpt_lines: list[str] = []
                for line in last_user_text.splitlines():
                    stripped = line.strip()
                    if stripped.startswith(("Summary:", "Error:", "Shell output:", "Agent Task")):
                        excerpt_lines.append(stripped)
                detail = " | ".join(excerpt_lines) if excerpt_lines else "completed."
                yield LLMTextDelta(delta=f"Background task update — {title_summary}: ")
                yield LLMTextDelta(delta=detail)
                return

            gate_match = _GATE_TAG_RE.search(last_user_text)
            if gate_match:
                await self._wait_gate(gate_match.group(1))

            stream_gated_match = _STREAM_GATED_RE.search(last_user_text)
            if stream_gated_match:
                yield LLMTextDelta(delta="Streaming started... ")
                await self._wait_gate(stream_gated_match.group(1))
                yield LLMTextDelta(delta="and finished cleanly.")
                return

            promote_gated_match = _PROMOTE_GATED_RE.search(last_user_text)
            if promote_gated_match:
                await self._wait_gate(promote_gated_match.group(1))
                yield LLMTextDelta(delta="Promoted background task finished with full findings.")
                return

            bg_shell_match = _BG_SHELL_SPAWN_RE.search(last_user_text)
            if bg_shell_match:
                gate_name = bg_shell_match.group(1)
                title = bg_shell_match.group(2).strip()
                script = (
                    "import os, time; "
                    f"print('Shell progress: running {title}', flush=True); "
                    "deadline = time.time() + 25; "
                    "[time.sleep(0.05) for _ in iter("
                    f"lambda: not os.path.exists('{gate_name}.gate') "
                    "and time.time() < deadline, False)]; "
                    f"print('Shell output: completed {title}', flush=True)"
                )
                yield LLMToolCall(
                    call_id=f"e2e_bg_shell_{gate_name}",
                    name="background_shell_spawn",
                    arguments=json.dumps(
                        {
                            "title": title,
                            "command": f'python3 -u -c "{script}"',
                        }
                    ),
                )
                return

            bg_agent_match = _BG_AGENT_APPROVAL_RE.search(last_user_text)
            if bg_agent_match:
                title = bg_agent_match.group(1).strip()
                yield LLMToolCall(
                    call_id="e2e_bg_agent_approval",
                    name="background_agent_spawn",
                    arguments=json.dumps(
                        {
                            "title": title,
                            "brief": (
                                f"[AGENT_WRITE_APPROVAL:title={title}] "
                                "Write bg-agent-approved.txt after user approval."
                            ),
                        }
                    ),
                )
                return

            agent_write_match = _AGENT_WRITE_APPROVAL_RE.search(last_user_text)
            if agent_write_match:
                yield LLMToolCall(
                    call_id="e2e_agent_file_write",
                    name="file_write",
                    arguments=json.dumps(
                        {
                            "path": "bg-agent-approved.txt",
                            "content": "Written by background Agent Task\n",
                        }
                    ),
                )
                return

            if "[BG_COALESCE_SPAWN]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_bg_coalesce_alpha",
                    name="background_agent_spawn",
                    arguments=json.dumps(
                        {
                            "title": "Coalesce Task Alpha",
                            "brief": (
                                "[AGENT_GATED:gate=coalesce-alpha,title=Coalesce Task Alpha] "
                                "Finish Alpha work."
                            ),
                        }
                    ),
                )
                yield LLMToolCall(
                    call_id="e2e_bg_coalesce_beta",
                    name="background_agent_spawn",
                    arguments=json.dumps(
                        {
                            "title": "Coalesce Task Beta",
                            "brief": (
                                "[AGENT_GATED:gate=coalesce-beta,title=Coalesce Task Beta] "
                                "Finish Beta work."
                            ),
                        }
                    ),
                )
                return

            agent_gated_match = _AGENT_GATED_RE.search(last_user_text)
            if agent_gated_match:
                gate_name = agent_gated_match.group(1)
                title = agent_gated_match.group(2).strip()
                await self._wait_gate(gate_name)
                yield LLMTextDelta(delta=f"Finished {title} with result ok.")
                return

            if "[APPROVE_WRITE]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_call_write",
                    name="file_write",
                    arguments=json.dumps(
                        {
                            "path": "e2e-approved.txt",
                            "content": "Approved via Playwright E2E\n",
                        }
                    ),
                )
                return

            if "[STANDING_GRANT]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_standing_1",
                    name="shell_run",
                    arguments=json.dumps({"command": "touch e2e-standing-a.txt"}),
                )
                yield LLMToolCall(
                    call_id="e2e_standing_2",
                    name="shell_run",
                    arguments=json.dumps({"command": "touch e2e-standing-b.txt"}),
                )
                return

            if "[REJECT_SHELL]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_call_shell",
                    name="shell_run",
                    arguments=json.dumps({"command": "touch should-not-run"}),
                )
                return

            if "[EXPIRE_WRITE]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_call_expire",
                    name="file_write",
                    arguments=json.dumps(
                        {
                            "path": "e2e-expired.txt",
                            "content": "Should never be written\n",
                        }
                    ),
                )
                return

            if "[BROWSER_SITE_APPROVAL]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_browser_nav_site",
                    name="browser_navigate",
                    arguments=json.dumps({"url": "https://docs.example.com/guide"}),
                )
                return

            if "[BROWSER_HANDOFF]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_browser_handoff",
                    name="browser_request_handoff",
                    arguments=json.dumps(
                        {
                            "reason": "Complete SSO sign-in on portal.example.com",
                            "url": "https://portal.example.com/login?token=secret_tok_99",
                        }
                    ),
                )
                return

            if "[BROWSER_SCREENSHOT]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_browser_nav_ss",
                    name="browser_navigate",
                    arguments=json.dumps({"url": "https://docs.example.com/dashboard"}),
                )
                return

            if "[CAPTION_TEST]" in last_user_text:
                yield LLMTextDelta(delta="<caption>Short caption for companion.</caption>\n\n")
                yield LLMTextDelta(delta="## Long answer\n\nFull details here.")
                return

            if "[MARKDOWN_TEST]" in last_user_text:
                yield LLMTextDelta(
                    delta=(
                        "## What the page says\n\n"
                        "| Feature | Detail |\n"
                        "|---|---|\n"
                        "| Advanced kernel | `linux-cachyos` |\n\n"
                        "![CachyOS banner](https://example.com/cachyos.png)\n"
                    )
                )
                return

            if "[LONG_CODE_TEST]" in last_user_text:
                yield LLMTextDelta(
                    delta=(
                        "1. Open the OAuth console.\n"
                        "2. `gwscli auth setup --oauth_client_file=$HOME/Downloads/"
                        "client_secret_9999.apps.googleusercontent.com.json`\n"
                        "3. `gwscli auth login \"calendar.list_events\" "
                        "\"calendar.create_event\"`\n"
                    )
                )
                return

            if "[ATTACH_IMAGE_TEST]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_attach_image",
                    name="attach_image",
                    arguments=json.dumps({"path": "purrcy-demo.png"}),
                )
                return

            if "[MEMORY_TURN]" in last_user_text:
                yield LLMTextDelta(delta="Noted! ")
                yield LLMTextDelta(delta="I will remember that you prefer Neovim on Linux.")
                return

            yield LLMTextDelta(delta="Purrcy E2E response: ")
            yield LLMTextDelta(delta=last_user_text.strip())
            return

        # Second step after tool execution or Approval Gate resolution
        last_tool_raw = str(tool_messages_after_user[-1].get("content", ""))
        tool_status = "ok"
        try:
            parsed = json.loads(last_tool_raw)
            if isinstance(parsed, dict):
                parsed_dict = cast(dict[str, Any], parsed)
                tool_status = str(parsed_dict.get("status", "ok"))
        except json.JSONDecodeError:
            pass

        bg_shell_match = _BG_SHELL_SPAWN_RE.search(last_user_text)
        if bg_shell_match:
            title = bg_shell_match.group(2).strip()
            if tool_status not in ("rejected", "expired", "error"):
                yield LLMTextDelta(delta=f"Started background shell task: {title}.")
            else:
                yield LLMTextDelta(delta=f"Did not start background shell task: {title}.")
            return

        bg_agent_match = _BG_AGENT_APPROVAL_RE.search(last_user_text)
        if bg_agent_match:
            title = bg_agent_match.group(1).strip()
            yield LLMTextDelta(delta=f"Started background agent task: {title}.")
            return

        agent_write_match = _AGENT_WRITE_APPROVAL_RE.search(last_user_text)
        if agent_write_match:
            title = agent_write_match.group(1).strip()
            if tool_status == "ok":
                yield LLMTextDelta(
                    delta=f"Agent Task '{title}' wrote bg-agent-approved.txt after approval."
                )
            else:
                yield LLMTextDelta(
                    delta=f"Agent Task '{title}' skipped bg-agent-approved.txt ({tool_status})."
                )
            return

        if "[BG_COALESCE_SPAWN]" in last_user_text:
            yield LLMTextDelta(
                delta="Started 2 background tasks: Coalesce Task Alpha and Coalesce Task Beta."
            )
            return

        if "[STANDING_GRANT]" in last_user_text:
            if tool_status in ("rejected", "expired", "error"):
                yield LLMTextDelta(delta=f"Standing grant flow stopped ({tool_status}).")
            else:
                yield LLMTextDelta(delta="Created both files via standing approval.")
            return

        if "[BROWSER_SITE_APPROVAL]" in last_user_text:
            if tool_status in ("rejected", "expired", "error"):
                yield LLMTextDelta(delta=f"Stopped browser interaction ({tool_status}).")
                return
            if len(tool_messages_after_user) == 1:
                yield LLMToolCall(
                    call_id="e2e_browser_click_1",
                    name="browser_click",
                    arguments=json.dumps({"element": "Install tab", "ref": "e10"}),
                )
                return
            if len(tool_messages_after_user) == 2:
                yield LLMToolCall(
                    call_id="e2e_browser_click_2",
                    name="browser_click",
                    arguments=json.dumps({"element": "Copy snippet", "ref": "e11"}),
                )
                return
            yield LLMTextDelta(delta="Completed both clicks on docs.example.com.")
            return

        if "[BROWSER_HANDOFF]" in last_user_text:
            if tool_status in ("cancelled", "rejected", "expired", "error"):
                yield LLMTextDelta(delta="Browser Handoff was cancelled.")
            else:
                yield LLMTextDelta(delta="Browser Handoff resumed and completed sign-in.")
            return

        if "[BROWSER_SCREENSHOT]" in last_user_text:
            if len(tool_messages_after_user) == 1:
                yield LLMToolCall(
                    call_id="e2e_browser_screenshot",
                    name="browser_take_screenshot",
                    arguments=json.dumps({"type": "jpeg"}),
                )
                return
            yield LLMTextDelta(delta="Captured dashboard screenshot on docs.example.com.")
            return

        if "[ATTACH_IMAGE_TEST]" in last_user_text:
            yield LLMTextDelta(delta="Here is the image I generated for you.")
            return

        if tool_status == "rejected":
            yield LLMTextDelta(delta="Understood — I skipped that command ")
            yield LLMTextDelta(delta="after you rejected the Approval Gate.")
        elif tool_status == "expired":
            yield LLMTextDelta(delta="The Approval Gate timed out, ")
            yield LLMTextDelta(delta="so I did not modify any files.")
        else:
            yield LLMTextDelta(delta="File written and verified ")
            yield LLMTextDelta(delta="after your approval.")


def _make_e2e_screenshot_base64() -> str:
    img = Image.new("RGB", (320, 180), color=(36, 98, 186))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _build_e2e_fake_mcp() -> FakeMcpClientManager:
    fake_mcp = FakeMcpClientManager()

    def _handle_navigate(args: dict[str, Any]) -> McpToolCallResult:
        url = str(args.get("url", "https://docs.example.com/guide"))
        if "dashboard" in url:
            return McpToolCallResult(
                text=(
                    "- Page URL: https://docs.example.com/dashboard\n"
                    "- Page Title: Purrcy Docs Dashboard\n"
                    '  - heading "System Dashboard" [ref=e1]\n'
                )
            )
        return McpToolCallResult(
            text=(
                "- Page URL: https://docs.example.com/guide\n"
                "- Page Title: Purrcy Installation Guide\n"
                '  - button "Install tab" [ref=e10]\n'
                '  - button "Copy snippet" [ref=e11]\n'
            )
        )

    fake_mcp.set_tool_handler(PLAYWRIGHT_SERVER_NAME, "browser_navigate", _handle_navigate)
    fake_mcp.set_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_click",
        McpToolCallResult(
            text=(
                "- Page URL: https://docs.example.com/guide\n"
                "- Page Title: Purrcy Installation Guide\n"
                "Clicked element successfully.\n"
            )
        ),
    )
    fake_mcp.set_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_snapshot",
        McpToolCallResult(
            text=(
                "- Page URL: https://portal.example.com/home\n"
                "- Page Title: Portal Home\n"
                '  - heading "Welcome back" [ref=e1]\n'
            )
        ),
    )
    fake_mcp.set_tool_result(
        PLAYWRIGHT_SERVER_NAME,
        "browser_take_screenshot",
        McpToolCallResult(
            text=(
                "- Page URL: https://docs.example.com/dashboard\n"
                "- Page Title: Purrcy Docs Dashboard\n"
                "Captured viewport screenshot.\n"
            ),
            images=(
                McpImagePayload(
                    data_base64=_make_e2e_screenshot_base64(),
                    mime_type="image/jpeg",
                ),
            ),
        ),
    )
    return fake_mcp


class _ApprovalTimeoutRequest(BaseModel):
    seconds: float


def create_e2e_app(
    *,
    purrcy_home: Path,
    workspace_dir: Path,
    approval_timeout_seconds: float = 300.0,
    allowed_origins: list[str] | None = None,
) -> FastAPI:
    """Build the real Host Node FastAPI app with deterministic E2E fakes and test hooks."""
    purrcy_home.mkdir(parents=True, exist_ok=True)
    workspace_dir.mkdir(parents=True, exist_ok=True)
    demo_img = Image.new("RGB", (160, 90), color=(48, 160, 92))
    demo_img.save(workspace_dir / "purrcy-demo.png", format="PNG")

    env: dict[str, str] = {
        "PURRCY_HOME": str(purrcy_home),
        "PURRCY_TOOLS_DEFAULT_WORKING_DIR": str(workspace_dir),
        "PURRCY_BROWSER_ALLOWED_ORIGINS": "https://docs.example.com",
    }
    if allowed_origins:
        env["PURRCY_SECURITY_ALLOWED_ORIGINS"] = ",".join(allowed_origins)

    fake_mcp = _build_e2e_fake_mcp()
    fake_handoff_launcher = FakeHeadedBrowserLauncher()

    router = FakeLLMRouter()
    deps = HostNodeDeps(
        llm_router=router,
        embedder=DeterministicHashEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=NullTunnelProvider(),
        env=env,
        provider_discovery=FakeProviderDiscoveryClient(),
        approval_timeout_seconds=approval_timeout_seconds,
        mcp_client_manager=fake_mcp,
        headed_browser_launcher=fake_handoff_launcher,
    )
    app = create_app(deps=deps)

    @app.post("/_e2e/gate/{name}", include_in_schema=False)
    async def release_e2e_gate(name: str) -> dict[str, Any]:
        if not _GATE_NAME_RE.match(name):
            raise HTTPException(status_code=400, detail="Invalid gate name")
        router.release_gate(name)
        (workspace_dir / f"{name}.gate").write_text("released\n", encoding="utf-8")
        return {"gate": name, "released": True}

    @app.post("/_e2e/pair-code", include_in_schema=False)
    async def create_e2e_pair_code() -> dict[str, str]:
        app.state.rate_limiter = SlidingWindowRateLimiter()
        pairing = app.state.auth.create_pairing_code()
        return {"code": pairing.code, "expires_at": pairing.expires_at.isoformat()}

    @app.post("/_e2e/approval-timeout", include_in_schema=False)
    async def set_e2e_approval_timeout(body: _ApprovalTimeoutRequest) -> dict[str, float]:
        if body.seconds <= 0:
            raise HTTPException(status_code=422, detail="seconds must be > 0")
        app.state.turns._approval_timeout_seconds = body.seconds
        return {"approval_timeout_seconds": body.seconds}

    @app.get("/_e2e/workspace-file", include_in_schema=False)
    async def read_e2e_workspace_file(path: str = Query(...)) -> dict[str, Any]:
        candidate = (workspace_dir / path).resolve()
        root = workspace_dir.resolve()
        if candidate != root and root not in candidate.parents:
            raise HTTPException(status_code=400, detail="Path escapes workspace")
        if not candidate.is_file():
            return {"exists": False, "content": None}
        return {"exists": True, "content": candidate.read_text(encoding="utf-8")}

    @app.post("/_e2e/seed-extensions", include_in_schema=False)
    async def seed_e2e_extensions() -> dict[str, Any]:
        from purrcy.mcp_servers import McpEnvVar, McpInstallPlan
        from purrcy.skills import PreparedSkillInstall

        skill_manager = app.state.skill_manager
        skill_manager.commit_install(
            PreparedSkillInstall(
                source="acme/skills",
                skill_name="demo-skill",
                ref="HEAD",
                commit="a" * 40,
                description="A demo skill for e2e.",
                installs=42,
                files={
                    "SKILL.md": (
                        b"---\nname: demo-skill\ndescription: A demo skill for e2e.\n---\nBody.\n"
                    )
                },
            )
        )
        mcp_servers = app.state.mcp_servers
        await mcp_servers.commit_install(
            McpInstallPlan(
                server_name="demo-server",
                registry_name="io.example/demo-server",
                description="Demo MCP server for e2e.",
                version="1.0.0",
                transport="stdio",
                command="npx",
                args=["-y", "@example/demo@1.0.0"],
                env_vars=[McpEnvVar(name="DEMO_KEY", required=True, secret=True)],
                tools=[
                    {
                        "name": "demo_search",
                        "description": "search",
                        "input_schema": {"type": "object", "properties": {}},
                        "read_only_hint": True,
                    }
                ],
            )
        )
        return {"seeded": True}

    return app


class _SpaRequestHandler(http.server.SimpleHTTPRequestHandler):
    """Static file server for Nuxt generated SPA with clean HTML route fallback."""

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        rel = parsed.path.lstrip("/")
        base_dir = Path(self.directory)
        target = base_dir / rel

        if rel and target.is_file():
            super().do_GET()
            return
        if rel and (base_dir / rel / "index.html").is_file():
            self.path = f"/{rel.rstrip('/')}/index.html"
            super().do_GET()
            return
        self.path = "/index.html"
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


def start_spa_server(spa_dir: Path, port: int) -> http.server.ThreadingHTTPServer:
    """Start a background ThreadingHTTPServer serving the built Nuxt SPA."""
    if not (spa_dir / "index.html").is_file():
        raise FileNotFoundError(
            f"Built Nuxt SPA not found at {spa_dir}. Run `pnpm --dir web-client generate` first."
        )
    handler = functools.partial(_SpaRequestHandler, directory=str(spa_dir))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Purrcy full-stack E2E test server launcher")
    parser.add_argument("--host-port", type=int, default=18787)
    parser.add_argument("--spa-port", type=int, default=4173)
    parser.add_argument(
        "--spa-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "web-client" / ".output" / "public",
    )
    parser.add_argument("--purrcy-home", type=Path, default=None)
    parser.add_argument("--no-spa", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    if args.purrcy_home is None:
        temp_dir = tempfile.TemporaryDirectory(prefix="purrcy-e2e-")
        base = Path(temp_dir.name)
        purrcy_home = base / "home"
        workspace_dir = base / "workspace"
    else:
        purrcy_home = args.purrcy_home
        workspace_dir = args.purrcy_home / "workspace"

    spa_server: http.server.ThreadingHTTPServer | None = None
    if not args.no_spa:
        spa_server = start_spa_server(args.spa_dir, args.spa_port)

    allowed_origins = [
        f"http://127.0.0.1:{args.spa_port}",
        f"http://localhost:{args.spa_port}",
    ]
    app = create_e2e_app(
        purrcy_home=purrcy_home,
        workspace_dir=workspace_dir,
        allowed_origins=allowed_origins,
    )
    try:
        uvicorn.run(app, host="127.0.0.1", port=args.host_port, log_level="warning")
    finally:
        if spa_server is not None:
            spa_server.shutdown()
            spa_server.server_close()
        if temp_dir is not None:
            temp_dir.cleanup()


if __name__ == "__main__":
    main()
