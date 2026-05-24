"""3-way merge for vault notes — Phase 8C (variant C).

When an update detects a revision conflict, the caller passes the user's
new body and the current DB body into :func:`three_way_merge`. If the two
changesets modify DIFFERENT line ranges, we auto-merge by applying both
patches; if they overlap, we surface the conflict to the user via the
Telegram diff UI.

Limitation: Phase 8 does not persist historical revisions, so we use the
current stored body as the ``base`` approximation. This means our merge
can only auto-resolve changes that are line-disjoint w.r.t. the current
state; true 3-way merges across several revisions of divergence are
Phase 9 work (revision history).
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field


@dataclass
class MergeResult:
    merged: bool
    content: str
    conflict_hunks: list[tuple[str, str]] = field(default_factory=list)

    @classmethod
    def success(cls, content: str) -> "MergeResult":
        return cls(merged=True, content=content, conflict_hunks=[])

    @classmethod
    def conflict(
        cls,
        user_version: str,
        hunks: list[tuple[str, str]],
    ) -> "MergeResult":
        return cls(merged=False, content=user_version, conflict_hunks=hunks)


def _ranges_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Half-open range overlap check — [a0, a1) vs [b0, b1).

    Adjacency (a1 == b0) is NOT an overlap; two patches that edit touching
    but disjoint line spans still auto-merge cleanly.
    """
    return not (a[1] <= b[0] or b[1] <= a[0])


def three_way_merge(
    base: str,
    user_version: str,
    current_version: str,
) -> MergeResult:
    """Attempt a line-based 3-way merge.

    If ``user_version`` and ``current_version`` both modify the same base
    line range, return a conflict carrying the original ``user_version``
    unchanged (caller will show the diff UI). Otherwise, apply both edit
    sets to the base and return the combined content.
    """
    base_lines = base.splitlines(keepends=True)
    user_lines = user_version.splitlines(keepends=True)
    current_lines = current_version.splitlines(keepends=True)

    # Special-case: user and current are identical — nothing to merge, just
    # accept the user content. Avoids spurious "no changes" conflict paths.
    if user_version == current_version:
        return MergeResult.success(user_version)

    user_ops = difflib.SequenceMatcher(
        None, base_lines, user_lines, autojunk=False
    ).get_opcodes()
    current_ops = difflib.SequenceMatcher(
        None, base_lines, current_lines, autojunk=False
    ).get_opcodes()

    user_edits: list[tuple[str, int, int, list[str]]] = []
    for tag, i1, i2, j1, j2 in user_ops:
        if tag != "equal":
            user_edits.append((tag, i1, i2, user_lines[j1:j2]))

    current_edits: list[tuple[str, int, int, list[str]]] = []
    for tag, i1, i2, j1, j2 in current_ops:
        if tag != "equal":
            current_edits.append((tag, i1, i2, current_lines[j1:j2]))

    # Detect overlaps in the BASE range the two edit sets touch.
    conflicts: list[tuple[str, str]] = []
    for _, ui1, ui2, _ in user_edits:
        for _, ci1, ci2, _ in current_edits:
            if _ranges_overlap((ui1, ui2), (ci1, ci2)):
                u_text = "".join(base_lines[ui1:ui2])
                c_text = "".join(base_lines[ci1:ci2])
                conflicts.append((u_text, c_text))
                break
    if conflicts:
        return MergeResult.conflict(user_version, conflicts)

    # No overlap → splice both edit sets into the base. Apply in
    # descending base-offset order so earlier edits don't shift later
    # ones' index ranges.
    combined: list[tuple[int, int, list[str]]] = [
        (i1, i2, new_lines) for _, i1, i2, new_lines in user_edits
    ] + [
        (i1, i2, new_lines) for _, i1, i2, new_lines in current_edits
    ]
    combined.sort(key=lambda e: e[0], reverse=True)

    result = list(base_lines)
    for i1, i2, new_lines in combined:
        result[i1:i2] = new_lines
    return MergeResult.success("".join(result))


def format_conflict_summary(hunks: list[tuple[str, str]]) -> str:
    """Human-readable summary of conflict hunks (plain text, no Markdown)."""
    if not hunks:
        return ""
    lines = [f"Обнаружено конфликтов: {len(hunks)}"]
    for i, (user_h, current_h) in enumerate(hunks, 1):
        lines.append(f"\nКонфликт #{i}:")
        lines.append(f"  Ваша версия: {user_h.strip()[:80]}...")
        lines.append(f"  Текущая:     {current_h.strip()[:80]}...")
    return "\n".join(lines)


__all__ = [
    "MergeResult",
    "format_conflict_summary",
    "three_way_merge",
]
