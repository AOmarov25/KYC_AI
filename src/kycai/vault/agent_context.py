"""Bridge between the agent loop and the vault tool executor — Phase 8C.

Callers (Telegram text handler) construct :class:`VaultAgentContext` per
turn and pass it to :func:`handle_tooled_conversation`. The agent loop uses
``get_tools()`` to expose vault tools next to the existing web tools, and
``execute()`` to dispatch a tool call through :class:`VaultToolExecutor` on
a fresh DB session.

Each vault tool call gets its own session so that a failure inside one tool
does not taint subsequent calls within the same loop turn.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kycai.vault.metrics import vault_tool_call_total
from kycai.vault.repository import VaultRepository
from kycai.vault.tool_executor import ToolExecutionError, VaultToolExecutor
from kycai.vault.tools import get_tools_for_plan

log = logging.getLogger(__name__)


@dataclass
class VaultAgentContext:
    """Per-turn context for exposing vault tools to the agent loop.

    *session_factory* is called each tool dispatch to open a new
    AsyncSession. It must be an async context manager factory — the same
    ``session_factory`` that :mod:`kycai.telegram.handlers` receives
    from aiogram dependency injection.
    """

    session_factory: Callable[[], Any]
    workspace_root: Path
    user_uuid: uuid.UUID
    telegram_id: int
    plan: str
    # Phase 8C — capture any conflict result a vault_update_note emits during
    # this turn. The Telegram handler reads this AFTER the agent loop returns
    # and renders diff + 3-button UI so the user can resolve.
    pending_conflicts: list[dict[str, Any]] = field(default_factory=list)

    def get_tools(self) -> list[dict[str, Any]]:
        """Return OpenAI-format tool schemas visible to the current plan."""
        return get_tools_for_plan(self.plan)

    async def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run one vault tool call. Always returns a JSON-safe dict.

        Errors are serialised into a structured response so the LLM can
        recover; we never let a tool exception bubble up into the agent
        loop and kill the user's turn.
        """
        try:
            async with self.session_factory() as session:
                executor = VaultToolExecutor(
                    session=session,
                    workspace_root=self.workspace_root,
                    user_id=self.user_uuid,
                    telegram_id=self.telegram_id,
                    plan=self.plan,
                )
                result = await executor.execute(name, arguments)
            status = result.get("status", "ok") if isinstance(result, dict) else "ok"
            if isinstance(result, dict) and status == "conflict":
                self.pending_conflicts.append(result)
            vault_tool_call_total.labels(
                tool=name, tier=self.plan, status=status
            ).inc()
            return result
        except ToolExecutionError as e:
            vault_tool_call_total.labels(
                tool=name, tier=self.plan, status=f"error:{e.code}"
            ).inc()
            return {
                "error": e.code,
                "message": e.message,
                "details": e.details,
            }
        except Exception as e:  # pragma: no cover - defensive
            log.exception("vault_agent_context: unexpected error on %s: %s", name, e)
            vault_tool_call_total.labels(
                tool=name, tier=self.plan, status="error:internal"
            ).inc()
            return {"error": "internal_error", "message": str(e)}

    async def list_active_notes(
        self, *, limit: int = 200
    ) -> list[tuple[str, str]]:
        """Return ``[(slug, title), ...]`` for all live notes of the
        caller. Used by the agent loop's delete-intent gate to resolve
        a free-form target name to a canonical slug before forcing a
        ``vault_delete_note`` tool call.
        """
        async with self.session_factory() as session:
            repo = VaultRepository(session, self.workspace_root)
            notes, _ = await repo.list_notes(
                self.user_uuid, page=1, page_size=limit
            )
            return [(n.slug, n.title) for n in notes]


__all__ = ["VaultAgentContext"]
