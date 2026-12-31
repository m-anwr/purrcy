"""HTTP routes for Tier 2 Memory Entries and Rolling Summary."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from purrcy.contracts import (
    MemoryCategory,
    MemoryEntryItem,
    MemoryListResponse,
    MemoryUpdateRequest,
    RollingSummaryResponse,
)
from purrcy.runtime import PairedDeviceDep, RuntimeDep

router = APIRouter()


@router.get(
    "/api/memories",
    response_model=MemoryListResponse,
    operation_id="listMemories",
    tags=["memory"],
)
async def list_memories(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    q: Annotated[str | None, Query()] = None,
    category: Annotated[MemoryCategory | None, Query()] = None,
    include_invalidated: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MemoryListResponse:
    entries, total = await runtime.tier2_store.list_entries(
        query=q,
        category=category,
        include_invalidated=include_invalidated,
        limit=limit,
        offset=offset,
    )
    return MemoryListResponse(entries=entries, total=total)


@router.get(
    "/api/memories/summary",
    response_model=RollingSummaryResponse,
    operation_id="getRollingSummary",
    tags=["memory"],
)
async def get_rolling_summary(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> RollingSummaryResponse:
    return await runtime.rolling_summary.get_summary()


@router.delete(
    "/api/memories/summary",
    response_model=RollingSummaryResponse,
    operation_id="resetRollingSummary",
    tags=["memory"],
)
async def reset_rolling_summary(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> RollingSummaryResponse:
    return await runtime.rolling_summary.reset_summary()


@router.patch(
    "/api/memories/{memory_id}",
    response_model=MemoryEntryItem,
    operation_id="updateMemory",
    tags=["memory"],
)
async def update_memory(
    memory_id: str,
    body: MemoryUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MemoryEntryItem:
    existing = await runtime.tier2_store.get_entry(memory_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memory Entry not found.",
        )
    updated, _redactions = await runtime.tier2_store.update_entry(
        memory_id,
        text=body.text,
        category=body.category,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Memory Entry cannot be empty or contain only secrets.",
        )
    return updated


@router.delete(
    "/api/memories/{memory_id}",
    response_model=MemoryEntryItem,
    operation_id="deleteMemory",
    tags=["memory"],
)
async def delete_memory(
    memory_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    reason: Annotated[str | None, Query()] = None,
) -> MemoryEntryItem:
    invalidated = await runtime.tier2_store.invalidate_entry(
        memory_id,
        reason=(reason or "").strip() or "Forgotten by user",
    )
    if invalidated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memory Entry not found.",
        )
    return invalidated
