"""Karpathy-style three-layer vault layout (Phase 26A — 2026-04-27).

Andrej Karpathy's LLM Wiki pattern (April 2026) splits a vault into
three layers:

  1. ``raw / inbox/``      — sources the user dropped in (URLs, PDFs,
                              clipped articles). Immutable: the LLM
                              reads from them but never edits.
  2. ``wiki/{sources, entities, concepts, synthesis}/``
                            — LLM-generated pages. The LLM owns these
                              fully and updates them as new sources
                              arrive.
  3. ``CLAUDE.md`` schema   — prompt-level governance. Lives in
                              ``system_prompts._INFRA_GUARDRAIL_NUDGE``
                              and the ``vault_ingest_url`` tool's
                              follow-up nudge — not on disk.

Our existing folder column on ``user_notes`` is a single ``VARCHAR(100)``
that the Phase 10A regex constrains to lowercase alphanumeric + dash /
underscore (no slashes). So instead of multi-segment paths we use
*reserved folder names* with a ``wiki-`` prefix that fit the existing
regex unchanged. This keeps the migration small (only ``is_immutable``)
and the existing flat-folder UI intact.

Convention
----------

* ``inbox`` (== ``folder IS NULL`` per the existing legacy convention,
  AND the literal string ``inbox`` going forward — see
  ``IS_INBOX_FOLDERS`` for the union check). Set ``is_immutable=True``
  for raw-source rows in inbox so the LLM can't rewrite them.
* ``wiki-sources``     — per-source summary pages (1 per ingested URL).
* ``wiki-entities``    — people, orgs, products, places.
* ``wiki-concepts``    — ideas, frameworks, definitions.
* ``wiki-synthesis``   — comparisons, analyses, narrative reports.

Notes outside these reserved folders behave as before — the user can
still create / move / delete arbitrary notes in any folder name they
choose. The reserved set only carries semantic conventions for the
ingest pipeline and the LLM's wiki-maintenance prompts.
"""

from __future__ import annotations

from typing import Final


# ── Reserved folder names ───────────────────────────────────────────────────

INBOX: Final[str] = "inbox"
WIKI_SOURCES: Final[str] = "wiki-sources"
WIKI_ENTITIES: Final[str] = "wiki-entities"
WIKI_CONCEPTS: Final[str] = "wiki-concepts"
WIKI_SYNTHESIS: Final[str] = "wiki-synthesis"


# All reserved Wiki folders the LLM is supposed to populate.
WIKI_FOLDERS: Final[frozenset[str]] = frozenset({
    WIKI_SOURCES, WIKI_ENTITIES, WIKI_CONCEPTS, WIKI_SYNTHESIS,
})

# Folders that semantically count as "inbox" (raw-source pile).
# The historical ``NULL`` value also belongs here — see
# ``is_inbox_folder`` for the union check.
IS_INBOX_FOLDERS: Final[frozenset[str]] = frozenset({INBOX})


def is_inbox_folder(folder: str | None) -> bool:
    """``True`` when *folder* refers to the inbox layer.

    Accepts both the legacy ``None`` ("no folder") and the explicit
    ``"inbox"`` literal so callers don't need to special-case the
    historical convention.
    """
    return folder is None or folder in IS_INBOX_FOLDERS


def is_wiki_folder(folder: str | None) -> bool:
    """``True`` when *folder* names a Wiki layer the LLM owns."""
    return folder in WIKI_FOLDERS


def reserved_folders_help() -> str:
    """Human-readable summary used in the system prompt + onboarding."""
    return (
        "Vault layout (Karpathy LLM-Wiki pattern):\n"
        "  • inbox             — raw sources (immutable, ingest-only)\n"
        "  • wiki-sources      — per-source summary pages\n"
        "  • wiki-entities     — people, orgs, products, places\n"
        "  • wiki-concepts     — ideas, frameworks, definitions\n"
        "  • wiki-synthesis    — comparisons, analyses, reports"
    )


__all__ = [
    "INBOX",
    "WIKI_SOURCES",
    "WIKI_ENTITIES",
    "WIKI_CONCEPTS",
    "WIKI_SYNTHESIS",
    "WIKI_FOLDERS",
    "is_inbox_folder",
    "is_wiki_folder",
    "reserved_folders_help",
]
