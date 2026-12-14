"""Dedicated E2E test server launcher for Playwright Chromium tests.

Instantiates the real Host Node via ``create_app(deps=...)`` with deterministic offline
fakes (FakeLLMRouter, DeterministicHashEmbedder, InMemorySecretStore, NullTunnelProvider,
FakeProviderDiscoveryClient) and an isolated ``PURRCY_HOME``, and optionally serves the
built static Nuxt SPA (``nuxt generate``) alongside it on a separate loopback origin.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import http.server
import json
import math
import re
import tempfile
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from purrcy.app import create_app
from purrcy.auth import SlidingWindowRateLimiter
from purrcy.contracts import ModelOption, ProviderType
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMStreamItem, LLMTextDelta, LLMToolCall, RouterConfig
from purrcy.secrets import InMemorySecretStore

_DELAY_RE = re.compile(r"\[DELAY_MS=(\d+)\]")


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

    def reconfigure(self, config: RouterConfig) -> None:
        chat_model = config.roles.get("chat")
        if chat_model:
            self._chat_model = chat_model
            self._chat_provider = chat_model.split("/", 1)[0] if "/" in chat_model else "fake"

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
            if msg.get("role") == "user":
                last_user_idx = idx
                last_user_text = str(msg.get("content", ""))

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

            if "[REJECT_SHELL]" in last_user_text:
                yield LLMToolCall(
                    call_id="e2e_call_shell",
                    name="shell_run",
                    arguments=json.dumps({"command": "echo should-not-run"}),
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

        if tool_status == "rejected":
            yield LLMTextDelta(delta="Understood — I skipped that command ")
            yield LLMTextDelta(delta="after you rejected the Approval Gate.")
        elif tool_status == "expired":
            yield LLMTextDelta(delta="The Approval Gate timed out, ")
            yield LLMTextDelta(delta="so I did not modify any files.")
        else:
            yield LLMTextDelta(delta="File written and verified ")
            yield LLMTextDelta(delta="after your approval.")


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

    env: dict[str, str] = {
        "PURRCY_HOME": str(purrcy_home),
        "PURRCY_TOOLS_DEFAULT_WORKING_DIR": str(workspace_dir),
    }
    if allowed_origins:
        env["PURRCY_SECURITY_ALLOWED_ORIGINS"] = ",".join(allowed_origins)

    deps = HostNodeDeps(
        llm_router=FakeLLMRouter(),
        embedder=DeterministicHashEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=NullTunnelProvider(),
        env=env,
        provider_discovery=FakeProviderDiscoveryClient(),
        approval_timeout_seconds=approval_timeout_seconds,
    )
    app = create_app(deps=deps)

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
