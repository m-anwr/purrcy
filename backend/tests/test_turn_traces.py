"""Tests for Turn Trace persistence, sanitization, REST API, retention, logging, and tool reads."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import (
    LiteLLMRouter,
    LLMStepMetadata,
    LLMStreamItem,
    LLMTextDelta,
    LLMToolCall,
    RouterConfig,
)
from purrcy.secrets import InMemorySecretStore


class _ScriptedMetadataLLMRouter:
    """Fake ToolCapableLLMRouter emitting scripted text, tool calls, and step metadata."""

    def __init__(self, steps: list[list[LLMStreamItem]]) -> None:
        self._steps = list(steps)

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return ""

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield ""

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        if not self._steps:
            yield LLMTextDelta(delta="Done.")
            return
        step = self._steps.pop(0)
        for item in step:
            yield item


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _FakeTunnelProvider:
    public_url: str | None = None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ready(self) -> bool:
        return True


def _deps(
    home: Path,
    llm_router: Any,
    *,
    working_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> HostNodeDeps:
    env: dict[str, str] = {"PURRCY_HOME": str(home)}
    if working_dir is not None:
        env["PURRCY_TOOLS_DEFAULT_WORKING_DIR"] = str(working_dir)
    if extra_env:
        env.update(extra_env)
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env=env,
    )


def _pair_device(client: Any, app: Any, name: str) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": name})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until(
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 40
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        event = cast(dict[str, Any], ws.receive_json())
        events.append(event)
        if predicate(event):
            return events
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


def test_turn_persists_full_trace_and_rest_endpoint_returns_sanitized_trace(
    tmp_path: Path,
) -> None:
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    secret_file = work_dir / "config.env"
    secret_file.write_text(
        "OPENAI_API_KEY=sk-proj-supersecretkey1234567890\n"
        "AUTH=Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig\n"
        "SAFE=hello-world\n",
        encoding="utf-8",
    )

    router = _ScriptedMetadataLLMRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="call_1",
                    name="file_read",
                    arguments=json.dumps({"path": "config.env"}),
                ),
                LLMStepMetadata(
                    model_provider="anthropic",
                    model_id="anthropic/claude-3-5-sonnet",
                    fallback_used=True,
                    prompt_tokens=120,
                    completion_tokens=25,
                ),
            ],
            [
                LLMTextDelta(delta="Checked the config file."),
                LLMStepMetadata(
                    model_provider="anthropic",
                    model_id="anthropic/claude-3-5-sonnet",
                    fallback_used=False,
                    prompt_tokens=200,
                    completion_tokens=40,
                ),
            ],
        ]
    )

    app = create_app(_deps(tmp_path / "home", router, working_dir=work_dir))
    with TestClient(app) as client:
        token = _pair_device(client, app, "Workstation")
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()  # session.snapshot
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-trace-1",
                    "text": "Inspect config.env",
                }
            )
            events = _recv_until(
                ws,
                lambda e: e.get("type") == "timeline.message" and e.get("role") == "assistant",
            )

        assistant_event = events[-1]
        turn_id = assistant_event.get("turn_id")
        assert isinstance(turn_id, str) and turn_id.startswith("turn_")

        # Unauthenticated request rejected
        unauth = client.get(f"/api/turns/{turn_id}/trace")
        assert unauth.status_code == 401

        # Unknown turn returns 404
        missing = client.get("/api/turns/turn_does_not_exist/trace", headers=headers)
        assert missing.status_code == 404

        # Full sanitized trace returned for the completed Turn
        resp = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
        assert resp.status_code == 200
        trace = resp.json()

        assert trace["turn_id"] == turn_id
        assert trace["status"] == "completed"
        assert trace["model_provider"] == "anthropic"
        assert trace["model_id"] == "anthropic/claude-3-5-sonnet"
        assert trace["fallback_used"] is True
        assert trace["prompt_tokens"] == 320
        assert trace["completion_tokens"] == 65
        assert isinstance(trace["latency_ms"], int) and trace["latency_ms"] >= 0
        assert trace["error_code"] is None
        assert trace["error_message"] is None

        assert len(trace["tool_runs"]) == 1
        tr = trace["tool_runs"][0]
        assert tr["ordinal"] == 1
        assert tr["tool_name"] == "file_read"
        assert tr["approval_status"] == "auto"
        assert tr["exit_code"] == 0
        assert "SAFE=hello-world" in tr["output_text"]
        # Raw secrets must never leak
        assert "sk-proj-supersecretkey1234567890" not in tr["output_text"]
        assert "eyJhbGciOiJIUzI1NiJ9" not in tr["output_text"]
        assert "[REDACTED]" in tr["output_text"]


def test_structured_json_logs_mirror_turn_and_tool_events_without_secrets(tmp_path: Path) -> None:
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    (work_dir / "note.txt").write_text("secret_key=sk-ant-verysecret1234567890", encoding="utf-8")

    router = _ScriptedMetadataLLMRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="call_log_1",
                    name="file_read",
                    arguments=json.dumps({"path": "note.txt"}),
                ),
                LLMStepMetadata(
                    model_provider="openai",
                    model_id="openai/gpt-4o",
                    fallback_used=False,
                    prompt_tokens=80,
                    completion_tokens=15,
                ),
            ],
            [
                LLMTextDelta(delta="Done reading."),
                LLMStepMetadata(
                    model_provider="openai",
                    model_id="openai/gpt-4o",
                    fallback_used=False,
                    prompt_tokens=90,
                    completion_tokens=10,
                ),
            ],
        ]
    )

    home = tmp_path / "home"
    app = create_app(_deps(home, router, working_dir=work_dir))
    with TestClient(app) as client:
        token = _pair_device(client, app, "LoggerTest")
        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-log-1",
                    "text": "Read note.txt",
                }
            )
            _recv_until(
                ws,
                lambda e: e.get("type") == "timeline.message" and e.get("role") == "assistant",
            )

    log_path = home / "logs" / "host-node.jsonl"
    assert log_path.is_file()
    raw_lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    records = [cast(dict[str, Any], json.loads(line)) for line in raw_lines]
    event_types = [r["event"] for r in records]

    assert "turn.started" in event_types
    assert "tool_run.recorded" in event_types
    assert "turn.completed" in event_types

    completed = next(r for r in records if r["event"] == "turn.completed")
    assert completed["model_provider"] == "openai"
    assert completed["model_id"] == "openai/gpt-4o"
    assert completed["prompt_tokens"] == 170
    assert completed["completion_tokens"] == 25
    assert "sk-ant-verysecret1234567890" not in log_path.read_text(encoding="utf-8")


async def test_turn_trace_read_defaults_to_limit_3_and_scrubs_secrets(tmp_path: Path) -> None:
    from purrcy.config import ToolsConfig
    from purrcy.db import Database
    from purrcy.tools import LocalToolRunner

    db = Database(tmp_path / "purrcy.db")
    await db.open()
    try:
        base = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
        for idx in range(5):
            tid = f"turn_{idx}"
            ts = (base + timedelta(minutes=idx)).isoformat()
            await db.connection.execute(
                """
                INSERT INTO turns (
                    turn_id, status, started_at, completed_at, model_provider, model_id,
                    fallback_used, prompt_tokens, completion_tokens, latency_ms,
                    error_code, error_message
                )
                VALUES (?, 'error', ?, ?, 'openai', 'openai/gpt-4o', 0, 50, 10, 123,
                        'llm_error', ?)
                """,
                (tid, ts, ts, f"Auth failed with api_key=sk-secret-key-999999999{idx}"),
            )
            await db.connection.execute(
                """
                INSERT INTO tool_runs (
                    tool_run_id, turn_id, ordinal, tool_name, args_json,
                    approval_status, exit_code, duration_ms, output_text, truncated, created_at
                )
                VALUES (?, ?, 1, 'shell_run', ?, 'approved', 1, 20, ?, 0, ?)
                """,
                (
                    f"tr_{idx}",
                    tid,
                    json.dumps({"command": "echo token=ghp_abcdefghijklmnopqrstuvwxyz123456"}),
                    "Authorization: Bearer super_secret_jwt_token_value",
                    ts,
                ),
            )
        await db.connection.commit()

        runner = LocalToolRunner(db=db, config=ToolsConfig())
        default_res = await runner.execute("turn_trace_read", {})
        assert default_res.ok is True
        parsed = cast(dict[str, Any], json.loads(default_res.db_output))
        assert len(parsed["traces"]) == 3
        assert [t["turn_id"] for t in parsed["traces"]] == ["turn_4", "turn_3", "turn_2"]

        # Verify secrets are scrubbed across error_message, args, and output_preview
        assert "sk-secret-key-" not in default_res.db_output
        assert "ghp_abcdefghijklmnopqrstuvwxyz123456" not in default_res.db_output
        assert "super_secret_jwt_token_value" not in default_res.db_output
        assert "[REDACTED]" in default_res.db_output

        # Specific turn_id lookup
        single_res = await runner.execute("turn_trace_read", {"turn_id": "turn_1"})
        single_parsed = cast(dict[str, Any], json.loads(single_res.db_output))
        assert [t["turn_id"] for t in single_parsed["traces"]] == ["turn_1"]
    finally:
        await db.close()


async def test_trace_retention_pruning_cleans_expired_traces_and_preserves_timeline(
    tmp_path: Path,
) -> None:
    from purrcy.db import Database
    from purrcy.traces import TurnTraceService

    db = Database(tmp_path / "purrcy.db")
    await db.open()
    try:
        now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
        old_ts = (now - timedelta(days=95)).isoformat()
        recent_ts = (now - timedelta(days=10)).isoformat()

        # Insert an expired turn + timeline message + tool_run + summary_chunk
        await db.connection.execute(
            """
            INSERT INTO turns (
                turn_id, status, started_at, completed_at, model_provider, model_id,
                fallback_used, prompt_tokens, completion_tokens, latency_ms,
                error_code, error_message, memory_trace_json
            )
            VALUES (
                'turn_old', 'completed', ?, ?, 'openai', 'openai/gpt-4o',
                1, 100, 20, 450, NULL, NULL, '{"retrieved": 2}'
            )
            """,
            (old_ts, old_ts),
        )
        await db.connection.execute(
            """
            INSERT INTO timeline_messages (message_id, turn_id, role, content, created_at)
            VALUES ('msg_old', 'turn_old', 'assistant', 'Historical answer kept forever', ?)
            """,
            (old_ts,),
        )
        await db.connection.execute(
            """
            INSERT INTO tool_runs (
                tool_run_id, turn_id, ordinal, tool_name, args_json,
                approval_status, exit_code, duration_ms, output_text, truncated, created_at
            )
            VALUES ('tr_old', 'turn_old', 1, 'file_list', '{}', 'auto', 0, 12, 'a.txt', 0, ?)
            """,
            (old_ts,),
        )
        await db.connection.execute(
            """
            INSERT INTO summary_chunks (chunk_id, from_seq, to_seq, summary_text, created_at)
            VALUES ('chunk_1', 1, 10, 'Rolling summary preserved', ?)
            """,
            (old_ts,),
        )

        # Insert a recent turn + tool_run
        await db.connection.execute(
            """
            INSERT INTO turns (
                turn_id, status, started_at, completed_at, model_provider, model_id,
                fallback_used, prompt_tokens, completion_tokens, latency_ms
            )
            VALUES (
                'turn_recent', 'completed', ?, ?, 'anthropic', 'anthropic/claude-3-5-sonnet',
                0, 200, 50, 310
            )
            """,
            (recent_ts, recent_ts),
        )
        await db.connection.execute(
            """
            INSERT INTO tool_runs (
                tool_run_id, turn_id, ordinal, tool_name, args_json,
                approval_status, exit_code, duration_ms, output_text, truncated, created_at
            )
            VALUES ('tr_recent', 'turn_recent', 1, 'file_read', '{}', 'auto', 0, 8, 'ok', 0, ?)
            """,
            (recent_ts,),
        )
        await db.connection.commit()

        service = TurnTraceService(db)

        # retention_days = 0 keeps everything forever
        assert await service.prune_expired_traces(0, now=now) == 0

        # retention_days = 90 prunes only turn_old
        pruned_count = await service.prune_expired_traces(90, now=now)
        assert pruned_count == 1

        old_trace = await service.get_trace("turn_old")
        assert old_trace is not None
        assert old_trace.model_provider is None
        assert old_trace.model_id is None
        assert old_trace.fallback_used is False
        assert old_trace.prompt_tokens is None
        assert old_trace.completion_tokens is None
        assert old_trace.latency_ms is None
        assert old_trace.memory_trace is None
        assert old_trace.tool_runs == []

        # Recent trace untouched
        recent_trace = await service.get_trace("turn_recent")
        assert recent_trace is not None
        assert recent_trace.model_provider == "anthropic"
        assert recent_trace.prompt_tokens == 200
        assert len(recent_trace.tool_runs) == 1

        # Timeline message and Rolling Summary chunk strictly preserved
        msg_cur = await db.connection.execute(
            "SELECT content FROM timeline_messages WHERE message_id = 'msg_old'"
        )
        msg_row = await msg_cur.fetchone()
        await msg_cur.close()
        assert msg_row is not None
        assert msg_row["content"] == "Historical answer kept forever"

        chunk_cur = await db.connection.execute(
            "SELECT summary_text FROM summary_chunks WHERE chunk_id = 'chunk_1'"
        )
        chunk_row = await chunk_cur.fetchone()
        await chunk_cur.close()
        assert chunk_row is not None
        assert chunk_row["summary_text"] == "Rolling summary preserved"
    finally:
        await db.close()


async def test_litellm_router_emits_step_metadata_and_detects_fallback() -> None:
    chunks: list[dict[str, Any]] = [
        {
            "model": "anthropic/claude-3-5-sonnet",
            "choices": [{"delta": {"content": "Hello from fallback"}}],
        },
        {
            "model": "anthropic/claude-3-5-sonnet",
            "choices": [],
            "usage": {"prompt_tokens": 42, "completion_tokens": 11},
        },
    ]

    class _FakeFallbackStreamingRouter:
        async def acompletion(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
            assert kwargs.get("stream_options") == {"include_usage": True}

            async def _gen() -> AsyncIterator[dict[str, Any]]:
                for c in chunks:
                    yield c

            return _gen()

    router = LiteLLMRouter(router_factory=lambda ml, fb: _FakeFallbackStreamingRouter())
    router.configure(
        RouterConfig(
            roles={"chat": "openai/gpt-4o"},
            fallback_models=("anthropic/claude-3-5-sonnet",),
        )
    )

    items = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "hi"}],
            tools=[],
        )
    ]
    meta_items = [item for item in items if isinstance(item, LLMStepMetadata)]
    assert meta_items == [
        LLMStepMetadata(
            model_provider="anthropic",
            model_id="anthropic/claude-3-5-sonnet",
            fallback_used=True,
            prompt_tokens=42,
            completion_tokens=11,
        )
    ]


async def test_litellm_router_detects_cross_provider_fallback_with_same_bare_model() -> None:
    chunks: list[dict[str, Any]] = [
        {
            "model": "gpt-4o",
            "_hidden_params": {"custom_llm_provider": "openrouter"},
            "choices": [{"delta": {"content": "Routed via OpenRouter"}}],
        }
    ]

    class _FakeCrossProviderRouter:
        async def acompletion(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
            async def _gen() -> AsyncIterator[dict[str, Any]]:
                for c in chunks:
                    yield c

            return _gen()

    router = LiteLLMRouter(router_factory=lambda ml, fb: _FakeCrossProviderRouter())
    router.configure(
        RouterConfig(
            roles={"chat": "openai/gpt-4o"},
            fallback_models=("openrouter/openai/gpt-4o",),
        )
    )

    items = [
        item
        async for item in router.stream_with_tools(
            "chat",
            [{"role": "user", "content": "hi"}],
            tools=[],
        )
    ]
    meta = next(item for item in items if isinstance(item, LLMStepMetadata))
    assert meta.model_provider == "openrouter"
    assert meta.fallback_used is True


def test_structured_trace_logger_rotates_file_sink(tmp_path: Path) -> None:
    from purrcy.traces import StructuredTraceLogger

    log_file = tmp_path / "logs" / "host-node.jsonl"
    logger = StructuredTraceLogger(log_file=log_file, to_file=True, max_bytes=200, backup_count=2)
    try:
        for i in range(6):
            logger.emit("turn.completed", turn_id=f"turn_{i}", payload="x" * 60)
    finally:
        logger.close()

    assert log_file.is_file()
    assert (tmp_path / "logs" / "host-node.jsonl.1").is_file()
