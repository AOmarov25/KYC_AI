from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _run_script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )


def test_perf_gate_warning_mode_is_non_blocking(tmp_path: Path) -> None:
    summary = tmp_path / "perf-summary.json"
    summary.write_text(json.dumps({"p95_ms": 900, "p99_ms": 1700, "error_rate": 0.01, "rps": 1}))

    proc = _run_script(
        "scripts/perf/perf_gate.py",
        "--summary",
        str(summary),
        "--p95-max",
        "500",
        "--p99-max",
        "1500",
        "--error-rate-max",
        "0.001",
        "--rps-min",
        "10",
    )

    assert proc.returncode == 0
    assert "WARN: perf gate violations:" in proc.stdout


def test_perf_gate_strict_mode_blocks_on_violation(tmp_path: Path) -> None:
    summary = tmp_path / "perf-summary.json"
    summary.write_text(json.dumps({"p95_ms": 900, "p99_ms": 1700, "error_rate": 0.01, "rps": 1}))

    proc = _run_script(
        "scripts/perf/perf_gate.py",
        "--summary",
        str(summary),
        "--p95-max",
        "500",
        "--p99-max",
        "1500",
        "--error-rate-max",
        "0.001",
        "--rps-min",
        "10",
        "--strict",
    )

    assert proc.returncode == 1
    assert "WARN: perf gate violations:" in proc.stdout


def test_slo_burn_rate_warning_mode_is_non_blocking() -> None:
    proc = _run_script(
        "scripts/slo/calc_burn_rate.py",
        "--prom-url",
        "http://127.0.0.1:9",
        "--max-burn",
        "1.0",
    )

    assert proc.returncode == 0
    assert "WARN: burn-rate query failed" in proc.stdout
    assert "warning mode" in proc.stdout


def test_slo_burn_rate_strict_mode_blocks_when_prometheus_unavailable() -> None:
    proc = _run_script(
        "scripts/slo/calc_burn_rate.py",
        "--prom-url",
        "http://127.0.0.1:9",
        "--max-burn",
        "1.0",
        "--strict",
    )

    assert proc.returncode == 1
    assert "WARN: burn-rate query failed" in proc.stdout
