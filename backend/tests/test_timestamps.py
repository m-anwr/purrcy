"""Tests for local-timezone per-message timestamps, echo stripping, and cache stability."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.contracts import MemoryEntryItem
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMStreamItem, LLMTextDelta
from purrcy.memory import CompletedTurnPair, _format_chunk_transcript, _pair_completed_turns
from purrcy.secrets import InMemorySecretStore
from purrcy.tier2_memory import format_memory_for_prompt
from purrcy.timestamps import (
    TIMESTAMP_PREFIX_RE,
    format_local_date,
    format_local_timestamp,
    is_potential_timestamp_prefix,
    stamp_message,
    strip_leading_timestamp,
)
from purrcy.turns import _CaptionStreamFilter, _extract_caption


class _RecordingLLMRouter:
    def __init__(self, *, stream_steps: list[list[LLMStreamItem]] | None = None) -> None:
        self._stream_steps = list(stream_steps or [])
        self.chat_calls: list[list[dict[str, Any]]] = []
        self.complete_calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.complete_calls.append((role, list(messages)))
        if role == "memory_extraction":
            return '{"operations": []}'
        return "Summary text."

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        self.chat_calls.append(list(messages))
        yield "Ok."

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        self.chat_calls.append(list(messages))
        if self._stream_steps:
            for item in self._stream_steps.pop(0):
                yield item
            return
        yield LLMTextDelta(delta="Good morning!")
        yield LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o")


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]

def _deps(home: Path, llm_router: Any) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )


def _pair(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "Test"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until(
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 40
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        ev = cast(dict[str, Any], ws.receive_json())
        events.append(ev)
        if predicate(ev):
            return events
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


def test_format_local_timestamp_and_date_with_explicit_timezone() -> None:
    tz_plus2 = timezone(timedelta(hours=2))
    tz_minus5 = timezone(timedelta(hours=-5))

    # 2026-12-24 23:30 UTC -> Fri 2026-12-25 01:30 +02:00 and Thu 2026-12-24 18:30 -05:00
    utc_iso = "2026-12-24T23:30:45+00:00"
    assert format_local_timestamp(utc_iso, tz=tz_plus2) == "[Fri, 2026-12-25 01:30 +02:00]"
    assert format_local_timestamp(utc_iso, tz=tz_minus5) == "[Thu, 2026-12-24 18:30 -05:00]"
    assert format_local_date(utc_iso, tz=tz_plus2) == "2026-12-25"
    assert format_local_date(utc_iso, tz=tz_minus5) == "2026-12-24"

    assert stamp_message("Good morning", utc_iso, tz=tz_plus2) == (
        "[Fri, 2026-12-25 01:30 +02:00] Good morning"
    )
    assert stamp_message("", utc_iso, tz=tz_plus2) == ""
    assert stamp_message("Hello", "not-a-date", tz=tz_plus2) == "Hello"


def test_strip_leading_timestamp_and_prefix_detection() -> None:
    assert strip_leading_timestamp("[Thu, 2026-12-24 11:06 +02:00] Hello!") == "Hello!"
    assert strip_leading_timestamp("[Thu, 2026-12-24 11:06 +02:00]\nHello!") == "Hello!"
    # Normal brackets and mid-message timestamps are untouched
    assert strip_leading_timestamp("[Docs](https://example.com)") == "[Docs](https://example.com)"
    assert strip_leading_timestamp("[1] first item") == "[1] first item"
    mid = "Log line: [Thu, 2026-12-24 11:06 +02:00] ok"
    assert strip_leading_timestamp(mid) == mid

    assert is_potential_timestamp_prefix("[") is True
    assert is_potential_timestamp_prefix("[Thu, 2026-12-24 11:06") is True
    assert is_potential_timestamp_prefix("[Thu, 2026-12-24 11:06 +02:00]") is True
    assert is_potential_timestamp_prefix("[Docs") is False
    assert is_potential_timestamp_prefix("[Monday]") is False
    assert is_potential_timestamp_prefix("[1]") is False
    assert is_potential_timestamp_prefix("Hello") is False


def test_caption_stream_filter_and_extract_caption_strip_echoed_timestamps_safely() -> None:
    # 1. Echoed timestamp streamed in small chunks before plain reply
    flt = _CaptionStreamFilter()
    chunks = ["[Thu", ", 2026-12-24", " 11:06 +02:00]", " Good ", "morning!"]
    streamed = "".join(flt.feed(c) for c in chunks) + flt.finish()
    assert streamed == "Good morning!"

    # 2. Echoed timestamp before <caption>...</caption>
    raw_before = "[Thu, 2026-12-24 11:06 +02:00] <caption>Quick note</caption>\nFull body here."
    flt2 = _CaptionStreamFilter()
    streamed2 = "".join(flt2.feed(raw_before[i : i + 5]) for i in range(0, len(raw_before), 5))
    streamed2 += flt2.finish()
    assert streamed2 == "Full body here."
    assert flt2.caption == "Quick note"
    assert _extract_caption(raw_before) == ("Full body here.", "Quick note")

    # 3. Echoed timestamp after <caption>...</caption> and inside caption
    raw_after = (
        "<caption>[Thu, 2026-12-24 11:06 +02:00] Quick note</caption>\n"
        "[Thu, 2026-12-24 11:06 +02:00] Full body here."
    )
    flt3 = _CaptionStreamFilter()
    streamed3 = "".join(flt3.feed(raw_after[i : i + 7]) for i in range(0, len(raw_after), 7))
    streamed3 += flt3.finish()
    assert streamed3 == "Full body here."
    assert flt3.caption == "Quick note"
    assert _extract_caption(raw_after) == ("Full body here.", "Quick note")

    # 4. Normal markdown link at start of reply is never harmed
    flt4 = _CaptionStreamFilter()
    link = "[Docs](https://example.com) has the info."
    streamed4 = "".join(flt4.feed(ch) for ch in link) + flt4.finish()
    assert streamed4 == link
    assert _extract_caption(link) == (link, None)

    # 5. Mid-message timestamp is preserved untouched
    flt5 = _CaptionStreamFilter()
    mid = "Happened at [Thu, 2026-12-24 11:06 +02:00] yesterday."
    streamed5 = "".join(flt5.feed(mid[i : i + 6]) for i in range(0, len(mid), 6)) + flt5.finish()
    assert streamed5 == mid
    assert _extract_caption(mid) == (mid, None)


def test_caption_parser_handles_square_bracket_caption_tags() -> None:
    # Caption-only square-bracket response (no body after [/caption])
    only = "[caption]Noted — Menna it is. Want me to try the call again?[/caption]"
    flt = _CaptionStreamFilter()
    streamed = "".join(flt.feed(ch) for ch in only) + flt.finish()
    assert streamed == ""
    assert flt.caption == "Noted — Menna it is. Want me to try the call again?"
    assert _extract_caption(only) == (
        "Noted — Menna it is. Want me to try the call again?",
        "Noted — Menna it is. Want me to try the call again?",
    )

    # Square-bracket caption followed by full markdown body
    with_body = "[caption]Short preview[/caption]\nHere is the **full** answer."
    flt2 = _CaptionStreamFilter()
    streamed2 = "".join(flt2.feed(ch) for ch in with_body) + flt2.finish()
    assert streamed2 == "Here is the **full** answer."
    assert flt2.caption == "Short preview"
    assert _extract_caption(with_body) == ("Here is the **full** answer.", "Short preview")


def test_multi_segment_turn_stamps_each_assistant_segment_and_rolling_summary_transcript() -> None:
    rows = [
        {
            "seq": 1,
            "turn_id": "turn_1",
            "role": "user",
            "content": "Run the migration",
            "created_at": "2026-12-24T09:00:00+00:00",
        },
        {
            "seq": 2,
            "turn_id": "turn_1",
            "role": "assistant",
            "content": "Checking before running.",
            "created_at": "2026-12-24T09:01:00+00:00",
        },
        {
            "seq": 3,
            "turn_id": "turn_1",
            "role": "assistant",
            "content": "Migration finished!",
            "created_at": "2026-12-24T10:15:00+00:00",
        },
    ]
    paired = _pair_completed_turns(rows)
    assert len(paired) == 1
    turn: CompletedTurnPair = paired[0]
    assert turn.user_created_at == "2026-12-24T09:00:00+00:00"
    assert turn.assistant_segments == (
        ("2026-12-24T09:01:00+00:00", "Checking before running."),
        ("2026-12-24T10:15:00+00:00", "Migration finished!"),
    )

    transcript = _format_chunk_transcript(paired)
    ts_u = format_local_timestamp("2026-12-24T09:00:00+00:00")
    ts_a1 = format_local_timestamp("2026-12-24T09:01:00+00:00")
    ts_a2 = format_local_timestamp("2026-12-24T10:15:00+00:00")
    assert f"Turn 1 User {ts_u}: Run the migration" in transcript
    assert f"Turn 1 Assistant {ts_a1}: Checking before running." in transcript
    assert f"Turn 1 Assistant {ts_a2}: Migration finished!" in transcript


def test_format_memory_for_prompt_uses_local_date() -> None:
    entry = MemoryEntryItem(
        id="mem_1",
        text="User has a dentist appointment on Fri, 2026-12-25.",
        category="fact",
        created_at="2026-12-24T23:30:00+00:00",
        updated_at="2026-12-24T23:30:00+00:00",
    )
    expected_date = format_local_date("2026-12-24T23:30:00+00:00")
    assert format_memory_for_prompt(entry) == (
        f"- [fact, {expected_date}] User has a dentist appointment on Fri, 2026-12-25."
    )


def test_foreground_turns_keep_prefix_cache_stable_and_strip_echoed_timestamps(
    tmp_path: Path,
) -> None:
    router = _RecordingLLMRouter(
        stream_steps=[
            # Turn 1: model echoes a timestamp prefix — must be stripped from delta and DB
            [
                LLMTextDelta(delta="[Thu, 2026-12-24 11:06 +02:00] "),
                LLMTextDelta(delta="Good morning! Still Thursday."),
                LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o"),
            ],
            # Turn 2: normal reply
            [
                LLMTextDelta(delta="All set."),
                LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o"),
            ],
        ]
    )
    app = create_app(deps=_deps(tmp_path, router))

    with TestClient(app) as client:
        token = _pair(client, app)
        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "cid_gm_1",
                    "text": "Good morning",
                }
            )
            turn1_events = _recv_until(
                ws,
                lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
            )
            turn1_deltas = "".join(
                str(ev["delta"]) for ev in turn1_events if ev.get("type") == "token.delta"
            )
            assert turn1_deltas == "Good morning! Still Thursday."
            assert turn1_events[-1]["content"] == "Good morning! Still Thursday."

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "cid_gm_2",
                    "text": "I have a meeting tomorrow with Sarah",
                }
            )
            _recv_until(
                ws,
                lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
            )

        assert len(router.chat_calls) == 2
        turn1_msgs = router.chat_calls[0]
        turn2_msgs = router.chat_calls[1]

        # Cache-friendly prefix stability: system prompt & Turn 1 user message are byte-identical
        assert turn1_msgs[0] == turn2_msgs[0]
        assert "Timestamps:" in turn1_msgs[0]["content"]
        assert turn1_msgs[-1] == turn2_msgs[1]
        assert TIMESTAMP_PREFIX_RE.match(turn2_msgs[1]["content"])
        assert strip_leading_timestamp(turn2_msgs[1]["content"]) == "Good morning"

        # Historical assistant message is stamped with its own DB created_at, not raw echoed text
        assert turn2_msgs[2]["role"] == "assistant"
        assert TIMESTAMP_PREFIX_RE.match(turn2_msgs[2]["content"])
        assert strip_leading_timestamp(turn2_msgs[2]["content"]) == "Good morning! Still Thursday."

        # Verify SQLite stored clean content (no timestamp prefix persisted)
        with sqlite3.connect(app.state.paths.db_file) as conn:
            rows = conn.execute(
                "SELECT role, content FROM timeline_messages ORDER BY seq ASC"
            ).fetchall()
        assert rows[0] == ("user", "Good morning")
        assert rows[1] == ("assistant", "Good morning! Still Thursday.")

    # Tier 2 extraction for Turn 2 received the local Turn timestamp
    extraction_calls = [msgs for role, msgs in router.complete_calls if role == "memory_extraction"]
    assert len(extraction_calls) >= 1
    assert "Turn timestamp (local): [" in extraction_calls[-1][1]["content"]


def test_timezone_host_setting_api_updates_timestamps_and_routine_defaults(tmp_path: Path) -> None:
    from purrcy.routines import RoutineDefinition
    from purrcy.timestamps import set_configured_timezone

    router = _RecordingLLMRouter()
    app = create_app(deps=_deps(tmp_path, router))

    try:
        with TestClient(app) as client:
            token = _pair(client, app)
            headers = {"Authorization": f"Bearer {token}"}

            # Default is Host OS (timezone=None)
            initial = client.get("/api/settings/timezone", headers=headers)
            assert initial.status_code == 200
            assert initial.json()["timezone"] is None
            assert initial.json()["effective_timezone"]

            # Invalid IANA zone is rejected with 422
            bad = client.put(
                "/api/settings/timezone",
                headers=headers,
                json={"timezone": "Mars/Olympus_Mons"},
            )
            assert bad.status_code == 422

            # Setting an explicit IANA zone updates timestamps and Routine defaults
            updated = client.put(
                "/api/settings/timezone",
                headers=headers,
                json={"timezone": "America/New_York"},
            )
            assert updated.status_code == 200
            body = updated.json()
            assert body["timezone"] == "America/New_York"
            assert body["effective_timezone"] == "America/New_York"
            assert body["updated_at"] is not None
            assert format_local_timestamp("2026-12-24T23:30:00+00:00") == (
                "[Thu, 2026-12-24 18:30 -05:00]"
            )

            routine = RoutineDefinition(name="Morning check", brief="Check inbox", cron="0 9 * * *")
            assert routine.timezone == "America/New_York"

            # Resetting to null restores Host OS default
            reset = client.put(
                "/api/settings/timezone",
                headers=headers,
                json={"timezone": None},
            )
            assert reset.status_code == 200
            assert reset.json()["timezone"] is None
    finally:
        set_configured_timezone(None)
