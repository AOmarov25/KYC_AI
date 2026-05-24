"""Webhook signature verification and replay-window guard (skeleton)."""

from __future__ import annotations

import hashlib
import hmac
import time


def verify_timestamp_window(ts: int, *, now: int | None = None, max_skew_s: int = 300) -> bool:
    current = int(time.time()) if now is None else now
    return abs(current - ts) <= max_skew_s


def retry_delay_seconds(attempt: int, *, base: int = 2, cap_s: int = 300) -> int:
    """Exponential backoff delay for webhook retries."""
    if attempt <= 1:
        return 0
    delay = base ** (attempt - 1)
    return min(delay, cap_s)


class PaymentWebhookVerifier:
    """HMAC-SHA256 verifier for payment provider callbacks."""

    def __init__(self, secret: str) -> None:
        self._secret = secret.encode("utf-8")

    def sign(self, payload: bytes) -> str:
        return hmac.new(self._secret, payload, hashlib.sha256).hexdigest()

    def verify(self, payload: bytes, signature_hex: str) -> bool:
        expected = self.sign(payload)
        return hmac.compare_digest(expected, signature_hex)
