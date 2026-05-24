"""ZeroClaw dependency cache (SHA-256 pool + symlink index + LRU cleanup)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


class DependencyCache:
    def __init__(self, root: str, *, max_bytes: int = 20 * 1024 * 1024 * 1024) -> None:
        self.root = Path(root).resolve()
        self.pool = self.root / "pool"
        self.index = self.root / "index"
        self.max_bytes = max_bytes
        self.pool.mkdir(parents=True, exist_ok=True)
        self.index.mkdir(parents=True, exist_ok=True)

    def _safe_index_path(self, manager: str, package_ref: str) -> Path:
        key = package_ref.replace("/", "_").replace("\\", "_").replace("..", "_").replace(":", "_")
        if not key:
            raise ValueError("invalid package ref")
        parent = self.index / manager
        path = parent / key
        parent.mkdir(parents=True, exist_ok=True)
        if path.parent != parent:
            raise ValueError("path traversal detected")
        return path

    @staticmethod
    def sha256_bytes(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def put_bytes(self, *, manager: str, package_ref: str, content: bytes) -> Path:
        digest = self.sha256_bytes(content)
        pooled = self.pool / digest
        if not pooled.exists():
            pooled.write_bytes(content)
        idx = self._safe_index_path(manager, package_ref)
        if idx.exists() or idx.is_symlink():
            idx.unlink()
        idx.symlink_to(pooled)
        os.utime(pooled, None)
        return pooled

    def get_path(self, *, manager: str, package_ref: str) -> Path | None:
        idx = self._safe_index_path(manager, package_ref)
        if not idx.exists():
            return None
        target = idx.resolve()
        if self.pool not in target.parents and target != self.pool:
            raise ValueError("cache index escapes pool")
        os.utime(target, None)
        return target

    def cleanup_lru(self) -> int:
        files = [p for p in self.pool.iterdir() if p.is_file()]
        files.sort(key=lambda p: p.stat().st_atime)
        total = sum(p.stat().st_size for p in files)
        removed = 0
        for p in files:
            if total <= self.max_bytes:
                break
            sz = p.stat().st_size
            p.unlink(missing_ok=True)
            total -= sz
            removed += 1
        return removed
