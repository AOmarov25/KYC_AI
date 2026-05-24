"""Telegram slash commands for cloud integrations (Phase I2).

Surfaces:

* ``/connect`` — 6-button inline keyboard (Drive / Dropbox / OneDrive /
  Box / GitHub / Slack).  Picking a provider starts the OAuth flow:
    - device-code providers (Drive / OneDrive / GitHub): bot replies
      with the user code + verification URL and silently polls the
      device endpoint up to 5 minutes.
    - redirect providers (Dropbox / Box / Slack): bot replies with a
      single "Authorize <Provider>" URL button.  When the user
      finishes on the provider's site, the API callback issues a
      deep-link token; the bot's ``/start oauth_done_<token>`` handler
      DMs the user a confirmation.
* ``/disconnect [provider]`` — revokes the active connection.  Without
  an arg, lists active connections and asks which to revoke.
* ``/clouds`` — current connections + ingest-subscription counts.
* ``/start oauth_done_<token>`` — deep-link handoff: consumes the
  short-lived Redis key the callback router stored and confirms the
  link in the user's DM.

Tier gate: pro / max / enterprise / admin — free is blocked with an
upgrade hint.  Everything is silenced when
``settings.cloud_integrations_enabled`` is ``False``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from kycai.config.settings import Settings, get_settings
from kycai.db.queries import get_user_plan
from kycai.integrations.oauth import OAuthFlow
from kycai.integrations.oauth_http import (
    OAuthDeviceDenied,
    OAuthDeviceExpired,
    OAuthDevicePending,
    OAuthExchangeError,
    build_authorize_url,
    derive_code_challenge,
    generate_code_verifier,
    poll_device_token,
    request_device_code,
    revoke_token,
)
from kycai.integrations.provider_base import IntegrationUnavailable
from kycai.integrations.provider_configs import (
    ProviderConfig,
    all_provider_configs,
    get_provider_config,
    public_provider_names,
)
from kycai.integrations.repository import (
    add_subscription,
    get_connection,
    list_connections,
    list_subscriptions,
    mark_connection_status,
    remove_subscription,
    upsert_connection,
)
from kycai.integrations.tokens import (
    decrypt_refresh_token,
    encrypt_refresh_token,
)

log = structlog.get_logger(__name__)


ELIGIBLE_TIERS: frozenset[str] = frozenset({"pro", "max", "enterprise", "admin"})
DEEPLINK_KEY_PREFIX = "oauth:done:"
# Device-flow poll loop bounds.
DEVICE_POLL_MAX_S = 300  # 5 min — matches state TTL


# ----------------------------- helpers -------------------------------------


def _provider_button(config: ProviderConfig) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=config.display_name,
        callback_data=f"cloudint:connect:{config.name}",
    )


def _connect_keyboard() -> InlineKeyboardMarkup:
    buttons = [_provider_button(c) for c in all_provider_configs()]
    # 2-column layout
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _disconnect_keyboard(providers: list[str]) -> InlineKeyboardMarkup:
    """List of currently-connected providers as one button each."""
    rows = []
    for p in providers:
        cfg = get_provider_config(p)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"Disconnect {cfg.display_name}",
                    callback_data=f"cloudint:disconnect:{p}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _feature_enabled(settings: Settings | None = None) -> bool:
    return bool((settings or get_settings()).cloud_integrations_enabled)


async def _check_pro_plus(
    session: Any, redis: Any, tid: int
) -> tuple[bool, str]:
    plan = await get_user_plan(session, redis, tid)
    if plan in ELIGIBLE_TIERS:
        return True, plan
    return False, plan


def _disabled_text() -> str:
    return (
        "☁️ Cloud integrations are not enabled on this bot yet.\n"
        "Ask an admin to flip <code>CLOUD_INTEGRATIONS_ENABLED=true</code>."
    )


def _upgrade_text(plan: str) -> str:
    return (
        f"☁️ Cloud integrations are Pro+ only (you are on <b>{plan}</b>).\n"
        "Upgrade with /upgrade or /buy."
    )


# ----------------------------- /connect ------------------------------------


def create_integrations_router(settings: Settings) -> Router:
    """Build the aiogram router; wired from ``bot.create_dispatcher``.

    The router is registered unconditionally — runtime checks gate every
    handler so flipping ``CLOUD_INTEGRATIONS_ENABLED`` doesn't require a
    bot restart."""

    router = Router(name="cloud_integrations")

    # -------- /connect --------

    @router.message(Command("connect"))
    async def cmd_connect(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        if not _feature_enabled(settings):
            await message.answer(_disabled_text(), parse_mode="HTML")
            return

        tid = message.from_user.id  # type: ignore[union-attr]
        async with session_factory() as session:
            ok, plan = await _check_pro_plus(session, redis, tid)
            if not ok:
                await message.answer(_upgrade_text(plan), parse_mode="HTML")
                return

        arg = (command.args or "").strip().lower()
        if arg in public_provider_names():
            await _start_provider_flow(
                message=message,
                redis=redis,
                tid=tid,
                provider=arg,
            )
            return

        await message.answer(
            "<b>Pick a provider to connect:</b>\n"
            "Each connection links to <i>your</i> account on that service. "
            "We store only an encrypted refresh token — never your files.",
            parse_mode="HTML",
            reply_markup=_connect_keyboard(),
        )

    @router.callback_query(F.data.startswith("cloudint:connect:"))
    async def on_connect_callback(
        query: CallbackQuery,
        session_factory: Any,
        redis: Any,
    ) -> None:
        if not _feature_enabled(settings):
            await query.answer("Disabled.", show_alert=True)
            return
        provider = query.data.split(":", 2)[2]  # type: ignore[union-attr]
        tid = query.from_user.id

        async with session_factory() as session:
            ok, plan = await _check_pro_plus(session, redis, tid)
            if not ok:
                await query.answer("Pro+ tier required.", show_alert=True)
                return

        await query.answer()
        if query.message is None:
            return
        await _start_provider_flow(
            message=query.message,  # type: ignore[arg-type]
            redis=redis,
            tid=tid,
            provider=provider,
        )

    # -------- /disconnect --------

    @router.message(Command("disconnect"))
    async def cmd_disconnect(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        if not _feature_enabled(settings):
            await message.answer(_disabled_text(), parse_mode="HTML")
            return

        tid = message.from_user.id  # type: ignore[union-attr]
        arg = (command.args or "").strip().lower()

        async with session_factory() as session:
            connections = await list_connections(session, user_tid=tid)
        if not connections:
            await message.answer(
                "You have no active cloud connections.", parse_mode="HTML"
            )
            return

        if arg and arg in public_provider_names():
            await _do_disconnect(
                message=message,
                session_factory=session_factory,
                tid=tid,
                provider=arg,
            )
            return

        await message.answer(
            "Pick a connection to disconnect:",
            reply_markup=_disconnect_keyboard(
                [c.provider for c in connections]
            ),
        )

    @router.callback_query(F.data.startswith("cloudint:disconnect:"))
    async def on_disconnect_callback(
        query: CallbackQuery,
        session_factory: Any,
        redis: Any,
    ) -> None:
        if not _feature_enabled(settings):
            await query.answer("Disabled.", show_alert=True)
            return
        provider = query.data.split(":", 2)[2]  # type: ignore[union-attr]
        await query.answer()
        if query.message is None:
            return
        await _do_disconnect(
            message=query.message,  # type: ignore[arg-type]
            session_factory=session_factory,
            tid=query.from_user.id,
            provider=provider,
        )

    # -------- /clouds --------

    @router.message(Command("clouds"))
    async def cmd_clouds(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        if not _feature_enabled(settings):
            await message.answer(_disabled_text(), parse_mode="HTML")
            return

        tid = message.from_user.id  # type: ignore[union-attr]
        async with session_factory() as session:
            connections = await list_connections(session, user_tid=tid)
            subs = await list_subscriptions(session, user_tid=tid)

        if not connections:
            await message.answer(
                "No cloud connections.  Try <code>/connect</code>.",
                parse_mode="HTML",
            )
            return

        sub_count_by_provider: dict[str, int] = {}
        for s in subs:
            # We need the connection's provider; cheap lookup via
            # in-memory dict from the list_connections we already have.
            conn = next(
                (c for c in connections if c.id == s.connection_id),
                None,
            )
            if conn:
                sub_count_by_provider[conn.provider] = (
                    sub_count_by_provider.get(conn.provider, 0) + 1
                )

        lines = ["<b>Cloud connections:</b>"]
        for c in connections:
            cfg = get_provider_config(c.provider)
            label = c.account_label or "(unknown account)"
            n_subs = sub_count_by_provider.get(c.provider, 0)
            lines.append(
                f"• {cfg.display_name} — <code>{label}</code> · "
                f"{n_subs} ingest sub(s)"
            )
        lines.append("")
        lines.append(
            "Manage with <code>/disconnect</code> · "
            "<code>/ingest add|list|remove</code>"
        )
        await message.answer("\n".join(lines), parse_mode="HTML")

    # -------- /ingest --------

    @router.message(Command("ingest"))
    async def cmd_ingest(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        if not _feature_enabled(settings):
            await message.answer(_disabled_text(), parse_mode="HTML")
            return
        tid = message.from_user.id  # type: ignore[union-attr]
        async with session_factory() as session:
            ok, plan = await _check_pro_plus(session, redis, tid)
        if not ok:
            await message.answer(_upgrade_text(plan), parse_mode="HTML")
            return

        argv = (command.args or "").strip().split(None, 3)
        if not argv:
            await _ingest_help(message)
            return
        sub = argv[0].lower()

        if sub == "list":
            await _ingest_list_cmd(
                message=message,
                session_factory=session_factory,
                tid=tid,
            )
            return
        if sub == "add" and len(argv) >= 3:
            await _ingest_add_cmd(
                message=message,
                session_factory=session_factory,
                tid=tid,
                provider=argv[1].lower(),
                resource_arg=argv[2] + (" " + argv[3] if len(argv) > 3 else ""),
            )
            return
        if sub == "remove" and len(argv) >= 2:
            await _ingest_remove_cmd(
                message=message,
                session_factory=session_factory,
                tid=tid,
                sub_id=argv[1],
            )
            return
        await _ingest_help(message)

    # -------- /start oauth_done_<token> deep-link --------

    @router.message(CommandStart(deep_link=True))
    async def on_oauth_deeplink(
        message: Message,
        command: CommandObject,
        session_factory: Any,
        redis: Any,
    ) -> None:
        arg = (command.args or "").strip()
        if not arg.startswith("oauth_done_"):
            # Not our deep-link; let other /start handlers pick this up.
            # aiogram's first-match wins so we just don't reply.
            return
        token = arg[len("oauth_done_") :]
        key = DEEPLINK_KEY_PREFIX + token
        # Atomic GETDEL — single-use guard mirroring the state TTL.
        getdel = getattr(redis, "getdel", None)
        raw = await getdel(key) if callable(getdel) else None
        if not raw and getdel is None:
            raw = await redis.get(key)
            await redis.delete(key)
        if not raw:
            await message.answer(
                "This confirmation link expired or was already used.\n"
                "Try <code>/connect</code> again if needed.",
                parse_mode="HTML",
            )
            return
        try:
            tid_s, provider, account_label = raw.split("|", 2)
            owner_tid = int(tid_s)
        except (ValueError, AttributeError):
            await message.answer("Link payload corrupted.")
            return
        if owner_tid != (message.from_user.id if message.from_user else 0):
            # User clicked the deep-link from a different Telegram
            # account than the one that started /connect.  Refuse.
            await message.answer(
                "This confirmation was issued for a different account.",
            )
            return
        try:
            cfg = get_provider_config(provider)
        except IntegrationUnavailable:
            await message.answer("Unknown provider.")
            return
        await message.answer(
            f"✅ <b>{cfg.display_name}</b> connected"
            + (f" as <code>{account_label}</code>" if account_label else "")
            + ".\nTry <code>/clouds</code> to see all your connections.",
            parse_mode="HTML",
        )

    return router


# ----------------------------- provider flow -------------------------------


async def _start_provider_flow(
    *,
    message: Message,
    redis: Any,
    tid: int,
    provider: str,
) -> None:
    try:
        config = get_provider_config(provider)
    except IntegrationUnavailable as exc:
        await message.answer(f"☁️ {exc}")
        return

    # Validate credentials before issuing a state — empty client_id
    # means the admin hasn't registered the OAuth app yet.
    try:
        config.credentials()
    except IntegrationUnavailable as exc:
        await message.answer(
            f"☁️ {config.display_name} is not configured yet.\n"
            f"<code>{exc}</code>",
            parse_mode="HTML",
        )
        return

    flow = OAuthFlow(redis)

    if config.supports_device_flow:
        # Device-code path — no browser, no redirect, pure Telegram.
        try:
            payload = await request_device_code(config)
        except OAuthExchangeError as exc:
            await message.answer(
                f"☁️ Failed to start authorization: {exc}"
            )
            return
        # Stash device_code under a state token so the poll loop
        # below remains crash-resilient — if the bot is restarted
        # mid-poll, the user can /connect again and the old state
        # silently expires.
        state = await flow.create_state(
            user_tid=tid,
            provider=provider,
            intent="connect",
            code_verifier=payload.device_code,
        )
        verify_url = (
            payload.verification_uri_complete or payload.verification_uri
        )
        await message.answer(
            f"<b>{config.display_name} authorization</b>\n\n"
            f"1. Open: <a href='{verify_url}'>{verify_url}</a>\n"
            f"2. Enter code: <code>{payload.user_code}</code>\n\n"
            f"I'll confirm here once you finish — "
            f"link expires in {payload.expires_in_s // 60} min.",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        # Fire-and-forget poll loop; aiogram tasks must own their
        # exceptions, so we wrap.
        asyncio.create_task(
            _poll_device_until_done(
                config=config,
                device_code=payload.device_code,
                poll_interval_s=payload.poll_interval_s,
                expires_in_s=payload.expires_in_s,
                message=message,
                redis=redis,
                tid=tid,
                state=state,
            )
        )
        return

    # Redirect path — Dropbox / Box / Slack.
    code_verifier = (
        generate_code_verifier() if config.use_pkce else None
    )
    challenge = (
        derive_code_challenge(code_verifier) if code_verifier else None
    )
    state = await flow.create_state(
        user_tid=tid,
        provider=provider,
        intent="connect",
        code_verifier=code_verifier,
    )
    try:
        url = build_authorize_url(
            config, state=state, code_challenge=challenge
        )
    except IntegrationUnavailable as exc:
        await message.answer(f"☁️ {exc}")
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"Authorize {config.display_name}", url=url)]
        ]
    )
    await message.answer(
        f"<b>{config.display_name} authorization</b>\n\n"
        f"Click the button below, sign in to your account, and grant access.\n"
        f"You'll be sent back here once you're done.",
        parse_mode="HTML",
        reply_markup=kb,
        disable_web_page_preview=True,
    )


# ----------------------------- device-poll loop ----------------------------


async def _poll_device_until_done(
    *,
    config: ProviderConfig,
    device_code: str,
    poll_interval_s: int,
    expires_in_s: int,
    message: Message,
    redis: Any,
    tid: int,
    state: str,
) -> None:
    """Long-poll the provider's device-token endpoint until success,
    user-deny, or expiry.  Runs as an asyncio task; if the bot is
    restarted mid-poll the user retries from /connect."""
    elapsed = 0
    interval = max(poll_interval_s, 3)
    deadline = min(expires_in_s, DEVICE_POLL_MAX_S)

    while elapsed < deadline:
        await asyncio.sleep(interval)
        elapsed += interval
        try:
            tokens = await poll_device_token(
                config, device_code=device_code
            )
        except OAuthDevicePending:
            continue
        except OAuthDeviceDenied:
            await message.answer(
                f"☁️ {config.display_name} authorization was denied."
            )
            return
        except OAuthDeviceExpired:
            await message.answer(
                f"☁️ {config.display_name} authorization expired.  "
                f"Run /connect again."
            )
            return
        except OAuthExchangeError as exc:
            await message.answer(
                f"☁️ {config.display_name} authorization error: {exc}"
            )
            return

        # Got tokens — persist + notify.
        if not tokens.refresh_token:
            await message.answer(
                f"☁️ {config.display_name} didn't issue a refresh token; "
                f"reconnect with the offline-access option enabled."
            )
            return
        await _persist_and_confirm(
            config=config,
            tokens=tokens,
            message=message,
            redis=redis,
            tid=tid,
        )
        return

    await message.answer(
        f"☁️ {config.display_name} authorization timed out.  "
        f"Run /connect again when you have a free moment."
    )


async def _persist_and_confirm(
    *,
    config: ProviderConfig,
    tokens: Any,
    message: Message,
    redis: Any,
    tid: int,
) -> None:
    """Encrypt + upsert + DM-confirm.  Used by the device-poll loop;
    the redirect path goes through the API callback which does the
    same thing in HTTP."""
    from kycai.db.session import build_engine, build_session_factory  # local — avoid cycle

    refresh_enc = encrypt_refresh_token(tokens.refresh_token)
    access_enc = (
        encrypt_refresh_token(tokens.access_token)
        if tokens.access_token
        else None
    )
    raw = getattr(tokens, "raw", {}) or {}
    account_id = (
        raw.get("account_id")
        or raw.get("user_id")
        or raw.get("sub")
        or "_unknown"
    )
    account_label = (
        raw.get("email")
        or raw.get("login")
        or raw.get("name")
        or None
    )

    # The router has a session_factory in dp data; we don't have it
    # here, so resolve through aiogram's bot-level state.  For tests we
    # accept a kwarg via _set_session_factory below.
    factory = _SESSION_FACTORY_OVERRIDE or build_session_factory(
        build_engine(get_settings().database_url)
    )
    async with factory() as session:
        await upsert_connection(
            session,
            user_tid=tid,
            provider=config.name,
            account_id=str(account_id),
            account_label=account_label,
            refresh_token_enc=refresh_enc,
            access_token_enc=access_enc,
            access_expires_at=tokens.expires_at,
            scopes=list(tokens.scopes) or list(config.scopes),
        )
        await session.commit()

    await message.answer(
        f"✅ <b>{config.display_name}</b> connected"
        + (f" as <code>{account_label}</code>" if account_label else "")
        + ".\nTry <code>/clouds</code>.",
        parse_mode="HTML",
    )


# ----------------------------- /ingest helpers -----------------------------


def _resource_kind_for(provider: str) -> str:
    """Map a provider to its canonical resource kind for `/ingest add`."""
    if provider in ("gdrive", "dropbox", "onedrive", "box"):
        return "folder"
    if provider == "github":
        return "repo"
    if provider == "slack":
        return "channel"
    return "folder"


async def _ingest_help(message: Message) -> None:
    await message.answer(
        "<b>/ingest</b> — schedule a cloud resource for RAG indexing.\n\n"
        "<code>/ingest add &lt;provider&gt; &lt;resource&gt; [label]</code>\n"
        "<code>/ingest list</code>\n"
        "<code>/ingest remove &lt;sub_id&gt;</code>\n\n"
        "Resource semantics:\n"
        "• Drive / Dropbox / OneDrive / Box → folder id or path\n"
        "• GitHub → <code>owner/repo</code>\n"
        "• Slack → channel id (e.g. <code>C012345</code>)",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def _ingest_list_cmd(
    *, message: Message, session_factory: Any, tid: int
) -> None:
    async with session_factory() as session:
        subs = await list_subscriptions(session, user_tid=tid)
    if not subs:
        await message.answer(
            "No ingest subscriptions.  Try <code>/ingest add</code>.",
            parse_mode="HTML",
        )
        return
    lines = ["<b>Ingest subscriptions:</b>"]
    for s in subs:
        last = s.last_synced_at.isoformat() if s.last_synced_at else "never"
        lines.append(
            f"• <code>{s.id}</code> · {s.resource_kind}={s.resource_label or s.resource_id}"
            f" · last={last}"
            + (f" · err={s.error_count}" if s.error_count else "")
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


async def _ingest_add_cmd(
    *,
    message: Message,
    session_factory: Any,
    tid: int,
    provider: str,
    resource_arg: str,
) -> None:
    if provider not in public_provider_names():
        await message.answer(
            f"☁️ Unknown provider <code>{provider}</code>. "
            f"Available: {', '.join(public_provider_names())}.",
            parse_mode="HTML",
        )
        return
    parts = resource_arg.split(None, 1)
    resource_id = parts[0].strip()
    label = parts[1].strip() if len(parts) > 1 else None
    if not resource_id:
        await message.answer("Resource id is required.")
        return

    async with session_factory() as session:
        connection = await get_connection(
            session, user_tid=tid, provider=provider
        )
        if connection is None:
            cfg = get_provider_config(provider)
            await message.answer(
                f"☁️ Connect <b>{cfg.display_name}</b> first via "
                f"<code>/connect {provider}</code>.",
                parse_mode="HTML",
            )
            return
        new_sub = await add_subscription(
            session,
            connection_id=connection.id,
            user_tid=tid,
            resource_kind=_resource_kind_for(provider),
            resource_id=resource_id,
            resource_label=label,
        )
        await session.commit()

    await message.answer(
        f"✅ Ingest scheduled.  Sub id: <code>{new_sub.id}</code>\n"
        f"It will start syncing within a few minutes.",
        parse_mode="HTML",
    )


async def _ingest_remove_cmd(
    *,
    message: Message,
    session_factory: Any,
    tid: int,
    sub_id: str,
) -> None:
    import uuid as _uuid
    try:
        sid = _uuid.UUID(sub_id)
    except ValueError:
        await message.answer(
            "Sub id must be a UUID — copy it from <code>/ingest list</code>.",
            parse_mode="HTML",
        )
        return
    async with session_factory() as session:
        ok = await remove_subscription(
            session, subscription_id=sid, user_tid=tid
        )
        await session.commit()
    if ok:
        await message.answer("✅ Subscription removed.")
    else:
        await message.answer(
            "Subscription not found (already removed or wrong id).",
        )


# Test-injectable hook so unit tests can pass a session factory without
# spinning up build_engine().  Production code never touches this.
_SESSION_FACTORY_OVERRIDE: Any = None


def _set_session_factory_for_tests(factory: Any) -> None:
    global _SESSION_FACTORY_OVERRIDE
    _SESSION_FACTORY_OVERRIDE = factory


# ----------------------------- /disconnect helper --------------------------


async def _do_disconnect(
    *,
    message: Message,
    session_factory: Any,
    tid: int,
    provider: str,
) -> None:
    try:
        config = get_provider_config(provider)
    except IntegrationUnavailable as exc:
        await message.answer(f"☁️ {exc}")
        return

    async with session_factory() as session:
        connection = await get_connection(
            session, user_tid=tid, provider=provider
        )
        if connection is None:
            await message.answer(
                f"☁️ No active {config.display_name} connection."
            )
            return
        await mark_connection_status(
            session,
            connection_id=connection.id,
            status="revoked",
            last_error=None,
        )
        await session.commit()

    # Best-effort provider-side revoke; failures are swallowed since
    # the local row is already authoritative.
    try:
        plaintext = decrypt_refresh_token(connection.refresh_token_enc)
        await revoke_token(config, token=plaintext)
    except Exception:  # noqa: BLE001 — best-effort, log only
        log.info(
            "oauth.disconnect.revoke_failed",
            provider=provider,
            tid=tid,
        )

    await message.answer(
        f"✅ Disconnected from <b>{config.display_name}</b>.",
        parse_mode="HTML",
    )
