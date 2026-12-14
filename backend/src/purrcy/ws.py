"""WebSocket /ws/agent endpoint, first-frame auth.hello, and active connection registry."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError

from purrcy.auth import AuthService, is_origin_allowed
from purrcy.config import HostConfig
from purrcy.contracts import (
    AuthHelloEvent,
    ClientEvent,
    PingEvent,
    PongEvent,
    SessionSnapshotEvent,
)
from purrcy.db import Database

WS_AUTH_TIMEOUT_SECONDS = 5.0
WS_CLOSE_UNAUTHORIZED = 4401

_CLIENT_EVENT_ADAPTER: TypeAdapter[Any] = TypeAdapter(ClientEvent)


class ConnectionManager:
    """Tracks authenticated /ws/agent WebSockets per Paired Device."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = {}

    def register(self, device_id: str, websocket: WebSocket) -> None:
        self._connections.setdefault(device_id, set()).add(websocket)

    def unregister(self, device_id: str, websocket: WebSocket) -> None:
        sockets = self._connections.get(device_id)
        if not sockets:
            return
        sockets.discard(websocket)
        if not sockets:
            self._connections.pop(device_id, None)

    async def disconnect_device(self, device_id: str) -> None:
        """Immediately close all active WebSockets for a revoked Paired Device."""
        sockets = list(self._connections.pop(device_id, set()))
        for ws in sockets:
            with contextlib.suppress(Exception):
                await ws.close(code=WS_CLOSE_UNAUTHORIZED, reason="Paired Device revoked")

    async def close_all(self) -> None:
        """Gracefully close all connected WebSockets on Host Node shutdown."""
        all_sockets = [ws for sockets in list(self._connections.values()) for ws in list(sockets)]
        self._connections.clear()
        for ws in all_sockets:
            with contextlib.suppress(Exception):
                await ws.close(code=1001, reason="Host Node shutting down")


async def _latest_timeline_seq(db: Database) -> int:
    cursor = await db.connection.execute(
        "SELECT COALESCE(MAX(seq), 0) AS latest_seq FROM timeline_messages"
    )
    row = await cursor.fetchone()
    await cursor.close()
    return 0 if row is None else int(row["latest_seq"])


async def handle_agent_websocket(websocket: WebSocket) -> None:
    """Handle /ws/agent with Origin validation and first-frame auth.hello enforcement."""
    config: HostConfig = websocket.app.state.config
    origin = websocket.headers.get("origin")
    if not is_origin_allowed(origin, config.security.allowed_origins):
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    await websocket.accept()

    # Never accept auth tokens in WebSocket URL query strings
    if "token" in websocket.query_params or "access_token" in websocket.query_params:
        await websocket.close(
            code=WS_CLOSE_UNAUTHORIZED,
            reason="Tokens are not accepted in WebSocket query strings",
        )
        return

    auth: AuthService = websocket.app.state.auth
    ws_manager: ConnectionManager = websocket.app.state.ws_manager
    db: Database = websocket.app.state.db
    timeout: float = float(getattr(websocket.app.state, "ws_auth_timeout", WS_AUTH_TIMEOUT_SECONDS))

    try:
        raw_first = await asyncio.wait_for(websocket.receive_json(), timeout=timeout)
    except (TimeoutError, WebSocketDisconnect, ValueError, RuntimeError):
        with contextlib.suppress(Exception):
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="auth.hello required")
        return

    try:
        first_event = _CLIENT_EVENT_ADAPTER.validate_python(raw_first)
    except ValidationError:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Invalid first frame")
        return

    if not isinstance(first_event, AuthHelloEvent):
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="First frame must be auth.hello")
        return

    try:
        device_id = await auth.verify_access_token(first_event.token)
    except HTTPException:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Unauthorized")
        return

    ws_manager.register(device_id, websocket)
    try:
        latest_seq = await _latest_timeline_seq(db)
        snapshot = SessionSnapshotEvent(type="session.snapshot", latest_seq=latest_seq)
        await websocket.send_json(snapshot.model_dump(mode="json"))

        while True:
            raw_msg = await websocket.receive_json()
            try:
                event = _CLIENT_EVENT_ADAPTER.validate_python(raw_msg)
            except ValidationError:
                continue
            if isinstance(event, PingEvent):
                pong = PongEvent(type="pong", ts=event.ts)
                await websocket.send_json(pong.model_dump(mode="json"))
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.unregister(device_id, websocket)
