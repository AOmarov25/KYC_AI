#!/usr/bin/env python3
"""Regression checks for Traefik insecure dashboard settings in compose files."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

FILES = [Path("docker-compose.yml"), Path("docker-compose.prod.yml")]


def _fail(msg: str) -> None:
    print(f"[traefik-security] {msg}")
    sys.exit(1)


def _commands(service: dict) -> list[str]:
    cmd = service.get("command", []) or []
    return [str(x) for x in cmd]


def main() -> None:
    for path in FILES:
        data = yaml.safe_load(path.read_text())
        service = (data.get("services") or {}).get("traefik") or {}
        commands = _commands(service)

        if any("--api.insecure=true" in c for c in commands):
            _fail(f"{path}: traefik has --api.insecure=true")

        if path.name == "docker-compose.yml":
            ports = [str(x) for x in (service.get("ports") or [])]
            if any(p.startswith("8080:") for p in ports):
                _fail(f"{path}: traefik exposes 8080 dashboard port")

    print("[traefik-security] OK")


if __name__ == "__main__":
    main()
