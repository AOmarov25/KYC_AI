#!/usr/bin/env python3
"""One-shot hygiene pass on provisioned Grafana dashboards.

Edits are line-based so the hand-crafted inline formatting (e.g. compact
`{"list": []}` and `{"h": 8, "w": 12, "x": 0, "y": 0}`) is preserved:

- `uid` inserted after `"graphTooltip": 0,` if missing, computed from filename.
- `"datasource": {"type": "prometheus", "uid": "prometheus"},` injected as the
  first inner line of every panel block that doesn't already declare a
  datasource. Detection walks JSON structurally once, line edits apply once.

Idempotent: a second run is a no-op. Run:

    python3 scripts/grafana_dashboard_hygiene.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

DASH_DIR = Path(__file__).resolve().parent.parent / "grafana" / "dashboards"

# Exact insert strings — match the hand-written style of the other dashboards.
PANEL_DS_LINE = '      "datasource": {"type": "prometheus", "uid": "prometheus"},'


def panels_missing_datasource(dashboard: dict) -> list[str]:
    """Return titles of top-level panels that don't declare a datasource."""
    missing: list[str] = []
    for p in dashboard.get("panels", []):
        if not isinstance(p, dict):
            continue
        if "datasource" not in p or p.get("datasource") is None:
            missing.append(p.get("title", ""))
    return missing


def insert_uid(lines: list[str], uid: str) -> bool:
    """Insert a top-level `"uid": "..."` line after the first matching anchor.

    Returns True if a change was made. Anchor: the first line that is
    `  "graphTooltip": N,` at indent 2 — this matches the pattern in every
    hand-crafted dashboard in this tree.
    """
    anchor = re.compile(r'^  "graphTooltip":\s*\d+,$')
    for i, line in enumerate(lines):
        if anchor.match(line):
            lines.insert(i + 1, f'  "uid": "{uid}",')
            return True
    return False


def insert_panel_datasources(lines: list[str], titles_missing: set[str]) -> int:
    """Insert a datasource line as the first inner line of each panel whose
    title matches an entry in `titles_missing`. Returns number of insertions.
    """
    count = 0
    # A panel block starts at a line matching `    {` and is followed (within
    # a few lines) by a `      "title": "<T>"` entry at indent 6. We walk
    # forwards, find the opening, peek for the title, and if it's in the set
    # we inject the datasource line right after the opening.
    i = 0
    n = len(lines)
    while i < n:
        if lines[i] == "    {":
            # Lookahead up to 15 lines for a title we're targeting.
            title_match = None
            for j in range(i + 1, min(i + 16, n)):
                m = re.match(r'^      "title":\s*"([^"]*)"[,]?$', lines[j])
                if m:
                    title_match = m.group(1)
                    break
            if title_match and title_match in titles_missing:
                # Sanity: don't double-insert if somehow a datasource crept in.
                already = any(
                    lines[k].lstrip().startswith('"datasource"')
                    for k in range(i + 1, min(i + 25, n))
                )
                if not already:
                    lines.insert(i + 1, PANEL_DS_LINE)
                    count += 1
                    n += 1
                    # Skip past the line we just inserted.
                    i += 1
        i += 1
    return count


def process(path: Path) -> list[str]:
    text = path.read_text()
    lines = text.splitlines()

    dashboard = json.loads(text)
    changes: list[str] = []

    # uid handling.
    if not dashboard.get("uid"):
        new_uid = path.stem
        if insert_uid(lines, new_uid):
            changes.append(f"  set uid = {new_uid}")

    # Per-panel datasource handling.
    titles_missing = set(panels_missing_datasource(dashboard))
    if titles_missing:
        inserted = insert_panel_datasources(lines, titles_missing)
        if inserted:
            changes.append(f"  injected datasource on {inserted} panel(s)")

    if changes:
        new_text = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        # Re-validate as JSON before writing; abort if we broke it.
        try:
            json.loads(new_text)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path.name}: edits broke JSON ({exc})")
        path.write_text(new_text)
    return changes


def main() -> int:
    if not DASH_DIR.is_dir():
        print(f"dashboard directory missing: {DASH_DIR}", file=sys.stderr)
        return 1
    total = 0
    for path in sorted(DASH_DIR.glob("*.json")):
        changes = process(path)
        if changes:
            print(f"{path.name}:")
            for line in changes:
                print(line)
            total += len(changes)
        else:
            print(f"{path.name}: OK (no changes needed)")
    print(f"\nTotal file mutations: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
