#!/usr/bin/env python3
"""Compute SLO burn-rate snapshots from Prometheus API.

Safe-by-default:
- works with placeholders
- warning mode by default (never blocks CI unless --strict is passed)
"""

from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request

DEFAULT_WINDOWS = ("1h", "6h", "24h")


def _query(prom_url: str, expr: str) -> float:
    params = urllib.parse.urlencode({"query": expr})
    url = f"{prom_url.rstrip('/')}/api/v1/query?{params}"
    with urllib.request.urlopen(url, timeout=15) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload.get("data", {}).get("result", [])
    if not result:
        return 0.0
    return float(result[0]["value"][1])


def _burn_expr(window: str) -> str:
    return (
        f'(sum(rate(kycai_api_requests_total{{status=~"5..",'
        f'route!~"/health.*|/metrics|/internal/startup-report"}}[{window}]))'
        f' / clamp_min(sum(rate(kycai_api_requests_total{{'
        f'route!~"/health.*|/metrics|/internal/startup-report"}}'
        f'[{window}])), 1)) / 0.01'
    )


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--prom-url", default="http://localhost:9090")
    p.add_argument("--max-burn", type=float, default=2.0)
    p.add_argument("--strict", action="store_true")
    args = p.parse_args()

    failed = False
    for window in DEFAULT_WINDOWS:
        expr = _burn_expr(window)
        try:
            value = _query(args.prom_url, expr)
        except Exception as exc:  # pragma: no cover - network/runtime dependent
            print(f"WARN: burn-rate query failed for {window}: {exc}")
            failed = True
            continue
        print(f"window={window} burn_rate={value:.3f} threshold={args.max_burn:.3f}")
        if value > args.max_burn:
            failed = True

    if failed and args.strict:
        return 1
    if failed:
        print("WARN: SLO burn-rate threshold exceeded or unavailable (warning mode)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
