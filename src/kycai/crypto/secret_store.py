"""Encrypted file-backed secret store.

Stores encrypted bytes in per-secret files under a configured directory.
Encryption/decryption is delegated to kycai.crypto.tokens helpers.
"""

from __future__ import annotations

from pathlib import Path

from kycai.crypto.tokens import decrypt_token, encrypt_token


class SecretStore:
    def __init__(
        self,
        root: str | Path,
        key: bytes,
        *,
        decryption_keys: list[bytes] | None = None,
    ) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)
        self._key = key
        self._decryption_keys = decryption_keys or []

    def _path(self, name: str) -> Path:
        safe = name.replace("/", "_")
        return self._root / f"{safe}.secret"

    def put(self, name: str, value: str) -> Path:
        p = self._path(name)
        p.write_bytes(encrypt_token(value, self._key))
        return p

    def get(self, name: str) -> str:
        p = self._path(name)
        return decrypt_token(p.read_bytes(), self._key, decryption_keys=self._decryption_keys)

    def delete(self, name: str) -> None:
        p = self._path(name)
        if p.exists():
            p.unlink()
