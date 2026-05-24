"""Obsidian-style wikilink parser (Phase 10B).

Extracts ``[[slug]]`` and ``[[slug|display text]]`` references from a
note body and normalises the target via :func:`kycai.vault.paths.slugify`
so a user can write ``[[My Note]]`` and have it resolve to the
``my-note`` slug that the repository actually stored.

The parser deliberately ignores links that normalise to an empty
slug — :func:`slugify` raises on empty / whitespace-only input, and
we don't want malformed ``[[ ]]`` fragments turning into spurious
broken-link rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from kycai.vault.paths import VaultPathError, slugify

# ``[[target]]`` or ``[[target|display]]``.
#
# - ``target`` excludes ``[ ] |`` so the parser doesn't swallow
#   adjacent links or the display-text separator.
# - ``display`` excludes ``[ ]`` only (pipes inside display text are
#   allowed in Obsidian).
# - Non-greedy on both groups so a line with multiple links yields
#   each one separately rather than one span from the first ``[[``
#   to the last ``]]``.
_WIKILINK_RE: Final[re.Pattern[str]] = re.compile(
    r"\[\[([^\[\]|]+?)(?:\|([^\[\]]+?))?\]\]"
)


@dataclass(frozen=True, slots=True)
class ParsedLink:
    """One ``[[...]]`` reference extracted from a note body.

    Attributes
    ----------
    target_slug
        Slug of the target note after :func:`slugify` normalisation.
        This is what the link resolver compares against
        ``user_notes.slug`` within the same user.
    display_text
        Original text after the ``|`` in ``[[slug|display]]``, or
        ``None`` if the link was written as ``[[slug]]``. Preserved
        verbatim (no slugification) because this is what the UI will
        render.
    position
        Character offset into the source body where ``[[`` starts.
        Useful for link-highlighting in the future; not load-bearing
        for the graph itself.
    """

    target_slug: str
    display_text: str | None
    position: int


def parse_wikilinks(body: str) -> list[ParsedLink]:
    """Return every ``[[...]]`` reference found in *body*.

    Order matches source order. Duplicates are NOT deduplicated here —
    that's the indexer's job, because the unique constraint
    ``uq_note_links_source_slug`` is the authoritative dedupe surface
    (and the indexer needs a stable ordering to decide which
    ``display_text`` to keep).
    """
    if not body:
        return []

    results: list[ParsedLink] = []
    for match in _WIKILINK_RE.finditer(body):
        raw_target = match.group(1).strip()
        try:
            target_slug = slugify(raw_target)
        except VaultPathError:
            # Empty/whitespace-only inside brackets — skip silently.
            continue

        display_raw = match.group(2)
        display = display_raw.strip() if display_raw is not None else None
        # A pipe with only whitespace after it ("[[foo|  ]]") — treat
        # as no display text rather than an empty string that the UI
        # would render as a blank anchor.
        if display == "":
            display = None

        results.append(
            ParsedLink(
                target_slug=target_slug,
                display_text=display,
                position=match.start(),
            )
        )

    return results


__all__ = ["ParsedLink", "parse_wikilinks"]
