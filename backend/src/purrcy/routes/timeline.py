"""HTTP routes for Timeline, Attachments, Turn Traces, and Background Tasks."""

from __future__ import annotations

import asyncio
from typing import Annotated
from urllib.parse import quote, unquote

from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from purrcy.attachments import MAX_UPLOAD_BYTES, AttachmentError
from purrcy.browser_screenshots import parse_stored_screenshot_meta, resolve_screenshot_file
from purrcy.contracts import (
    AttachmentItem,
    AttachmentLibraryResponse,
    BackgroundTaskCancelResponse,
    BackgroundTaskListResponse,
    BackgroundTaskStatus,
    BackgroundTaskTraceResponse,
    TimelineResponse,
    TurnTraceResponse,
)
from purrcy.runtime import PairedDeviceDep, RuntimeDep

router = APIRouter()


@router.get(
    "/api/timeline",
    response_model=TimelineResponse,
    operation_id="getTimeline",
    tags=["timeline"],
)
async def get_timeline(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    after_seq: Annotated[int | None, Query(ge=0)] = None,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> TimelineResponse:
    return await runtime.turns.list_timeline(
        after_seq=after_seq,
        before_seq=before_seq,
        limit=limit,
    )


@router.get(
    "/api/attachments",
    response_model=AttachmentLibraryResponse,
    operation_id="listAttachments",
    tags=["attachments"],
)
async def list_attachments(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    role: Annotated[str, Query(pattern="^(assistant|user|all)$")] = "assistant",
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> AttachmentLibraryResponse:
    role_filter = "all" if role == "all" else ("user" if role == "user" else "assistant")
    items = await runtime.attachments.list_library(role=role_filter, limit=limit)
    return AttachmentLibraryResponse(attachments=items)


@router.post(
    "/api/attachments",
    response_model=AttachmentItem,
    status_code=status.HTTP_201_CREATED,
    operation_id="uploadAttachment",
    tags=["attachments"],
)
async def upload_attachment(
    request: Request,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> AttachmentItem:
    """Upload one attachment as the raw request body; returns an id for prompt.send."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, "Attachment is too large (max 25 MB)."
        )
    raw_filename = request.headers.get("x-attachment-filename")
    filename = unquote(raw_filename) if raw_filename else None
    content_type = request.headers.get("content-type")
    try:
        return await runtime.attachments.create(
            await request.body(),
            filename=filename,
            content_type=content_type,
        )
    except AttachmentError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.get(
    "/api/attachments/{attachment_id}",
    operation_id="getAttachment",
    tags=["attachments"],
    response_class=Response,
)
async def get_attachment(
    attachment_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> Response:
    loaded = await runtime.attachments.read_attachment(attachment_id)
    if loaded is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found.")
    data, mime_type, filename, kind = loaded
    headers = {
        "Cache-Control": "private, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if kind != "image":
        ascii_name = filename.encode("ascii", errors="ignore").decode("ascii").replace('"', "_")
        ascii_name = ascii_name or "attachment"
        headers["Content-Disposition"] = (
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
        )
    return Response(
        content=data,
        media_type=mime_type,
        headers=headers,
    )


@router.delete(
    "/api/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteAttachment",
    tags=["attachments"],
)
async def delete_attachment(
    attachment_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> Response:
    if not await runtime.attachments.delete(attachment_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/api/turns/{turn_id}/trace",
    response_model=TurnTraceResponse,
    operation_id="getTurnTrace",
    tags=["traces"],
)
async def get_turn_trace(
    turn_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> TurnTraceResponse:
    trace = await runtime.traces.get_trace(turn_id)
    if trace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Turn Trace not found.",
        )
    return trace


@router.get(
    "/api/browser/traces/{tool_run_id}/screenshot",
    operation_id="getBrowserTraceScreenshot",
    tags=["traces"],
    responses={
        200: {"content": {"image/jpeg": {}}},
        404: {"description": "Screenshot not found."},
        410: {"description": "Screenshot expired or pruned."},
    },
)
async def get_browser_trace_screenshot(
    tool_run_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> Response:
    cursor = await runtime.db.connection.execute(
        "SELECT screenshot_meta_json FROM tool_runs WHERE tool_run_id = ?",
        (tool_run_id,),
    )
    row = await cursor.fetchone()
    await cursor.close()
    if row is None or row["screenshot_meta_json"] is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Screenshot not found.",
        )
    meta = parse_stored_screenshot_meta(row["screenshot_meta_json"])
    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Screenshot metadata is invalid.",
        )
    file_path = resolve_screenshot_file(runtime.paths.browser_traces_dir, meta.relative_path)
    if file_path is None or not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Screenshot expired or pruned.",
        )
    data = await asyncio.to_thread(file_path.read_bytes)
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get(
    "/api/background-tasks",
    response_model=BackgroundTaskListResponse,
    operation_id="listBackgroundTasks",
    tags=["background-tasks"],
)
async def list_background_tasks(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    task_status: Annotated[BackgroundTaskStatus | None, Query(alias="status")] = None,
    active_only: Annotated[bool, Query()] = False,
) -> BackgroundTaskListResponse:
    tasks, total = await runtime.background_tasks.list_tasks(
        limit=limit,
        offset=offset,
        status=task_status,
        active_only=active_only,
    )
    return BackgroundTaskListResponse(tasks=tasks, total=total)


@router.get(
    "/api/background-tasks/{task_id}",
    response_model=BackgroundTaskTraceResponse,
    operation_id="getBackgroundTaskTrace",
    tags=["background-tasks"],
)
async def get_background_task_trace(
    task_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> BackgroundTaskTraceResponse:
    trace = await runtime.background_tasks.get_task_trace(task_id)
    if trace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Background Task not found.",
        )
    return trace


@router.post(
    "/api/background-tasks/{task_id}/cancel",
    response_model=BackgroundTaskCancelResponse,
    operation_id="cancelBackgroundTask",
    tags=["background-tasks"],
)
async def cancel_background_task(
    task_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> BackgroundTaskCancelResponse:
    cancelled = await runtime.background_tasks.cancel_task(task_id)
    trace = await runtime.background_tasks.get_task_trace(task_id)
    if trace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Background Task not found.",
        )
    return BackgroundTaskCancelResponse(
        task_id=task_id,
        cancelled=cancelled,
        status=trace.status,
    )
