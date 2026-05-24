from types import SimpleNamespace

from kycai.api.billing import _expected_wallet_for_network


def test_expected_wallet_by_network() -> None:
    s = SimpleNamespace(
        payments_usdt_trc20_wallet="TABC",
        payments_usdt_erc20_wallet="0x123",
    )
    assert _expected_wallet_for_network(s, "trc20") == "TABC"
    assert _expected_wallet_for_network(s, "erc20") == "0x123"
    assert _expected_wallet_for_network(s, "unknown") == ""
