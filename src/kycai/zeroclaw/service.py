"""ZeroClaw service — coordinates DB records, encryption, and Docker orchestration."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import docker.errors
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
import structlog

from kycai.crypto.store import SecretStoreProtocol
from kycai.crypto.tokens import encrypt_token, rotate_token
from kycai.db.models import User, ZeroClawInstance
from kycai.observability.metrics import observe_zeroclaw_error, observe_zeroclaw_operation
from kycai.zeroclaw.orchestrator import ContainerOrchestrator

log = structlog.get_logger(__name__)

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "provisioning": {"running", "error"},
    "running": {"stopping", "deleting", "error"},
    "stopping": {"stopped", "error"},
    "stopped": {"running", "deleting", "error"},
    "deleting": {"deleted", "error"},
    "error": {"stopped", "running"},
}


class ZeroClawService:
    """High-level operations for provisioning/deprovisioning ZeroClaw instances."""

    def __init__(
        self,
        *,
        orchestrator: ContainerOrchestrator,
        encryption_key: bytes,
        litellm_master_key: str,
        secret_store: SecretStoreProtocol | None = None,
        session_factory=None,
        allow_docker_fallback: bool = True,
    ) -> None:
        self._orch = orchestrator
        self._enc_key = encryption_key
        self._litellm_key = litellm_master_key
        self._secret_store = secret_store
        self._session_factory = session_factory
        self._allow_docker_fallback = allow_docker_fallback

    async def _observe_operation(self, operation: str, fn):
        started = datetime.now(timezone.utc)
        try:
            result = await fn()
            latency_ms = (datetime.now(timezone.utc) - started).total_seconds() * 1000
            observe_zeroclaw_operation(operation=operation, status="ok", latency_ms=latency_ms)
            return result
        except Exception as exc:
            latency_ms = (datetime.now(timezone.utc) - started).total_seconds() * 1000
            observe_zeroclaw_operation(operation=operation, status="error", latency_ms=latency_ms)
            observe_zeroclaw_error(operation=operation, error_type=type(exc).__name__)
            raise

    def _safe_secret_store_put(self, key: str, value: str) -> None:
        if self._secret_store is None:
            return
        try:
            self._secret_store.put(key, value)
        except Exception as exc:  # pragma: no cover - backend specific
            log.warning("zeroclaw_secret_store_degraded", key=key, error=str(exc))

    async def _get_or_create_user(self, session, tid: int) -> User:
        result = await session.execute(sa.select(User).where(User.telegram_id == tid))
        user = result.scalar_one_or_none()
        if user is not None:
            return user
        user = User(telegram_id=tid)
        session.add(user)
        await session.flush()
        return user

    async def _create_instance_record(
        self,
        *,
        tid: int,
        token_enc: bytes,
        bot_username: str,
        container_id: str,
    ) -> None:
        if self._session_factory is None:
            return
        try:
            async with self._session_factory() as session:
                user = await self._get_or_create_user(session, tid)
                session.add(
                    ZeroClawInstance(
                        user_id=user.id,
                        telegram_token_enc=token_enc,
                        bot_username=bot_username,
                        container_id=container_id,
                        status="provisioning",
                        last_active_at=datetime.now(timezone.utc),
                    )
                )
                await session.commit()
        except Exception as exc:  # pragma: no cover - backend specific
            log.warning("zeroclaw_db_create_failed", tid=tid, error=str(exc))

    async def _update_instance_status(self, container_id: str, status: str) -> None:
        if self._session_factory is None:
            return
        try:
            async with self._session_factory() as session:
                result = await session.execute(
                    sa.select(ZeroClawInstance).where(ZeroClawInstance.container_id == container_id)
                )
                row = result.scalar_one_or_none()
                if row is None:
                    return
                current = row.status or "provisioning"
                if current == status or status in _ALLOWED_TRANSITIONS.get(current, set()):
                    row.status = status
                    row.last_active_at = datetime.now(timezone.utc)
                    await session.commit()
                else:
                    log.warning(
                        "zeroclaw_invalid_transition",
                        container_id=container_id,
                        current=current,
                        target=status,
                    )
        except Exception as exc:  # pragma: no cover - backend specific
            log.warning("zeroclaw_db_update_failed", container_id=container_id, error=str(exc))

    async def _safe_update_status(self, container_id: str, status: str) -> None:
        try:
            await self._update_instance_status(container_id, status)
        except Exception as exc:  # pragma: no cover - defensive
            log.warning(
                "zeroclaw_status_update_degraded",
                container_id=container_id,
                status=status,
                error=str(exc),
            )

    async def provision(
        self,
        *,
        user_tid: int,
        bot_token: str,
        bot_username: str,
    ) -> dict[str, Any]:
        """Encrypt token, launch container, persist instance, return instance info."""

        async def _run() -> dict[str, Any]:
            token_enc = encrypt_token(bot_token, self._enc_key)
            self._safe_secret_store_put(f"zeroclaw:{user_tid}:{bot_username}", bot_token)

            container_id = self._orch.create(
                user_tid=user_tid,
                bot_token=bot_token,
                api_key=self._litellm_key,
            )
            await self._create_instance_record(
                tid=user_tid,
                token_enc=token_enc,
                bot_username=bot_username,
                container_id=container_id,
            )
            await self._safe_update_status(container_id, "running")

            log.info(
                "zeroclaw_provisioned",
                tid=user_tid,
                bot=bot_username,
                container=container_id,
            )

            return {
                "container_id": container_id,
                "token_enc": token_enc,
                "bot_username": bot_username,
                "status": "running",
            }

        return await self._observe_operation("provision", _run)

    async def deprovision(self, container_id: str) -> None:
        """Stop and remove a ZeroClaw container."""

        async def _run() -> None:
            await self._safe_update_status(container_id, "deleting")
            self._orch.remove(container_id)
            await self._safe_update_status(container_id, "deleted")

        await self._observe_operation("deprovision", _run)

    async def get_instance_status(self, container_id: str) -> str:
        """Return Docker container status."""

        async def _run() -> str:
            return self._orch.get_status(container_id)

        return await self._observe_operation("get_status", _run)

    async def stop_instance(self, container_id: str) -> None:
        """Suspend (stop) a container."""

        async def _run() -> None:
            await self._safe_update_status(container_id, "stopping")
            self._orch.stop(container_id)
            await self._safe_update_status(container_id, "stopped")

        await self._observe_operation("stop", _run)

    async def start_instance(self, container_id: str) -> None:
        """Resume (start) a stopped container."""

        async def _run() -> None:
            self._orch.start(container_id)
            await self._safe_update_status(container_id, "running")

        await self._observe_operation("start", _run)

    async def rotate_all_tokens(self, *, previous_keys: list[bytes] | None = None) -> int:
        """Rotate all stored encrypted bot tokens to the active key."""

        async def _run() -> int:
            if self._session_factory is None:
                return 0
            rotated = 0
            try:
                async with self._session_factory() as session:
                    result = await session.execute(sa.select(ZeroClawInstance))
                    rows = result.scalars().all()
                    for row in rows:
                        if not row.telegram_token_enc:
                            continue
                        row.telegram_token_enc = rotate_token(
                            row.telegram_token_enc,
                            self._enc_key,
                            previous_keys=previous_keys,
                        )
                        rotated += 1
                    if rotated:
                        await session.commit()
            except (SQLAlchemyError, ValueError) as exc:
                log.warning("zeroclaw_token_rotation_failed", error=str(exc))
                return 0
            return rotated

        return await self._observe_operation("rotate_tokens", _run)

    async def is_instance_owned_by(self, container_id: str, user_tid: int) -> bool:
        """Return True when *container_id* belongs to *user_tid*."""
        if self._session_factory is not None:
            try:
                async with self._session_factory() as session:
                    result = await session.execute(
                        sa.select(ZeroClawInstance.id)
                        .join(User, ZeroClawInstance.user_id == User.id)
                        .where(
                            ZeroClawInstance.container_id == container_id,
                            User.telegram_id == user_tid,
                        )
                    )
                    return result.scalar_one_or_none() is not None
            except SQLAlchemyError as exc:
                log.warning(
                    "zeroclaw_db_owner_check_failed",
                    tid=user_tid,
                    container_id=container_id,
                    error=str(exc),
                )
                return False

        if not self._allow_docker_fallback:
            return False

        name_prefix = f"zeroclaw-{user_tid}"
        try:
            container = self._orch._client.containers.get(container_id)
            return container.name.startswith(name_prefix)
        except docker.errors.DockerException:
            return False

    async def list_instances(self, user_tid: int) -> list[dict[str, Any]]:
        """List instances for a user from DB when available; otherwise from Docker."""
        if self._session_factory is not None:
            try:
                async with self._session_factory() as session:
                    result = await session.execute(
                        sa.select(ZeroClawInstance)
                        .join(User, ZeroClawInstance.user_id == User.id)
                        .where(User.telegram_id == user_tid)
                        .order_by(ZeroClawInstance.created_at.desc())
                    )
                    rows = result.scalars().all()
                return [
                    {
                        "container_id": r.container_id or "",
                        "name": r.bot_username or f"zeroclaw-{user_tid}",
                        "status": r.status,
                    }
                    for r in rows
                ]
            except SQLAlchemyError as exc:
                log.warning("zeroclaw_db_list_failed", tid=user_tid, error=str(exc))
                return []

        if not self._allow_docker_fallback:
            return []

        name_prefix = f"zeroclaw-{user_tid}"
        try:
            containers = self._orch._client.containers.list(all=True, filters={"name": name_prefix})
            return [
                {
                    "container_id": c.short_id,
                    "name": c.name,
                    "status": c.status,
                }
                for c in containers
            ]
        except docker.errors.DockerException:
            return []
