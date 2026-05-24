"""Unit tests for ``cloud_archive`` and ``cloud_extract``.

Patch :func:`kycai.agents.tool_executor._cloud_open` to bypass the
database/user-resolution path and feed the executors a hand-rolled
fake Nextcloud client. Covers happy-path, limits, and zip-bomb /
path-traversal defences.
"""

from __future__ import annotations

import io
import tempfile
import zipfile
from typing import Any

import pytest

from kycai.agents import tool_executor
from kycai.agents.tool_executor import (
    _ARCHIVE_MAX_ENTRIES,
    _ARCHIVE_MAX_TOTAL_BYTES,
    _ARCHIVE_ZIP_BOMB_RATIO,
    execute_cloud_archive,
    execute_cloud_extract,
)
from kycai.cloud.nextcloud import (
    CloudError,
    CloudFile,
    CloudNotFound,
)


# ── fake redis (in-memory, just enough for quota + queue) ───────────


class _FakeRedis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.kv: dict[str, str] = {}

    async def llen(self, key: str) -> int:
        return len(self.lists.get(key, []))

    async def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    async def expire(self, key: str, ttl: int) -> bool:
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.kv[key] = value
        return True

    async def incr(self, key: str) -> int:
        v = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(v)
        return v

    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        lst = self.lists.get(key, [])
        end = stop + 1 if stop != -1 else len(lst)
        return lst[start:end]

    async def delete(self, key: str) -> int:
        existed = int(key in self.lists or key in self.kv)
        self.lists.pop(key, None)
        self.kv.pop(key, None)
        return existed


# ── fake Nextcloud client ───────────────────────────────────────────


class _FakeCloud:
    """In-memory cloud surface. ``files`` is a flat dict path→bytes;
    folders are inferred from path prefixes."""

    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        self.files: dict[str, bytes] = files or {}
        self.dirs: set[str] = set()
        self.write_log: list[tuple[str, int, bool]] = []

    def add(self, path: str, data: bytes) -> None:
        self.files[path.lstrip("/")] = data

    def _children(self, path: str) -> list[CloudFile]:
        prefix = (path.rstrip("/") + "/") if path else ""
        seen: dict[str, CloudFile] = {}
        for fp, blob in self.files.items():
            if not fp.startswith(prefix):
                continue
            rest = fp[len(prefix):]
            if "/" in rest:
                child = rest.split("/", 1)[0]
                key = f"{prefix}{child}"
                if key not in seen:
                    seen[key] = CloudFile(path=key, is_dir=True, size=0)
            else:
                seen[fp] = CloudFile(path=fp, is_dir=False, size=len(blob))
        return list(seen.values())

    async def stat(self, path: str) -> CloudFile:
        path = path.lstrip("/")
        if path in self.files:
            return CloudFile(path=path, is_dir=False, size=len(self.files[path]))
        prefix = path.rstrip("/") + "/"
        if path in self.dirs or any(fp.startswith(prefix) for fp in self.files):
            return CloudFile(path=path, is_dir=True, size=0)
        raise CloudNotFound(path)

    async def list_dir(self, path: str = "") -> list[CloudFile]:
        return self._children(path)

    async def read(self, path: str) -> bytes:
        path = path.lstrip("/")
        if path not in self.files:
            raise CloudNotFound(path)
        return self.files[path]

    async def mkdir(self, path: str) -> None:
        self.dirs.add(path.lstrip("/"))

    async def write(
        self, path: str, data: bytes, *, overwrite: bool = True,
    ) -> int:
        path = path.lstrip("/")
        if not overwrite and path in self.files:
            raise CloudError(f"file exists: {path}")
        self.files[path] = data
        self.write_log.append((path, len(data), overwrite))
        return len(data)

    async def stream_write(
        self,
        path: str,
        source: Any,
        *,
        max_bytes: int = _ARCHIVE_MAX_TOTAL_BYTES,
        overwrite: bool = True,
    ) -> int:
        if isinstance(source, (bytes, bytearray)):
            data = bytes(source)
        else:
            source.seek(0)
            data = source.read()
        return await self.write(path, data, overwrite=overwrite)

    async def stream_read(
        self, path: str, *, max_bytes: int = _ARCHIVE_MAX_TOTAL_BYTES,
    ) -> tempfile.SpooledTemporaryFile:
        path = path.lstrip("/")
        if path not in self.files:
            raise CloudNotFound(path)
        spool: tempfile.SpooledTemporaryFile = tempfile.SpooledTemporaryFile(
            max_size=64 * 1024, mode="w+b",
        )
        spool.write(self.files[path])
        spool.seek(0)
        return spool


@pytest.fixture
def patched_cloud_open(monkeypatch):
    """Return a function that, given a _FakeCloud, patches
    ``_cloud_open`` to yield it."""
    def _patch(fake: _FakeCloud) -> None:
        async def _fake_open(**_kw: Any):
            return fake, None
        monkeypatch.setattr(tool_executor, "_cloud_open", _fake_open)
        # Bypass quota gate: peek_tool_quota reads redis; our redis stub
        # has no plan key, so it uses defaults — that's fine. But we
        # also need ``increment_tool_usage`` to be a no-op so we can
        # run without a full quota schema.

        async def _noop_peek(*_a, **_kw):
            return None

        async def _noop_inc(*_a, **_kw):
            return None

        monkeypatch.setattr(tool_executor, "peek_tool_quota", _noop_peek)
        monkeypatch.setattr(tool_executor, "increment_tool_usage", _noop_inc)

    return _patch


# ── cloud_archive — happy paths ─────────────────────────────────────


@pytest.mark.asyncio
async def test_archive_chat_delivery_packs_real_zip(patched_cloud_open):
    fake = _FakeCloud()
    fake.add("a.txt", b"hello\n")
    fake.add("b.txt", b"world\n")
    patched_cloud_open(fake)

    redis = _FakeRedis()
    res = await execute_cloud_archive(
        {"paths": ["a.txt", "b.txt"], "deliver": "chat"},
        user_id="tg:42",
        redis=redis,
    )
    assert res.get("ok") is True, res
    assert res["delivery"] == "chat"
    assert res["entries"] == 2
    assert res["format"] == "zip"
    assert res["uncompressed_bytes"] == 12

    # Verify queue contains a real ZIP.
    import base64
    import json as _j
    queued = redis.lists["kycai:pending_files:tg:42"]
    assert len(queued) == 1
    item = _j.loads(queued[0])
    assert item["mime"] == "application/zip"
    blob = base64.b64decode(item["data_b64"])
    assert blob[:4] == b"PK\x03\x04"
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        names = sorted(zf.namelist())
        assert names == ["a.txt", "b.txt"]
        assert zf.read("a.txt") == b"hello\n"


@pytest.mark.asyncio
async def test_archive_cloud_delivery_writes_zip_back(patched_cloud_open):
    fake = _FakeCloud()
    fake.add("notes/q1.md", b"# Q1\n")
    fake.add("notes/q2.md", b"# Q2\n")
    patched_cloud_open(fake)

    res = await execute_cloud_archive(
        {
            "paths": ["notes"],
            "deliver": "cloud",
            "cloud_path": "backups/notes-archive",
        },
        user_id="tg:42",
        redis=_FakeRedis(),
    )
    assert res.get("ok") is True, res
    assert res["delivery"] == "cloud"
    assert res["cloud_path"] == "backups/notes-archive.zip"
    assert res["entries"] == 2

    # Real zip on disk in fake cloud.
    blob = fake.files["backups/notes-archive.zip"]
    assert blob[:4] == b"PK\x03\x04"
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        assert sorted(zf.namelist()) == ["notes/q1.md", "notes/q2.md"]


@pytest.mark.asyncio
async def test_archive_folder_recursion(patched_cloud_open):
    fake = _FakeCloud()
    fake.add("docs/2024/jan.md", b"jan\n")
    fake.add("docs/2024/feb.md", b"feb\n")
    fake.add("docs/2025/jan.md", b"jan25\n")
    fake.add("other.txt", b"x\n")
    patched_cloud_open(fake)

    res = await execute_cloud_archive(
        {"paths": ["docs"], "deliver": "chat"},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res["ok"] is True
    assert res["entries"] == 3   # 3 .md under docs/, not other.txt


# ── cloud_archive — defensive paths ─────────────────────────────────


@pytest.mark.asyncio
async def test_archive_empty_paths_rejected(patched_cloud_open):
    patched_cloud_open(_FakeCloud())
    res = await execute_cloud_archive(
        {"paths": [], "deliver": "chat"},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("error") == "invalid_arguments"


@pytest.mark.asyncio
async def test_archive_invalid_deliver(patched_cloud_open):
    patched_cloud_open(_FakeCloud())
    res = await execute_cloud_archive(
        {"paths": ["a.txt"], "deliver": "ftp"},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("error") == "invalid_arguments"
    assert "deliver" in res["reason"]


@pytest.mark.asyncio
async def test_archive_missing_path_reported(patched_cloud_open):
    fake = _FakeCloud()
    patched_cloud_open(fake)
    res = await execute_cloud_archive(
        {"paths": ["missing.txt"], "deliver": "chat"},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("error") == "empty_input"


@pytest.mark.asyncio
async def test_archive_chat_too_large_for_telegram(monkeypatch, patched_cloud_open):
    """If compressed output exceeds Telegram's 50 MB cap, the chat-
    delivery path must reject with too_large and suggest cloud."""
    # Use incompressible random data so DEFLATE can't shrink below cap.
    import os
    fake = _FakeCloud()
    fake.add("big.bin", os.urandom(40 * 1024 * 1024))
    fake.add("big2.bin", os.urandom(20 * 1024 * 1024))
    patched_cloud_open(fake)
    # Lower _MAX_FILE_BYTES so we don't actually allocate 50 MB+.
    monkeypatch.setattr(tool_executor, "_MAX_FILE_BYTES", 32 * 1024 * 1024)

    res = await execute_cloud_archive(
        {"paths": ["big.bin", "big2.bin"], "deliver": "chat"},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("error") == "too_large"
    assert "deliver='cloud'" in res["reason"]


# ── cloud_extract — happy + defensive ───────────────────────────────


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_extract_happy_path(patched_cloud_open):
    fake = _FakeCloud()
    zip_blob = _make_zip({
        "a.txt": b"alpha\n",
        "sub/b.md": b"# bee\n",
    })
    fake.add("incoming.zip", zip_blob)
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "incoming.zip", "dest": "extracted"},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("ok") is True, res
    assert sorted(res["extracted"]) == ["extracted/a.txt", "extracted/sub/b.md"]
    assert fake.files["extracted/a.txt"] == b"alpha\n"
    assert fake.files["extracted/sub/b.md"] == b"# bee\n"


@pytest.mark.asyncio
async def test_extract_path_traversal_skipped(patched_cloud_open):
    fake = _FakeCloud()
    zip_blob = _make_zip({
        "../escape.txt": b"nope\n",
        "ok.txt": b"yes\n",
    })
    fake.add("evil.zip", zip_blob)
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "evil.zip"}, user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("ok") is True
    assert res["extracted"] == ["ok.txt"]
    assert any(s["path"].endswith("escape.txt") for s in res["skipped"])
    assert "../escape.txt" not in fake.files
    assert "escape.txt" not in fake.files


@pytest.mark.asyncio
async def test_extract_absolute_path_skipped(patched_cloud_open):
    fake = _FakeCloud()
    zip_blob = _make_zip({"/etc/passwd": b"x\n", "good.txt": b"y\n"})
    fake.add("a.zip", zip_blob)
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "a.zip"}, user_id="tg:1", redis=_FakeRedis(),
    )
    assert res["ok"] is True
    # absolute paths must not appear in extracted
    assert all(not p.startswith("/") for p in res["extracted"])
    assert any(s["reason"] == "unsafe_path" for s in res["skipped"])


@pytest.mark.asyncio
async def test_extract_zip_bomb_rejected(patched_cloud_open):
    """Synthesise an entry whose uncompressed/compressed ratio is
    > 100×. A run of identical zero bytes compresses to almost nothing."""
    fake = _FakeCloud()
    payload = b"\x00" * (200 * 1024)  # 200 KB of zeros
    zip_blob = _make_zip({"bomb.bin": payload, "small.txt": b"hi\n"})
    fake.add("z.zip", zip_blob)
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "z.zip"}, user_id="tg:1", redis=_FakeRedis(),
    )
    assert res["ok"] is True
    assert res["extracted"] == ["small.txt"]
    assert any(
        s["path"] == "bomb.bin" and s["reason"].startswith("zip_bomb_ratio")
        for s in res["skipped"]
    )


@pytest.mark.asyncio
async def test_extract_not_a_zip(patched_cloud_open):
    fake = _FakeCloud()
    fake.add("fake.zip", b"this is plain text not a zip")
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "fake.zip"}, user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("error") == "not_a_zip"


@pytest.mark.asyncio
async def test_extract_missing_zip(patched_cloud_open):
    patched_cloud_open(_FakeCloud())
    res = await execute_cloud_extract(
        {"zip_path": "nope.zip"}, user_id="tg:1", redis=_FakeRedis(),
    )
    assert res.get("error") == "not_found"


@pytest.mark.asyncio
async def test_extract_overwrite_default_false(patched_cloud_open):
    fake = _FakeCloud()
    fake.add("dest/already.txt", b"existing\n")
    fake.add("a.zip", _make_zip({"already.txt": b"new\n"}))
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "a.zip", "dest": "dest"},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res["ok"] is True
    # overwrite=False → existing kept, entry skipped
    assert fake.files["dest/already.txt"] == b"existing\n"
    assert any(s["path"] == "already.txt" for s in res["skipped"])


@pytest.mark.asyncio
async def test_extract_overwrite_true(patched_cloud_open):
    fake = _FakeCloud()
    fake.add("dest/already.txt", b"existing\n")
    fake.add("a.zip", _make_zip({"already.txt": b"new\n"}))
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "a.zip", "dest": "dest", "overwrite": True},
        user_id="tg:1", redis=_FakeRedis(),
    )
    assert res["ok"] is True
    assert fake.files["dest/already.txt"] == b"new\n"


@pytest.mark.asyncio
async def test_extract_dot_dot_segment_rejected(patched_cloud_open):
    fake = _FakeCloud()
    zip_blob = _make_zip({"a/../b/escape.txt": b"x\n", "ok/c.txt": b"y\n"})
    fake.add("z.zip", zip_blob)
    patched_cloud_open(fake)

    res = await execute_cloud_extract(
        {"zip_path": "z.zip"}, user_id="tg:1", redis=_FakeRedis(),
    )
    assert res["ok"] is True
    assert res["extracted"] == ["ok/c.txt"]
    assert any(s["reason"] == "unsafe_path" for s in res["skipped"])
