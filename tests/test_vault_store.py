from __future__ import annotations

from unittest.mock import MagicMock, patch

from kycai.crypto.tokens import generate_key
from kycai.crypto.vault_store import VaultSecretStore


@patch("kycai.crypto.vault_store.hvac.Client")
def test_vault_store_roundtrip(mock_client_cls) -> None:
    mock_client = MagicMock()
    mock_client.is_authenticated.return_value = True
    mock_client_cls.return_value = mock_client

    key = generate_key()
    store = VaultSecretStore(
        url="http://vault:8200",
        token="root",
        mount_point="secret",
        prefix="kycai",
        encryption_key=key,
    )

    path = store.put("zeroclaw:1:bot", "123:TOKEN")
    assert path == "kycai/zeroclaw:1:bot"

    payload = mock_client.secrets.kv.v2.create_or_update_secret.call_args.kwargs["secret"]["value"]
    mock_client.secrets.kv.v2.read_secret_version.return_value = {
        "data": {"data": {"value": payload}}
    }

    got = store.get("zeroclaw:1:bot")
    assert got == "123:TOKEN"

    store.delete("zeroclaw:1:bot")
    assert mock_client.secrets.kv.v2.delete_metadata_and_all_versions.called


@patch("kycai.crypto.vault_store.hvac.Client")
def test_vault_store_auth_failure(mock_client_cls) -> None:
    mock_client = MagicMock()
    mock_client.is_authenticated.return_value = False
    mock_client_cls.return_value = mock_client

    try:
        VaultSecretStore(
            url="http://vault:8200",
            token="bad",
            mount_point="secret",
            prefix="kycai",
            encryption_key=generate_key(),
        )
    except ValueError as exc:
        assert "authentication failed" in str(exc)
    else:
        raise AssertionError("VaultSecretStore should fail when auth fails")
