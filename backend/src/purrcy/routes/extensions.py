"""HTTP routes for Skills and MCP Server Extensions."""

from __future__ import annotations

import json
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Response, status

from purrcy.contracts import (
    ExtensionOperationResponse,
    ExtensionsListResponse,
    McpAutoApproveRequest,
    McpEnabledRequest,
    McpEnvVarStatus,
    McpSecretRequest,
    McpServerExtensionItem,
    SkillDisabledRequest,
    SkillExtensionItem,
)
from purrcy.runtime import PairedDeviceDep, RuntimeDep
from purrcy.skills import SkillInstallError

router = APIRouter()


@router.get(
    "/api/extensions",
    response_model=ExtensionsListResponse,
    operation_id="listExtensions",
    tags=["extensions"],
)
async def list_extensions(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ExtensionsListResponse:
    skills = [SkillExtensionItem(**item) for item in runtime.skill_manager.snapshot()]
    servers: list[McpServerExtensionItem] = []
    for item in runtime.mcp_servers.snapshot():
        servers.append(
            McpServerExtensionItem(
                name=str(item["name"]),
                registry_name=str(item["registry_name"]),
                description=str(item["description"]),
                version=str(item["version"]),
                transport=str(item["transport"]),
                command=str(item["command"]),
                args=cast(list[str], item["args"]),
                url=str(item["url"]),
                enabled=bool(item["enabled"]),
                auto_approve_readonly=bool(item["auto_approve_readonly"]),
                tool_count=int(item["tool_count"]),
                env_vars=[
                    McpEnvVarStatus(**var)
                    for var in cast(list[dict[str, Any]], item["env_vars"])
                ],
            )
        )
    return ExtensionsListResponse(skills=skills, mcp_servers=servers)


@router.post(
    "/api/extensions/skills/{name}/disabled",
    response_model=ExtensionOperationResponse,
    operation_id="setSkillDisabled",
    tags=["extensions"],
)
async def set_skill_disabled(
    name: str,
    body: SkillDisabledRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ExtensionOperationResponse:
    try:
        runtime.skill_manager.set_disabled(name, body.disabled)
    except SkillInstallError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.hint) from exc
    return ExtensionOperationResponse(status="ok")


@router.delete(
    "/api/extensions/skills/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="removeSkill",
    tags=["extensions"],
)
async def remove_skill(
    name: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> Response:
    try:
        runtime.skill_manager.remove(name)
    except SkillInstallError as exc:
        code = (
            status.HTTP_409_CONFLICT
            if exc.status.value == "name_conflict"
            else status.HTTP_404_NOT_FOUND
        )
        raise HTTPException(code, exc.hint) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/api/extensions/mcp/{name}/enabled",
    response_model=ExtensionOperationResponse,
    operation_id="setMcpServerEnabled",
    tags=["extensions"],
)
async def set_mcp_server_enabled(
    name: str,
    body: McpEnabledRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ExtensionOperationResponse:
    payload = json.loads(await runtime.mcp_servers.set_enabled(name, body.enabled))
    if payload["status"] == "not_found":
        raise HTTPException(status.HTTP_404_NOT_FOUND, payload["hint"])
    if payload["status"] != "ok":
        raise HTTPException(status.HTTP_409_CONFLICT, payload["hint"])
    return ExtensionOperationResponse(status="ok")


@router.post(
    "/api/extensions/mcp/{name}/auto-approve",
    response_model=ExtensionOperationResponse,
    operation_id="setMcpAutoApprove",
    tags=["extensions"],
)
async def set_mcp_auto_approve(
    name: str,
    body: McpAutoApproveRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ExtensionOperationResponse:
    if runtime.mcp_servers.server_record(name) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP server not installed.")
    await runtime.mcp_servers.set_auto_approve_readonly(name, body.auto_approve_readonly)
    return ExtensionOperationResponse(status="ok")


@router.post(
    "/api/extensions/mcp/{name}/secrets",
    response_model=ExtensionOperationResponse,
    operation_id="setMcpSecret",
    tags=["extensions"],
)
async def set_mcp_secret(
    name: str,
    body: McpSecretRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ExtensionOperationResponse:
    record = runtime.mcp_servers.server_record(name)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP server not installed.")
    known = {
        str(var.get("name") or "")
        for var in cast(list[dict[str, Any]], json.loads(str(record["env_json"])))
    }
    if body.env_name not in known:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Server '{name}' does not request env var '{body.env_name}'.",
        )
    await runtime.mcp_servers.set_secret(name, body.env_name, body.value)
    return ExtensionOperationResponse(status="ok")


@router.post(
    "/api/extensions/mcp/{name}/refresh-tools",
    response_model=ExtensionOperationResponse,
    operation_id="refreshMcpTools",
    tags=["extensions"],
)
async def refresh_mcp_tools(
    name: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ExtensionOperationResponse:
    payload = json.loads(await runtime.mcp_servers.refresh_tools(name))
    if payload["status"] == "not_found":
        raise HTTPException(status.HTTP_404_NOT_FOUND, payload["hint"])
    return ExtensionOperationResponse(status=payload["status"], hint=payload["hint"])


@router.delete(
    "/api/extensions/mcp/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="removeMcpServer",
    tags=["extensions"],
)
async def remove_mcp_server(
    name: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> Response:
    if runtime.mcp_servers.server_record(name) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP server not installed.")
    await runtime.mcp_servers.remove(name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
