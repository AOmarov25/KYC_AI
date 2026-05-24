"""Admin router: /admin pairing …  and  /admin allowlist …

Only reachable by users whose Telegram ID is in ADMIN_TELEGRAM_IDS.
The AccessMiddleware already lets admins through (admin_ids → "allow" in
the gate), so the AdminFilter here is an extra safety net inside the router.
"""

from __future__ import annotations

import contextlib

from aiogram import Bot, Router
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import Message

from kycai.access.allowlist import approve, deny, ensure_record, list_approved
from kycai.access.pairing import get_pairing_by_code, list_pending_pairings
from kycai.config.settings import Settings

_NOTIFY_APPROVED = "✅ Your access request has been approved! Send /start to begin."
_NOTIFY_DENIED = "🚫 Your access request was denied."
_NOTIFY_REVOKED = "🚫 Your access was revoked."


class AdminFilter(BaseFilter):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def __call__(self, message: Message) -> bool:
        return (
            message.from_user is not None and message.from_user.id in self._settings.admin_ids_set
        )


def create_admin_router(settings: Settings) -> Router:
    router = Router(name="admin")
    router.message.filter(AdminFilter(settings))

    @router.message(Command("admin"))
    async def admin_cmd(
        message: Message,
        command: CommandObject,
        bot: Bot,
        session_factory,
        redis,
    ) -> None:
        args = (command.args or "").split()
        if not args:
            await message.answer(
                "Usage:\n"
                "  /admin pairing list\n"
                "  /admin pairing approve <CODE>\n"
                "  /admin pairing deny <CODE>\n"
                "  /admin allowlist list\n"
                "  /admin allowlist add <TID>\n"
                "  /admin allowlist remove <TID>\n"
                "  /admin code create [--max_uses N] [--days N]\n"
                "  /admin code list\n"
                "  /admin code revoke <id_prefix>\n"
                "  /admin clouds stats\n"
                "  /admin clouds revoke <TID> <provider>"
            )
            return

        sub = args[0].lower()
        admin_tid: int = message.from_user.id  # type: ignore[union-attr]

        if sub == "pairing":
            await _handle_pairing(message, bot, session_factory, redis, args[1:], admin_tid)
        elif sub == "allowlist":
            await _handle_allowlist(message, bot, session_factory, redis, args[1:], admin_tid)
        elif sub == "code":
            await _handle_code(message, session_factory, args[1:], admin_tid)
        elif sub == "clouds":
            await _handle_clouds(message, session_factory, args[1:], admin_tid)
        else:
            await message.answer(
                f"Unknown subcommand: {sub!r}. "
                "Use 'pairing', 'allowlist', or 'code'."
            )

    return router


# ── /admin pairing … ──────────────────────────────────────────────────────────


async def _handle_pairing(
    message: Message,
    bot: Bot,
    session_factory,
    redis,
    args: list[str],
    admin_tid: int,
) -> None:
    action = args[0].lower() if args else ""

    if action == "list":
        pending = await list_pending_pairings(redis)
        if not pending:
            await message.answer("No pending pairing requests.")
            return
        lines = [f"TID {p.tid}  code: {p.code}" for p in pending]
        await message.answer("Pending pairings:\n" + "\n".join(lines))
        return

    if action in ("approve", "deny") and len(args) >= 2:
        code = args[1].upper()
        info = await get_pairing_by_code(redis, code)
        if info is None:
            await message.answer(f"Code {code!r} not found or expired.")
            return

        async with session_factory() as session:
            if action == "approve":
                await approve(session, redis, info.tid, approved_by=admin_tid, code=code)
                notify = _NOTIFY_APPROVED
            else:
                await deny(session, redis, info.tid, denied_by=admin_tid, code=code)
                notify = _NOTIFY_DENIED

        verb = "Approved" if action == "approve" else "Denied"
        await message.answer(f"{verb} TID {info.tid}.")
        with contextlib.suppress(Exception):
            await bot.send_message(info.tid, notify)
        return

    await message.answer("Usage: /admin pairing list | approve <CODE> | deny <CODE>")


# ── /admin allowlist … ────────────────────────────────────────────────────────


async def _handle_allowlist(
    message: Message,
    bot: Bot,
    session_factory,
    redis,
    args: list[str],
    admin_tid: int,
) -> None:
    action = args[0].lower() if args else ""

    if action == "list":
        async with session_factory() as session:
            tids = await list_approved(session)
        if not tids:
            await message.answer("Allowlist is empty.")
            return
        await message.answer("Approved users:\n" + "\n".join(str(t) for t in tids))
        return

    if action in ("add", "remove") and len(args) >= 2:
        try:
            target_tid = int(args[1])
        except ValueError:
            await message.answer("TID must be an integer.")
            return

        async with session_factory() as session:
            if action == "add":
                await ensure_record(session, target_tid)
                await approve(session, redis, target_tid, approved_by=admin_tid, code=None)
                notify = _NOTIFY_APPROVED
            else:
                await deny(session, redis, target_tid, denied_by=admin_tid, code=None)
                notify = _NOTIFY_REVOKED

        verb = "added to" if action == "add" else "removed from"
        await message.answer(f"TID {target_tid} {verb} allowlist.")
        with contextlib.suppress(Exception):
            await bot.send_message(target_tid, notify)
        return

    await message.answer("Usage: /admin allowlist list | add <TID> | remove <TID>")


# ── /admin code … ─────────────────────────────────────────────────────────────


async def _handle_code(
    message: Message,
    session_factory,
    args: list[str],
    admin_tid: int,
) -> None:
    """Mint, list, or revoke closed-test access codes.

    * ``create [--max_uses N] [--days N]`` — mint a new code. ``--days``
      is the code's validity window (not the trial length); default is
      no expiry. ``--max_uses`` defaults to 1.
    * ``list`` — show the 20 most recently minted active codes (by id +
      usage counter; plaintext is never recoverable from storage).
    * ``revoke <id_prefix>`` — mark every active code whose UUID begins
      with ``id_prefix`` as ``revoked`` so it can't be redeemed.
    """
    import html as _html

    from kycai.access.codes import list_active_codes, mint_code, revoke_code_by_prefix

    if not args:
        await message.answer(
            "Usage:\n"
            "  /admin code create [--max_uses N] [--days N]\n"
            "  /admin code list\n"
            "  /admin code revoke <id_prefix>"
        )
        return

    action = args[0].lower()

    if action == "create":
        max_uses = 1
        valid_for_days: int | None = None
        i = 1
        while i < len(args):
            flag = args[i]
            if flag in ("--max_uses", "--max-uses") and i + 1 < len(args):
                try:
                    max_uses = max(1, int(args[i + 1]))
                except ValueError:
                    await message.answer("--max_uses expects an integer ≥ 1.")
                    return
                i += 2
                continue
            if flag in ("--days", "--valid-for-days") and i + 1 < len(args):
                try:
                    valid_for_days = max(1, int(args[i + 1]))
                except ValueError:
                    await message.answer("--days expects an integer ≥ 1.")
                    return
                i += 2
                continue
            await message.answer(f"Unknown flag: {flag!r}")
            return

        async with session_factory() as session:
            result = await mint_code(
                session,
                admin_tid=admin_tid,
                max_uses=max_uses,
                valid_for_days=valid_for_days,
            )
            await session.commit()

        expiry_line = (
            f"\nExpires: <code>{_html.escape(result.expires_at.isoformat())}</code>"
            if result.expires_at
            else "\nExpires: never"
        )
        # Plaintext is shown ONCE — the message is intentionally terse
        # so an operator can screenshot + delete.
        await message.answer(
            "✅ <b>Access code minted</b>\n\n"
            f"<code>{_html.escape(result.plaintext)}</code>\n\n"
            f"ID: <code>{_html.escape(str(result.code_id))}</code>\n"
            f"Max uses: {result.max_uses}"
            f"{expiry_line}\n\n"
            "⚠️ Сохрани код сейчас — из БД он не восстановится."
        )
        return

    if action == "list":
        async with session_factory() as session:
            codes = await list_active_codes(session, limit=20)
        if not codes:
            await message.answer("No active access codes.")
            return
        lines = [f"🎫 Active codes ({len(codes)}):"]
        for c in codes:
            exp = c.expires_at.strftime("%Y-%m-%d") if c.expires_at else "never"
            lines.append(
                f"• <code>{_html.escape(str(c.id)[:8])}…</code> — "
                f"{c.current_uses}/{c.max_uses} uses, expires: {exp}"
            )
        await message.answer("\n".join(lines))
        return

    if action == "revoke":
        if len(args) < 2 or not args[1].strip():
            await message.answer("Usage: /admin code revoke <id_prefix>")
            return
        prefix = args[1].strip()
        async with session_factory() as session:
            revoked = await revoke_code_by_prefix(session, prefix)
            await session.commit()
        await message.answer(
            f"✅ Revoked {revoked} code(s) matching <code>{_html.escape(prefix)}</code>"
            if revoked
            else f"No active code matches prefix <code>{_html.escape(prefix)}</code>"
        )
        return

    await message.answer(
        f"Unknown code action: {action!r}. Use 'create', 'list', or 'revoke'."
    )


# ----------------------------- Phase I8 — /admin clouds --------------------


async def _handle_clouds(
    message: Message, session_factory, args: list[str], admin_tid: int
) -> None:
    """Cloud-integrations admin surface.

    Subcommands:
      stats — per-provider connection / sub counts + error rate
      revoke <TID> <provider> — admin-side disconnect for a user
    """
    import sqlalchemy as sa

    if not args:
        await message.answer(
            "Usage:\n"
            "  /admin clouds stats\n"
            "  /admin clouds revoke <TID> <provider>"
        )
        return

    sub = args[0].lower()

    if sub == "stats":
        async with session_factory() as session:
            rows = await session.execute(
                sa.text(
                    """
                    SELECT provider, status, COUNT(*) AS n
                    FROM cloud_connections
                    GROUP BY provider, status
                    ORDER BY provider, status
                    """
                )
            )
            conn_rows = list(rows.mappings().all())

            sub_rows = await session.execute(
                sa.text(
                    """
                    SELECT
                        c.provider AS provider,
                        s.status AS status,
                        COUNT(*) AS n
                    FROM cloud_ingest_subscriptions s
                    JOIN cloud_connections c ON c.id = s.connection_id
                    GROUP BY c.provider, s.status
                    ORDER BY c.provider, s.status
                    """
                )
            )
            sub_data = list(sub_rows.mappings().all())

        if not conn_rows:
            await message.answer("No cloud connections in DB.")
            return

        lines = ["<b>Cloud connections:</b>"]
        for r in conn_rows:
            lines.append(
                f"• {r['provider']} · {r['status']} = {r['n']}"
            )
        if sub_data:
            lines.append("\n<b>Ingest subscriptions:</b>")
            for r in sub_data:
                lines.append(
                    f"• {r['provider']} · {r['status']} = {r['n']}"
                )
        await message.answer("\n".join(lines), parse_mode="HTML")
        return

    if sub == "revoke" and len(args) >= 3:
        try:
            target_tid = int(args[1])
        except ValueError:
            await message.answer("TID must be an integer.")
            return
        provider = args[2].lower()

        from kycai.integrations.provider_configs import public_provider_names
        if provider not in public_provider_names():
            await message.answer(
                f"Unknown provider {provider!r}. "
                f"Use one of: {', '.join(public_provider_names())}"
            )
            return

        async with session_factory() as session:
            result = await session.execute(
                sa.text(
                    """
                    UPDATE cloud_connections
                    SET status = 'revoked',
                        last_error = :reason,
                        updated_at = NOW()
                    WHERE user_tid = :tid AND provider = :prov
                          AND status = 'active'
                    """
                ),
                {
                    "tid": target_tid,
                    "prov": provider,
                    "reason": f"admin-revoked by tid={admin_tid}",
                },
            )
            await session.commit()
        await message.answer(
            f"✅ Revoked {result.rowcount} {provider} connection(s) "
            f"for tid {target_tid}."
        )
        return

    await message.answer(
        f"Unknown clouds action: {sub!r}.  Use 'stats' or 'revoke'."
    )
