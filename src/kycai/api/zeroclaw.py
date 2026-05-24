"""REST API endpoints for ZeroClaw instance management."""

from __future__ import annotations

from typing import Any

import docker.errors
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from kycai.api.auth import require_api_auth

router = APIRouter(prefix="/api/zeroclaw", tags=["zeroclaw"])

_REVOKED_JTI_PREFIX = "auth:revoked-jti:"


class InstanceActionResponse(BaseModel):
    status: str
    instance_id: str


class InstanceInfo(BaseModel):
    container_id: str
    name: str
    status: str


async def _require_instance_access(request: Request, instance_id: str, tid: int) -> None:
    svc = request.app.state.zeroclaw_service
    allowed = await svc.is_instance_owned_by(instance_id, tid)
    if not allowed:
        raise HTTPException(status_code=404, detail="instance not found")


async def _require_not_revoked(request: Request, jti: str) -> None:
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        return
    key = f"{_REVOKED_JTI_PREFIX}{jti}"
    try:
        revoked = await redis.get(key)
    except (OSError, RuntimeError, ValueError):
        # Controlled fallback: short JWT TTL limits blast radius.
        return
    if revoked:
        raise HTTPException(status_code=401, detail="token revoked")


@router.get("/my", response_model=list[InstanceInfo])
async def list_my_instances(
    request: Request,
    authorization: str | None = Header(default=None),
) -> list[dict[str, Any]]:
    """List ZeroClaw instances for the authenticated user."""
    auth = require_api_auth(authorization, required_scopes={"zeroclaw:read"})
    await _require_not_revoked(request, auth.jti)
    svc = request.app.state.zeroclaw_service
    return await svc.list_instances(auth.user_tid)


@router.post("/{instance_id}/stop", response_model=InstanceActionResponse)
async def stop_instance(
    instance_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    """Stop a running ZeroClaw instance."""
    auth = require_api_auth(authorization, required_scopes={"zeroclaw:write"})
    await _require_not_revoked(request, auth.jti)
    await _require_instance_access(request, instance_id, auth.user_tid)
    svc = request.app.state.zeroclaw_service
    try:
        await svc.stop_instance(instance_id)
        return {"status": "stopped", "instance_id": instance_id}
    except docker.errors.NotFound as exc:
        raise HTTPException(status_code=404, detail="instance not found") from exc


@router.post("/{instance_id}/start", response_model=InstanceActionResponse)
async def start_instance(
    instance_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    """Start a stopped ZeroClaw instance."""
    auth = require_api_auth(authorization, required_scopes={"zeroclaw:write"})
    await _require_not_revoked(request, auth.jti)
    await _require_instance_access(request, instance_id, auth.user_tid)
    svc = request.app.state.zeroclaw_service
    try:
        await svc.start_instance(instance_id)
        return {"status": "started", "instance_id": instance_id}
    except docker.errors.NotFound as exc:
        raise HTTPException(status_code=404, detail="instance not found") from exc


@router.delete("/{instance_id}", response_model=InstanceActionResponse)
async def delete_instance(
    instance_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    """Delete a ZeroClaw instance."""
    auth = require_api_auth(authorization, required_scopes={"zeroclaw:write"})
    await _require_not_revoked(request, auth.jti)
    await _require_instance_access(request, instance_id, auth.user_tid)
    svc = request.app.state.zeroclaw_service
    try:
        await svc.deprovision(instance_id)
        return {"status": "deleted", "instance_id": instance_id}
    except docker.errors.NotFound as exc:
        raise HTTPException(status_code=404, detail="instance not found") from exc
