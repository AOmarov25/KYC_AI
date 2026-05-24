"""LLM tool definitions + executors for cloud integrations
(``drive_*``, ``dropbox_*``, …).

Living in ``kycai.agents`` rather than ``kycai.integrations`` because
tool schemas + executor signatures are agent-loop concerns; the
integrations package owns the provider API surface.

Each tool follows the existing executor convention:

    async def execute_<tool>(
        args: dict[str, Any],
        *, user_id: str, redis: Any,
        session_factory: Any | None = None,
        settings: Any | None = None,
        **_: Any,
    ) -> dict[str, Any]

Returning a dict with either ``ok: True`` + payload, or
``error: <code>`` + ``reason``.  ``error: "ineligible"`` is the
agreed-upon shape for tier-gate refusals so the model surfaces a
polite "Pro+ tier required" message rather than fabricating storage
that doesn't exist.
"""

from __future__ import annotations

from typing import Any

from kycai.integrations.adapter_factory import (
    ConnectionMissing,
    ConnectionRevoked,
    build_adapter,
)
from kycai.integrations.oauth_http import OAuthExchangeError
from kycai.integrations.provider_base import (
    CloudReadResult,
    IntegrationError,
    IntegrationUnavailable,
)


ELIGIBLE_TIERS: frozenset[str] = frozenset(
    {"pro", "max", "enterprise", "admin"}
)


# ----------------------------- tool schemas --------------------------------


def build_drive_tools() -> list[dict[str, Any]]:
    """Google Drive tool definitions — OpenAI-compatible function specs."""
    return [
        {
            "type": "function",
            "function": {
                "name": "drive_list",
                "description": (
                    "List files/folders in the user's connected Google "
                    "Drive. Requires the user to have run `/connect "
                    "gdrive` first. Returns a flat list of entries "
                    "under the given folder; pass `folder_id` to drill "
                    "into a subfolder (omit / leave empty for the "
                    "root). Pro+ tier; returns ``error: 'ineligible'`` "
                    "for free users."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "folder_id": {
                            "type": "string",
                            "description": (
                                "Drive folder id, or empty / omitted "
                                "for the user's My Drive root."
                            ),
                            "default": "",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 200,
                            "default": 50,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "drive_read",
                "description": (
                    "Read the contents of a single Google Drive file. "
                    "Google Docs / Sheets / Slides are exported as "
                    "plain text / CSV / plain text. Binary files "
                    "larger than 10MB or with non-textual MIME return "
                    "a ``binary_url`` instead of inline text."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_id": {
                            "type": "string",
                            "description": "Drive file id.",
                        },
                    },
                    "required": ["file_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "drive_search",
                "description": (
                    "Full-text search across the user's Google Drive "
                    "(excludes trashed files). Returns up to ``limit`` "
                    "matches."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Free-text query.",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 20,
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "drive_write",
                "description": (
                    "Create a new file in the user's Google Drive. "
                    "``content`` must be UTF-8 text. Set ``folder_id`` "
                    "to put the file under a specific folder, or "
                    "leave it empty for My Drive root."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "File name including extension.",
                        },
                        "content": {
                            "type": "string",
                            "description": "UTF-8 text content.",
                        },
                        "folder_id": {
                            "type": "string",
                            "default": "",
                        },
                        "mime_type": {
                            "type": "string",
                            "description": (
                                "Optional MIME type — defaults to "
                                "text/plain or sniffed from extension."
                            ),
                            "default": "",
                        },
                    },
                    "required": ["name", "content"],
                },
            },
        },
    ]


# ----------------------------- helpers -------------------------------------


def _ineligible(reason: str) -> dict[str, Any]:
    return {"error": "ineligible", "reason": reason}


def _disabled() -> dict[str, Any]:
    return {
        "error": "disabled",
        "reason": (
            "cloud_integrations_enabled=false — admin must flip the "
            "feature flag before integrations can be used"
        ),
    }


async def _tier_ok(
    session_factory: Any, redis: Any, user_id: str
) -> tuple[bool, str]:
    """Pro+ tier gate.  Returns ``(ok, plan_label)``."""
    from kycai.db.queries import get_user_plan
    try:
        tid = int(user_id)
    except (TypeError, ValueError):
        return False, "unknown"
    async with session_factory() as session:
        plan = await get_user_plan(session, redis, tid)
    return plan in ELIGIBLE_TIERS, plan


_PROVIDER_DISPLAY: dict[str, str] = {
    "gdrive": "Google Drive",
    "dropbox": "Dropbox",
    "onedrive": "OneDrive",
    "box": "Box",
}


async def _build(
    *,
    provider: str,
    user_id: str,
    session_factory: Any,
    settings: Any,
) -> tuple[Any | None, dict[str, Any] | None]:
    """Resolve an adapter for the calling user against ``provider``.

    Returns ``(adapter, None)`` on success or ``(None, error_dict)``
    when the user has no active connection, the connection is revoked,
    the refresh token was rejected, or the feature is off.
    """
    display = _PROVIDER_DISPLAY.get(provider, provider)
    if settings is not None and not getattr(
        settings, "cloud_integrations_enabled", False
    ):
        return None, _disabled()

    try:
        tid = int(user_id)
    except (TypeError, ValueError):
        return None, {
            "error": "invalid_user",
            "reason": "user_id is not a Telegram tid",
        }

    async with session_factory() as session:
        try:
            adapter = await build_adapter(
                session,
                user_tid=tid,
                provider=provider,
                settings=settings,
            )
        except ConnectionMissing:
            return None, {
                "error": "not_connected",
                "reason": (
                    f"User has no {display} connection. "
                    f"Suggest `/connect {provider}` in DM."
                ),
            }
        except ConnectionRevoked as exc:
            return None, {"error": "revoked", "reason": str(exc)}
        except OAuthExchangeError as exc:
            return None, {
                "error": "refresh_failed",
                "reason": (
                    f"{display} refused our refresh token: {exc}. "
                    f"Suggest /disconnect {provider} then /connect {provider}."
                ),
            }
        except IntegrationUnavailable as exc:
            return None, {"error": "unavailable", "reason": str(exc)}

    return adapter, None


# Backwards-compat alias — earlier I3 code path called ``_build_drive``.
async def _build_drive(
    *, user_id: str, session_factory: Any, settings: Any
) -> tuple[Any | None, dict[str, Any] | None]:
    return await _build(
        provider="gdrive",
        user_id=user_id,
        session_factory=session_factory,
        settings=settings,
    )


# ----------------------------- executors -----------------------------------


async def execute_drive_list(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any | None = None,
    settings: Any | None = None,
    **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Drive integration is Pro+ (current: {plan})")

    adapter, err = await _build_drive(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]

    folder_id = (args.get("folder_id") or "").strip() or None
    limit = max(1, min(int(args.get("limit") or 50), 200))
    try:
        entries = await adapter.list_resources(folder_id, limit=limit)
    except IntegrationError as exc:
        return {"error": "drive_failed", "reason": str(exc)}
    return {
        "ok": True,
        "folder_id": folder_id or "root",
        "count": len(entries),
        "entries": [
            {
                "id": e.id,
                "name": e.name,
                "is_folder": e.is_folder,
                "size_bytes": e.size_bytes,
                "mime_type": e.mime_type,
                "modified": e.modified_at.isoformat() if e.modified_at else None,
                "web_url": e.web_url,
            }
            for e in entries
        ],
    }


async def execute_drive_read(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any | None = None,
    settings: Any | None = None,
    **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Drive integration is Pro+ (current: {plan})")

    file_id = (args.get("file_id") or "").strip()
    if not file_id:
        return {"error": "invalid_arguments", "reason": "file_id required"}

    adapter, err = await _build_drive(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]

    try:
        result: CloudReadResult = await adapter.read_resource(file_id)
    except IntegrationError as exc:
        return {"error": "drive_failed", "reason": str(exc)}
    return {
        "ok": True,
        "file": {
            "id": result.file.id,
            "name": result.file.name,
            "mime_type": result.file.mime_type,
            "size_bytes": result.file.size_bytes,
            "web_url": result.file.web_url,
        },
        "text": result.text,
        "binary_url": result.binary_url,
    }


async def execute_drive_search(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any | None = None,
    settings: Any | None = None,
    **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Drive integration is Pro+ (current: {plan})")
    query = (args.get("query") or "").strip()
    if not query:
        return {"error": "invalid_arguments", "reason": "query required"}

    adapter, err = await _build_drive(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]

    limit = max(1, min(int(args.get("limit") or 20), 100))
    try:
        hits = await adapter.search(query, limit=limit)
    except IntegrationError as exc:
        return {"error": "drive_failed", "reason": str(exc)}
    return {
        "ok": True,
        "query": query,
        "count": len(hits),
        "entries": [
            {
                "id": e.id,
                "name": e.name,
                "is_folder": e.is_folder,
                "size_bytes": e.size_bytes,
                "mime_type": e.mime_type,
                "web_url": e.web_url,
            }
            for e in hits
        ],
    }


async def execute_drive_write(
    args: dict[str, Any],
    *,
    user_id: str,
    redis: Any,
    session_factory: Any | None = None,
    settings: Any | None = None,
    **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Drive integration is Pro+ (current: {plan})")

    name = (args.get("name") or "").strip()
    content = args.get("content")
    if not name or content is None:
        return {
            "error": "invalid_arguments",
            "reason": "name and content required",
        }
    if not isinstance(content, str):
        return {
            "error": "invalid_arguments",
            "reason": "content must be a UTF-8 string",
        }

    adapter, err = await _build_drive(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]

    parent_id = (args.get("folder_id") or "root").strip() or "root"
    mime_type = (args.get("mime_type") or "").strip() or None
    try:
        created = await adapter.write_resource(
            parent_id=parent_id,
            name=name,
            content=content.encode("utf-8"),
            mime_type=mime_type,
        )
    except IntegrationError as exc:
        return {"error": "drive_failed", "reason": str(exc)}
    return {
        "ok": True,
        "file": {
            "id": created.id,
            "name": created.name,
            "mime_type": created.mime_type,
            "web_url": created.web_url,
        },
    }


# ----------------------------- generic storage tools -----------------------


def _build_storage_tool_schemas(
    provider: str, display: str
) -> list[dict[str, Any]]:
    """Generate the 4 list/read/search/write tool specs for a storage
    provider so I4 can wire Dropbox / OneDrive / Box without
    copy-pasting 200 lines of nearly-identical schema JSON."""
    return [
        {
            "type": "function",
            "function": {
                "name": f"{provider}_list",
                "description": (
                    f"List files/folders in the user's connected "
                    f"{display}.  Requires `/connect {provider}` first.  "
                    "Pro+ tier."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "folder_id": {
                            "type": "string",
                            "description": (
                                f"{display}-native folder id, empty for root."
                            ),
                            "default": "",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 200,
                            "default": 50,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": f"{provider}_read",
                "description": (
                    f"Read a single file from the user's {display}.  "
                    "Text files come back inline; large or binary files "
                    "return a `binary_url` for the file-delivery path."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_id": {
                            "type": "string",
                            "description": f"{display}-native file id.",
                        },
                    },
                    "required": ["file_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": f"{provider}_search",
                "description": (
                    f"Full-text search across the user's {display}."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 20,
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": f"{provider}_write",
                "description": (
                    f"Create a new text file in the user's {display}.  "
                    "Content must be UTF-8 text."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "content": {"type": "string"},
                        "folder_id": {"type": "string", "default": ""},
                        "mime_type": {"type": "string", "default": ""},
                    },
                    "required": ["name", "content"],
                },
            },
        },
    ]


def _make_storage_executors(provider: str) -> dict[str, Any]:
    """Mint 4 executors bound to ``provider``.  Mirror of the explicit
    Drive executors above, but parameterised so the new I4 providers
    share one implementation."""

    async def _list(
        args: dict[str, Any],
        *,
        user_id: str,
        redis: Any,
        session_factory: Any | None = None,
        settings: Any | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if session_factory is None:
            return {"error": "internal", "reason": "session_factory missing"}
        ok, plan = await _tier_ok(session_factory, redis, user_id)
        if not ok:
            return _ineligible(
                f"{_PROVIDER_DISPLAY.get(provider, provider)} integration "
                f"is Pro+ (current: {plan})"
            )
        adapter, err = await _build(
            provider=provider,
            user_id=user_id,
            session_factory=session_factory,
            settings=settings,
        )
        if adapter is None:
            return err  # type: ignore[return-value]
        folder_id = (args.get("folder_id") or "").strip() or None
        limit = max(1, min(int(args.get("limit") or 50), 200))
        try:
            entries = await adapter.list_resources(folder_id, limit=limit)
        except IntegrationError as exc:
            return {"error": f"{provider}_failed", "reason": str(exc)}
        return {
            "ok": True,
            "folder_id": folder_id or "root",
            "count": len(entries),
            "entries": [
                {
                    "id": e.id,
                    "name": e.name,
                    "is_folder": e.is_folder,
                    "size_bytes": e.size_bytes,
                    "mime_type": e.mime_type,
                    "modified": (
                        e.modified_at.isoformat() if e.modified_at else None
                    ),
                    "web_url": e.web_url,
                }
                for e in entries
            ],
        }

    async def _read(
        args: dict[str, Any],
        *,
        user_id: str,
        redis: Any,
        session_factory: Any | None = None,
        settings: Any | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if session_factory is None:
            return {"error": "internal", "reason": "session_factory missing"}
        ok, plan = await _tier_ok(session_factory, redis, user_id)
        if not ok:
            return _ineligible(
                f"{_PROVIDER_DISPLAY.get(provider, provider)} integration "
                f"is Pro+ (current: {plan})"
            )
        file_id = (args.get("file_id") or "").strip()
        if not file_id:
            return {"error": "invalid_arguments", "reason": "file_id required"}
        adapter, err = await _build(
            provider=provider,
            user_id=user_id,
            session_factory=session_factory,
            settings=settings,
        )
        if adapter is None:
            return err  # type: ignore[return-value]
        try:
            result = await adapter.read_resource(file_id)
        except IntegrationError as exc:
            return {"error": f"{provider}_failed", "reason": str(exc)}
        return {
            "ok": True,
            "file": {
                "id": result.file.id,
                "name": result.file.name,
                "mime_type": result.file.mime_type,
                "size_bytes": result.file.size_bytes,
                "web_url": result.file.web_url,
            },
            "text": result.text,
            "binary_url": result.binary_url,
        }

    async def _search(
        args: dict[str, Any],
        *,
        user_id: str,
        redis: Any,
        session_factory: Any | None = None,
        settings: Any | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if session_factory is None:
            return {"error": "internal", "reason": "session_factory missing"}
        ok, plan = await _tier_ok(session_factory, redis, user_id)
        if not ok:
            return _ineligible(
                f"{_PROVIDER_DISPLAY.get(provider, provider)} integration "
                f"is Pro+ (current: {plan})"
            )
        query = (args.get("query") or "").strip()
        if not query:
            return {"error": "invalid_arguments", "reason": "query required"}
        adapter, err = await _build(
            provider=provider,
            user_id=user_id,
            session_factory=session_factory,
            settings=settings,
        )
        if adapter is None:
            return err  # type: ignore[return-value]
        limit = max(1, min(int(args.get("limit") or 20), 100))
        try:
            hits = await adapter.search(query, limit=limit)
        except IntegrationError as exc:
            return {"error": f"{provider}_failed", "reason": str(exc)}
        return {
            "ok": True,
            "query": query,
            "count": len(hits),
            "entries": [
                {
                    "id": e.id,
                    "name": e.name,
                    "is_folder": e.is_folder,
                    "size_bytes": e.size_bytes,
                    "mime_type": e.mime_type,
                    "web_url": e.web_url,
                }
                for e in hits
            ],
        }

    async def _write(
        args: dict[str, Any],
        *,
        user_id: str,
        redis: Any,
        session_factory: Any | None = None,
        settings: Any | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if session_factory is None:
            return {"error": "internal", "reason": "session_factory missing"}
        ok, plan = await _tier_ok(session_factory, redis, user_id)
        if not ok:
            return _ineligible(
                f"{_PROVIDER_DISPLAY.get(provider, provider)} integration "
                f"is Pro+ (current: {plan})"
            )
        name = (args.get("name") or "").strip()
        content = args.get("content")
        if not name or content is None:
            return {
                "error": "invalid_arguments",
                "reason": "name and content required",
            }
        if not isinstance(content, str):
            return {
                "error": "invalid_arguments",
                "reason": "content must be a UTF-8 string",
            }
        adapter, err = await _build(
            provider=provider,
            user_id=user_id,
            session_factory=session_factory,
            settings=settings,
        )
        if adapter is None:
            return err  # type: ignore[return-value]
        parent_id = (args.get("folder_id") or "root").strip() or "root"
        mime_type = (args.get("mime_type") or "").strip() or None
        try:
            created = await adapter.write_resource(
                parent_id=parent_id,
                name=name,
                content=content.encode("utf-8"),
                mime_type=mime_type,
            )
        except IntegrationError as exc:
            return {"error": f"{provider}_failed", "reason": str(exc)}
        return {
            "ok": True,
            "file": {
                "id": created.id,
                "name": created.name,
                "mime_type": created.mime_type,
                "web_url": created.web_url,
            },
        }

    return {
        f"{provider}_list": _list,
        f"{provider}_read": _read,
        f"{provider}_search": _search,
        f"{provider}_write": _write,
    }


def build_dropbox_tools() -> list[dict[str, Any]]:
    return _build_storage_tool_schemas("dropbox", "Dropbox")


def build_onedrive_tools() -> list[dict[str, Any]]:
    return _build_storage_tool_schemas("onedrive", "OneDrive")


def build_box_tools() -> list[dict[str, Any]]:
    return _build_storage_tool_schemas("box", "Box")


DROPBOX_EXECUTORS = _make_storage_executors("dropbox")
ONEDRIVE_EXECUTORS = _make_storage_executors("onedrive")
BOX_EXECUTORS = _make_storage_executors("box")


# ----------------------------- GitHub tools (collab) -----------------------


def build_github_tools() -> list[dict[str, Any]]:
    """GitHub uses specialised tools rather than the generic storage
    schema — repos / files / issues / PRs each get their own surface."""
    return [
        {
            "type": "function",
            "function": {
                "name": "github_repo_list",
                "description": (
                    "List repositories the user has read access to "
                    "(owned, collaborator, or org member).  Requires "
                    "`/connect github`.  Pro+ tier."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 30,
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "github_file_read",
                "description": (
                    "Read a file from a GitHub repo at a given ref "
                    "(branch / tag / SHA; defaults to HEAD on the "
                    "default branch).  Files larger than 10MB return "
                    "a `binary_url` instead of inline text."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "path": {"type": "string"},
                        "ref": {"type": "string", "default": ""},
                    },
                    "required": ["owner", "repo", "path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "github_file_write",
                "description": (
                    "Create or update a file in a GitHub repo via PR. "
                    "Always creates a NEW branch off the default branch, "
                    "commits the change, and opens a pull request — "
                    "direct pushes to the default branch are refused. "
                    "Returns the new PR's number + URL."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "path": {"type": "string"},
                        "content": {
                            "type": "string",
                            "description": "UTF-8 file content.",
                        },
                        "new_branch": {
                            "type": "string",
                            "description": (
                                "Branch name to create. MUST NOT match "
                                "the repo's default branch."
                            ),
                        },
                        "commit_message": {"type": "string"},
                        "pr_title": {"type": "string"},
                        "pr_body": {"type": "string", "default": ""},
                    },
                    "required": [
                        "owner",
                        "repo",
                        "path",
                        "content",
                        "new_branch",
                        "commit_message",
                        "pr_title",
                    ],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "github_issue_create",
                "description": (
                    "Open a new issue in the specified repo."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "title": {"type": "string"},
                        "body": {"type": "string", "default": ""},
                        "labels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "default": [],
                        },
                    },
                    "required": ["owner", "repo", "title"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "github_pr_list",
                "description": (
                    "List pull requests (default: open) in the repo."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "state": {
                            "type": "string",
                            "enum": ["open", "closed", "all"],
                            "default": "open",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 30,
                        },
                    },
                    "required": ["owner", "repo"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "github_pr_comment",
                "description": (
                    "Post a comment on a pull request (general PR "
                    "conversation comment, not an inline review)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "pr_number": {"type": "integer"},
                        "body": {"type": "string"},
                    },
                    "required": ["owner", "repo", "pr_number", "body"],
                },
            },
        },
    ]


async def _build_github(
    *, user_id: str, session_factory: Any, settings: Any,
) -> tuple[Any | None, dict[str, Any] | None]:
    return await _build(
        provider="github",
        user_id=user_id,
        session_factory=session_factory,
        settings=settings,
    )


async def execute_github_repo_list(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"GitHub integration is Pro+ (current: {plan})")
    adapter, err = await _build_github(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    limit = max(1, min(int(args.get("limit") or 30), 100))
    try:
        repos = await adapter.list_repos(limit=limit)
    except IntegrationError as exc:
        return {"error": "github_failed", "reason": str(exc)}
    return {
        "ok": True,
        "count": len(repos),
        "repos": [
            {
                "full_name": r.full_name,
                "default_branch": r.default_branch,
                "private": r.private,
                "description": r.description,
                "html_url": r.html_url,
            }
            for r in repos
        ],
    }


async def execute_github_file_read(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"GitHub integration is Pro+ (current: {plan})")
    owner = (args.get("owner") or "").strip()
    repo = (args.get("repo") or "").strip()
    path = (args.get("path") or "").strip()
    if not (owner and repo and path):
        return {
            "error": "invalid_arguments",
            "reason": "owner, repo, and path are required",
        }
    ref = (args.get("ref") or "").strip() or None
    adapter, err = await _build_github(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    try:
        result = await adapter.read_file(
            owner=owner, repo=repo, path=path, ref=ref
        )
    except IntegrationError as exc:
        return {"error": "github_failed", "reason": str(exc)}
    return {
        "ok": True,
        "file": {
            "id": result.file.id,
            "path": result.file.path,
            "size_bytes": result.file.size_bytes,
            "web_url": result.file.web_url,
        },
        "text": result.text,
        "binary_url": result.binary_url,
    }


async def execute_github_file_write(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    from kycai.integrations.github import GitHubProtectedBranchError

    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"GitHub integration is Pro+ (current: {plan})")

    required = ("owner", "repo", "path", "content", "new_branch",
                "commit_message", "pr_title")
    missing = [k for k in required if not (args.get(k) or "").strip()
               if isinstance(args.get(k), str)] + [
        k for k in required if k not in args
    ]
    if missing:
        return {
            "error": "invalid_arguments",
            "reason": f"missing/empty: {', '.join(missing)}",
        }

    adapter, err = await _build_github(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]

    try:
        result = await adapter.write_file_via_pr(
            owner=args["owner"],
            repo=args["repo"],
            path=args["path"],
            content=args["content"],
            new_branch=args["new_branch"],
            commit_message=args["commit_message"],
            pr_title=args["pr_title"],
            pr_body=args.get("pr_body") or None,
        )
    except GitHubProtectedBranchError as exc:
        return {"error": "protected_branch", "reason": str(exc)}
    except IntegrationError as exc:
        return {"error": "github_failed", "reason": str(exc)}
    return {"ok": True, **result}


async def execute_github_issue_create(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"GitHub integration is Pro+ (current: {plan})")
    owner = (args.get("owner") or "").strip()
    repo = (args.get("repo") or "").strip()
    title = (args.get("title") or "").strip()
    if not (owner and repo and title):
        return {
            "error": "invalid_arguments",
            "reason": "owner, repo, title required",
        }
    adapter, err = await _build_github(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    try:
        out = await adapter.create_issue(
            owner=owner,
            repo=repo,
            title=title,
            body=args.get("body") or None,
            labels=args.get("labels") or None,
        )
    except IntegrationError as exc:
        return {"error": "github_failed", "reason": str(exc)}
    return {"ok": True, **out}


async def execute_github_pr_list(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"GitHub integration is Pro+ (current: {plan})")
    owner = (args.get("owner") or "").strip()
    repo = (args.get("repo") or "").strip()
    if not (owner and repo):
        return {
            "error": "invalid_arguments",
            "reason": "owner and repo required",
        }
    adapter, err = await _build_github(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    state = (args.get("state") or "open").strip()
    limit = max(1, min(int(args.get("limit") or 30), 100))
    try:
        prs = await adapter.list_pulls(
            owner=owner, repo=repo, state=state, limit=limit
        )
    except IntegrationError as exc:
        return {"error": "github_failed", "reason": str(exc)}
    return {
        "ok": True,
        "count": len(prs),
        "pulls": [
            {
                "number": p.number,
                "title": p.title,
                "state": p.state,
                "head_branch": p.head_branch,
                "base_branch": p.base_branch,
                "html_url": p.html_url,
            }
            for p in prs
        ],
    }


async def execute_github_pr_comment(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"GitHub integration is Pro+ (current: {plan})")
    owner = (args.get("owner") or "").strip()
    repo = (args.get("repo") or "").strip()
    body = (args.get("body") or "").strip()
    pr_number = args.get("pr_number")
    if not (owner and repo and body and isinstance(pr_number, int)):
        return {
            "error": "invalid_arguments",
            "reason": "owner, repo, pr_number (int), body required",
        }
    adapter, err = await _build_github(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    try:
        out = await adapter.comment_pr(
            owner=owner, repo=repo, pr_number=int(pr_number), body=body
        )
    except IntegrationError as exc:
        return {"error": "github_failed", "reason": str(exc)}
    return {"ok": True, **out}


GITHUB_EXECUTORS: dict[str, Any] = {
    "github_repo_list": execute_github_repo_list,
    "github_file_read": execute_github_file_read,
    "github_file_write": execute_github_file_write,
    "github_issue_create": execute_github_issue_create,
    "github_pr_list": execute_github_pr_list,
    "github_pr_comment": execute_github_pr_comment,
}


# ----------------------------- Slack tools (collab) ------------------------


def build_slack_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "slack_channels",
                "description": (
                    "List Slack channels the user can read (public + "
                    "private channels they're a member of).  Requires "
                    "`/connect slack`.  Pro+ tier."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 200,
                            "default": 50,
                        }
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "slack_messages_read",
                "description": (
                    "Read the latest messages from a Slack channel."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "channel": {
                            "type": "string",
                            "description": (
                                "Channel ID (e.g. `C012345`).  Get IDs "
                                "via `slack_channels`."
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 200,
                            "default": 50,
                        },
                        "oldest_ts": {
                            "type": "string",
                            "description": (
                                "Optional Slack ts; only return messages "
                                "newer than this."
                            ),
                            "default": "",
                        },
                    },
                    "required": ["channel"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "slack_message_send",
                "description": (
                    "Send a message to a Slack channel AS THE USER (the "
                    "human who connected this workspace).  Messages are "
                    "visible to everyone in the channel — confirm with "
                    "the user before invoking on a public channel."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string"},
                        "text": {"type": "string"},
                        "thread_ts": {
                            "type": "string",
                            "description": (
                                "Optional thread ts to reply into."
                            ),
                            "default": "",
                        },
                    },
                    "required": ["channel", "text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "slack_search",
                "description": (
                    "Search messages across the user's Slack workspace."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 20,
                        },
                    },
                    "required": ["query"],
                },
            },
        },
    ]


async def _build_slack(
    *, user_id: str, session_factory: Any, settings: Any,
) -> tuple[Any | None, dict[str, Any] | None]:
    return await _build(
        provider="slack",
        user_id=user_id,
        session_factory=session_factory,
        settings=settings,
    )


async def execute_slack_channels(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Slack integration is Pro+ (current: {plan})")
    adapter, err = await _build_slack(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    limit = max(1, min(int(args.get("limit") or 50), 200))
    try:
        channels = await adapter.list_channels(limit=limit)
    except IntegrationError as exc:
        return {"error": "slack_failed", "reason": str(exc)}
    return {
        "ok": True,
        "count": len(channels),
        "channels": [
            {
                "id": c.id,
                "name": c.name,
                "is_private": c.is_private,
                "is_member": c.is_member,
                "purpose": c.purpose,
            }
            for c in channels
        ],
    }


async def execute_slack_messages_read(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Slack integration is Pro+ (current: {plan})")
    channel = (args.get("channel") or "").strip()
    if not channel:
        return {"error": "invalid_arguments", "reason": "channel required"}
    adapter, err = await _build_slack(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    limit = max(1, min(int(args.get("limit") or 50), 200))
    oldest = (args.get("oldest_ts") or "").strip() or None
    try:
        msgs = await adapter.read_messages(
            channel=channel, limit=limit, oldest_ts=oldest
        )
    except IntegrationError as exc:
        return {"error": "slack_failed", "reason": str(exc)}
    return {
        "ok": True,
        "channel": channel,
        "count": len(msgs),
        "messages": [
            {
                "ts": m.ts,
                "user": m.user,
                "text": m.text,
                "thread_ts": m.thread_ts,
            }
            for m in msgs
        ],
    }


async def execute_slack_message_send(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Slack integration is Pro+ (current: {plan})")
    channel = (args.get("channel") or "").strip()
    text = (args.get("text") or "").strip()
    if not (channel and text):
        return {
            "error": "invalid_arguments",
            "reason": "channel and text required",
        }
    adapter, err = await _build_slack(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    thread_ts = (args.get("thread_ts") or "").strip() or None
    try:
        out = await adapter.send_message(
            channel=channel, text=text, thread_ts=thread_ts
        )
    except IntegrationError as exc:
        return {"error": "slack_failed", "reason": str(exc)}
    return {"ok": True, **out}


async def execute_slack_search(
    args: dict[str, Any], *, user_id: str, redis: Any,
    session_factory: Any | None = None, settings: Any | None = None, **_: Any,
) -> dict[str, Any]:
    if session_factory is None:
        return {"error": "internal", "reason": "session_factory missing"}
    ok, plan = await _tier_ok(session_factory, redis, user_id)
    if not ok:
        return _ineligible(f"Slack integration is Pro+ (current: {plan})")
    query = (args.get("query") or "").strip()
    if not query:
        return {"error": "invalid_arguments", "reason": "query required"}
    adapter, err = await _build_slack(
        user_id=user_id, session_factory=session_factory, settings=settings,
    )
    if adapter is None:
        return err  # type: ignore[return-value]
    limit = max(1, min(int(args.get("limit") or 20), 100))
    try:
        hits = await adapter.search(query, limit=limit)
    except IntegrationError as exc:
        return {"error": "slack_failed", "reason": str(exc)}
    return {
        "ok": True,
        "query": query,
        "count": len(hits),
        "entries": [
            {
                "ts": e.id,
                "snippet": e.name,
                "channel": e.path,
                "permalink": e.web_url,
            }
            for e in hits
        ],
    }


SLACK_EXECUTORS: dict[str, Any] = {
    "slack_channels": execute_slack_channels,
    "slack_messages_read": execute_slack_messages_read,
    "slack_message_send": execute_slack_message_send,
    "slack_search": execute_slack_search,
}


# Dispatch table — picked up by ``tool_executor.TOOL_EXECUTORS`` merge.
DRIVE_EXECUTORS: dict[str, Any] = {
    "drive_list": execute_drive_list,
    "drive_read": execute_drive_read,
    "drive_search": execute_drive_search,
    "drive_write": execute_drive_write,
}

# Combined map used by tool_executor.py during initial wiring.
ALL_INTEGRATION_EXECUTORS: dict[str, Any] = {
    **DRIVE_EXECUTORS,
    **DROPBOX_EXECUTORS,
    **ONEDRIVE_EXECUTORS,
    **BOX_EXECUTORS,
    **GITHUB_EXECUTORS,
    **SLACK_EXECUTORS,
}
