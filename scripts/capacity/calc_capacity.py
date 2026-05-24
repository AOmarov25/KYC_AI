#!/usr/bin/env python3
"""Simple capacity calculator for code-only baseline planning."""

from __future__ import annotations

import argparse
import json
import math


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--peak-rps", type=float, required=True)
    p.add_argument("--per-pod-rps", type=float, required=True)
    p.add_argument("--safety-factor", type=float, default=1.3)
    p.add_argument("--target-cpu", type=float, default=0.7)
    args = p.parse_args()

    required = math.ceil((args.peak_rps / max(args.per_pod_rps, 0.001)) * args.safety_factor)
    result = {
        "peak_rps": args.peak_rps,
        "per_pod_rps": args.per_pod_rps,
        "safety_factor": args.safety_factor,
        "required_pods": required,
        "hpa_min_replicas": max(2, required // 2),
        "hpa_max_replicas": max(required + 2, required * 2),
        "target_cpu_utilization": args.target_cpu,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
