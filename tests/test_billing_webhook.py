from kycai.billing.webhook import (
    PaymentWebhookVerifier,
    retry_delay_seconds,
    verify_timestamp_window,
)


def test_webhook_verifier_ok() -> None:
    verifier = PaymentWebhookVerifier("secret")
    payload = b'{"invoice":"123"}'
    sig = verifier.sign(payload)
    assert verifier.verify(payload, sig)


def test_webhook_verifier_rejects_bad_signature() -> None:
    verifier = PaymentWebhookVerifier("secret")
    assert not verifier.verify(b"{}", "deadbeef")


def test_timestamp_window_guard() -> None:
    now = 1_700_000_000
    assert verify_timestamp_window(now, now=now)
    assert not verify_timestamp_window(now - 1000, now=now, max_skew_s=300)


def test_retry_delay_exponential_backoff() -> None:
    assert retry_delay_seconds(1) == 0
    assert retry_delay_seconds(2) == 2
    assert retry_delay_seconds(3) == 4
    assert retry_delay_seconds(10, cap_s=60) == 60
