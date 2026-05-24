"""Unit tests for dv-merchant webhook adapter (signature + body parsing)."""

from __future__ import annotations

import hashlib

import pytest

from kycai.api.billing_dvnet import _amount_to_minor, _strip_unconfirmed_prefix
from kycai.billing.dvnet_verifier import (
    compute_dvnet_signature,
    verify_dvnet_signature,
)


SECRET = "0123456789abcdef0123456789abcdef"
PAYLOAD = b'{"type":"PaymentReceived","amount":"30.00"}'


def test_compute_signature_matches_dv_merchant_algo() -> None:
    """dv-merchant signs with SHA256(payload || secret) — replicate exactly."""
    expected = hashlib.sha256(PAYLOAD + SECRET.encode()).hexdigest()
    assert compute_dvnet_signature(PAYLOAD, SECRET) == expected


def test_verify_accepts_correct_signature() -> None:
    sig = compute_dvnet_signature(PAYLOAD, SECRET)
    assert verify_dvnet_signature(PAYLOAD, SECRET, sig)


def test_verify_rejects_modified_body() -> None:
    sig = compute_dvnet_signature(PAYLOAD, SECRET)
    assert not verify_dvnet_signature(PAYLOAD + b" ", SECRET, sig)


def test_verify_rejects_wrong_secret() -> None:
    sig = compute_dvnet_signature(PAYLOAD, SECRET)
    assert not verify_dvnet_signature(PAYLOAD, "different_secret", sig)


def test_verify_case_insensitive_hex() -> None:
    sig = compute_dvnet_signature(PAYLOAD, SECRET).upper()
    assert verify_dvnet_signature(PAYLOAD, SECRET, sig)


def test_verify_rejects_empty_inputs() -> None:
    assert not verify_dvnet_signature(PAYLOAD, "", "abc")
    assert not verify_dvnet_signature(PAYLOAD, SECRET, "")


def test_strip_prefix_removes_unconfirmed_keys() -> None:
    src = {
        "unconfirmed_type": "PaymentNotConfirmed",
        "unconfirmed_amount": "30.00",
        "unconfirmed_wallet": {
            "unconfirmed_id": "abc",
            "unconfirmed_store_external_id": "uuid-here",
        },
        "transactions": {  # unprefixed sibling — must be preserved
            "tx_id": "tx-1",
        },
    }
    out = _strip_unconfirmed_prefix(src)
    assert out["type"] == "PaymentNotConfirmed"
    assert out["amount"] == "30.00"
    assert out["wallet"]["id"] == "abc"
    assert out["wallet"]["store_external_id"] == "uuid-here"
    assert out["transactions"]["tx_id"] == "tx-1"


def test_strip_prefix_idempotent_on_clean_payload() -> None:
    src = {"type": "PaymentReceived", "amount": "30.00"}
    assert _strip_unconfirmed_prefix(src) == src


@pytest.mark.parametrize(
    "amount,currency,expected",
    [
        ("30.00", "USD", 3000),
        ("30", "USD", 3000),
        ("0.01", "USD", 1),
        ("100.50", "USD", 10050),
    ],
)
def test_amount_to_minor_usd(amount: str, currency: str, expected: int) -> None:
    assert _amount_to_minor(amount, currency) == expected


def test_amount_to_minor_unsupported_currency() -> None:
    assert _amount_to_minor("30.00", "EUR") is None


def test_amount_to_minor_invalid_string() -> None:
    assert _amount_to_minor("not-a-number", "USD") is None


def test_amount_to_minor_none() -> None:
    assert _amount_to_minor(None, "USD") is None
