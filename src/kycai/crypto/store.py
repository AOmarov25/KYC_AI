"""Secret store protocol abstractions."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class SecretStoreProtocol(Protocol):
    def put(self, name: str, value: str) -> Path | str: ...

    def get(self, name: str) -> str: ...

    def delete(self, name: str) -> None: ...
