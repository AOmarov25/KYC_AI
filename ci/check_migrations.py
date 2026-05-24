"""Lightweight migration contract checks for Alembic revision chain.

Implementation intentionally uses AST parsing (no module import) so it can run
in minimal CI environments without DB/alembic dependencies.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

VERSIONS_DIR = Path("src/kycai/db/alembic/versions")


def _read_migration(path: Path) -> tuple[str, str | None, bool, bool]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    revision: str | None = None
    down_revision: str | None = None
    has_upgrade = False
    has_downgrade = False

    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                    value = node.value
                    if isinstance(value, ast.Constant):
                        if target.id == "revision":
                            revision = str(value.value) if value.value is not None else None
                        else:
                            down_revision = str(value.value) if value.value is not None else None
        elif isinstance(node, ast.FunctionDef):
            if node.name == "upgrade":
                has_upgrade = True
            if node.name == "downgrade":
                has_downgrade = True

    if not revision:
        raise RuntimeError(f"missing revision in {path.name}")
    return revision, down_revision, has_upgrade, has_downgrade


def main() -> int:
    files = sorted(VERSIONS_DIR.glob("*.py"))
    if not files:
        raise RuntimeError("no migration files found")

    revisions: dict[str, str | None] = {}
    down_refs: set[str | None] = set()

    for file in files:
        revision, down_revision, has_upgrade, has_downgrade = _read_migration(file)
        if revision in revisions:
            raise RuntimeError(f"duplicate revision id: {revision}")
        if not has_upgrade or not has_downgrade:
            raise RuntimeError(f"upgrade/downgrade must be declared in {file.name}")

        revisions[revision] = down_revision
        down_refs.add(down_revision)

    heads = [rev for rev in revisions if rev not in down_refs]
    roots = [rev for rev, down in revisions.items() if down is None]

    if len(roots) != 1:
        raise RuntimeError(f"expected exactly one root migration, found {len(roots)}: {roots}")
    if len(heads) != 1:
        raise RuntimeError(f"expected exactly one head migration, found {len(heads)}: {heads}")

    missing_parent = sorted({down for down in revisions.values() if down is not None and down not in revisions})
    if missing_parent:
        raise RuntimeError(f"broken chain, missing down_revision targets: {missing_parent}")

    print(f"OK: root={roots[0]} head={heads[0]} revisions={len(revisions)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
