"""LLM-callable vault tools — Phase 8C.

Exposed to the bot agent via OpenAI function-calling schemas.
Execution is handled by :class:`kycai.vault.tool_executor.VaultToolExecutor`.
"""
from __future__ import annotations

from typing import Any

from kycai.config.plans import get_vault_feature


VAULT_LIST_NOTES: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_list_notes",
        "description": (
            "List the user's NOTES — short text/markdown documents "
            "authored as notes. ONLY USE when the user message "
            "explicitly contains «заметка» / «заметки» / «note» / "
            "«notes». For ANY other phrasing — 'хранилище', "
            "'storage', 'files', 'облако', 'cloud', 'мои файлы' — "
            "use cloud_list, not this tool. "
            "OUTPUT (CRITICAL): the tool response includes a "
            "``formatted_text`` field — a pre-rendered listing in "
            "the exact format the user expects. You MUST reply to "
            "the user with this string verbatim, with at most a "
            "very short trailing line (≤ 1 sentence). DO NOT "
            "render the ``notes`` array yourself, DO NOT build a "
            "markdown table, DO NOT show UUIDs or revisions. "
            "Just paste ``formatted_text``. "
            "If you have not called this tool in this turn, you do "
            "not know whether notes exist — never claim «нет "
            "заметок» / «no notes» without calling the tool first."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max notes to return (1-50).",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 50,
                },
                "cursor": {
                    "type": "string",
                    "description": (
                        "Pagination cursor from a previous response (optional)."
                    ),
                },
            },
            "required": [],
        },
    },
}


VAULT_GET_NOTE: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_get_note",
        "description": (
            "Retrieve the full content of a specific note by slug or UUID. "
            "Use when the user asks to open, read, or show a specific note. "
            "Call this BEFORE vault_update_note or vault_append_note to "
            "discover the current revision number for optimistic locking."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug (e.g. 'my-notes') or UUID.",
                },
            },
            "required": ["note_id"],
        },
    },
}


VAULT_CREATE_NOTE: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_create_note",
        "description": (
            "Create a new note in the user's vault. Use when the "
            "user asks to add, create, save, or write a new note "
            "AND you already have both ``title`` and ``body`` "
            "content for it.\n"
            "CRITICAL — if the user's request lacks a title or body "
            "(e.g. they just say «создай заметку» without saying "
            "WHAT to put in it), you MUST ask them in plain text "
            "what title and content they want. DO NOT respond with "
            "pseudo-action lines like «🔍 В процессе создания…» / "
            "«Creating note…» / «One moment, drafting…» — those "
            "are forbidden because they imply an action that isn't "
            "actually happening (no tool_call was made), and the "
            "user is left waiting for a result that never arrives. "
            "Either call the tool with concrete title+body, OR ask "
            "for them — never both, never neither."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Note title (1-255 chars).",
                },
                "body": {
                    "type": "string",
                    "description": (
                        "Note body in Markdown (supports headings, lists, "
                        "code blocks, tables, [[wikilinks]] to other notes)."
                    ),
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional tags for categorization.",
                    "default": [],
                },
                "folder": {
                    "type": "string",
                    "description": (
                        "Optional folder to place the note in. "
                        "Karpathy LLM-Wiki conventions:\n"
                        "  • 'inbox' (or omit) — raw scratch / fleeting "
                        "thoughts;\n"
                        "  • 'wiki-sources' — per-source summary pages "
                        "(one per ingested URL/article);\n"
                        "  • 'wiki-entities' — people, organisations, "
                        "products, places;\n"
                        "  • 'wiki-concepts' — ideas, frameworks, "
                        "definitions;\n"
                        "  • 'wiki-synthesis' — comparisons, analyses, "
                        "narrative reports.\n"
                        "Use whichever fits; user-defined folder names "
                        "are also accepted (lowercase alphanumeric + "
                        "dash/underscore, ≤100 chars)."
                    ),
                },
            },
            "required": ["title", "body"],
        },
    },
}


VAULT_UPDATE_NOTE: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_update_note",
        "description": (
            "Replace a note's body entirely. REQUIRES expected_revision for "
            "optimistic locking. If the revision mismatches, returns a "
            "structured conflict response (status='conflict') with diff data. "
            "Use when the user asks to edit, modify, or rewrite a note."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug or UUID.",
                },
                "body": {
                    "type": "string",
                    "description": "New body content (replaces existing body).",
                },
                "expected_revision": {
                    "type": "integer",
                    "description": (
                        "Current revision number of the note. Must match the "
                        "DB. Call vault_get_note first to obtain it."
                    ),
                    "minimum": 1,
                },
            },
            "required": ["note_id", "body", "expected_revision"],
        },
    },
}


VAULT_APPEND_NOTE: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_append_note",
        "description": (
            "Append text to an existing note's body (does not replace). "
            "REQUIRES expected_revision. Use when the user asks to add to a "
            "note, append content, or continue a note."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug or UUID.",
                },
                "text": {
                    "type": "string",
                    "description": "Text to append at the end of the body.",
                },
                "expected_revision": {
                    "type": "integer",
                    "description": (
                        "Current revision number (call vault_get_note first)."
                    ),
                    "minimum": 1,
                },
            },
            "required": ["note_id", "text", "expected_revision"],
        },
    },
}


VAULT_DELETE_NOTE: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_delete_note",
        "description": (
            "Soft-delete a NOTE (moves to trash, retention per "
            "tier). One-shot — a single call deletes the note. "
            "Use when the user's request unambiguously asks to "
            "delete a specific note: «удали [заметку] X», «delete "
            "note X», «снеси заметку X». For «удали все» first "
            "list with vault_list_notes, then call vault_delete_note "
            "for each returned slug in the same turn. "
            "Result on success: {ok: true, status: 'deleted'} — "
            "you may then tell the user the note was deleted. The "
            "``confirm_token`` parameter is legacy and unused; do "
            "not pass it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug or UUID to delete.",
                },
                "confirm_token": {
                    "type": "string",
                    "description": (
                        "Confirmation token from a prior turn. Omit or pass "
                        "empty string on the first call to obtain one."
                    ),
                },
            },
            "required": ["note_id"],
        },
    },
}


VAULT_SEARCH: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_search",
        "description": (
            "Search the user's notes using hybrid semantic + keyword search. "
            "Use when the user wants to find notes about a topic. Requires "
            "Pro+ tier (free tier does not have access to this tool)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query in natural language.",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of results to return (1-10).",
                    "default": 5,
                    "minimum": 1,
                    "maximum": 10,
                },
            },
            "required": ["query"],
        },
    },
}


VAULT_MOVE_NOTE: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_move_note",
        "description": (
            "Move a note to a different flat folder in the user's vault. "
            "Folders are single-level (no nesting). Pass 'inbox' or an "
            "empty string to move the note back to the ungrouped inbox. "
            "Folder names must be lowercase alphanumeric with dash or "
            "underscore, 1-100 chars."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug or UUID.",
                },
                "folder": {
                    "type": "string",
                    "description": (
                        "Target folder name (flat, single level). "
                        "Use 'inbox' or '' to unset."
                    ),
                },
            },
            "required": ["note_id", "folder"],
        },
    },
}


VAULT_LIST_BACKLINKS: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_list_backlinks",
        "description": (
            "List notes that link to a given note via `[[wikilink]]` syntax. "
            "Use when the user asks 'which notes reference X?', 'what links "
            "here?', or wants to see the incoming edges of the note graph. "
            "Always call this with a specific note id/slug returned by "
            "vault_list_notes or vault_get_note."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug or UUID whose backlinks to list.",
                },
            },
            "required": ["note_id"],
        },
    },
}


VAULT_FIND_BROKEN_LINKS: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_find_broken_links",
        "description": (
            "Return outgoing `[[wikilinks]]` in the user's vault that do NOT "
            "resolve to an existing note — useful for maintenance ('show me "
            "broken links', 'what needs cleaning up?'). Each item includes "
            "the source note title and the unresolved target slug so the "
            "caller can either create the missing note or remove the link."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max broken links to return (1-50).",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 50,
                },
            },
            "required": [],
        },
    },
}


VAULT_GET_REVISION_HISTORY: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_get_revision_history",
        "description": (
            "Return the recent edit history of a note as a list of "
            "revisions (newest first). Use when the user asks 'what "
            "changed?', 'show me the history', or 'when was this last "
            "edited?'. Each entry includes revision_num, timestamp, and "
            "size. Revisions are capped per tier (free=5, pro=50, "
            "zeroclaw=100, enterprise=unlimited) — older entries may "
            "have been pruned."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug or UUID whose history to fetch.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max revisions to return (1-50).",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 50,
                },
            },
            "required": ["note_id"],
        },
    },
}


VAULT_ROLLBACK_REVISION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_rollback_revision",
        "description": (
            "Restore a note to the state captured in a past revision. "
            "Use when the user asks to 'undo', 'roll back', or 'revert' "
            "a note to an earlier version. The current body is "
            "automatically snapshotted first, so the rollback itself can "
            "be undone. Confirm the revision_num with the user before "
            "calling — call vault_get_revision_history first if unsure."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "Note slug or UUID to restore.",
                },
                "revision_num": {
                    "type": "integer",
                    "description": (
                        "Target revision number to restore. Must exist in "
                        "the note's history (see vault_get_revision_history)."
                    ),
                    "minimum": 1,
                },
            },
            "required": ["note_id", "revision_num"],
        },
    },
}


VAULT_INGEST_URL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_ingest_url",
        "description": (
            "Karpathy LLM-Wiki ingest pipeline (Phase 26B, 2026-04-27). "
            "Fetch a URL, store its body as an immutable raw source in "
            "the user's vault under the ``inbox`` folder, and return "
            "the captured slug + a snippet so you can synthesise wiki "
            "pages on the next iteration.\n\n"
            "Use when the user drops a URL in chat and asks you to "
            "«сохрани в базу знаний» / «добавь в second brain» / "
            "«ingest this article» / «прочитай и запомни», or when you "
            "decide a fetched article should become a permanent "
            "knowledge-base entry.\n\n"
            "AFTER ingest: synthesise 1-3 wiki pages from the captured "
            "content using ``vault_create_note`` with one of the "
            "Karpathy-reserved folders:\n"
            "  • ``wiki-sources``  — one summary per ingested URL "
            "(always create this; link back to the raw inbox source "
            "via [[<source_slug>]]);\n"
            "  • ``wiki-entities`` — one page per unique person / org / "
            "product / place mentioned;\n"
            "  • ``wiki-concepts`` — one page per definition or "
            "framework worth its own entry;\n"
            "  • ``wiki-synthesis`` — comparisons / analyses tying "
            "≥2 sources together.\n\n"
            "DO NOT try to update or delete the inbox raw note — it is "
            "marked immutable; the repository will refuse. Always link "
            "back via wikilinks instead."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": (
                        "Absolute URL to fetch. Must include the scheme "
                        "(http:// or https://). Same fetch policy as "
                        "``web_fetch`` — robots-respecting, 5 MB cap."
                    ),
                },
                "title_hint": {
                    "type": "string",
                    "description": (
                        "Optional human-readable title for the raw note. "
                        "If omitted the page's <title> or first H1 is "
                        "used; if neither is available the URL host + "
                        "path is used."
                    ),
                },
            },
            "required": ["url"],
        },
    },
}


ALL_VAULT_TOOLS: list[dict[str, Any]] = [
    VAULT_LIST_NOTES,
    VAULT_GET_NOTE,
    VAULT_CREATE_NOTE,
    VAULT_UPDATE_NOTE,
    VAULT_APPEND_NOTE,
    VAULT_DELETE_NOTE,
    VAULT_SEARCH,
    VAULT_MOVE_NOTE,
    VAULT_LIST_BACKLINKS,
    VAULT_FIND_BROKEN_LINKS,
    VAULT_GET_REVISION_HISTORY,
    VAULT_ROLLBACK_REVISION,
    VAULT_INGEST_URL,
]


TOOL_ACL: dict[str, list[str]] = {
    "vault_list_notes": ["crud"],
    "vault_get_note": ["crud"],
    "vault_create_note": ["crud"],
    "vault_update_note": ["crud"],
    "vault_append_note": ["crud"],
    "vault_delete_note": ["crud"],
    "vault_search": ["crud", "rag"],
    "vault_move_note": ["crud"],
    "vault_list_backlinks": ["crud"],
    "vault_find_broken_links": ["crud"],
    "vault_get_revision_history": ["crud"],
    "vault_rollback_revision": ["crud"],
    "vault_ingest_url": ["crud"],
}


def get_tools_for_plan(plan: str) -> list[dict[str, Any]]:
    """Return the list of tool schemas available to a given plan.

    The filter applies :data:`TOOL_ACL`: a tool is exposed only when every
    required vault feature flag is true for the plan.
    """
    allowed: list[dict[str, Any]] = []
    for tool in ALL_VAULT_TOOLS:
        name = tool["function"]["name"]
        required_features = TOOL_ACL.get(name, [])
        if all(get_vault_feature(plan, f) for f in required_features):
            allowed.append(tool)
    return allowed


__all__ = [
    "ALL_VAULT_TOOLS",
    "TOOL_ACL",
    "VAULT_APPEND_NOTE",
    "VAULT_CREATE_NOTE",
    "VAULT_DELETE_NOTE",
    "VAULT_FIND_BROKEN_LINKS",
    "VAULT_GET_NOTE",
    "VAULT_INGEST_URL",
    "VAULT_LIST_BACKLINKS",
    "VAULT_LIST_NOTES",
    "VAULT_MOVE_NOTE",
    "VAULT_SEARCH",
    "VAULT_UPDATE_NOTE",
    "get_tools_for_plan",
]
