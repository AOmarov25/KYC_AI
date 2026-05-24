"""Styled QR-code generation for payment addresses."""

from __future__ import annotations

import io

import qrcode
from qrcode.constants import ERROR_CORRECT_M
from qrcode.image.pil import PilImage


def generate_payment_qr(
    payload: str,
    *,
    fill_color: str = "#000000",
    back_color: str = "#FFFFFF",
    box_size: int = 10,
    border: int = 2,
) -> bytes:
    if not payload:
        raise ValueError("payload must be non-empty")
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(
        fill_color=fill_color,
        back_color=back_color,
        image_factory=PilImage,
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_payment_uri(network: str, address: str, amount_usd: float | None = None) -> str:
    """Build a wallet-app-friendly URI for the given network.

    Most wallets accept the bare address; we still emit standard BIP-21-style
    URIs where supported, so apps that scan the QR can pre-fill the recipient.
    """
    addr = address.strip()
    if not addr:
        raise ValueError("address must be non-empty")
    n = network.strip().lower()
    if n in ("btc", "bitcoin"):
        return f"bitcoin:{addr}"
    if n in ("ltc", "litecoin"):
        return f"litecoin:{addr}"
    if n in ("erc20", "ethereum", "eth", "bsc", "bnb"):
        return f"ethereum:{addr}"
    if n in ("trc20", "tron", "trx"):
        return f"tron:{addr}"
    if n in ("sol", "solana"):
        return f"solana:{addr}"
    if n in ("xrp", "ripple"):
        return f"ripple:{addr}"
    return addr
