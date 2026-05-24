#!/usr/bin/env python3
"""Strict docker-compose security checks for production override."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

DANGEROUS_CAPS = {"SYS_ADMIN", "SYS_PTRACE", "NET_ADMIN", "ALL"}
USER_OPTIONAL = {
    "traefik",  # binds low port and may need root without extra setup
    "vllm-8b",  # GPU runtime specifics
    "vllm-24b",  # GPU runtime specifics
    "postgres",  # official image defaults
    "redis",  # official image defaults
    "vault",  # may need privileged fs semantics
}


def fail(msg: str) -> None:
    print(f"[compose-security] {msg}")
    sys.exit(1)


def main() -> None:
    path = Path("docker-compose.prod.yml")
    data = yaml.safe_load(path.read_text())
    services: dict[str, dict] = data.get("services", {})

    for name, svc in services.items():
        if svc.get("privileged") is True:
            fail(f"service '{name}' must not use privileged: true")

        for cap in svc.get("cap_add", []) or []:
            if str(cap).upper() in DANGEROUS_CAPS:
                fail(f"service '{name}' has dangerous cap_add '{cap}'")

        if name not in USER_OPTIONAL:
            user = svc.get("user")
            if not user:
                fail(f"service '{name}' must set non-root user explicitly")
            user_text = str(user).strip()
            if user_text in {"0", "root", "0:0", "root:root"}:
                fail(f"service '{name}' must not run as root (user={user_text})")

        sec_opts = set(svc.get("security_opt", []) or [])
        if "no-new-privileges:true" not in sec_opts:
            fail(f"service '{name}' must enable no-new-privileges")

        cap_drop = set(svc.get("cap_drop", []) or [])
        if "ALL" not in cap_drop:
            fail(f"service '{name}' must drop all capabilities")

    print("[compose-security] OK")


if __name__ == "__main__":
    main()
