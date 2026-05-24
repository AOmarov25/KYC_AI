"""Tool executor wiring guardrails + quotas + audit + search backend (Phase 5.3).

Single entry point per tool. Each executor runs the pipeline:

  1. args validation (types + required + length cap)   → ``invalid_arguments``
  2. quota PEEK (read-only, no increment)              → ``quota_exceeded``
  3. guardrail check (harmful query / SSRF)            → ``policy_block``
     · charges the quota: an abuse attempt is the user's fault
  4. execute the backend (``kycai.tools.search``)    → ``service_unavailable``
     · does NOT charge the quota on backend failure
  5. on success: sanitize PII, charge the quota, record outcome="ok"

All error branches return a JSON-serializable dict. Exceptions never
bubble to the LLM — the outer agent loop appends each dict verbatim as
the ``role: "tool"`` content.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from kycai.security import (
    GuardrailBlock,
    ToolQuotaError,
    increment_tool_usage,
    is_harmful_query,
    mask_pii,
    peek_tool_quota,
)
from kycai.security.audit import record_guardrail_block, record_tool_call
from kycai.tools.file_builders import (
    SUPPORTED_FORMATS,
    FileBuildError,
    build_file,
)
from kycai.tools.file_delivery import enqueue_file
from kycai.tools.search import (
    FetchUnavailable,
    SearchUnavailable,
    web_fetch,
    web_search,
)
from kycai.tools.weather import WeatherFetchError, weather_fetch

log = structlog.get_logger(__name__)

_MAX_QUERY_LEN = 2_000
_ALLOWED_FRESHNESS = {"any", "day", "week", "month", "year"}
_ALLOWED_CATEGORIES = {"general", "news", "science", "it"}

# Telegram cloud Bot API caps ``sendDocument`` at 50 MB; on a
# self-hosted local Bot API it would be 2 GB. We use the cloud cap so
# the executor's "too_large" error matches the real delivery failure
# point and the LLM gets a clean signal to apologise.
_MAX_FILE_BYTES = 50 * 1024 * 1024
# Defence in depth — content/rows arriving from the LLM are bounded so
# a runaway tool call can't allocate gigabytes. ~5 MB raw text is more
# than enough for any reasonable doc; office builders compress it.
_MAX_CONTENT_CHARS = 5 * 1024 * 1024
_MAX_ROWS = 50_000
_FORMAT_MIMES = {
    "txt": "text/plain",
    "md": "text/markdown",
    "html": "text/html",
    "json": "application/json",
    "csv": "text/csv",
    "xml": "application/xml",
    "rtf": "application/rtf",
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
    "xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ),
    "pptx": (
        "application/vnd.openxmlformats-officedocument."
        "presentationml.presentation"
    ),
    "epub": "application/epub+zip",
    "odt": "application/vnd.oasis.opendocument.text",
    "pdf": "application/pdf",
}


# ── helpers ──────────────────────────────────────────────────────────────────


def _quota_key(user_id: str) -> int:
    """Stable integer for Redis quota keys.

    ``tg:<int>`` IDs pass through directly. Anything else (admin jobs,
    tests, background workers) is hashed with SHA-256; taking the first 4
    bytes gives a stable 31-bit int that survives process restarts — the
    built-in ``hash()`` is per-process randomized (PEP 456) and would give
    a different key after every restart.
    """
    if user_id.startswith("tg:"):
        try:
            return int(user_id[3:])
        except ValueError:
            pass
    digest = hashlib.sha256(user_id.encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _validate_search_args(args: dict[str, Any]) -> str | None:
    """Return error tag or None if args are OK."""
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return "invalid_arguments"
    if len(query) > _MAX_QUERY_LEN:
        return "query_too_long"

    max_results = args.get("max_results", 5)
    if not isinstance(max_results, int) or not (1 <= max_results <= 10):
        return "invalid_arguments"

    freshness = args.get("freshness", "any")
    if freshness not in _ALLOWED_FRESHNESS:
        return "invalid_arguments"

    categories = args.get("categories")
    if categories is not None and categories not in _ALLOWED_CATEGORIES:
        return "invalid_arguments"

    return None


def _validate_fetch_args(args: dict[str, Any]) -> str | None:
    url = args.get("url")
    if not isinstance(url, str) or not url.strip():
        return "empty_url"
    max_chars = args.get("max_chars", 20_000)
    if not isinstance(max_chars, int) or not (500 <= max_chars <= 100_000):
        return "invalid_arguments"
    return None


# ── executors ────────────────────────────────────────────────────────────────


async def execute_web_search(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    plan: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Run one ``web_search`` tool invocation end-to-end.

    *plan* — caller's plan-ladder name (or rate-limit-tier name). Routed
    through :func:`kycai.config.plans.get_tool_quota` so paid tiers
    pick up their per-tier daily caps. ``None`` = free-tier defaults.
    """
    start = time.monotonic()

    def _elapsed() -> float:
        return time.monotonic() - start

    # Phase 1 — args validation (no Redis, no audit).
    err = _validate_search_args(args)
    if err is not None:
        record_tool_call(
            tool="search", outcome="error", latency_s=_elapsed(), user_id=user_id, reason=err
        )
        return {"error": err}

    query = args["query"]
    kwargs: dict[str, Any] = {
        "max_results": args.get("max_results", 5),
        "freshness": args.get("freshness", "any"),
    }
    if (cat := args.get("categories")) is not None:
        kwargs["categories"] = cat

    tid = _quota_key(user_id)

    # Phase 2 — quota peek (read-only, no increment).
    try:
        await peek_tool_quota(redis, tid, "search", plan=plan)
    except ToolQuotaError as exc:
        record_tool_call(
            tool="search",
            outcome="quota",
            latency_s=_elapsed(),
            user_id=user_id,
            reason="daily_limit_reached",
        )
        return {"error": "quota_exceeded", "detail": str(exc)}

    # Phase 3 — harmful-query guardrail. Abuse attempt → charge the user.
    try:
        is_harmful_query(query)
    except GuardrailBlock as blk:
        await increment_tool_usage(redis, tid, "search", plan=plan)
        record_guardrail_block(blk.category, detail=blk.reason_detail, user_id=user_id)
        record_tool_call(
            tool="search",
            outcome="blocked",
            latency_s=_elapsed(),
            user_id=user_id,
            reason=blk.category,
        )
        return {"error": "policy_block"}

    # Phase 4 — backend. Backend outage → do NOT charge the user.
    try:
        results = await web_search(query, **kwargs)
    except SearchUnavailable as exc:
        log.warning("tool_executor.search.backend_unavailable", user_id=user_id, error=str(exc))
        record_tool_call(
            tool="search",
            outcome="error",
            latency_s=_elapsed(),
            user_id=user_id,
            reason="search_unavailable",
        )
        return {"error": "service_unavailable"}

    # Phase 5 — success: charge quota, sanitize, record, return.
    await increment_tool_usage(redis, tid, "search", plan=plan)
    record_tool_call(tool="search", outcome="ok", latency_s=_elapsed(), user_id=user_id)
    return {
        "query": query,
        "results": [
            {
                "title": r.title,
                "url": r.url,
                "snippet": mask_pii(r.snippet),
                "engine": r.engine,
            }
            for r in results
        ],
    }


async def execute_web_fetch(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    plan: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Run one ``web_fetch`` tool invocation end-to-end.

    *plan* — caller's tier; see :func:`execute_web_search` docstring.
    """
    start = time.monotonic()

    def _elapsed() -> float:
        return time.monotonic() - start

    err = _validate_fetch_args(args)
    if err is not None:
        record_tool_call(
            tool="fetch", outcome="error", latency_s=_elapsed(), user_id=user_id, reason=err
        )
        return {"error": err}

    url = args["url"]
    max_chars = args.get("max_chars", 20_000)
    tid = _quota_key(user_id)

    # Quota peek.
    try:
        await peek_tool_quota(redis, tid, "fetch", plan=plan)
    except ToolQuotaError as exc:
        record_tool_call(
            tool="fetch",
            outcome="quota",
            latency_s=_elapsed(),
            user_id=user_id,
            reason="daily_limit_reached",
        )
        return {"error": "quota_exceeded", "detail": str(exc)}

    # Backend (is_safe_url + robots.txt run inside web_fetch). The
    # redis handle is forwarded so robots.txt rules are cached for 1h
    # per host instead of being re-fetched on every page.
    try:
        content = await web_fetch(url, max_chars=max_chars, redis=redis)
    except GuardrailBlock as blk:
        await increment_tool_usage(redis, tid, "fetch", plan=plan)
        record_guardrail_block(blk.category, detail=blk.reason_detail, user_id=user_id)
        record_tool_call(
            tool="fetch",
            outcome="blocked",
            latency_s=_elapsed(),
            user_id=user_id,
            reason=blk.category,
        )
        return {"error": "policy_block"}
    except FetchUnavailable as exc:
        log.warning("tool_executor.fetch.backend_unavailable", url=url, error=str(exc))
        record_tool_call(
            tool="fetch",
            outcome="error",
            latency_s=_elapsed(),
            user_id=user_id,
            reason="fetch_unavailable",
        )
        return {"error": "service_unavailable"}

    await increment_tool_usage(redis, tid, "fetch", plan=plan)
    record_tool_call(tool="fetch", outcome="ok", latency_s=_elapsed(), user_id=user_id)
    return {"url": url, "content": mask_pii(content)}


async def execute_weather_fetch(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    plan: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Phase 5.5 — dedicated weather tool. Same quota bucket as ``fetch``
    (shared daily limit; weather IS a fetch semantically)."""
    start = time.monotonic()

    def _elapsed() -> float:
        return time.monotonic() - start

    location = args.get("location")
    if not isinstance(location, str) or not location.strip():
        record_tool_call(
            tool="weather",
            outcome="error",
            latency_s=_elapsed(),
            user_id=user_id,
            reason="invalid_arguments",
        )
        return {"error": "invalid_arguments"}

    tid = _quota_key(user_id)
    try:
        await peek_tool_quota(redis, tid, "fetch", plan=plan)
    except ToolQuotaError as exc:
        record_tool_call(
            tool="weather",
            outcome="quota",
            latency_s=_elapsed(),
            user_id=user_id,
            reason="daily_limit_reached",
        )
        return {"error": "quota_exceeded", "detail": str(exc)}

    try:
        result = await weather_fetch(location)
    except WeatherFetchError as exc:
        log.warning("tool_executor.weather.backend_unavailable", location=location, error=str(exc))
        record_tool_call(
            tool="weather",
            outcome="error",
            latency_s=_elapsed(),
            user_id=user_id,
            reason="weather_unavailable",
        )
        return {"error": "service_unavailable"}

    await increment_tool_usage(redis, tid, "fetch", plan=plan)
    record_tool_call(tool="weather", outcome="ok", latency_s=_elapsed(), user_id=user_id)
    # result is already JSON-safe (dict of primitives)
    return result


# ── registry for the agent loop ──────────────────────────────────────────────

def _safe_filename(name: str | None, fmt: str) -> str:
    """Sanitise an LLM-supplied filename. Drops directory components,
    strips characters Telegram rejects, ensures the right extension."""
    base = (name or "").strip()
    if "/" in base or "\\" in base:
        base = base.replace("\\", "/").rsplit("/", 1)[-1]
    # Telegram tolerates most chars but control chars and quotes break
    # the multipart upload. Be conservative.
    base = re.sub(r"[\x00-\x1f\"<>|*?]", "_", base)
    base = base.strip(" .") or f"document.{fmt}"
    if not base.lower().endswith(f".{fmt.lower()}"):
        # Replace any existing extension with the canonical one for fmt.
        stem = base.rsplit(".", 1)[0] if "." in base else base
        base = f"{stem}.{fmt}"
    # Hard cap on length — Telegram filenames over ~256 bytes get
    # rejected by some clients.
    return base[:240]


async def execute_file_build(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    plan: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Build a file and queue it for Telegram delivery.

    Returns a JSON-serialisable status to the LLM. On success the file
    is *not* echoed back — the Telegram handler picks it up from the
    Redis queue and ``answer_document``s it after the loop returns.
    """
    _start = time.monotonic()

    fmt_raw = args.get("format")
    if not isinstance(fmt_raw, str):
        return {"error": "invalid_arguments", "reason": "format must be a string"}
    fmt = fmt_raw.strip().lower().lstrip(".")
    if fmt not in SUPPORTED_FORMATS:
        return {
            "error": "invalid_arguments",
            "reason": f"unsupported format '{fmt_raw}'",
            "supported": list(SUPPORTED_FORMATS),
        }

    content = args.get("content")
    rows = args.get("rows")
    title = args.get("title")
    author = args.get("author")
    sheet_name = args.get("sheet_name") or "Sheet1"

    # Content size guard. ``content`` can be a string or structured
    # JSON; we bound the serialised form so a 200 MB JSON blob can't
    # land here.
    try:
        ser_size = len(json.dumps(content, ensure_ascii=False))
    except (TypeError, ValueError):
        return {"error": "invalid_arguments", "reason": "content not JSON-serialisable"}
    if ser_size > _MAX_CONTENT_CHARS:
        return {
            "error": "content_too_large",
            "reason": f"content exceeds {_MAX_CONTENT_CHARS} chars",
            "size_chars": ser_size,
        }
    if isinstance(rows, list) and len(rows) > _MAX_ROWS:
        return {
            "error": "content_too_large",
            "reason": f"rows exceeds {_MAX_ROWS}",
            "rows": len(rows),
        }

    # Quota PEEK — file builds count under the same "fetch" bucket as
    # web_fetch / weather_fetch so we don't have to migrate quota
    # schema for a new tool. A user who can fetch can build.
    tid = _quota_key(user_id)
    try:
        await peek_tool_quota(redis, tid, "fetch", plan=plan)
    except ToolQuotaError:
        record_tool_call(
            tool="file_build",
            outcome="quota_exceeded",
            latency_s=time.monotonic() - _start,
            user_id=user_id,
        )
        return {"error": "quota_exceeded"}

    # Build.
    try:
        payload = build_file(
            fmt,
            content=content,
            rows=rows,
            title=title if isinstance(title, str) else None,
            author=author if isinstance(author, str) else None,
            sheet_name=sheet_name if isinstance(sheet_name, str) else "Sheet1",
        )
    except FileBuildError as exc:
        log.warning(
            "tool_executor.file_build.failed",
            user_id=user_id,
            fmt=fmt,
            error=str(exc),
        )
        record_tool_call(
            tool="file_build",
            outcome="build_failed",
            latency_s=time.monotonic() - _start,
            user_id=user_id,
        )
        return {"error": "build_failed", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 — translate to JSON for LLM
        log.warning(
            "tool_executor.file_build.unexpected",
            user_id=user_id,
            fmt=fmt,
            error=str(exc),
        )
        record_tool_call(
            tool="file_build",
            outcome="service_unavailable",
            latency_s=time.monotonic() - _start,
            user_id=user_id,
        )
        return {"error": "service_unavailable"}

    size = len(payload)
    if size > _MAX_FILE_BYTES:
        record_tool_call(
            tool="file_build",
            outcome="too_large",
            latency_s=time.monotonic() - _start,
            user_id=user_id,
        )
        return {
            "error": "too_large",
            "reason": (
                "result exceeds Telegram's 50 MB sendDocument cap; "
                "ask for a shorter document, fewer rows, or a "
                "lighter format (txt/md/csv)."
            ),
            "size_bytes": size,
            "max_bytes": _MAX_FILE_BYTES,
        }

    filename = _safe_filename(args.get("filename"), fmt)
    mime = _FORMAT_MIMES.get(fmt, "application/octet-stream")
    caption_arg = args.get("caption")
    caption = caption_arg if isinstance(caption_arg, str) else None

    queued = await enqueue_file(
        redis,
        user_id,
        payload=payload,
        filename=filename,
        mime=mime,
        caption=caption,
    )
    if not queued:
        record_tool_call(
            tool="file_build",
            outcome="queue_full",
            latency_s=time.monotonic() - _start,
            user_id=user_id,
        )
        return {
            "error": "queue_full",
            "reason": "too many pending files for this user; wait then retry",
        }

    await increment_tool_usage(redis, tid, "fetch", plan=plan)
    record_tool_call(
        tool="file_build",
        outcome="ok",
        latency_s=time.monotonic() - _start,
        user_id=user_id,
    )
    log.info(
        "tool_executor.file_build.ok",
        user_id=user_id,
        fmt=fmt,
        size_bytes=size,
        filename=filename,
    )
    return {
        "ok": True,
        "format": fmt,
        "filename": filename,
        "size_bytes": size,
        "mime": mime,
        "delivery": "queued",
        "note": (
            "file has been queued for delivery to the user's chat — "
            "do NOT include the file contents in your reply."
        ),
    }


# --- cloud_* executors -----------------------------------------------------
# All five cloud tools share the same prelude:
#   1. Resolve tid from user_id ("tg:<int>")
#   2. Look up the User row + plan
#   3. Plan-gate via :mod:`kycai.cloud.provisioning`
#   4. Provision-on-demand and obtain a user-scoped client
# The shared :func:`_cloud_open` helper does steps 1–4 and returns a
# tuple suitable for ``async with`` style use; on any failure it
# returns a JSON dict with ``error`` set so the caller's outer code
# can ``return`` it straight to the LLM.


async def _cloud_open(
    *,
    user_id: str,
    session_factory: Any,
    settings: Any,
    redis: Any = None,
) -> tuple[Any, dict[str, Any] | None]:
    """Resolve user → plan → provisioned NextcloudClient.

    Returns ``(client, error_dict)``. Exactly one of the two is None.
    """
    if session_factory is None or settings is None:
        return None, {
            "error": "service_unavailable",
            "reason": "cloud handlers wiring missing in caller",
        }

    if not user_id.startswith("tg:"):
        return None, {
            "error": "invalid_arguments",
            "reason": "cloud tools require a Telegram user context",
        }
    try:
        tid = int(user_id[3:])
    except ValueError:
        return None, {
            "error": "invalid_arguments",
            "reason": "malformed user_id",
        }

    from kycai.cloud.nextcloud import (
        CloudError as _CE,
        CloudUnavailable as _CU,
    )
    from kycai.cloud.provisioning import get_user_client
    from kycai.db.queries import get_user_plan
    from kycai.profile.service import get_or_create_user

    try:
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            plan = await get_user_plan(session, redis, tid)
            client = await get_user_client(
                session=session,
                user=user,
                plan=plan,
                settings=settings,
            )
    except _CU as exc:
        return None, {"error": "service_unavailable", "reason": str(exc)}
    except _CE as exc:
        return None, {"error": "build_failed", "reason": str(exc)}

    if client is None:
        return None, {
            "error": "ineligible",
            "reason": (
                "cloud storage is available on the enterprise tier — "
                "apologise to the user and stop."
            ),
        }
    return client, None


def _format_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0
    return f"{n:.1f} GB"


async def execute_cloud_list(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.cloud.nextcloud import CloudError, CloudNotFound

    path = args.get("path") or ""
    if not isinstance(path, str):
        return {"error": "invalid_arguments", "reason": "path must be a string"}

    client, err = await _cloud_open(
        user_id=user_id, session_factory=session_factory, settings=settings, redis=redis,
    )
    if err is not None:
        return err
    try:
        entries = await client.list_dir(path)
    except CloudNotFound:
        return {"error": "not_found", "path": path}
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}

    return {
        "ok": True,
        "path": path,
        "count": len(entries),
        "entries": [
            {
                "path": e.path,
                "is_dir": e.is_dir,
                "size_bytes": e.size,
                "size_human": _format_size(e.size) if not e.is_dir else "",
                "modified": e.last_modified,
                "mime": e.mime,
            }
            for e in entries
        ],
    }


async def execute_cloud_read(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.cloud.nextcloud import CloudError, CloudNotFound

    path = args.get("path")
    if not isinstance(path, str) or not path.strip():
        return {"error": "invalid_arguments", "reason": "path is required"}

    client, err = await _cloud_open(
        user_id=user_id, session_factory=session_factory, settings=settings, redis=redis,
    )
    if err is not None:
        return err
    try:
        blob = await client.read(path)
    except CloudNotFound:
        return {"error": "not_found", "path": path}
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}

    # Hand the bytes to the existing extractor pipeline so the LLM
    # gets readable text regardless of format.
    from kycai.telegram.file_processing import dispatch_extract

    extracted = dispatch_extract(None, blob, path)
    if extracted is None:
        return {
            "error": "unsupported_format",
            "reason": "file is binary / no text extractor available",
            "path": path,
            "size_bytes": len(blob),
        }

    return {
        "ok": True,
        "path": path,
        "size_bytes": len(blob),
        "text": extracted,
    }


async def execute_cloud_write(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.cloud.nextcloud import (
        CloudError,
        CloudQuotaExceeded,
        _normalize_path,
    )
    from kycai.tools.file_builders import (
        SUPPORTED_FORMATS,
        FileBuildError,
        build_file,
    )

    path_arg = args.get("path")
    if not isinstance(path_arg, str) or not path_arg.strip():
        return {"error": "invalid_arguments", "reason": "path is required"}

    try:
        path = _normalize_path(path_arg)
    except CloudError as exc:
        return {"error": "invalid_arguments", "reason": str(exc)}

    fmt = args.get("format")
    if not isinstance(fmt, str) or not fmt:
        # Infer from extension.
        if "." in path:
            fmt = path.rsplit(".", 1)[-1].lower()
        else:
            return {
                "error": "invalid_arguments",
                "reason": "format must be supplied or inferable from path extension",
            }
    fmt = fmt.lstrip(".").lower()
    content = args.get("content")
    rows = args.get("rows")
    title = args.get("title") if isinstance(args.get("title"), str) else None

    # Bound payload size pre-build — same defence the build_file
    # executor uses.
    try:
        ser = json.dumps(content, ensure_ascii=False)
    except (TypeError, ValueError):
        return {"error": "invalid_arguments", "reason": "content not JSON-serialisable"}
    if len(ser) > _MAX_CONTENT_CHARS:
        return {"error": "content_too_large", "size_chars": len(ser)}

    # Two write paths:
    #   1. ``fmt`` is in ``SUPPORTED_FORMATS`` → ``build_file`` produces
    #      a binary (.docx, .xlsx, etc.) or an encoded text blob.
    #   2. ``fmt`` is anything else → fall back to writing ``content``
    #      as UTF-8 bytes. Covers source code (.py, .sh, .ts, .sql,
    #      .yaml, Dockerfile, .env, ...) and other plain-text formats
    #      the build pipeline doesn't model. ``content`` MUST be a
    #      string in this branch — anything else is rejected.
    if fmt in SUPPORTED_FORMATS:
        try:
            payload = build_file(fmt, content=content, rows=rows, title=title)
        except FileBuildError as exc:
            return {"error": "build_failed", "reason": str(exc)}
    else:
        if not isinstance(content, str):
            return {
                "error": "invalid_arguments",
                "reason": (
                    f"format '{fmt}' is treated as plain text — "
                    "``content`` must be a string for this path"
                ),
                "structured_formats": list(SUPPORTED_FORMATS),
            }
        payload = content.encode("utf-8")

    if len(payload) > _MAX_FILE_BYTES:
        return {
            "error": "too_large",
            "reason": "result exceeds 50 MB cap",
            "size_bytes": len(payload),
        }

    client, err = await _cloud_open(
        user_id=user_id, session_factory=session_factory, settings=settings, redis=redis,
    )
    if err is not None:
        return err

    # Auto-create parent directories.
    parts = path.split("/")
    if len(parts) > 1:
        cur = ""
        for seg in parts[:-1]:
            cur = f"{cur}/{seg}" if cur else seg
            try:
                await client.mkdir(cur)
            except CloudError as exc:
                return {
                    "error": "build_failed",
                    "reason": f"mkdir {cur}: {exc}",
                }

    try:
        written = await client.write(path, payload)
    except CloudQuotaExceeded:
        return {
            "error": "quota_exceeded",
            "reason": "user storage quota would be exceeded",
        }
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}

    return {
        "ok": True,
        "path": path,
        "format": fmt,
        "size_bytes": written,
    }


async def execute_cloud_save_attachment(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    """Pipe a stashed Telegram attachment straight into Nextcloud.

    Companion to ``cloud_write``. Where ``cloud_write`` *builds* a
    new file from Markdown / rows, this one *forwards* the bytes the
    user has already uploaded — supports any binary format Telegram
    accepts.
    """
    from kycai.cloud.nextcloud import (
        CloudError,
        CloudQuotaExceeded,
        _normalize_path,
    )
    from kycai.tools.attachment_stash import fetch_attachment

    ref = args.get("attachment_ref")
    if not isinstance(ref, str) or not ref.strip():
        return {
            "error": "invalid_arguments",
            "reason": "attachment_ref is required (must be the att_… handle from the system message)",
        }

    entry = await fetch_attachment(redis, user_id, ref.strip())
    if entry is None:
        return {
            "error": "attachment_not_found",
            "reason": (
                "no attachment under that ref — it may have expired "
                "(5 min TTL) or never existed; ask the user to "
                "re-upload"
            ),
        }

    target_arg = args.get("target_path")
    if isinstance(target_arg, str) and target_arg.strip():
        target_raw = target_arg.strip()
    else:
        target_raw = entry["filename"]

    try:
        path = _normalize_path(target_raw)
    except CloudError as exc:
        return {"error": "invalid_arguments", "reason": str(exc)}

    payload = entry["payload"]
    if len(payload) > _MAX_FILE_BYTES:
        return {
            "error": "too_large",
            "reason": "attachment exceeds 50 MB cap",
            "size_bytes": len(payload),
        }

    client, err = await _cloud_open(
        user_id=user_id,
        session_factory=session_factory,
        settings=settings,
        redis=redis,
    )
    if err is not None:
        return err

    parts = path.split("/")
    if len(parts) > 1:
        cur = ""
        for seg in parts[:-1]:
            cur = f"{cur}/{seg}" if cur else seg
            try:
                await client.mkdir(cur)
            except CloudError as exc:
                return {
                    "error": "build_failed",
                    "reason": f"mkdir {cur}: {exc}",
                }

    try:
        written = await client.write(path, payload)
    except CloudQuotaExceeded:
        return {
            "error": "quota_exceeded",
            "reason": "user storage quota would be exceeded",
        }
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}

    return {
        "ok": True,
        "path": path,
        "size_bytes": written,
        "mime": entry["mime"],
        "source": "telegram_attachment",
    }


# --- archive (zip pack/unpack) executors -----------------------------------
#
# These two tools let the LLM produce / consume real ZIP archives end-
# to-end against the user's cloud, without falling back to "build a
# txt that looks like a zip" tricks. They use the streaming helpers
# on NextcloudClient so the bot process never holds more than ~128 MB
# of any single archive in RAM.

_ARCHIVE_MAX_TOTAL_BYTES: int = 2 * 1024 * 1024 * 1024  # 2 GiB
_ARCHIVE_MAX_ENTRIES: int = 1000
_ARCHIVE_ZIP_BOMB_RATIO: int = 100   # max uncompressed/compressed ratio per entry
_ARCHIVE_SPOOL_THRESHOLD: int = 128 * 1024 * 1024
_ARCHIVE_MAGIC_LOCAL: bytes = b"PK\x03\x04"
_ARCHIVE_MAGIC_EMPTY: bytes = b"PK\x05\x06"


async def _expand_archive_paths(
    client: Any,
    raw_paths: list[str],
    *,
    max_entries: int,
) -> tuple[list[tuple[str, int]], list[dict[str, Any]]]:
    """Resolve a mixed list of file/folder paths to a flat list of
    ``(path, size)`` files. Folders are walked recursively, breadth-first.

    Returns ``(files, errors)``. Each error is a dict with ``path`` and
    ``reason`` so the executor can report partial failures without
    aborting the whole archive.
    """
    from kycai.cloud.nextcloud import (
        CloudError,
        CloudFile,
        CloudNotFound,
        _normalize_path,
    )

    files: list[tuple[str, int]] = []
    errors: list[dict[str, Any]] = []
    seen: set[str] = set()

    queue: list[str] = []
    for raw in raw_paths:
        try:
            queue.append(_normalize_path(raw))
        except CloudError as exc:
            errors.append({"path": raw, "reason": str(exc)})

    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        try:
            info: CloudFile = await client.stat(path)
        except CloudNotFound:
            errors.append({"path": path, "reason": "not_found"})
            continue
        except CloudError as exc:
            errors.append({"path": path, "reason": str(exc)})
            continue
        if info.is_dir:
            try:
                children = await client.list_dir(path)
            except CloudError as exc:
                errors.append({"path": path, "reason": f"list: {exc}"})
                continue
            for ch in children:
                if ch.path not in seen:
                    queue.append(ch.path)
        else:
            files.append((path, info.size))
            if len(files) > max_entries:
                # Caller will surface this as a hard error.
                return files, errors
    return files, errors


async def execute_cloud_archive(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    plan: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Pack files/folders from cloud into a real ZIP and either deliver
    to chat or save back into cloud.

    Args (LLM-side):
        paths: list[str] — files and/or folders to include (folders
            recurse).
        deliver: "chat" | "cloud" (default: "chat") — where the zip goes.
        archive_name: str | None — filename for chat delivery.
        cloud_path: str | None — destination path in cloud (deliver=cloud).
    """
    import tempfile
    import time as _t
    import zipfile

    from kycai.cloud.nextcloud import (
        CloudError,
        CloudNotFound,
        CloudQuotaExceeded,
        _normalize_path,
    )

    _start = _t.monotonic()

    paths_arg = args.get("paths")
    if not isinstance(paths_arg, list) or not paths_arg:
        return {
            "error": "invalid_arguments",
            "reason": "paths must be a non-empty list of strings",
        }
    raw_paths: list[str] = []
    for p in paths_arg:
        if not isinstance(p, str) or not p.strip():
            return {
                "error": "invalid_arguments",
                "reason": "every path must be a non-empty string",
            }
        raw_paths.append(p.strip())

    deliver = args.get("deliver", "chat")
    if deliver not in ("chat", "cloud"):
        return {
            "error": "invalid_arguments",
            "reason": "deliver must be 'chat' or 'cloud'",
        }

    name_arg = args.get("archive_name")
    archive_name = _safe_filename(
        name_arg if isinstance(name_arg, str) and name_arg.strip() else "archive.zip",
        "zip",
    )

    cloud_path: str | None = None
    if deliver == "cloud":
        cp_arg = args.get("cloud_path")
        cp_raw = (
            cp_arg.strip()
            if isinstance(cp_arg, str) and cp_arg.strip()
            else archive_name
        )
        try:
            cloud_path = _normalize_path(cp_raw)
        except CloudError as exc:
            return {"error": "invalid_arguments", "reason": str(exc)}
        if not cloud_path.lower().endswith(".zip"):
            cloud_path = f"{cloud_path}.zip"

    tid = _quota_key(user_id)
    try:
        await peek_tool_quota(redis, tid, "fetch", plan=plan)
    except ToolQuotaError:
        record_tool_call(
            tool="cloud_archive",
            outcome="quota_exceeded",
            latency_s=_t.monotonic() - _start,
            user_id=user_id,
        )
        return {"error": "quota_exceeded"}

    client, err = await _cloud_open(
        user_id=user_id,
        session_factory=session_factory,
        settings=settings,
        redis=redis,
    )
    if err is not None:
        return err

    files, expand_errors = await _expand_archive_paths(
        client, raw_paths, max_entries=_ARCHIVE_MAX_ENTRIES,
    )
    if len(files) > _ARCHIVE_MAX_ENTRIES:
        return {
            "error": "too_many_entries",
            "reason": (
                f"archive would exceed {_ARCHIVE_MAX_ENTRIES} entries; "
                "narrow the paths or pack in chunks"
            ),
            "limit": _ARCHIVE_MAX_ENTRIES,
        }
    if not files:
        return {
            "error": "empty_input",
            "reason": "no readable files matched paths",
            "errors": expand_errors,
        }

    total_uncompressed = sum(s for _p, s in files)
    if total_uncompressed > _ARCHIVE_MAX_TOTAL_BYTES:
        return {
            "error": "too_large",
            "reason": (
                f"total uncompressed {total_uncompressed} exceeds "
                f"{_ARCHIVE_MAX_TOTAL_BYTES} byte cap"
            ),
            "uncompressed_bytes": total_uncompressed,
            "max_bytes": _ARCHIVE_MAX_TOTAL_BYTES,
        }

    spool: tempfile.SpooledTemporaryFile = tempfile.SpooledTemporaryFile(
        max_size=_ARCHIVE_SPOOL_THRESHOLD, mode="w+b",
    )
    skipped: list[dict[str, Any]] = list(expand_errors)
    packed = 0
    try:
        with zipfile.ZipFile(
            spool, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6,
        ) as zf:
            for fpath, _fsize in files:
                try:
                    blob = await client.read(fpath)
                except CloudNotFound:
                    skipped.append({"path": fpath, "reason": "not_found"})
                    continue
                except CloudError as exc:
                    skipped.append({"path": fpath, "reason": str(exc)})
                    continue
                zf.writestr(fpath.lstrip("/"), blob)
                packed += 1

        spool.seek(0, 2)
        compressed_size = spool.tell()
        spool.seek(0)

        if packed == 0:
            return {
                "error": "empty_input",
                "reason": "every source path failed to read",
                "errors": skipped,
            }

        if deliver == "chat":
            if compressed_size > _MAX_FILE_BYTES:
                record_tool_call(
                    tool="cloud_archive",
                    outcome="too_large",
                    latency_s=_t.monotonic() - _start,
                    user_id=user_id,
                )
                return {
                    "error": "too_large",
                    "reason": (
                        f"compressed archive {compressed_size} bytes "
                        f"exceeds Telegram {_MAX_FILE_BYTES} byte cap; "
                        "use deliver='cloud' instead"
                    ),
                    "compressed_bytes": compressed_size,
                    "max_bytes": _MAX_FILE_BYTES,
                }
            payload = spool.read()
            queued = await enqueue_file(
                redis, user_id,
                payload=payload,
                filename=archive_name,
                mime="application/zip",
                caption=None,
            )
            if not queued:
                record_tool_call(
                    tool="cloud_archive",
                    outcome="queue_full",
                    latency_s=_t.monotonic() - _start,
                    user_id=user_id,
                )
                return {"error": "queue_full"}
            await increment_tool_usage(redis, tid, "fetch", plan=plan)
            record_tool_call(
                tool="cloud_archive",
                outcome="ok",
                latency_s=_t.monotonic() - _start,
                user_id=user_id,
            )
            log.info(
                "tool_executor.cloud_archive.ok",
                user_id=user_id,
                delivery="chat",
                entries=packed,
                uncompressed_bytes=total_uncompressed,
                compressed_bytes=compressed_size,
            )
            return {
                "ok": True,
                "delivery": "chat",
                "filename": archive_name,
                "format": "zip",
                "entries": packed,
                "uncompressed_bytes": total_uncompressed,
                "compressed_bytes": compressed_size,
                "skipped": skipped,
                "note": (
                    "archive has been queued for chat delivery — do "
                    "NOT include zip contents in your reply"
                ),
            }

        # deliver == "cloud"
        assert cloud_path is not None
        parts = cloud_path.split("/")
        if len(parts) > 1:
            cur = ""
            for seg in parts[:-1]:
                cur = f"{cur}/{seg}" if cur else seg
                try:
                    await client.mkdir(cur)
                except CloudError as exc:
                    return {
                        "error": "build_failed",
                        "reason": f"mkdir {cur}: {exc}",
                    }
        try:
            written = await client.stream_write(
                cloud_path, spool, max_bytes=_ARCHIVE_MAX_TOTAL_BYTES,
            )
        except CloudQuotaExceeded:
            return {
                "error": "quota_exceeded",
                "reason": "user storage quota would be exceeded",
            }
        except CloudError as exc:
            return {"error": "build_failed", "reason": str(exc)}

        await increment_tool_usage(redis, tid, "fetch", plan=plan)
        record_tool_call(
            tool="cloud_archive",
            outcome="ok",
            latency_s=_t.monotonic() - _start,
            user_id=user_id,
        )
        log.info(
            "tool_executor.cloud_archive.ok",
            user_id=user_id,
            delivery="cloud",
            entries=packed,
            uncompressed_bytes=total_uncompressed,
            compressed_bytes=written,
            cloud_path=cloud_path,
        )
        return {
            "ok": True,
            "delivery": "cloud",
            "cloud_path": cloud_path,
            "format": "zip",
            "entries": packed,
            "uncompressed_bytes": total_uncompressed,
            "compressed_bytes": written,
            "skipped": skipped,
        }
    finally:
        spool.close()


async def execute_cloud_extract(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    plan: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Extract a ZIP from cloud back into cloud paths.

    Args:
        zip_path: str — path to the .zip in cloud.
        dest: str — destination directory inside cloud (default: root).
        overwrite: bool — replace existing files (default: False).
    """
    import tempfile
    import time as _t
    import zipfile

    from kycai.cloud.nextcloud import (
        CloudError,
        CloudNotFound,
        CloudQuotaExceeded,
        _normalize_path,
    )

    _start = _t.monotonic()

    zp_arg = args.get("zip_path")
    if not isinstance(zp_arg, str) or not zp_arg.strip():
        return {
            "error": "invalid_arguments",
            "reason": "zip_path is required",
        }
    try:
        zip_path = _normalize_path(zp_arg.strip())
    except CloudError as exc:
        return {"error": "invalid_arguments", "reason": str(exc)}

    dest_arg = args.get("dest", "")
    if dest_arg is None:
        dest_arg = ""
    if not isinstance(dest_arg, str):
        return {
            "error": "invalid_arguments",
            "reason": "dest must be a string",
        }
    try:
        dest = _normalize_path(dest_arg.strip())
    except CloudError as exc:
        return {"error": "invalid_arguments", "reason": str(exc)}

    overwrite_arg = args.get("overwrite", False)
    overwrite = bool(overwrite_arg)

    tid = _quota_key(user_id)
    try:
        await peek_tool_quota(redis, tid, "fetch", plan=plan)
    except ToolQuotaError:
        record_tool_call(
            tool="cloud_extract",
            outcome="quota_exceeded",
            latency_s=_t.monotonic() - _start,
            user_id=user_id,
        )
        return {"error": "quota_exceeded"}

    client, err = await _cloud_open(
        user_id=user_id,
        session_factory=session_factory,
        settings=settings,
        redis=redis,
    )
    if err is not None:
        return err

    try:
        spool = await client.stream_read(
            zip_path, max_bytes=_ARCHIVE_MAX_TOTAL_BYTES,
        )
    except CloudNotFound:
        return {"error": "not_found", "path": zip_path}
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}

    try:
        head = spool.read(4)
        spool.seek(0)
        if head not in (_ARCHIVE_MAGIC_LOCAL, _ARCHIVE_MAGIC_EMPTY):
            return {
                "error": "not_a_zip",
                "reason": "file does not have a ZIP magic-byte header",
                "path": zip_path,
            }

        try:
            zf = zipfile.ZipFile(spool, mode="r")
        except zipfile.BadZipFile as exc:
            return {"error": "not_a_zip", "reason": str(exc), "path": zip_path}

        with zf:
            members = zf.infolist()
            if len(members) > _ARCHIVE_MAX_ENTRIES:
                return {
                    "error": "too_many_entries",
                    "reason": (
                        f"zip has {len(members)} entries; cap is "
                        f"{_ARCHIVE_MAX_ENTRIES}"
                    ),
                    "limit": _ARCHIVE_MAX_ENTRIES,
                }

            total_uncompressed = sum(m.file_size for m in members)
            if total_uncompressed > _ARCHIVE_MAX_TOTAL_BYTES:
                return {
                    "error": "too_large",
                    "reason": (
                        f"total uncompressed {total_uncompressed} exceeds "
                        f"{_ARCHIVE_MAX_TOTAL_BYTES} byte cap"
                    ),
                    "uncompressed_bytes": total_uncompressed,
                    "max_bytes": _ARCHIVE_MAX_TOTAL_BYTES,
                }

            extracted: list[str] = []
            skipped: list[dict[str, Any]] = []

            for m in members:
                name = m.filename
                if m.is_dir() or name.endswith("/"):
                    continue
                # Path safety.
                if (
                    not name
                    or "\x00" in name
                    or name.startswith("/")
                    or "\\" in name
                ):
                    skipped.append({"path": name, "reason": "unsafe_path"})
                    continue
                parts = name.split("/")
                if any(seg in ("", "..") for seg in parts):
                    skipped.append({"path": name, "reason": "unsafe_path"})
                    continue
                # Zip-bomb ratio.
                if m.compress_size > 0:
                    ratio = m.file_size / max(m.compress_size, 1)
                    if ratio > _ARCHIVE_ZIP_BOMB_RATIO:
                        skipped.append({
                            "path": name,
                            "reason": f"zip_bomb_ratio_{int(ratio)}x",
                        })
                        continue
                # Per-file size cap (matches Nextcloud client write cap).
                from kycai.cloud.nextcloud import MAX_WRITE_BYTES
                if m.file_size > MAX_WRITE_BYTES:
                    skipped.append({
                        "path": name,
                        "reason": f"entry_too_large_{m.file_size}",
                    })
                    continue

                target = f"{dest}/{name}" if dest else name
                try:
                    target = _normalize_path(target)
                except CloudError as exc:
                    skipped.append({"path": name, "reason": str(exc)})
                    continue

                # mkdir parent chain.
                parent_parts = target.split("/")[:-1]
                if parent_parts:
                    cur = ""
                    for seg in parent_parts:
                        cur = f"{cur}/{seg}" if cur else seg
                        try:
                            await client.mkdir(cur)
                        except CloudError as exc:
                            skipped.append({
                                "path": name,
                                "reason": f"mkdir {cur}: {exc}",
                            })
                            cur = None  # type: ignore[assignment]
                            break
                    if cur is None:
                        continue

                try:
                    data = zf.read(m)
                except (zipfile.BadZipFile, OSError) as exc:
                    skipped.append({"path": name, "reason": str(exc)})
                    continue

                try:
                    await client.write(target, data, overwrite=overwrite)
                except CloudQuotaExceeded:
                    skipped.append({"path": name, "reason": "quota_exceeded"})
                    continue
                except CloudError as exc:
                    skipped.append({"path": name, "reason": str(exc)})
                    continue
                extracted.append(target)
    finally:
        spool.close()

    await increment_tool_usage(redis, tid, "fetch", plan=plan)
    record_tool_call(
        tool="cloud_extract",
        outcome="ok",
        latency_s=_t.monotonic() - _start,
        user_id=user_id,
    )
    log.info(
        "tool_executor.cloud_extract.ok",
        user_id=user_id,
        zip_path=zip_path,
        dest=dest or "/",
        extracted=len(extracted),
        skipped=len(skipped),
    )
    return {
        "ok": True,
        "zip_path": zip_path,
        "dest": dest or "/",
        "extracted": extracted,
        "extracted_count": len(extracted),
        "skipped": skipped,
        "total_uncompressed": total_uncompressed,
    }


async def execute_cloud_delete(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.cloud.nextcloud import CloudError, CloudNotFound

    path = args.get("path")
    if not isinstance(path, str) or not path.strip():
        return {"error": "invalid_arguments", "reason": "path is required"}

    client, err = await _cloud_open(
        user_id=user_id, session_factory=session_factory, settings=settings, redis=redis,
    )
    if err is not None:
        return err
    try:
        await client.delete(path)
    except CloudNotFound:
        return {"error": "not_found", "path": path}
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}
    return {"ok": True, "path": path}


async def execute_cloud_search(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    """Recursive filename substring match — the shipped Nextcloud doesn't
    have ``files_fulltextsearch`` enabled, so we walk PROPFIND
    breadth-first up to a fixed depth and collect matches client-side.
    """
    from kycai.cloud.nextcloud import CloudError

    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return {"error": "invalid_arguments", "reason": "query is required"}
    needle = query.strip().lower()
    cap = max(1, min(int(args.get("max_results") or 20), 50))

    client, err = await _cloud_open(
        user_id=user_id, session_factory=session_factory, settings=settings, redis=redis,
    )
    if err is not None:
        return err

    matches: list[dict[str, Any]] = []
    visited = 0
    queue: list[str] = [""]
    seen: set[str] = set()
    # Hard depth/visit cap to bound the walk on huge trees.
    while queue and len(matches) < cap and visited < 500:
        cur = queue.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        try:
            entries = await client.list_dir(cur)
        except CloudError:
            continue
        visited += 1
        for e in entries:
            name = e.path.rsplit("/", 1)[-1]
            if needle in name.lower():
                matches.append(
                    {
                        "path": e.path,
                        "is_dir": e.is_dir,
                        "size_bytes": e.size,
                    }
                )
                if len(matches) >= cap:
                    break
            if e.is_dir:
                queue.append(e.path)
    return {
        "ok": True,
        "query": query,
        "matches": matches,
        "count": len(matches),
        "scanned_dirs": visited,
    }


# --- micro_* executors -----------------------------------------------------


async def _micro_open(
    *,
    user_id: str,
    session_factory: Any,
    redis: Any = None,
) -> tuple[int | None, dict[str, Any] | None]:
    """Resolve user → plan → eligibility for the microsandbox.

    Returns ``(tid, error_dict)``. Same shape as :func:`_cloud_open`.
    """
    if session_factory is None:
        return None, {
            "error": "service_unavailable",
            "reason": "microsandbox handlers wiring missing in caller",
        }
    if not user_id.startswith("tg:"):
        return None, {
            "error": "invalid_arguments",
            "reason": "micro tools require a Telegram user context",
        }
    try:
        tid = int(user_id[3:])
    except ValueError:
        return None, {"error": "invalid_arguments", "reason": "malformed user_id"}

    from kycai.cloud.provisioning import is_eligible
    from kycai.db.queries import get_user_plan
    from kycai.profile.service import get_or_create_user

    async with session_factory() as session:
        await get_or_create_user(session, tid)
        plan = await get_user_plan(session, redis, tid)
    if not is_eligible(plan):
        return None, {
            "error": "ineligible",
            "reason": (
                "microsandbox is available on the enterprise tier — "
                "apologise to the user and stop."
            ),
        }
    return tid, None


async def execute_micro_run(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.microsandbox.runtime import (
        MicroSandboxError,
        exec_command,
    )
    from kycai.microsandbox.profile import EXEC_TIMEOUT_SEC

    cmd = args.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return {"error": "invalid_arguments", "reason": "command is required"}
    timeout = int(args.get("timeout_s") or EXEC_TIMEOUT_SEC)
    timeout = max(1, min(timeout, EXEC_TIMEOUT_SEC))

    tid, err = await _micro_open(
        user_id=user_id, session_factory=session_factory, redis=redis,
    )
    if err is not None:
        return err
    try:
        result = await exec_command(tid, cmd, timeout=timeout)
    except MicroSandboxError as exc:
        return {"error": exc.tag, "reason": str(exc)}

    return {
        "ok": result.exit_code == 0 and not result.timed_out,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "duration_s": round(result.duration_s, 3),
        "truncated": result.truncated,
        "timed_out": result.timed_out,
    }


async def execute_micro_write(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.microsandbox.runtime import MicroSandboxError, write_file

    path = args.get("path")
    content = args.get("content")
    if not isinstance(path, str) or not path.strip():
        return {"error": "invalid_arguments", "reason": "path is required"}
    if not isinstance(content, str):
        return {"error": "invalid_arguments", "reason": "content must be a string"}

    tid, err = await _micro_open(
        user_id=user_id, session_factory=session_factory, redis=redis,
    )
    if err is not None:
        return err
    try:
        written = await write_file(tid, path, content.encode("utf-8"))
    except MicroSandboxError as exc:
        return {"error": exc.tag, "reason": str(exc)}
    return {"ok": True, "path": path, "size_bytes": written}


async def execute_micro_read(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.microsandbox.runtime import MicroSandboxError, read_file

    path = args.get("path")
    if not isinstance(path, str) or not path.strip():
        return {"error": "invalid_arguments", "reason": "path is required"}

    tid, err = await _micro_open(
        user_id=user_id, session_factory=session_factory, redis=redis,
    )
    if err is not None:
        return err
    try:
        blob = await read_file(tid, path)
    except MicroSandboxError as exc:
        return {"error": exc.tag, "reason": str(exc)}

    from kycai.telegram.file_processing import dispatch_extract

    extracted = dispatch_extract(None, blob, path)
    if extracted is None:
        # Plain UTF-8 text fallback for non-extractable content (most
        # likely a binary file the user didn't intend to read this way).
        try:
            extracted = blob.decode("utf-8")
        except UnicodeDecodeError:
            return {
                "error": "unsupported_format",
                "path": path,
                "size_bytes": len(blob),
            }
    return {"ok": True, "path": path, "size_bytes": len(blob), "text": extracted}


async def execute_micro_ls(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.microsandbox.runtime import MicroSandboxError, list_dir

    path = args.get("path") or ""
    if not isinstance(path, str):
        return {"error": "invalid_arguments", "reason": "path must be a string"}

    tid, err = await _micro_open(
        user_id=user_id, session_factory=session_factory, redis=redis,
    )
    if err is not None:
        return err
    try:
        entries = await list_dir(tid, path)
    except MicroSandboxError as exc:
        return {"error": exc.tag, "reason": str(exc)}
    return {"ok": True, "path": path, "entries": entries, "count": len(entries)}


async def execute_micro_status(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    from kycai.microsandbox.runtime import MicroSandboxError, status

    tid, err = await _micro_open(
        user_id=user_id, session_factory=session_factory, redis=redis,
    )
    if err is not None:
        return err
    try:
        st = await status(tid)
    except MicroSandboxError as exc:
        return {"error": exc.tag, "reason": str(exc)}
    return {
        "ok": True,
        "running": st.running,
        "container": st.container_name,
        "started_at": st.started_at.isoformat() if st.started_at else None,
        "workspace_used_bytes": st.workspace_bytes,
        "workspace_quota_bytes": st.workspace_quota_bytes,
        "cpu_quota": st.cpu_quota,
        "memory_bytes": st.memory_bytes,
    }


# --- cross-surface byte-perfect transfer (Phase F.6) --------------------
#
# ``cloud_to_micro`` and ``micro_to_cloud`` move a file between the two
# user-facing storage surfaces *without* round-tripping the bytes through
# the LLM as a tool-call argument. This is the only correct way to copy
# anything bigger than a few KB or anything binary (xlsx, png, zip, …).
# The previous prescription — ``cloud_read`` → ``micro_write(content=…)``
# — turned the LLM into a lossy bytes carrier: 28 KB CSVs came out at
# 1.6 KB, and on bad days the LLM hallucinated a plausible body instead
# of echoing the actual one.


async def execute_cloud_to_micro(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    """Copy ``cloud_path`` from the user's cloud storage straight into
    ``micro_path`` inside their microsandbox /workspace, byte-perfect.
    No LLM round-trip — this is what to use when the user says "положи
    файл из облака в микро" / "перекинь / закинь в микро / в /workspace"."""
    import hashlib

    from kycai.cloud.nextcloud import CloudError, CloudNotFound
    from kycai.microsandbox.runtime import MicroSandboxError, write_file

    cloud_path = args.get("cloud_path") or args.get("src")
    micro_path = args.get("micro_path") or args.get("dst") or cloud_path
    if not isinstance(cloud_path, str) or not cloud_path.strip():
        return {"error": "invalid_arguments", "reason": "cloud_path is required"}
    if not isinstance(micro_path, str) or not micro_path.strip():
        return {"error": "invalid_arguments", "reason": "micro_path is required"}

    client, c_err = await _cloud_open(
        user_id=user_id, session_factory=session_factory,
        settings=settings, redis=redis,
    )
    if c_err is not None:
        return c_err
    tid, m_err = await _micro_open(
        user_id=user_id, session_factory=session_factory, redis=redis,
    )
    if m_err is not None:
        return m_err

    try:
        blob = await client.read(cloud_path)
    except CloudNotFound:
        return {"error": "not_found", "path": cloud_path}
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}

    try:
        written = await write_file(tid, micro_path, blob)
    except MicroSandboxError as exc:
        return {"error": exc.tag, "reason": str(exc)}

    return {
        "ok": True,
        "cloud_path": cloud_path,
        "micro_path": micro_path,
        "size_bytes": written,
        "sha256": hashlib.sha256(blob).hexdigest(),
    }


async def execute_micro_to_cloud(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    """Copy ``micro_path`` from the user's microsandbox /workspace into
    ``cloud_path`` in their cloud storage, byte-perfect."""
    import hashlib

    from kycai.cloud.nextcloud import (
        CloudError,
        CloudQuotaExceeded,
        _normalize_path,
    )
    from kycai.microsandbox.runtime import MicroSandboxError, read_file

    micro_path = args.get("micro_path") or args.get("src")
    cloud_path = args.get("cloud_path") or args.get("dst") or micro_path
    if not isinstance(micro_path, str) or not micro_path.strip():
        return {"error": "invalid_arguments", "reason": "micro_path is required"}
    if not isinstance(cloud_path, str) or not cloud_path.strip():
        return {"error": "invalid_arguments", "reason": "cloud_path is required"}

    try:
        normalized = _normalize_path(cloud_path)
    except CloudError as exc:
        return {"error": "invalid_arguments", "reason": str(exc)}

    client, c_err = await _cloud_open(
        user_id=user_id, session_factory=session_factory,
        settings=settings, redis=redis,
    )
    if c_err is not None:
        return c_err
    tid, m_err = await _micro_open(
        user_id=user_id, session_factory=session_factory, redis=redis,
    )
    if m_err is not None:
        return m_err

    try:
        blob = await read_file(tid, micro_path)
    except MicroSandboxError as exc:
        return {"error": exc.tag, "reason": str(exc)}

    try:
        written = await client.write(normalized, blob)
    except CloudQuotaExceeded as exc:
        return {"error": "quota_exceeded", "reason": str(exc)}
    except CloudError as exc:
        return {"error": "build_failed", "reason": str(exc)}

    return {
        "ok": True,
        "micro_path": micro_path,
        "cloud_path": normalized,
        "size_bytes": written,
        "sha256": hashlib.sha256(blob).hexdigest(),
    }


# --- chat_recall executor (Phase 16) -------------------------------------


async def execute_chat_recall(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any = None,
    settings: Any = None,
    **_: Any,
) -> dict[str, Any]:
    """FTS over the user's active chat + 20 nearest neighbour chats.
    Returns matching snippets so the LLM can answer questions like
    'we discussed this before, what was it'."""
    if session_factory is None:
        return {
            "error": "service_unavailable",
            "reason": "chat_recall wiring missing in caller",
        }
    if not user_id.startswith("tg:"):
        return {
            "error": "invalid_arguments",
            "reason": "chat_recall requires a Telegram user context",
        }
    try:
        tid = int(user_id[3:])
    except ValueError:
        return {"error": "invalid_arguments", "reason": "malformed user_id"}

    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return {"error": "invalid_arguments", "reason": "query is required"}
    cap = max(1, min(int(args.get("max_results") or 10), 20))

    from kycai.chats.repository import recall_search

    try:
        async with session_factory() as session:
            hits = await recall_search(
                session, tid, query, max_results=cap,
            )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "tool_executor.chat_recall.failed",
            user_id=user_id, error=str(exc),
        )
        return {"error": "service_unavailable", "reason": str(exc)}

    return {
        "ok": True,
        "query": query,
        "count": len(hits),
        "hits": [
            {
                "chat_title": h.chat_title or "(без названия)",
                "is_current_chat": h.is_current_chat,
                "role": h.role,
                "content": h.content[:1000],
                "created_at": h.created_at.isoformat(),
            }
            for h in hits
        ],
    }


TOOL_EXECUTORS: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "web_search": execute_web_search,
    "web_fetch": execute_web_fetch,
    "weather_fetch": execute_weather_fetch,
    "build_file": execute_file_build,
    "cloud_list": execute_cloud_list,
    "cloud_read": execute_cloud_read,
    "cloud_write": execute_cloud_write,
    "cloud_save_attachment": execute_cloud_save_attachment,
    "cloud_delete": execute_cloud_delete,
    "cloud_search": execute_cloud_search,
    "cloud_archive": execute_cloud_archive,
    "cloud_extract": execute_cloud_extract,
    "micro_run": execute_micro_run,
    "micro_write": execute_micro_write,
    "micro_read": execute_micro_read,
    "micro_ls": execute_micro_ls,
    "micro_status": execute_micro_status,
    "cloud_to_micro": execute_cloud_to_micro,
    "micro_to_cloud": execute_micro_to_cloud,
    "chat_recall": execute_chat_recall,
}

# Phase I3 — cloud-integrations adapter executors (Drive in V1; I4-I6
# extend with dropbox / onedrive / box / github / slack).  Merged into
# the main table lazily so installs without the integrations package
# pay zero import cost.
try:
    from kycai.agents.integrations_tools import ALL_INTEGRATION_EXECUTORS

    TOOL_EXECUTORS.update(ALL_INTEGRATION_EXECUTORS)
except ImportError:  # pragma: no cover — only triggered in a partial install
    pass
