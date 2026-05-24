"""Signature verifier for dv-merchant (dv.net) webhook callbacks.

dv-merchant signs webhooks with `SHA256(payload || secret)` (NOT HMAC) and
sends the hex digest in the `X-Sign` header. See
``services/dv-merchant/internal/tools/hash/hash.go::SHA256Signature`` and
``internal/service/store/webhook.go`` in the dv-bundle source.

This is distinct from our generic ``/api/billing/webhooks/usdt`` endpoint,
which uses HMAC-SHA256 with `X-Signature` header.
"""

from __future__ import annotations

import hashlib
import hmac


def compute_dvnet_signature(payload: bytes, secret: str) -> str:
    """Replicate dv-merchant's SHA256(payload || secret) hex digest."""
    h = hashlib.sha256()
    h.update(payload + secret.encode("utf-8"))
    return h.hexdigest()


def verify_dvnet_signature(payload: bytes, secret: str, x_sign_header: str) -> bool:
    if not secret or not x_sign_header:
        return False
    expected = compute_dvnet_signature(payload, secret)
    return hmac.compare_digest(expected.lower(), x_sign_header.strip().lower())
