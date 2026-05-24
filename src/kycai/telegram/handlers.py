"""Public text handler — route → optional RAG → reply (stream or batch).

Access and request rate limits are enforced by dispatcher middlewares.
Onboarding (onboarding.py) owns /start, /skip, /cancel, /profile.
Session commands (session_commands.py) own /status, /usage.
"""

from __future__ import annotations

import re
from contextlib import suppress
from typing import Any


def _html_escape_simple(s: str) -> str:
    return (
        (s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )

import structlog
from aiogram import Router
from aiogram.types import Message

from pathlib import Path

from kycai.agents.agent_loop import handle_tooled_conversation
from kycai.agents.router_heuristic import assess_search_need
from kycai.chat.history import append_message, load_history, trim_history
from kycai.config.plans import get_plan as get_plan_config
from kycai.config.settings import Settings
from kycai.db.queries import get_user_plan
from kycai.llm.lite_client import BudgetExceededError
from kycai.llm.tenancy import get_user_key
from kycai.profile.context import build_profile_context
from kycai.profile.service import get_or_create_user, get_profile
from kycai.rate_limit.limiter import RateLimitError, check_token_limit
from kycai.telegram.conflict_commands import render_pending_conflicts
from kycai.vault.agent_context import VaultAgentContext
from kycai.vault.context_injection import build_rag_context

log = structlog.get_logger(__name__)

_CHARS_PER_TOKEN: int = 4


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // _CHARS_PER_TOKEN)


def _format_rag_context(hits: list[dict[str, Any]]) -> str:
    if not hits:
        return ""
    lines = ["[RAG context]"]
    for idx, hit in enumerate(hits, start=1):
        content = (hit.get("content") or "").strip()
        source = (hit.get("source") or "").strip()
        if source:
            lines.append(f"{idx}. ({source}) {content}")
        else:
            lines.append(f"{idx}. {content}")
    return "\n".join(lines)


def create_main_router() -> Router:
    """Return the main text handler router (fallback, must be last)."""
    router = Router(name="main")

    @router.message()
    async def text_handler(
        message: Message,
        session_factory: Any,
        redis: Any,
        settings: Settings,
        rag_store: Any,
        plan: str | None = None,
    ) -> None:
        tid: int = message.from_user.id  # type: ignore[union-attr]
        text: str = message.text or ""

        if not text.strip():
            return

        # Layer 1 of the infrastructure-disclosure defence (see
        # kycai.agents.infra_filter). When the user asks plainly
        # for IPs / hostnames / models / hardware / topology / etc.
        # of THIS deployment, short-circuit with a refusal BEFORE the
        # LLM is even invoked. Cheaper, deterministic, and removes
        # the abliterated-model "I'll just answer everything" failure
        # mode that the operator caught on 2026-04-27.
        from kycai.agents.infra_filter import (
            REFUSAL_TEMPLATE as _INFRA_REFUSAL,
            is_infra_disclosure_request,
        )

        if is_infra_disclosure_request(text):
            log.info("infra_disclosure_blocked_at_input", tid=tid, prompt=text[:120])
            await message.answer(_INFRA_REFUSAL)
            return

        # Coder-cache shortcut: a follow-up like "пришли файлом" / "сохрани в
        # api.py" / "as a file" repackages the previous /code answer as a
        # Telegram document, without dispatching to the chat LLM. Falls
        # through silently when nothing is cached.
        from kycai.telegram.coder_reply import (
            is_pure_file_request,
            redeliver_from_cache,
        )

        if is_pure_file_request(text):
            done = await redeliver_from_cache(
                message=message,
                redis=redis,
                tid=tid,
                user_prompt=text,
                chunk_limit=4_000,
            )
            if done:
                return

        # Generic repackage shortcut: "отправь предыдущий ответ как docx"
        # / "send as pdf" — pull the last assistant turn from chat
        # history and ship it through ``build_file`` directly. Skips
        # the LLM entirely when the prompt is a pure repackage request.
        #
        # If the user used Telegram's *Reply* feature on a specific
        # earlier bot message, prefer that message's text as the
        # repackage source — without this, the handler always grabs
        # ``history[-1]`` and ignores which message the user pointed at.
        from kycai.telegram.file_repackage import (
            detect_repackage_intent,
            repackage_last_reply,
        )

        repkg_fmt, repkg_name = detect_repackage_intent(text)
        if repkg_fmt is not None:
            replied_to = message.reply_to_message
            replied_text: str | None = None
            if replied_to is not None:
                # 1. Cached body keyed on telegram message_id — set by
                # answer_document call sites (coder_reply, repackage)
                # exactly so reply-to-document resolves the right source.
                from kycai.telegram.reply_cache import (
                    get_assistant_message,
                )

                cached = await get_assistant_message(
                    redis, tid, replied_to.message_id
                )
                if cached:
                    replied_text = cached
                # 2. Document the bot OR user sent — fetch from Telegram
                # and extract. Handles documents older than the cache
                # hooks (e.g. anything sent before commit 1edf047) and
                # any user-uploaded document the user is asking us to
                # repackage. Returns None on binary media / extractor
                # failure, in which case we fall through to text/caption.
                if replied_text is None and replied_to.document is not None:
                    from kycai.telegram.reply_context import (
                        fetch_replied_document_text,
                    )

                    extracted = await fetch_replied_document_text(message)
                    if extracted:
                        replied_text = extracted
                # 3. Plain text / caption fallback (text-message reply).
                if replied_text is None:
                    candidate = (
                        replied_to.text or replied_to.caption or ""
                    ).strip()
                    if candidate:
                        replied_text = candidate
            done = await repackage_last_reply(
                message=message,
                redis=redis,
                tid=tid,
                fmt=repkg_fmt,
                custom_name=repkg_name,
                source_text=replied_text,
            )
            if done:
                return
            # No cached reply yet → fall through and let the LLM
            # handle it as a normal turn.

        # Phase 27: nudge toward /onionKyc when the user explicitly asks
        # for darknet / Tor / .onion search. The main agent loop has no
        # Tor egress, so attempting it via web_fetch just times out;
        # /onionKyc is the dedicated tier-gated pipeline.
        from kycai.agents.intent_router import (
            classify_code_route,
            is_darknet_trigger,
        )

        if is_darknet_trigger(text):
            await message.answer(
                "🧅 Похоже, вам нужен поиск в Tor / darknet.\n\n"
                "Используйте отдельную команду:\n"
                "<code>/onionKyc &lt;запрос&gt;</code> — поиск\n"
                "<code>/onionKyc_dive &lt;url&gt;</code> — глубокий fetch\n\n"
                "<i>Доступно на тарифах Max Enterprise и admin. "
                "Обычный /ask не имеет Tor-egress.</i>",
                parse_mode="HTML",
            )
            return

        # Auto-route: explicit code-author / code-execute intents
        # bypass the reasoning loop. ``coder`` lands in the same
        # agentic /code pipeline (write → sandbox-exec → debug);
        # ``execute`` keeps the reasoning loop but jams a hard
        # extra_system telling the model to use ``micro_run`` and
        # nothing else.
        _route = classify_code_route(text)
        if _route == "coder":
            from kycai.telegram.ai_commands import run_coder_pipeline

            await run_coder_pipeline(message, text, session_factory, redis)
            return
        # ``execute`` falls through to the reasoning loop below; the
        # extra_system override is appended near the call site so it
        # composes with profile / RAG / skills context.

        if plan is None:
            async with session_factory() as session:
                plan = await get_user_plan(session, redis, tid)

        # Tenancy: per-user LiteLLM virtual key + Phase 5.3 agent loop.
        # Free and pro plans both route through agent_loop with role=reasoning
        # (plan-tier throughput caps are enforced by RateLimitMiddleware).
        profile_context = ""
        rag_context = ""
        user_id = None
        api_key = None
        try:
            async with session_factory() as session:
                user = await get_or_create_user(session, tid)
                user_id = user.id
                api_key = await get_user_key(user)
                profile = await get_profile(session, user.id)
            if profile is not None:
                profile_context = build_profile_context(profile)
        except Exception:
            pass

        if user_id is not None and get_plan_config(plan).get("rag", False):
            try:
                async with session_factory() as session:
                    hits = await rag_store.search(session, user_id, text, limit=settings.rag_top_k)
                rag_context = _format_rag_context(hits)
            except Exception:
                rag_context = ""

        # Phase 8B: hybrid vault RAG — user's personal notes. Complements
        # the Phase 7 rag_context (generic KB). Gated on tier.vault.rag,
        # so Free tier stays at Phase 7 behaviour.
        vault_context = ""
        if user_id is not None:
            try:
                async with session_factory() as session:
                    vault_context, _ = await build_rag_context(
                        session=session,
                        user_id=user_id,
                        query=text,
                        tier=plan,
                        top_k=5,
                    )
            except Exception as e:
                log.warning("vault_rag_failed", tid=tid, error=str(e))

        # Qwen chat template only allows one "system" message at position 0.
        # Profile + RAG context go via agent_loop's `extra_system` kwarg
        # (merged into the lead system), not as a second system turn.
        max_hist = get_plan_config(plan).get("max_history_messages", 20)
        history = await load_history(redis, tid)
        # Phase A' — skills hydrate before RAG/profile so the domain-
        # specific instructions precede the data they act on. The helper
        # no-ops when SKILLS_ENABLED is false or the caller isn't
        # gate-passed (admin-only by default).
        from kycai.skills.integration import hydrate_skills

        skills_block = hydrate_skills(
            message=text,
            plan=plan,
            context="default_chat",
            tid=tid,
            settings=settings,
        )
        ctx_parts = [
            x for x in [skills_block, profile_context, rag_context, vault_context] if x
        ]
        # 2026-04-26 — execute pre-pass. The abliterated reasoning
        # model has been observed running scripts BEFORE downloading
        # them, mixing relative + absolute paths, fabricating CSV
        # content, using `python3 -c` and heredoc despite explicit
        # bans — chewing 15 iterations without ever producing a
        # working /workspace. We do the file-copy step
        # deterministically here (cloud_read → micro_write for every
        # filename mentioned in the message) and hand the model a
        # one-step task: «files are at /workspace/X — run X».
        user_tag = f"tg:{tid}"
        _execute_copied: list[str] = []
        _execute_failed: list[str] = []
        if _route == "execute":
            # 2026-04-26 — filename regex. ``[\w.()-]+`` (NO space) so
            # «Запусти sleep_analysis.py с файлом Workout_Routine"
            # "(Sheet4).csv» splits into two filenames at the spaces
            # instead of capturing the whole phrase. Parens kept so
            # «Workout_Routine(Sheet4).csv» still matches.
            _file_re = re.compile(
                r"(?<![\w.-])([\w.()-]+\.(?:py|sh|js|ts|rb|pl|lua|R|"
                r"csv|json|yaml|yml|txt|md|sql|tsv))(?![\w])",
                re.IGNORECASE,
            )
            _seen: set[str] = set()
            _filenames = []
            for m in _file_re.finditer(text):
                fn = m.group(1).strip()
                if fn and fn not in _seen and len(_filenames) < 5:
                    _seen.add(fn)
                    _filenames.append(fn)
            if _filenames:
                # 2026-04-26 — copy raw BYTES, not extracted text.
                # ``cloud_read`` tool feeds bytes through
                # ``dispatch_extract`` which fails on CP1251 CSVs and
                # binaries. We open the Nextcloud client directly,
                # pull bytes, and call ``microsandbox.runtime.write_file``
                # which accepts bytes — works for ANY file regardless
                # of encoding or format.
                from kycai.cloud.nextcloud import (
                    CloudError,
                    CloudNotFound,
                )
                from kycai.agents.tool_executor import _cloud_open
                from kycai.microsandbox.runtime import (
                    MicroSandboxError,
                    write_file,
                )
                _cloud, _err = await _cloud_open(
                    user_id=user_tag,
                    session_factory=session_factory,
                    settings=settings,
                    redis=redis,
                )
                if _err is not None:
                    log.warning(
                        "execute_pre_pass.cloud_open_failed",
                        tid=tid, err=_err,
                    )
                    _execute_failed.extend(_filenames)
                else:
                    for fn in _filenames:
                        try:
                            blob = await _cloud.read(fn)
                        except CloudNotFound:
                            log.warning(
                                "execute_pre_pass.cloud_not_found",
                                tid=tid, file=fn,
                            )
                            _execute_failed.append(fn)
                            continue
                        except CloudError as exc:
                            log.warning(
                                "execute_pre_pass.cloud_read_failed",
                                tid=tid, file=fn, error=str(exc),
                            )
                            _execute_failed.append(fn)
                            continue
                        except Exception as exc:  # noqa: BLE001
                            log.warning(
                                "execute_pre_pass.cloud_unexpected",
                                tid=tid, file=fn, error=str(exc),
                            )
                            _execute_failed.append(fn)
                            continue
                        try:
                            await write_file(tid, fn, blob)
                            _execute_copied.append(fn)
                            log.info(
                                "execute_pre_pass.copied",
                                tid=tid, file=fn,
                                size_bytes=len(blob),
                            )
                        except MicroSandboxError as exc:
                            log.warning(
                                "execute_pre_pass.micro_write_failed",
                                tid=tid, file=fn,
                                error=str(exc),
                            )
                            _execute_failed.append(fn)
                        except Exception as exc:  # noqa: BLE001
                            log.warning(
                                "execute_pre_pass.micro_unexpected",
                                tid=tid, file=fn,
                                error=str(exc),
                            )
                            _execute_failed.append(fn)
                log.info(
                    "execute_pre_pass.done",
                    tid=tid,
                    copied=_execute_copied,
                    failed=_execute_failed,
                )
        if _route == "execute":
            if _execute_copied:
                _files_str = ", ".join(_execute_copied)
                _main = next(
                    (f for f in _execute_copied if f.endswith(
                        (".py", ".sh", ".js", ".ts")
                    )),
                    _execute_copied[0],
                )
                _exec_block = (
                    "──── EXECUTE READY ────\n"
                    f"Файлы из облака уже скопированы в /workspace: "
                    f"{_files_str}.\n\n"
                    "ОДИН шаг — вызови ``micro_run`` со ВСЕМИ "
                    "зависимостями в одной строке (pandas, "
                    "matplotlib, seaborn, scipy, numpy, sklearn — "
                    "уже установлены в base image; угадай "
                    "недостающее по ``import`` из главного "
                    "скрипта). Команда:\n\n"
                    "  ``cd /workspace && python3 "
                    f"/workspace/{_main}``\n\n"
                    "(или с pip-предустановкой если нужно: "
                    "``pip install -q <missing> && cd /workspace "
                    f"&& python3 /workspace/{_main}``)\n\n"
                    "Затем ОДИН ``micro_run`` для recursive listing "
                    "(``micro_ls`` НЕ заходит в подпапки и покажет "
                    "только верхний уровень):\n\n"
                    "  ``find /workspace -type f -printf '%p\\t%s\\n' "
                    "| sort``\n\n"
                    "Этот вывод даёт полный список ВСЕХ файлов "
                    "рекурсивно с размерами в байтах. Используй его "
                    "для финального formatting.\n\n"
                    "Затем финальный ответ строго в этом формате "
                    "(ничего лишнего):\n\n"
                    "  ✅ Скрипт отработал.\n"
                    "  stdout: <1-3 числа из output, либо «—»>\n\n"
                    "  📁 /workspace\n"
                    "  📄 <имя файла> · <размер>\n"
                    "  📄 <имя файла> · <размер>\n"
                    "  …\n\n"
                    "  Могу перенести файлы в облако / запустить "
                    "ещё раз / показать stdout полностью — скажи, "
                    "что нужно.\n\n"
                    "Формат /workspace копируй точно как у "
                    "``/cloud ls``: одна строка ``📁 /workspace``, "
                    "затем по одной ``📄 <basename> · <human-size>``"
                    " на каждый файл (включая то, что в подпапках "
                    "вроде ``output/foo.png``). Размер — KB / MB c "
                    "одним знаком после запятой (``6.5 KB``, "
                    "``234 KB``, ``1.2 MB``). Это точно то что "
                    "вернул ``micro_ls`` — ничего не выдумывай.\n\n"
                    "ЗАПРЕЩЕНО: ``python3 -c``, heredoc "
                    "(``cat<<EOF``), повторно ``cloud_read`` (файлы "
                    "уже здесь), повторно ``micro_write`` (файлы "
                    "уже здесь), переписывать код, дублировать "
                    "код в ответе, описывать план перед запуском. "
                    "Никаких преамбул — сразу ``micro_run``.\n"
                    "──── END ────\n"
                )
                ctx_parts.insert(0, _exec_block)
            elif _execute_failed:
                ctx_parts.insert(
                    0,
                    (
                        "──── EXECUTE FAILED PRE-PASS ────\n"
                        f"Не удалось скачать файлы из облака: "
                        f"{', '.join(_execute_failed)}.\n"
                        "Скажи пользователю одной строкой: «Не "
                        f"нашёл «{_execute_failed[0]}» в облаке — "
                        "проверь имя файла или пришли его "
                        "вложением.» Не пытайся вызывать tools.\n"
                        "──── END ────"
                    ),
                )
            else:
                # No filename detected in message — fall back to
                # legacy verbose prompt.
                ctx_parts.insert(
                    0,
                    (
                        "──── EXECUTE-ONLY MODE ────\n"
                        "Пользователь попросил ЗАПУСТИТЬ код в его "
                        "персональной micro-песочнице (/workspace). "
                        "Если код в сообщении — ``micro_write"
                        "(path='<basename>.py', content=…)`` (path "
                        "ОТНОСИТЕЛЬНО /workspace, БЕЗ префикса) "
                        "→ ``micro_run cd /workspace && python3 "
                        "<basename>.py`` → ``micro_ls``. ЗАПРЕЩЕНО: "
                        "``python3 -c``, heredoc, дублировать код "
                        "в ответе, описывать план до запуска."
                    ),
                )
        extra_system = "\n\n".join(ctx_parts)

        # Phase 5.4 — strong_yes queries get tool_choice="required" on iter 1
        # so the LLM can't skip the search step. Cheap double-call (heuristic
        # is <1ms regex); agent_loop re-runs it internally for metrics.
        force = assess_search_need(text).signal == "strong_yes"
        # Auto-route ``execute`` ⇒ user explicitly asked to RUN a
        # script. Stage-5 canary may route this to Claude Sonnet,
        # which sometimes hallucinates "I don't have access to
        # micro_run" despite having the tool. Force tool_choice
        # required on iter 1 so the model has to invoke micro_ls
        # / cloud_read / micro_run instead of refusing in text.
        if _route == "execute":
            force = True

        vault_ctx: VaultAgentContext | None = None
        if user_id is not None:
            vault_ctx = VaultAgentContext(
                session_factory=session_factory,
                workspace_root=Path(settings.workspace_root),
                user_uuid=user_id,
                telegram_id=tid,
                plan=plan,
            )
        from kycai.telegram.streaming import StreamingEditor

        editor = StreamingEditor(message)
        await editor.start()

        # If the user used Telegram's *Reply* feature on an earlier
        # message, build a short preamble + (for documents) the
        # extracted body, and prepend to the user prompt. Without this
        # the LLM has zero signal that the user is replying to anything
        # specific and routinely hallucinates understanding ("yes, I
        # see which message you mean") on questions like "do you see
        # the message I'm replying to?".
        agent_text = text
        replied_to = message.reply_to_message
        if replied_to is not None:
            from kycai.telegram.reply_context import (
                build_reply_context_prefix,
                fetch_replied_document_text,
            )

            prefix = build_reply_context_prefix(replied_to)
            doc_body: str | None = None
            if replied_to.document is not None:
                try:
                    doc_body = await fetch_replied_document_text(message)
                except Exception as exc:  # noqa: BLE001
                    log.warning("reply_ctx_fetch_failed", tid=tid, error=str(exc))
            parts: list[str] = []
            if prefix:
                parts.append(prefix)
            if doc_body:
                parts.append(f"```\n{doc_body[:30000]}\n```")
            parts.append(text)
            agent_text = "\n\n".join(parts)

        reply_text = ""
        try:
            reply_text = await handle_tooled_conversation(
                user_tag,
                agent_text,
                # Plain-text path → LiteLLM complexity router decides
                # kus-chat / kus-reasoning / kus-coder. Explicit /ask
                # /think /code commands keep their pinned tier.
                role="auto",
                history=history,
                redis=redis,
                api_key=api_key,
                extra_system=extra_system,
                force_tool_use=force,
                progress_cb=editor.on_progress,
                delta_cb=editor.on_delta,
                vault_context=vault_ctx,
                session_factory=session_factory,
                settings=settings,
                plan=plan,
            )
        except BudgetExceededError as exc:
            log.info("plain_budget_exceeded", tid=tid, error=str(exc))
            await message.answer(
                "⏱ Лимит токенов / запросов исчерпан. Лимит сбрасывается в 00:00 UTC."
            )
            return
        except Exception as exc:
            log.warning("llm_error", tid=tid, error=str(exc))
            await message.answer("⚠️ Произошла ошибка при обращении к модели.")
            return
        if not reply_text.strip():
            await message.answer("⚠️ Пустой ответ от модели.")
            return

        # Phase E.15 — cloud UX parity. deliver_coder_reply parses
        # fenced code blocks out of the response and posts intro +
        # inline-or-document code + outro, matching the /code path.
        # No-code responses fall through to a single editor.finalize()
        # call internally, so behaviour for pure-prose answers is
        # identical to the previous direct finalize() call.
        from kycai.telegram.coder_reply import deliver_coder_reply

        await deliver_coder_reply(
            editor=editor,
            answer=reply_text,
            chunk_limit=4_000,
            user_prompt=text,
            redis=redis,
            tid=tid,
        )

        # Drain the file-build queue: if the LLM called the
        # ``build_file`` tool during this turn, the executor stashed
        # the bytes in Redis. Send them now as Telegram documents.
        try:
            from kycai.telegram.ai_commands import _flush_pending_files

            await _flush_pending_files(message, redis, user_tag)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "handlers.flush_pending_files_failed",
                tid=tid,
                error=str(exc),
            )

        # Phase 8C — if any vault_update_note returned a conflict during
        # this turn, render the diff UI + inline keyboard so the user can
        # pick a resolution. The agent's prose already mentions the
        # conflict; this adds the interactive affordance.
        if vault_ctx is not None and vault_ctx.pending_conflicts:
            try:
                await render_pending_conflicts(
                    message, redis, vault_ctx.pending_conflicts
                )
            except Exception as e:
                log.warning(
                    "vault_conflict_render_failed", tid=tid, error=str(e)
                )

        await append_message(
            redis, tid, "user", text,
            session_factory=session_factory, plan=plan,
        )
        await append_message(
            redis, tid, "assistant", reply_text,
            session_factory=session_factory, plan=plan,
        )
        await trim_history(redis, tid, max_hist)

        # Phase 16 — auto-name untitled chats. The /ask/code/think
        # paths handle this inside _persist_turn; the plain-text
        # path used to skip it, leaving conversational chats forever
        # nameless. Single entry point now lives in llm_helpers.
        try:
            from kycai.chats.llm_helpers import maybe_auto_title_active

            await maybe_auto_title_active(
                tid=tid, plan=plan, session_factory=session_factory,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug(
                "handlers.maybe_auto_title_failed",
                tid=tid, error=str(exc),
            )

        try:
            await check_token_limit(redis, tid, plan, _estimate_tokens(reply_text))
        except RateLimitError as exc:
            log.info("tpd_exceeded", tid=tid, error=str(exc))

    return router
