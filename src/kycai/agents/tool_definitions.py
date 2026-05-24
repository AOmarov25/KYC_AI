"""OpenAI-compatible tool schemas for the web-search agent (Phase 5.3).

Two tools — ``web_search`` and ``web_fetch`` — rendered as the dicts that
get passed to ``chat.completions.create(tools=[...])``. Descriptions
bake in the current date and the dynamic year threshold so the LLM has
the routing guidance redundantly (system prompt in B.1 is the primary
channel; tool descriptions are belt-and-suspenders).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any


def _today(current_date: date | None) -> date:
    return current_date or datetime.now(UTC).date()


def build_web_search_tool(current_date: date | None = None) -> dict[str, Any]:
    today = _today(current_date)
    cutoff = today.year - 1
    description = (
        f"Search the web for current information. Today is {today.isoformat()}. "
        f"CALL this tool for any query about: current prices / exchange rates / "
        f"stock tickers, weather, breaking news, role holders "
        f"(current CEO / president / mayor / minister), binary release events "
        f"('did X release'), or any year earlier than {cutoff} (stale knowledge). "
        f"DO NOT call for: concept / definition / 'what is X' / 'explain how X works', "
        f"coding tasks (write / implement / refactor), historical overviews, "
        f"or pure math / logic. The common false-positive trap is substring "
        f"matching — 'новостей' inside 'напиши функцию для парсинга новостей' "
        f"is a noun in a coding request, not a news query."
    )
    return {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query. Keep concise; 3-8 words typical.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "How many results to return.",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 5,
                    },
                    "freshness": {
                        "type": "string",
                        "description": (
                            "Time window for results. Use 'day' for breaking news, "
                            "'week' for recent events, 'any' for general queries."
                        ),
                        "enum": ["any", "day", "week", "month", "year"],
                        "default": "any",
                    },
                    # No default here — if the LLM omits, we leave the backend
                    # to pick its own default. Less surface area for unusual
                    # tool_call shapes, per operator guidance.
                    "categories": {
                        "type": "string",
                        "description": (
                            "SearXNG category filter. Use 'news' for breaking news; "
                            "'it' for software/API questions; 'science' for research."
                        ),
                        "enum": ["general", "news", "science", "it"],
                    },
                },
                "required": ["query"],
            },
        },
    }


def build_web_fetch_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": (
                "Fetch a specific URL and return its markdown content via Jina Reader. "
                "Use this AFTER web_search when you need the full text of one of the "
                "result URLs. Only public http/https endpoints are allowed — "
                "private/internal URLs are rejected."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "format": "uri",
                        "description": "Absolute http:// or https:// URL.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": (
                            "Truncation limit on fetched content. Default 20000 keeps "
                            "tool output small in the conversation context; raise up "
                            "to 100000 only when you need long-form text."
                        ),
                        "minimum": 500,
                        "maximum": 100_000,
                        "default": 20_000,
                    },
                },
                "required": ["url"],
            },
        },
    }


def build_weather_fetch_tool() -> dict[str, Any]:
    """Phase 5.5 — direct weather API tool (wttr.in + Open-Meteo fallback).

    Registered ALONGSIDE web_search/web_fetch so the model can pick the
    right tool. System prompt (build_system_prompt with weather intent)
    explicitly instructs: "For weather queries, call weather_fetch
    INSTEAD of web_search + web_fetch — direct API, no HTML parsing."
    """
    return {
        "type": "function",
        "function": {
            "name": "weather_fetch",
            "description": (
                "Get current weather for a city / location. Use this INSTEAD "
                "of web_search + web_fetch for any weather, temperature, or "
                "forecast query — the HTML of yandex.ru/pogoda and gismeteo "
                "is JS-rendered and scrapes return empty numbers. "
                "Returns real-time temp_c, feels_like_c, condition, humidity, "
                "wind, source URL. Works for international cities."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "location": {
                        "type": "string",
                        "description": (
                            "City name in any language, e.g. 'Kazan', 'Москва', "
                            "'New York', 'Tokyo'. Spaces allowed."
                        ),
                    }
                },
                "required": ["location"],
            },
        },
    }


def build_spawn_subagent_tool() -> dict[str, Any]:
    """Phase C.0/C.1 — delegate planning or specialised consultation to a
    sub-agent. Sub-agents run in an isolated context and return a
    condensed result; their internal reasoning and tool calls do NOT
    enter the parent conversation.

    Registered ONLY when the caller is permitted to spawn sub-agents
    (``SUBAGENTS_ENABLED=true`` plus admin-only canary gating). The
    enum tracks the registered specialist types — extend it whenever
    a new specialist is added under ``kycai.agents.subagents.*``.

    Phase C.0 shipped ``planner``; Phase C.1 adds ``cloud_consultant``.
    """
    return {
        "type": "function",
        "function": {
            "name": "spawn_subagent",
            "description": (
                "Delegate to a specialised sub-agent. Sub-agent runs in "
                "isolated context and returns a condensed result.\n\n"
                "Available types:\n\n"
                "- planner: Decompose a complex query into 3-8 ordered "
                "steps. Use for multi-step research / multi-tool tasks "
                "where the user asks to compare/research multiple things "
                "or the task needs coordinated tool calls. Returns a JSON "
                "plan you read as a directive and execute with your own "
                "tools.\n\n"
                "- cloud_consultant: Consult a capable cloud reasoning "
                "model for a SPECIFIC knowledge gap. Use SPARINGLY when:\n"
                "  • Specialised domain (medical, legal, scientific edge "
                "cases)\n"
                "  • Very recent events post local model training cutoff\n"
                "  • Niche technical details you genuinely don't know\n"
                "  Don't use for: web-searchable facts (use web_search), "
                "general reasoning, opinions, code generation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "subagent_type": {
                        "type": "string",
                        "enum": ["planner", "cloud_consultant"],
                        "description": "Which specialist to invoke.",
                    },
                    "task": {
                        "type": "string",
                        "description": (
                            "Clear task description for the sub-agent. "
                            "For planner: full context about what the user "
                            "needs accomplished. For cloud_consultant: be "
                            "specific about THE GAP, not the whole user "
                            "query — single focused factual question."
                        ),
                    },
                },
                "required": ["subagent_type", "task"],
            },
        },
    }


def build_chat_recall_tool() -> dict[str, Any]:
    """``chat_recall`` — Phase 16. Search the user's chat history
    when the answer isn't visible in the current context, the vault,
    or cloud. Hits return excerpts plus the originating chat title
    so the LLM can cite where the user discussed something
    previously."""
    return {
        "type": "function",
        "function": {
            "name": "chat_recall",
            "description": (
                "Search the user's previous chat messages (current "
                "chat full history + 20 most-recently-used neighbour "
                "chats) for a query. Use when the user asks about "
                "something they discussed before that you don't see "
                "in the current conversation context, vault, or "
                "cloud — e.g. 'мы обсуждали с тобой X на прошлой "
                "неделе', 'remember when I told you about Y', "
                "'что я говорил про Z'. The tool returns matching "
                "snippets with chat titles and timestamps; cite "
                "them when answering."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Free-form search query. Postgres "
                            "full-text search applies — natural "
                            "phrasing works ('foo bar', 'foo -bar' "
                            "to exclude). 2-6 keywords typical."
                        ),
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Cap on returned snippets.",
                        "minimum": 1,
                        "maximum": 20,
                        "default": 10,
                    },
                },
                "required": ["query"],
            },
        },
    }


def build_micro_tools() -> list[dict[str, Any]]:
    """Tool schemas for the per-user micro-sandbox.

    Seven operations: ``micro_run`` (execute a command), ``micro_write``
    + ``micro_read`` (file IO), ``micro_ls`` (directory listing),
    ``micro_status``, plus the cross-surface byte-perfect transfers
    ``cloud_to_micro`` and ``micro_to_cloud`` (Phase F.6). Plan-gated
    to enterprise in the executor; ineligible callers receive
    ``error: "ineligible"`` and the LLM apologises.

    Path semantics: paths are relative to ``/workspace``. The runtime
    rejects ``..`` and absolute paths outside ``/workspace`` before
    any docker call.
    """
    return [
        {
            "type": "function",
            "function": {
                "name": "micro_run",
                "description": (
                    "Run a shell command inside the user's isolated "
                    "micro-sandbox (2 GB RAM, 0.01 CPU, 64 PIDs, 30 min "
                    "wall-clock cap, package-manager-only egress — "
                    "``pip install`` / ``npm install`` / ``apt-get "
                    "install`` reach pypi/npm/apt/github mirrors via "
                    "an HTTP proxy; arbitrary internet hosts are "
                    "blocked). The container persists between calls "
                    "— files written to ``/workspace`` survive "
                    "subsequent ``micro_run``s. Use this when the "
                    "user asks to: execute Python / Node / shell, "
                    "install a library and run code that needs it, "
                    "transform data, run a quick computation, query "
                    "a local SQLite DB, or anything that benefits "
                    "from a real shell. Do NOT use for: scraping "
                    "arbitrary websites (only mirror egress), long "
                    "jobs (30 min hard cap), or heavy ML / browsers. "
                    "Available on the enterprise tier."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "description": (
                                "Shell command to run via ``sh -c``. "
                                "For Python: ``python3 -c \"...\"`` "
                                "or ``python3 script.py``. The CWD "
                                "is /workspace."
                            ),
                        },
                        "timeout_s": {
                            "type": "integer",
                            "description": (
                                "Wall-clock cap, 1..1800 seconds "
                                "(up to 30 min). Defaults to 1800."
                            ),
                            "minimum": 1,
                            "maximum": 1800,
                            "default": 1800,
                        },
                    },
                    "required": ["command"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "micro_write",
                "description": (
                    "Write a text file into the user's micro-sandbox "
                    "``/workspace`` directory. Used to stage a script "
                    "or data file before ``micro_run`` executes it. "
                    "Quota: 2 GB workspace; 16 MB per write. Parent "
                    "directories are created automatically."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Path relative to /workspace. e.g. "
                                "``script.py`` or ``data/input.csv``."
                            ),
                        },
                        "content": {
                            "type": "string",
                            "description": (
                                "Text content. Binary files are not "
                                "supported through this tool — for "
                                "those, ``micro_run`` can fetch them "
                                "from cloud storage instead."
                            ),
                        },
                    },
                    "required": ["path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "micro_read",
                "description": (
                    "Read a text file from the user's micro-sandbox "
                    "``/workspace`` directory. The bot routes the "
                    "bytes through the standard text-extraction "
                    "pipeline so docx / pdf / xlsx etc. yield "
                    "readable prose just like ``cloud_read``."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "File path relative to /workspace.",
                        },
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "micro_ls",
                "description": (
                    "List the contents of a directory inside the "
                    "user's micro-sandbox ``/workspace``."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Path relative to /workspace. Empty / "
                                "omitted = workspace root."
                            ),
                            "default": "",
                        },
                    },
                    "required": [],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "micro_status",
                "description": (
                    "Report the user's micro-sandbox state — running? "
                    "started when? how many bytes of /workspace used? "
                    "Use after a long-looking turn so the user knows "
                    "their session is still warm, or before a heavy "
                    "``micro_run`` so they know how much room is left."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cloud_to_micro",
                "description": (
                    "Copy a file from the user's cloud storage straight "
                    "into their micro-sandbox ``/workspace``, "
                    "byte-perfect. Server-side stream — bytes do NOT "
                    "go through the LLM. ALWAYS use this for "
                    "transfers («перекинь / закинь / скопируй / "
                    "отправь в микро / в /workspace»); never paste "
                    "file content through ``micro_write``. Also the "
                    "only correct way to move binaries (xlsx, png, "
                    "zip, …) since ``micro_write`` is text-only. "
                    "Caps: 50 MB cloud read, 16 MB micro write, "
                    "2 GB workspace quota. Returns ``size_bytes`` + "
                    "``sha256`` of the copied bytes."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "cloud_path": {
                            "type": "string",
                            "description": (
                                "Source path in the user's cloud "
                                "(relative to their cloud root). "
                                "e.g. ``data.csv`` or "
                                "``reports/2026.xlsx``."
                            ),
                        },
                        "micro_path": {
                            "type": "string",
                            "description": (
                                "Destination path in /workspace "
                                "(relative). Defaults to "
                                "``cloud_path`` if omitted."
                            ),
                        },
                    },
                    "required": ["cloud_path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "micro_to_cloud",
                "description": (
                    "Copy a file from the user's micro-sandbox "
                    "``/workspace`` back to their cloud storage, "
                    "byte-perfect. Server-side stream — bytes do NOT "
                    "go through the LLM. Use this whenever the user "
                    "asks to save / push / sync micro output back to "
                    "cloud («сохрани в облако / выгрузи / положи "
                    "обратно»). Caps: 50 MB cloud write, cloud "
                    "quota applies. Returns ``size_bytes`` + "
                    "``sha256`` of the copied bytes."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "micro_path": {
                            "type": "string",
                            "description": (
                                "Source path in /workspace "
                                "(relative)."
                            ),
                        },
                        "cloud_path": {
                            "type": "string",
                            "description": (
                                "Destination path in the user's "
                                "cloud root (relative). Defaults to "
                                "``micro_path`` if omitted."
                            ),
                        },
                    },
                    "required": ["micro_path"],
                },
            },
        },
    ]


def build_cloud_tools() -> list[dict[str, Any]]:
    """Tool schemas for the per-user encrypted Nextcloud workspace.

    These are visible to every LLM turn; the executors gate the
    actual Nextcloud calls behind the enterprise tier and return
    ``error: "ineligible"`` when the caller doesn't qualify, so the
    model can apologise politely instead of pretending to operate on
    storage that doesn't exist.

    Path semantics (across all five tools):
      * Paths are *relative* to the user's root — no leading slash,
        no ``..`` traversals.
      * An empty / missing path means "the root folder".
      * Folders use forward slashes; trailing slash is optional.
    """
    return [
        {
            "type": "function",
            "function": {
                "name": "cloud_list",
                "description": (
                    "List FILES in the user's encrypted CLOUD STORAGE "
                    "(Nextcloud). THIS IS THE ONLY TOOL TO CALL for "
                    "any phrase about storage, cloud, files, "
                    "attachments. MUST USE for: «покажи мое облако», "
                    "«что у меня в облаке», «покажи мое хранилище», "
                    "«покажи содержимое хранилища», «что в "
                    "хранилище», «мои файлы», «list my cloud / my "
                    "storage / my files», «what's in my storage / "
                    "cloud / /folder». In this product «хранилище» "
                    "ALWAYS means cloud — never vault. "
                    "DO NOT also call vault_list_notes for the same "
                    "user query — show ONLY the cloud listing. The "
                    "user explicitly DOES NOT want a combined "
                    "vault+cloud answer; they want the storage they "
                    "asked for, nothing else. "
                    "Output formatting (mandatory): render the "
                    "result as a plain emoji list, NOT a markdown "
                    "table. Format:\n"
                    "  ☁️ /<path or empty>\n"
                    "  📁 <folder>/\n"
                    "  📄 <filename> · <size_human>\n"
                    "One entry per line; folders before files; no "
                    "headers, no pipe tables, no extra commentary "
                    "after the list. "
                    "Returns directories first, then files, with "
                    "size and modification time. Available on the "
                    "enterprise tier — falls back to "
                    "``error: ineligible`` otherwise."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Folder path relative to the user's "
                                "root. Empty / omitted = root."
                            ),
                            "default": "",
                        },
                    },
                    "required": [],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cloud_read",
                "description": (
                    "Download a file from the user's cloud storage "
                    "and read its text content. The bot routes the "
                    "bytes through the same extraction pipeline used "
                    "for Telegram document uploads, so docx / pptx / "
                    "xlsx / pdf / epub / rtf / odt / html / md / txt "
                    "/ csv / json / xml all return readable text. "
                    "Use when the user references a file in their "
                    "cloud and you need its contents to answer "
                    "('summarise report.docx', 'read /notes/Q1.md', "
                    "'найди в plan.pdf …')."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Path of the file to read, relative "
                                "to the user's root."
                            ),
                        },
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cloud_write",
                "description": (
                    "Save / overwrite a NEWLY-AUTHORED file in the "
                    "user's cloud storage. Use for content that the "
                    "LLM produces in this turn (generated code, "
                    "drafted reports, freshly-built spreadsheets) — "
                    "NOT for files the user just uploaded; those go "
                    "through ``cloud_save_attachment``. For office "
                    "formats (docx, pptx, xlsx, epub, odt, pdf), "
                    "the tool builds the file from the supplied "
                    "Markdown / rows just like the ``build_file`` "
                    "tool — same content shape applies (use "
                    "``content`` for prose / Markdown, ``rows`` for "
                    "spreadsheets). For structured-text formats "
                    "(txt, md, html, json, csv, xml, rtf) "
                    "``content`` is written verbatim. For ANY OTHER "
                    "extension (.py, .sh, .ts, .sql, .yaml, .toml, "
                    ".env, Dockerfile, source code, configs, logs) "
                    "``content`` is written as UTF-8 plain text — "
                    "just pass the file body as a string. Parent "
                    "directories are created automatically. Use "
                    "when the user asks to 'save', 'put', 'upload', "
                    "'write', 'add to cloud', 'сохрани', 'положи в "
                    "облако'."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Destination path including filename "
                                "and extension, relative to root. "
                                "Parent folders are auto-created."
                            ),
                        },
                        "format": {
                            "type": "string",
                            "description": (
                                "Optional format override. If "
                                "omitted, the tool infers it from the "
                                "extension in ``path``."
                            ),
                        },
                        "content": {
                            "description": (
                                "Markdown for office formats / plain "
                                "string for text formats / "
                                "JSON-serialisable object for json."
                            ),
                        },
                        "rows": {
                            "type": "array",
                            "description": (
                                "Spreadsheet rows for xlsx / csv "
                                "(array of arrays of cell values)."
                            ),
                            "items": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                        },
                        "title": {
                            "type": "string",
                            "description": (
                                "Optional title for office formats "
                                "(used as cover heading / metadata)."
                            ),
                        },
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cloud_save_attachment",
                "description": (
                    "Save a file the user JUST UPLOADED via Telegram "
                    "directly to their cloud storage, byte-for-byte "
                    "(no rebuild, no re-encoding). Use this — NOT "
                    "``cloud_write`` — when the system message says "
                    "an attachment is available (look for "
                    "``attachment_ref=att_…``) and the user wants to "
                    "stash, archive, or upload that same file. "
                    "Typical phrasings: 'залей это в облако / в моё "
                    "облако / в хранилище', 'сохрани этот файл', "
                    "'upload to my cloud', 'put this in cloud', "
                    "'save as report.pdf'. Supports any binary "
                    "format (.zip, .db, images, archives) — the "
                    "``cloud_write`` build-from-Markdown path "
                    "cannot. The tool auto-creates parent folders."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "attachment_ref": {
                            "type": "string",
                            "description": (
                                "The ``att_…`` reference handed to "
                                "you by the system message. Must "
                                "match exactly."
                            ),
                        },
                        "target_path": {
                            "type": "string",
                            "description": (
                                "Optional destination path "
                                "(relative to cloud root). If "
                                "omitted, the original Telegram "
                                "filename is used at the root. Pass "
                                "a path like 'archive/2026/foo.pdf' "
                                "to nest into folders — they are "
                                "auto-created."
                            ),
                        },
                    },
                    "required": ["attachment_ref"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cloud_delete",
                "description": (
                    "Delete a file or folder in the user's cloud. "
                    "Folders are deleted recursively (Nextcloud "
                    "behaviour). Use only when the user explicitly "
                    "asks to remove something — never as a side "
                    "effect of another action."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Path of the file or folder to "
                                "delete, relative to the user's root."
                            ),
                        },
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cloud_search",
                "description": (
                    "Search the user's cloud for files whose name "
                    "contains *query*. Currently a recursive "
                    "filename match (Nextcloud's full-text search "
                    "requires the optional ``files_fulltextsearch`` "
                    "app, which we don't ship). Use when the user "
                    "asks 'where is …', 'найди файл про …'."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": (
                                "Substring to match against "
                                "filenames (case-insensitive)."
                            ),
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Cap on returned matches.",
                            "minimum": 1,
                            "maximum": 50,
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
                "name": "cloud_archive",
                "description": (
                    "Pack one or more files / folders from the "
                    "user's cloud into a real ZIP archive. Folders "
                    "are walked recursively. The archive is then "
                    "either delivered to the user's Telegram chat "
                    "(``deliver='chat'``) or saved back into cloud "
                    "(``deliver='cloud'``). Use this — never "
                    "``build_file`` or ``cloud_write`` — when the "
                    "user asks for a zip / архив. Caps: ≤2 GB total "
                    "uncompressed, ≤1000 entries; chat delivery is "
                    "additionally capped at 50 MB compressed."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Files and/or folders in the user's "
                                "cloud to include. Folders are "
                                "expanded recursively."
                            ),
                            "minItems": 1,
                        },
                        "deliver": {
                            "type": "string",
                            "enum": ["chat", "cloud"],
                            "description": (
                                "'chat' — send the zip as a Telegram "
                                "document attached to this turn; "
                                "'cloud' — write the zip back into "
                                "cloud at ``cloud_path``."
                            ),
                            "default": "chat",
                        },
                        "archive_name": {
                            "type": "string",
                            "description": (
                                "Filename for chat delivery (must "
                                "end in .zip; will be coerced)."
                            ),
                        },
                        "cloud_path": {
                            "type": "string",
                            "description": (
                                "Target path in cloud when "
                                "``deliver='cloud'``. Defaults to "
                                "``archive.zip`` at root."
                            ),
                        },
                    },
                    "required": ["paths"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cloud_extract",
                "description": (
                    "Extract a ZIP archive from the user's cloud "
                    "back into individual files in cloud. Path-"
                    "traversal-safe, zip-bomb guarded (rejects "
                    "entries with >100x compression ratio), and "
                    "capped at 2 GB total uncompressed / 1000 "
                    "entries. Per-entry size is bounded by the same "
                    "50 MB write cap as ``cloud_write``. Use when "
                    "the user uploads or stores a zip and asks to "
                    "распаковать / unpack / extract it."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "zip_path": {
                            "type": "string",
                            "description": (
                                "Path to the ``.zip`` file in cloud."
                            ),
                        },
                        "dest": {
                            "type": "string",
                            "description": (
                                "Destination folder in cloud. "
                                "Defaults to root (``\"\"``); folder "
                                "is auto-created."
                            ),
                            "default": "",
                        },
                        "overwrite": {
                            "type": "boolean",
                            "description": (
                                "If true, replace files that "
                                "already exist at the destination."
                            ),
                            "default": False,
                        },
                    },
                    "required": ["zip_path"],
                },
            },
        },
    ]


def build_file_build_tool() -> dict[str, Any]:
    """Build a downloadable file (docx/pptx/xlsx/epub/odt/pdf/html/md/txt/csv/json/xml/rtf)
    and ship it to the user's Telegram chat.

    The tool builds the file in memory, queues it for delivery
    alongside the chat reply, and returns the file's metadata to the
    model so it can mention what was sent. ``content`` accepts a
    Markdown string for office formats (docx / pptx / epub / odt /
    pdf) — the builder converts headings, paragraphs, lists, tables
    and code fences. For ``xlsx`` / ``csv`` use ``rows`` instead.

    Files larger than ``max_bytes`` (set by the executor — Telegram's
    cloud Bot API caps ``sendDocument`` at 50 MB) are rejected with
    ``error="too_large"`` so the model can apologise to the user.
    """
    return {
        "type": "function",
        "function": {
            "name": "build_file",
            "description": (
                "Build a downloadable file and send it to the user's "
                "chat as a Telegram document. Use when the user asks "
                "for a file (e.g. 'сделай docx', 'send xlsx', 'pptx "
                "пожалуйста', 'оформи в epub'). Supported formats: "
                "docx, pptx, xlsx, epub, odt, pdf, html, md, txt, csv, "
                "json, xml, rtf. For office text formats (docx/pptx/"
                "epub/odt/pdf) the ``content`` field takes Markdown — "
                "use # / ## headings, blank-line-separated paragraphs, "
                "bullet (-) and numbered (1.) lists, fenced code "
                "(```), and pipe tables. For pptx, separate slides "
                "with --- on its own line. For xlsx/csv use ``rows`` "
                "(an array of arrays). For json the ``content`` may "
                "be either a JSON-serialisable object or a string "
                "with valid JSON. The tool returns metadata; do NOT "
                "echo the file's contents in your reply — Telegram "
                "delivers it automatically. After calling, write a "
                "short user-facing acknowledgement only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "format": {
                        "type": "string",
                        "enum": [
                            "docx", "pptx", "xlsx", "epub", "odt", "pdf",
                            "html", "md", "txt", "csv", "json", "xml", "rtf",
                        ],
                        "description": "Output file format.",
                    },
                    "filename": {
                        "type": "string",
                        "description": (
                            "Filename including the extension. If omitted, "
                            "the tool synthesises one from the title or "
                            "format (e.g. 'document.docx')."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": (
                            "Optional document title. Used as the cover "
                            "heading for office formats and as the EPUB "
                            "metadata title."
                        ),
                    },
                    "author": {
                        "type": "string",
                        "description": (
                            "Optional author name. Used by EPUB metadata."
                        ),
                    },
                    "content": {
                        "description": (
                            "Markdown content for office formats / plain "
                            "text for txt+md+html+xml+rtf / JSON object "
                            "or JSON string for json. For pptx, separate "
                            "slides with a line of ``---``. For epub, "
                            "either a Markdown string (single chapter) "
                            "or an array of "
                            "``{title, content}`` chapter objects."
                        ),
                    },
                    "rows": {
                        "type": "array",
                        "description": (
                            "Spreadsheet rows: array of arrays of cell "
                            "values (stringified). Use the first row "
                            "for headers. Required for xlsx/csv when "
                            "``content`` is absent. For multi-sheet "
                            "xlsx pass a ``{sheets: [{name, rows}, "
                            "...]}`` object in ``content`` instead."
                        ),
                        "items": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "sheet_name": {
                        "type": "string",
                        "description": (
                            "Sheet name for single-sheet xlsx (default "
                            "'Sheet1'). Truncated to 31 chars."
                        ),
                    },
                },
                "required": ["format"],
            },
        },
    }


def get_all_tools(
    current_date: date | None = None,
    *,
    enable_subagents: bool = False,
    enable_cloud_integrations: bool = False,
) -> list[dict[str, Any]]:
    """Tool schemas, ready for ``chat.completions.create(tools=...)``.

    Always includes web_search / web_fetch / weather_fetch. The
    ``spawn_subagent`` tool is gated behind ``enable_subagents`` so the
    model cannot call it when the feature flag is off or the caller is
    outside the admin canary.  ``enable_cloud_integrations`` likewise
    hides the ``drive_*`` / ``dropbox_*`` / … tool schemas until the
    operator flips ``CLOUD_INTEGRATIONS_ENABLED=true`` — keeps prompt
    weight down on installs that aren't using the feature.
    """
    tools: list[dict[str, Any]] = [
        build_web_search_tool(current_date),
        build_web_fetch_tool(),
        build_weather_fetch_tool(),
        build_file_build_tool(),
        *build_cloud_tools(),
        *build_micro_tools(),
        build_chat_recall_tool(),
    ]
    if enable_subagents:
        tools.append(build_spawn_subagent_tool())
    if enable_cloud_integrations:
        # Lazy import — keeps the integrations package off the import
        # path for installs that don't use it.
        from kycai.agents.integrations_tools import (
            build_box_tools,
            build_drive_tools,
            build_dropbox_tools,
            build_github_tools,
            build_onedrive_tools,
            build_slack_tools,
        )
        tools.extend(build_drive_tools())
        tools.extend(build_dropbox_tools())
        tools.extend(build_onedrive_tools())
        tools.extend(build_box_tools())
        tools.extend(build_github_tools())
        tools.extend(build_slack_tools())
    return tools
