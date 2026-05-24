"""Vault-backed secret store using KV v2."""

from __future__ import annotations

import hvac

from kycai.crypto.tokens import decrypt_token, encrypt_token


class VaultSecretStore:
    def __init__(
        self,
        *,
        url: str,
        token: str,
        mount_point: str,
        prefix: str,
        encryption_key: bytes,
        decryption_keys: list[bytes] | None = None,
        verify: bool = True,
    ) -> None:
        self._client = hvac.Client(url=url, token=token, verify=verify)
        if not self._client.is_authenticated():
            raise ValueError("vault authentication failed")
        self._mount_point = mount_point
        self._prefix = prefix.strip("/")
        self._encryption_key = encryption_key
        self._decryption_keys = decryption_keys or []

    def _path(self, name: str) -> str:
        safe = name.replace("/", "_")
        if self._prefix:
            return f"{self._prefix}/{safe}"
        return safe

    def put(self, name: str, value: str) -> str:
        path = self._path(name)
        payload = encrypt_token(value, self._encryption_key).decode("utf-8")
        self._client.secrets.kv.v2.create_or_update_secret(
            mount_point=self._mount_point,
            path=path,
            secret={"value": payload},
        )
        return path

    def get(self, name: str) -> str:
        path = self._path(name)
        response = self._client.secrets.kv.v2.read_secret_version(
            mount_point=self._mount_point,
            path=path,
        )
        value = response["data"]["data"]["value"]
        return decrypt_token(
            value.encode("utf-8"),
            self._encryption_key,
            decryption_keys=self._decryption_keys,
        )

    def delete(self, name: str) -> None:
        path = self._path(name)
        self._client.secrets.kv.v2.delete_metadata_and_all_versions(
            mount_point=self._mount_point,
            path=path,
        )
