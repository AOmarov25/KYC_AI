"""Backfill ``tier`` metadata on LiteLLM virtual keys.

Phase 7C requires every virtual key to carry a ``tier`` label so the
AutoRouterHook can apply the TIER_MATRIX allowlist. Keys created before
Phase 7C have no ``tier`` metadata; this script derives one from the key's
existing ``max_budget`` and patches the metadata in place.

Usage
-----
  # dry-run (default) — shows what would change
  python scripts/migrate_tier_metadata.py

  # actually apply
  python scripts/migrate_tier_metadata.py --apply

Budget → tier mapping mirrors docs/ops/phase-7C-autonomous-brief.md §Tier matrix:

    budget >= 100  →  api_100
    budget >=  50  →  chat_50
    budget >=  30  →  chat_30
    else           →  free
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import httpx


def _classify(budget: float) -> str:
    if budget >= 100:
        return "api_100"
    if budget >= 50:
        return "chat_50"
    if budget >= 30:
        return "chat_30"
    return "free"


def _list_keys(client: httpx.Client, base_url: str, master_key: str) -> list[str]:
    """Page through ``/key/list`` — LiteLLM caps size at 100 per page."""
    out: list[str] = []
    page = 1
    while True:
        resp = client.get(
            f"{base_url}/key/list",
            headers={"Authorization": f"Bearer {master_key}"},
            params={"size": 100, "page": page},
        )
        resp.raise_for_status()
        payload = resp.json()
        raw = payload.get("keys", [])
        if not raw:
            break
        for item in raw:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                tok = item.get("token") or item.get("key")
                if tok:
                    out.append(tok)
        total_pages = payload.get("total_pages", 1)
        if page >= total_pages:
            break
        page += 1
    return out


def _get_info(client: httpx.Client, base_url: str, master_key: str, token: str) -> dict[str, Any]:
    resp = client.get(
        f"{base_url}/key/info",
        headers={"Authorization": f"Bearer {master_key}"},
        params={"key": token},
    )
    resp.raise_for_status()
    body = resp.json()
    return body.get("info") or body


def _update_metadata(
    client: httpx.Client,
    base_url: str,
    master_key: str,
    token: str,
    metadata: dict[str, Any],
) -> None:
    resp = client.post(
        f"{base_url}/key/update",
        headers={"Authorization": f"Bearer {master_key}"},
        json={"key": token, "metadata": metadata},
    )
    resp.raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually write the tier metadata (default is dry-run)",
    )
    args = parser.parse_args()

    master_key = os.environ.get("LITELLM_MASTER_KEY")
    if not master_key:
        print("ERROR: LITELLM_MASTER_KEY not set", file=sys.stderr)
        return 2

    base_url = os.environ.get("LITELLM_URL", "http://localhost:4000").rstrip("/")
    apply = args.apply

    with httpx.Client(timeout=30.0) as client:
        tokens = _list_keys(client, base_url, master_key)
        print(f"Found {len(tokens)} virtual keys at {base_url}")

        changed = 0
        already = 0
        errored = 0
        for token in tokens:
            try:
                info = _get_info(client, base_url, master_key, token)
            except httpx.HTTPError as e:
                errored += 1
                print(f"  {token[:16]}...: ERROR fetching info: {e}")
                continue

            metadata = info.get("metadata") or {}
            alias = info.get("key_alias") or ""
            budget = info.get("max_budget") or 0.0

            if metadata.get("tier"):
                already += 1
                print(f"  {token[:16]}... [{alias}]: tier={metadata['tier']!r} (already set)")
                continue

            new_tier = _classify(float(budget))
            updated_metadata = {**metadata, "tier": new_tier}
            action = "APPLY" if apply else "DRY-RUN"
            print(
                f"  {token[:16]}... [{alias}]: budget=${budget} → tier={new_tier!r}  [{action}]"
            )
            if apply:
                try:
                    _update_metadata(client, base_url, master_key, token, updated_metadata)
                    changed += 1
                except httpx.HTTPError as e:
                    errored += 1
                    print(f"    ERROR writing metadata: {e}")

        print()
        print(f"Summary: updated={changed if apply else 0} already_set={already} errors={errored} total={len(tokens)}")
        if not apply and (len(tokens) - already - errored) > 0:
            print("Re-run with --apply to write the tier metadata.")
        return 1 if errored else 0


if __name__ == "__main__":
    sys.exit(main())
