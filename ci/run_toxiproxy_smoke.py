"""Simple toxiproxy smoke check for CI.

Verifies admin API availability and expected proxies from bootstrap config.
"""

from __future__ import annotations

import json
import sys
import urllib.request

TOXIPROXY_API = "http://127.0.0.1:8474/proxies"
EXPECTED = {"postgres", "redis"}


def _extract_proxy_names(payload: object) -> set[str]:
    """Return proxy names from Toxiproxy payload.

    Toxiproxy may return either:
    - a mapping of proxy name -> proxy object (most common), or
    - a list of proxy objects with a `name` field.
    """

    if isinstance(payload, dict):
        return {str(name) for name in payload.keys()}

    if isinstance(payload, list):
        names: set[str] = set()
        for item in payload:
            if isinstance(item, dict):
                name = item.get("name")
                if isinstance(name, str):
                    names.add(name)
        return names

    raise TypeError(f"unexpected toxiproxy payload type: {type(payload).__name__}")


def main() -> int:
    with urllib.request.urlopen(TOXIPROXY_API, timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    names = _extract_proxy_names(data)
    missing = EXPECTED - names
    if missing:
        raise RuntimeError(f"missing toxiproxy proxies: {sorted(missing)}")

    print(f"OK: toxiproxy proxies present: {sorted(names)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
