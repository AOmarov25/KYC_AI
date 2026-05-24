"""Unit tests for the cross-surface byte-perfect transfer tools
(``cloud_to_micro``, ``micro_to_cloud``) added in Phase F.6.

The whole point of these tools is that bytes do NOT pass through the
LLM as a JSON string argument — they flow directly from the cloud
client to the microsandbox runtime (and vice-versa) on the server.
That means the round-trip MUST be byte-perfect, including binary
content, very large bodies, and filenames with shell-unfriendly
characters that previously broke the lossy ``cloud_read`` →
``micro_write`` chain (e.g. ``Workout_Routine(Sheet4).csv``).
"""

from __future__ import annotations

import hashlib
import os
from typing import Any

import pytest

from kycai.agents import tool_executor
from kycai.agents.tool_executor import (
    execute_cloud_to_micro,
    execute_micro_to_cloud,
)
from kycai.cloud.nextcloud import CloudError, CloudNotFound


class _FakeCloud:
    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        self.files: dict[str, bytes] = files or {}
        self.write_log: list[tuple[str, int]] = []

    async def read(self, path: str) -> bytes:
        path = path.lstrip("/")
        if path not in self.files:
            raise CloudNotFound(path)
        return self.files[path]

    async def write(
        self, path: str, data: bytes, *, overwrite: bool = True,
    ) -> int:
        path = path.lstrip("/")
        self.files[path] = data
        self.write_log.append((path, len(data)))
        return len(data)


@pytest.fixture
def fake_cloud() -> _FakeCloud:
    return _FakeCloud()


@pytest.fixture
def micro_store() -> dict[str, bytes]:
    """In-memory backing for the patched micro write_file/read_file."""
    return {}


@pytest.fixture
def patch_surfaces(monkeypatch, fake_cloud: _FakeCloud, micro_store):
    """Wire fake cloud + in-memory micro into the executors."""
    async def _open_cloud(**_kw: Any):
        return fake_cloud, None

    async def _open_micro(**_kw: Any):
        return 12345, None

    async def _write_file(tid: int, path: str, data: bytes) -> int:
        micro_store[path] = bytes(data)
        return len(data)

    async def _read_file(tid: int, path: str) -> bytes:
        if path not in micro_store:
            raise tool_executor_micro_error("not_found", f"missing {path}")
        return micro_store[path]

    def tool_executor_micro_error(tag: str, msg: str):
        from kycai.microsandbox.runtime import MicroSandboxError
        return MicroSandboxError(tag, msg)

    monkeypatch.setattr(tool_executor, "_cloud_open", _open_cloud)
    monkeypatch.setattr(tool_executor, "_micro_open", _open_micro)

    # Patch the symbols the executor imports lazily.
    from kycai.microsandbox import runtime as micro_runtime
    monkeypatch.setattr(micro_runtime, "write_file", _write_file)
    monkeypatch.setattr(micro_runtime, "read_file", _read_file)


# ── happy-path: byte-perfect round-trip ───────────────────────────


@pytest.mark.asyncio
async def test_cloud_to_micro_byte_perfect_csv(
    patch_surfaces, fake_cloud, micro_store,
):
    """A 30 KB CSV with shell-unfriendly filename round-trips byte
    for byte. Reproduces the user-visible bug: previously this came
    out as 1.6 KB because the LLM had to echo the body as a tool-call
    argument."""
    csv_body = ("Date;Name;Session_Type;Sleep_Duration;Sleep_Score\n"
                + "2026-04-27;Alex;Run;7.5;88\n" * 1100).encode("utf-8")
    assert len(csv_body) > 28_000
    fake_cloud.files["Workout_Routine(Sheet4).csv"] = csv_body

    result = await execute_cloud_to_micro(
        {"cloud_path": "Workout_Routine(Sheet4).csv"},
        user_id="tg:931625009",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["ok"] is True
    assert result["size_bytes"] == len(csv_body)
    assert result["sha256"] == hashlib.sha256(csv_body).hexdigest()
    assert micro_store["Workout_Routine(Sheet4).csv"] == csv_body


@pytest.mark.asyncio
async def test_cloud_to_micro_handles_binary_payload(
    patch_surfaces, fake_cloud, micro_store,
):
    """Binary file (e.g. PNG) — ``cloud_read``+``micro_write`` cannot
    do this because ``micro_write`` is text-only. The new tool just
    streams bytes."""
    png = bytes.fromhex("89504E470D0A1A0A") + os.urandom(8192)
    fake_cloud.files["chart.png"] = png

    result = await execute_cloud_to_micro(
        {"cloud_path": "chart.png", "micro_path": "out/chart.png"},
        user_id="tg:1",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["ok"] is True
    assert result["micro_path"] == "out/chart.png"
    assert micro_store["out/chart.png"] == png


@pytest.mark.asyncio
async def test_micro_to_cloud_byte_perfect(
    patch_surfaces, fake_cloud, micro_store,
):
    payload = os.urandom(64 * 1024)
    micro_store["report.bin"] = payload

    result = await execute_micro_to_cloud(
        {"micro_path": "report.bin", "cloud_path": "uploads/report.bin"},
        user_id="tg:1",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["ok"] is True
    assert result["size_bytes"] == len(payload)
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()
    assert fake_cloud.files["uploads/report.bin"] == payload


@pytest.mark.asyncio
async def test_micro_to_cloud_defaults_dst_to_src(
    patch_surfaces, fake_cloud, micro_store,
):
    micro_store["data.csv"] = b"a,b,c\n1,2,3\n"

    result = await execute_micro_to_cloud(
        {"micro_path": "data.csv"},
        user_id="tg:1",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["ok"] is True
    assert fake_cloud.files["data.csv"] == b"a,b,c\n1,2,3\n"


# ── error paths ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_cloud_to_micro_missing_path(patch_surfaces):
    result = await execute_cloud_to_micro(
        {},
        user_id="tg:1",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["error"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_cloud_to_micro_not_found(
    patch_surfaces, fake_cloud,
):
    result = await execute_cloud_to_micro(
        {"cloud_path": "ghost.txt"},
        user_id="tg:1",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["error"] == "not_found"
    assert result["path"] == "ghost.txt"


@pytest.mark.asyncio
async def test_cloud_to_micro_cloud_read_error_surfaced(
    monkeypatch, micro_store,
):
    class _BrokenCloud:
        async def read(self, path: str) -> bytes:
            raise CloudError("boom")

    async def _open_cloud(**_kw: Any):
        return _BrokenCloud(), None

    async def _open_micro(**_kw: Any):
        return 1, None

    monkeypatch.setattr(tool_executor, "_cloud_open", _open_cloud)
    monkeypatch.setattr(tool_executor, "_micro_open", _open_micro)

    result = await execute_cloud_to_micro(
        {"cloud_path": "x.csv"},
        user_id="tg:1",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["error"] == "build_failed"


@pytest.mark.asyncio
async def test_micro_to_cloud_missing_src(patch_surfaces):
    result = await execute_micro_to_cloud(
        {},
        user_id="tg:1",
        redis=None,
        session_factory=object(),
        settings=object(),
    )
    assert result["error"] == "invalid_arguments"


# ── registration sanity ──────────────────────────────────────────


def test_executors_registered():
    """Both new tools are wired into the dispatch map."""
    assert "cloud_to_micro" in tool_executor.TOOL_EXECUTORS
    assert "micro_to_cloud" in tool_executor.TOOL_EXECUTORS
    assert tool_executor.TOOL_EXECUTORS["cloud_to_micro"] is execute_cloud_to_micro
    assert tool_executor.TOOL_EXECUTORS["micro_to_cloud"] is execute_micro_to_cloud


def test_tools_in_definitions():
    from kycai.agents.tool_definitions import build_micro_tools
    names = {t["function"]["name"] for t in build_micro_tools()}
    assert "cloud_to_micro" in names
    assert "micro_to_cloud" in names


def test_mutating_set_includes_transfers():
    from kycai.agents.agent_loop import _MUTATING_TOOL_NAMES
    assert "cloud_to_micro" in _MUTATING_TOOL_NAMES
    assert "micro_to_cloud" in _MUTATING_TOOL_NAMES
