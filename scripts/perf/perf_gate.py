#!/usr/bin/env python3
"""Perf gate helper for warning/non-blocking CI mode.

Reads summary JSON (k6-like shape or custom shape):
{
  "p95_ms": 420,
  "p99_ms": 780,
  "error_rate": 0.003,
  "rps": 45
}
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--summary", required=True)
    p.add_argument("--p95-max", type=float, default=800)
    p.add_argument("--p99-max", type=float, default=1200)
    p.add_argument("--error-rate-max", type=float, default=0.01)
    p.add_argument("--rps-min", type=float, default=10)
    p.add_argument("--strict", action="store_true")
    args = p.parse_args()

    data = json.loads(Path(args.summary).read_text(encoding="utf-8"))
    p95 = float(data.get("p95_ms", 0))
    p99 = float(data.get("p99_ms", 0))
    error_rate = float(data.get("error_rate", 0))
    rps = float(data.get("rps", 0))

    failures: list[str] = []
    if p95 > args.p95_max:
        failures.append(f"p95_ms={p95} > {args.p95_max}")
    if p99 > args.p99_max:
        failures.append(f"p99_ms={p99} > {args.p99_max}")
    if error_rate > args.error_rate_max:
        failures.append(f"error_rate={error_rate} > {args.error_rate_max}")
    if rps < args.rps_min:
        failures.append(f"rps={rps} < {args.rps_min}")

    print(
        "Perf summary:",
        json.dumps(
            {
                "p95_ms": p95,
                "p99_ms": p99,
                "error_rate": error_rate,
                "rps": rps,
                "strict": args.strict,
            },
            ensure_ascii=False,
        ),
    )

    if not failures:
        print("OK: perf gate passed")
        return 0

    print("WARN: perf gate violations:")
    for item in failures:
        print(f" - {item}")

    return 1 if args.strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
