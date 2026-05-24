"""Unit tests for QR generator and extended network → wallet mapping."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kycai.api.billing import _expected_wallet_for_network
from kycai.billing.qr import build_payment_uri, generate_payment_qr


def test_qr_emits_png_bytes() -> None:
    png = generate_payment_qr("bitcoin:bc1qexample", fill_color="#49cf48", back_color="#010101")
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "output must start with PNG signature"
    assert len(png) > 100


def test_qr_rejects_empty_payload() -> None:
    with pytest.raises(ValueError):
        generate_payment_qr("")


@pytest.mark.parametrize(
    "network,expected_scheme",
    [
        ("btc", "bitcoin:"),
        ("bitcoin", "bitcoin:"),
        ("ltc", "litecoin:"),
        ("erc20", "ethereum:"),
        ("bnb", "ethereum:"),
        ("trc20", "tron:"),
        ("sol", "solana:"),
        ("xrp", "ripple:"),
    ],
)
def test_uri_scheme_mapping(network: str, expected_scheme: str) -> None:
    uri = build_payment_uri(network, "ADDRESS123")
    assert uri.startswith(expected_scheme)
    assert uri.endswith("ADDRESS123")


def test_uri_unknown_network_returns_bare_address() -> None:
    assert build_payment_uri("doge", "DAddr") == "DAddr"


def _settings_stub(**fields: str) -> SimpleNamespace:
    base = dict(
        payments_usdt_trc20_wallet="TRC20WALLET",
        payments_usdt_erc20_wallet="ERC20WALLET",
        payments_btc_wallet="BTCWALLET",
        payments_ltc_wallet="LTCWALLET",
        payments_sol_wallet="SOLWALLET",
        payments_xrp_wallet="XRPWALLET",
        payments_bnb_wallet="BNBWALLET",
    )
    base.update(fields)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "network,expected",
    [
        ("trc20", "TRC20WALLET"),
        ("erc20", "ERC20WALLET"),
        ("btc", "BTCWALLET"),
        ("BITCOIN", "BTCWALLET"),
        ("ltc", "LTCWALLET"),
        ("Litecoin", "LTCWALLET"),
        ("sol", "SOLWALLET"),
        ("solana", "SOLWALLET"),
        ("xrp", "XRPWALLET"),
        ("ripple", "XRPWALLET"),
        ("bnb", "BNBWALLET"),
        ("bsc", "BNBWALLET"),
    ],
)
def test_wallet_lookup_all_networks(network: str, expected: str) -> None:
    s = _settings_stub()
    assert _expected_wallet_for_network(s, network) == expected


def test_wallet_lookup_unknown_returns_empty() -> None:
    s = _settings_stub()
    assert _expected_wallet_for_network(s, "doge") == ""
