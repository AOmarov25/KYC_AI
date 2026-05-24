"""AccessGate — the single entry point for access-control decisions.

Call order:
  1. admin_ids      → allow
  2. allow_from     → auto-approve + allow
  3. disabled       → ignore
  4. open / pairing → allow (trial gate in middleware handles the rest)
  5. already approved in DB/cache → allow
  6. allowlist      → block

Note: the legacy ``pairing`` policy that issued a 6-char code and asked
users to forward it to the admin has been decommissioned in favour of
the closed-test access-code trial flow in ``kycai.access.codes`` +
``kycai.telegram.onboarding``. ``DM_POLICY=pairing`` is now treated
as a synonym for ``open`` at the gate level; the actual "must have an
active trial / paid / admin" decision is enforced by the trial gate
in ``AccessMiddleware``.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from kycai.access.allowlist import approve, ensure_record, is_approved
from kycai.access.policy import DMPolicy, GateDecision

_MSG_DENIED = "🚫 Доступ запрещён. Обратитесь к администратору."


class AccessGate:
    @staticmethod
    async def check(
        *,
        tid: int,
        policy: DMPolicy,
        admin_ids: set[int],
        allow_from: set[int],
        session: AsyncSession,
        redis,
        ttl_s: int,
        pending_limit: int,
    ) -> GateDecision:
        """Evaluate access for *tid* and return a GateDecision.

        Must be the first thing called before any LLM, tools, or history
        access. Only "allow" decisions should proceed past this point.
        """
        # ── 1. Admin always passes ────────────────────────────────────────────
        if tid in admin_ids:
            return GateDecision(decision="allow")

        # ── 2. Explicit bypass list → auto-approve once ───────────────────────
        if tid in allow_from:
            await ensure_record(session, tid)
            await approve(session, redis, tid, approved_by=None, code=None)
            return GateDecision(decision="allow")

        # ── 3. Policy: disabled ───────────────────────────────────────────────
        if policy == DMPolicy.disabled:
            return GateDecision(decision="ignore")

        # ── 4. Policy: open or pairing (legacy alias) ─────────────────────────
        # The pairing policy used to block + issue a 6-char forwarding
        # code; that flow is retired. Both now fall through to the trial
        # gate in AccessMiddleware.
        if policy in (DMPolicy.open, DMPolicy.pairing):
            return GateDecision(decision="allow")

        # ── 5. Already approved (DB, cached in Redis) ─────────────────────────
        if await is_approved(session, redis, tid):
            return GateDecision(decision="allow")

        # ── 6. Policy: allowlist — hard block ─────────────────────────────────
        if policy == DMPolicy.allowlist:
            return GateDecision(decision="block", message=_MSG_DENIED)

        return GateDecision(decision="block", message=_MSG_DENIED)
