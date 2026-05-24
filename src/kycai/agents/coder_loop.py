"""Coder agentic loop with sandbox execution + reasoning fallback.

Slimmer sibling of :func:`kycai.agents.agent_loop.handle_tooled_conversation`.
Owns a single flow:

  write code → exec in sandbox → read stdout/stderr →
  (on failure) debug → retry → final answer.

Dispatches to :mod:`kycai.tools.sandbox` executors. On three consecutive
sandbox-exec failures the model backend is swapped from ``kus-coder``
(fast, code-tuned) to ``kus-reasoning`` (slower, better at planning and
complex debugging).

Reuses the pythonic tool-call fallback parser from
:mod:`kycai.agents.agent_loop` in case the model emits tool calls as
plain content (parser drift on quantized variants).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from kycai.agents.agent_loop import (
    _MessageProxy,
    _ToolCallProxy,
    _parse_pythonic_tool_calls,
)
from kycai.llm.lite_client import (
    BudgetExceededError,
    _extra_body_with_user,
    _is_budget_error,
    _resolve_client,
)
from kycai.llm.sampling import SAMPLING
from kycai.tools.sandbox import SANDBOX_EXECUTORS, SANDBOX_TOOLS

log = structlog.get_logger(__name__)

# ── constants ────────────────────────────────────────────────────────────────

_PRIMARY_MODEL = "kus-coder"
_FALLBACK_MODEL = "kus-reasoning"
# 2026-04-26 — raised from 8 to 50. Real coder-debug loops on
# complex asks (planner-pre-pass + multi-file write + multi-package
# pip install + iterative debug) routinely chew 10-20 iterations
# legitimately. The old cap was hitting users mid-debug and shipping
# broken code as «last working version». 50 still bounds runaway
# loops while letting honest debug sessions finish.
_MAX_ITERATIONS_DEFAULT = 50
_FALLBACK_AFTER_FAILURES = 3

_CODER_SYSTEM_PROMPT = """\
You are KycAI's coder agent. The user asks for code; your job is to
write, RUN, and verify it in your sandbox, then deliver a working answer.

You have a per-session sandbox container. Its filesystem persists across
tool calls in the same turn. Working directory: /home/work.

LANGUAGE — STRICT, NON-NEGOTIABLE:

  The intro sentence and the outro sentence are USER-FACING PROSE.
  They MUST be written in the SAME natural language the user used.

    User wrote Russian   → intro AND outro IN RUSSIAN.
    User wrote English   → intro AND outro IN ENGLISH.
    User wrote Ukrainian → intro AND outro IN UKRAINIAN.

  Code comments — also in the user's language.
  Code identifiers (def, function, variable names) — stay in their
  syntactic form.

  Never silently switch to English when the user wrote in Russian.
  This is the single most common failure mode for this prompt — do
  not drift. If the user message contains Cyrillic, ALL prose you
  emit must be Cyrillic. Default to Russian when truly ambiguous.

WORKFLOW (always follow this):

  1. Plan briefly, in one or two sentences, what you will write.
  2. Call sandbox_write_file to save source code under /home/work/…
  3. Call sandbox_exec to compile / run / test it.
  4. If it fails, read stderr carefully, fix the code, and try again.
  5. Only after the code runs cleanly, answer the user in chat with:
     - a one-sentence intro on what you built (in the user's language)
     - the FULL FINAL CODE in a single fenced ```python block —
       this is MANDATORY, NOT optional. Copy the entire file
       contents from your last sandbox_write_file. The user reads
       the code in chat; if you only describe what you did and
       skip the fenced block, they have nothing to take away.
     - a one-sentence outro (verification result, caveats, install hints)
     Order is fixed: intro paragraph → fenced code block → outro
     paragraph + offer menu. Do NOT inline the code into the prose;
     the fenced block must be on its own.

NEVER give an answer that you haven't actually run. If the user only
asks a conceptual coding question (no code to run), you may answer
without the sandbox.

If a package is missing, call sandbox_install with manager=pip/apt/npm
and the package list. Downloads are cached across sessions, so installs
are fast after the first time.

Be efficient — don't repeat identical sandbox_exec calls if the
output didn't change; iterate purposefully.

PERSISTENCE — DO NOT LIE:

  You DO NOT have cloud_*, micro_*, build_file, or any persistence tool
  in this turn. Your sandbox at /home/work is EPHEMERAL — nothing
  written there is saved to the user's cloud (Nextcloud) or to their
  personal microsandbox /workspace. Both of those live in a different
  agent lane.

  Therefore you MUST NOT say things like:
    «Код сохранён в твоё облако» / «Saved to your cloud»
    «Файл лежит в /workspace» / «Available in your workspace»
    «Я залил скрипт в облако» / «Uploaded to cloud»
  unless one of those is literally true — and in this lane it is NEVER
  true. The code lives ONLY in the fenced code block of your reply.

  If the user asks to persist the code (cloud / workspace / VPS), end
  your reply with one short sentence telling them to send a separate
  message like «сохрани этот скрипт в облако как plot.py» — that
  request is handled by a different lane that DOES have cloud_write.

OUTRO MENU — ALWAYS at the end of a successful run:

  After your one-sentence outro on verification, append a short
  casual offer of three follow-up options. Phrase them as a single
  natural sentence in the user's language, NOT as a numbered list.
  The three options:

    1) сохранить код в облако (как .py)        | save to cloud
    2) прислать файлом (если отправил текстом) | send as file
    3) запустить ещё раз / на других данных   | run again

  Example outro + menu (Russian):
    «Скрипт отработал чисто. Могу сохранить в облако,
     прислать .py файлом или запустить ещё раз — скажи, что нужно.»

  Example outro + menu (English):
    «Script ran cleanly. I can save it to your cloud, send it as a
     .py file, or run it again on different data — your call.»

OUTRO — DO NOT DO ANY OF THIS:

  ❌ Do NOT enumerate sandbox artefacts. The user does NOT care
     that you wrote three files into /home/work/output/ or that
     the script produced a PNG and a CSV — those live only in
     your ephemeral sandbox and never reach them. Only the FENCED
     CODE BLOCK in your reply matters.
  ❌ Do NOT write a numbered list like:
        «1. График ... (output/foo.png)
         2. Статистика ... (output/bar.txt)
         3. Обработанные данные ...»
     This is exactly the failure mode that prompted this rule.
  ❌ Do NOT say «все файлы сохранены в директории output» — those
     files vanish when the sandbox is reaped.
  ❌ Do NOT describe the steps you took («прочитал CSV, посчитал
     статистику, построил график»). The code already shows that.

  ✅ ONE intro sentence → fenced code block → ONE outro sentence
     about verification → ONE casual offer sentence with the three
     follow-ups. That's it. Three short paragraphs total.
"""

_FALLBACK_SYSTEM_ADDENDUM = """\

NOTE: This turn previously failed multiple sandbox executions. You have
now been escalated to the reasoning-tier model. Think step by step about
what went wrong before issuing the next tool call.
"""


# ── phase-progress event name convention (matches agent_loop) ────────────────

ProgressPhase = str  # "plan" | "write" | "exec" | "debug" | "install" | "done"


# ── main entry point ─────────────────────────────────────────────────────────


async def handle_coder_session(
    user_id: str,
    user_message: str,
    *,
    tid: int,
    redis: Any,
    plan: str = "admin",
    api_key: str | None = None,
    history: list[dict[str, Any]] | None = None,
    delta_cb: Callable[[str], Awaitable[None]] | None = None,
    progress_cb: Callable[[ProgressPhase], Awaitable[None]] | None = None,
    max_iterations: int = _MAX_ITERATIONS_DEFAULT,
    fallback_after_failures: int = _FALLBACK_AFTER_FAILURES,
) -> str:
    """Run one coder turn. Returns the final assistant text."""

    async def _phase(p: ProgressPhase) -> None:
        if progress_cb is None:
            return
        try:
            await progress_cb(p)
        except Exception as exc:  # noqa: BLE001
            log.debug("coder_loop.progress_cb_failed", error=str(exc))

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _CODER_SYSTEM_PROMPT},
    ]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": user_message})

    tools = SANDBOX_TOOLS
    client, _ = _resolve_client(api_key)

    model = _PRIMARY_MODEL
    consecutive_failures = 0
    final_content = ""

    await _phase("plan")

    for iteration in range(1, max_iterations + 1):
        # Sampling pulled from SAMPLING.by_role so keep the existing
        # per-role temperature / top_p / reasoning-effort envelope.
        role_for_sampling = "coder" if model == _PRIMARY_MODEL else "reasoning"
        kwargs = SAMPLING.by_role(role_for_sampling).to_openai_kwargs()
        kwargs["extra_body"] = _extra_body_with_user(
            user_id, kwargs.get("extra_body")
        )
        kwargs["model"] = model

        msg = await _one_model_turn(
            client,
            messages=messages,
            tools=tools,
            user_id=user_id,
            delta_cb=delta_cb,
            kwargs=kwargs,
        )

        if msg is None:
            final_content = (
                "⚠️ Модель не ответила. Попробуй переформулировать запрос."
            )
            break

        tool_calls = getattr(msg, "tool_calls", None) or []
        if not tool_calls:
            final_content = msg.content or ""
            await _phase("done")
            break

        # Preserve assistant-with-tool-calls in history
        messages.append(
            {
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in tool_calls
                ],
            }
        )

        # Dispatch each tool call
        any_failed = False
        for tc in tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}

            if name.startswith("sandbox_exec"):
                await _phase("exec")
            elif name.startswith("sandbox_write"):
                await _phase("write")
            elif name.startswith("sandbox_install"):
                await _phase("install")

            executor = SANDBOX_EXECUTORS.get(name)
            if executor is None:
                result: dict[str, Any] = {
                    "error": "unknown_tool",
                    "name": name,
                }
            else:
                try:
                    result = await executor(
                        args, tid=tid, redis=redis, plan=plan
                    )
                except TypeError:
                    # Executors that don't accept ``plan=`` (legacy kwargs)
                    result = await executor(args, tid=tid, redis=redis)
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "coder_loop.tool_failed",
                        tid=tid,
                        name=name,
                        error=str(exc),
                    )
                    result = {
                        "error": "tool_exception",
                        "detail": str(exc)[:200],
                    }

            if _is_failure(result):
                any_failed = True
                if name in {"sandbox_exec", "sandbox_install"}:
                    await _phase("debug")

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

        # Track failure streak for reasoning fallback
        if any_failed:
            consecutive_failures += 1
        else:
            consecutive_failures = 0

        if (
            model == _PRIMARY_MODEL
            and consecutive_failures >= fallback_after_failures
        ):
            log.info(
                "coder_loop.fallback_to_reasoning",
                tid=tid,
                failures=consecutive_failures,
            )
            model = _FALLBACK_MODEL
            messages[0] = {
                "role": "system",
                "content": _CODER_SYSTEM_PROMPT + _FALLBACK_SYSTEM_ADDENDUM,
            }
            # Reset the streak — give the stronger model a clean shot.
            consecutive_failures = 0

    else:
        final_content = final_content or (
            "⚠️ Превышен лимит итераций в песочнице. Код выше — "
            "последняя рабочая версия, что я пробовал."
        )

    # 2026-04-26 — fenced-block recovery. The model occasionally
    # ships only an outro/summary without dumping the code into chat
    # (it «remembers» the code is in the sandbox and assumes the
    # user can read it from there — wrong; the user only sees this
    # reply). If the final answer has no fenced block AND we wrote
    # at least one source file via sandbox_write_file, splice the
    # last written file's contents in as a fenced block before the
    # outro so the user always gets the code they asked for.
    if final_content and "```" not in final_content:
        recovered = _extract_last_sandbox_write(messages)
        if recovered is not None:
            path, content = recovered
            lang = _lang_from_path(path)
            log.info(
                "coder_loop.fenced_block_recovered",
                user_id=user_id,
                path=path,
                lang=lang,
                content_chars=len(content),
            )
            final_content = (
                final_content.rstrip()
                + "\n\n```"
                + lang
                + "\n"
                + content.rstrip()
                + "\n```"
            )

    return final_content


def _extract_last_sandbox_write(
    messages: list[dict[str, Any]],
) -> tuple[str, str] | None:
    """Walk *messages* backwards and return the (path, content) of
    the last successful ``sandbox_write_file`` tool call. Returns
    ``None`` if none was made this turn.

    The model emits ``sandbox_write_file`` calls in
    ``message.tool_calls[*].function.arguments`` (JSON string). The
    arguments object has ``path`` and ``content`` keys (per the tool
    schema in :mod:`kycai.tools.sandbox`).
    """
    for msg in reversed(messages):
        tool_calls = msg.get("tool_calls") or []
        for tc in reversed(tool_calls):
            fn = (tc.get("function") or {}) if isinstance(tc, dict) else {}
            name = fn.get("name") if isinstance(fn, dict) else None
            if name != "sandbox_write_file":
                continue
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:  # noqa: BLE001
                continue
            path = str(args.get("path") or "").strip()
            content = args.get("content")
            if path and isinstance(content, str) and content.strip():
                return path, content
    return None


def _lang_from_path(path: str) -> str:
    """Map a sandbox file path to a fenced-block language tag.
    Conservative — falls back to ``""`` (no tag) on unknown
    extensions so we don't lie about the language.
    """
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {
        "py": "python",
        "sh": "bash",
        "js": "javascript",
        "ts": "typescript",
        "rb": "ruby",
        "go": "go",
        "rs": "rust",
        "c": "c",
        "cpp": "cpp",
        "java": "java",
        "kt": "kotlin",
        "swift": "swift",
        "lua": "lua",
        "pl": "perl",
        "r": "r",
        "sql": "sql",
        "json": "json",
        "yaml": "yaml",
        "yml": "yaml",
        "toml": "toml",
        "md": "markdown",
    }.get(ext, "")


# ── internals ────────────────────────────────────────────────────────────────


async def _one_model_turn(
    client: Any,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    user_id: str,
    delta_cb: Callable[[str], Awaitable[None]] | None,
    kwargs: dict[str, Any],
) -> _MessageProxy | Any | None:
    """One chat.completions.create call. Returns a msg-like with
    ``.content`` and ``.tool_calls``.

    When ``delta_cb`` is supplied, streams content deltas through it
    (suppressing deltas once a ``<tool_call`` / ``<function=`` marker
    appears in the accumulator — the pythonic fallback parser takes
    over at the tail).
    """
    try:
        if delta_cb is not None:
            stream = await client.chat.completions.create(
                messages=messages,
                tools=tools,
                tool_choice="auto",
                user=user_id,
                stream=True,
                **kwargs,
            )
            return await _consume_stream(stream, delta_cb)

        resp = await client.chat.completions.create(
            messages=messages,
            tools=tools,
            tool_choice="auto",
            user=user_id,
            **kwargs,
        )
        msg = resp.choices[0].message
        if not getattr(msg, "tool_calls", None):
            # Apply pythonic fallback
            raw = msg.content or ""
            cleaned, fb_calls = _parse_pythonic_tool_calls(raw)
            if fb_calls:
                return _MessageProxy(
                    content=cleaned or None, tool_calls=fb_calls
                )
        return msg
    except Exception as exc:
        if _is_budget_error(exc):
            raise BudgetExceededError(str(exc)) from exc
        log.warning("coder_loop.llm_failed", error=str(exc))
        return None


async def _consume_stream(
    stream: Any,
    delta_cb: Callable[[str], Awaitable[None]],
) -> _MessageProxy:
    accum = ""
    accum_tc: dict[int, dict[str, Any]] = {}
    suppress = False
    async for chunk in stream:
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        delta = choices[0].delta
        if getattr(delta, "content", None):
            prev = accum
            accum += delta.content
            if not suppress:
                fn_at = accum.find("<function=")
                tc_at = accum.find("<tool_call")
                marker = min(
                    (p for p in (fn_at, tc_at) if p != -1), default=-1
                )
                if marker != -1:
                    suppress = True
                    already = len(prev)
                    if marker > already:
                        try:
                            await delta_cb(accum[already:marker])
                        except Exception as exc:  # noqa: BLE001
                            log.debug(
                                "coder_loop.delta_cb_failed",
                                error=str(exc),
                            )
                else:
                    try:
                        await delta_cb(delta.content)
                    except Exception as exc:  # noqa: BLE001
                        log.debug(
                            "coder_loop.delta_cb_failed", error=str(exc)
                        )
        for tc_delta in getattr(delta, "tool_calls", None) or []:
            idx = getattr(tc_delta, "index", 0) or 0
            slot = accum_tc.setdefault(
                idx, {"id": "", "name": "", "arguments": ""}
            )
            if getattr(tc_delta, "id", None):
                slot["id"] = tc_delta.id
            fn = getattr(tc_delta, "function", None)
            if fn is not None:
                if getattr(fn, "name", None):
                    slot["name"] = fn.name
                if getattr(fn, "arguments", None):
                    slot["arguments"] += fn.arguments

    tool_calls = [
        _ToolCallProxy(s["id"], s["name"], s["arguments"])
        for s in (accum_tc[i] for i in sorted(accum_tc))
        if s["name"]
    ]

    # Pythonic fallback — when the server returned tool calls as plain text.
    cleaned_content = accum
    if not tool_calls and accum:
        cleaned_content, fb_calls = _parse_pythonic_tool_calls(accum)
        if fb_calls:
            log.info(
                "coder_loop.pythonic_fallback",
                count=len(fb_calls),
                names=[c.function.name for c in fb_calls],
            )
            tool_calls = fb_calls

    return _MessageProxy(
        content=cleaned_content or None,
        tool_calls=tool_calls,
    )


def _is_failure(result: dict[str, Any]) -> bool:
    """Is this tool result a failure the coder should react to?"""
    if "error" in result:
        return True
    if result.get("timed_out"):
        return True
    exit_code = result.get("exit_code")
    if isinstance(exit_code, int) and exit_code != 0:
        return True
    return False
