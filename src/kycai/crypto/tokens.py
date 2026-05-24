"""Token encryption helpers with versioned envelopes.

Formats:
- ``pqc-v1:`` legacy AES-256-GCM envelope with a single symmetric key.
- ``hybrid-v2:`` hybrid KEM+ECDH envelope (ML-KEM-768 + X25519) with HKDF,
  AES-256-GCM payload, and key id (kid) for rotation support.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pqcrypto.kem import ml_kem_768

_LEGACY_PREFIX = b"pqc-v1:"
_HYBRID_PREFIX = b"hybrid-v2:"
_HYBRID_KEY_PREFIX = b"hybrid-key-v2:"


@dataclass(slots=True)
class HybridKeyMaterial:
    kid: str
    x25519_private: bytes
    x25519_public: bytes
    mlkem_private: bytes
    mlkem_public: bytes


@dataclass(slots=True)
class ParsedKeys:
    active: HybridKeyMaterial | None
    by_kid: dict[str, HybridKeyMaterial]
    legacy_key: bytes | None


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


def generate_key() -> bytes:
    """Generate active hybrid key material (X25519 + ML-KEM-768).

    Returned value is an encoded key descriptor suitable for
    ``token_encryption_key`` / ``token_encryption_keys``.
    """
    x_priv = x25519.X25519PrivateKey.generate()
    x_pub = x_priv.public_key()
    ml_pub, ml_priv = ml_kem_768.generate_keypair()
    kid = _b64e(os.urandom(6))
    payload = {
        "v": 2,
        "kid": kid,
        "x25519_private": _b64e(x_priv.private_bytes_raw()),
        "x25519_public": _b64e(x_pub.public_bytes_raw()),
        "mlkem_private": _b64e(ml_priv),
        "mlkem_public": _b64e(ml_pub),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return _HYBRID_KEY_PREFIX + base64.urlsafe_b64encode(raw)


def _decode_legacy_key(key: bytes) -> bytes:
    raw = base64.urlsafe_b64decode(key)
    if len(raw) != 32:
        raise ValueError("invalid legacy key size: expected 32 bytes")
    return raw


def _parse_hybrid_key(key: bytes) -> HybridKeyMaterial:
    if not key.startswith(_HYBRID_KEY_PREFIX):
        raise ValueError("not a hybrid key")
    payload = json.loads(base64.urlsafe_b64decode(key[len(_HYBRID_KEY_PREFIX) :]).decode("utf-8"))
    if payload.get("v") != 2:
        raise ValueError("unsupported hybrid key version")
    return HybridKeyMaterial(
        kid=payload["kid"],
        x25519_private=_b64d(payload["x25519_private"]),
        x25519_public=_b64d(payload["x25519_public"]),
        mlkem_private=_b64d(payload["mlkem_private"]),
        mlkem_public=_b64d(payload["mlkem_public"]),
    )


def _parse_keys(key: bytes, decryption_keys: list[bytes] | None = None) -> ParsedKeys:
    candidates = [key, *(decryption_keys or [])]
    by_kid: dict[str, HybridKeyMaterial] = {}
    active: HybridKeyMaterial | None = None
    legacy: bytes | None = None

    for idx, candidate in enumerate(candidates):
        try:
            parsed = _parse_hybrid_key(candidate)
            by_kid[parsed.kid] = parsed
            if idx == 0:
                active = parsed
            continue
        except Exception:
            pass

        try:
            legacy = _decode_legacy_key(candidate)
        except Exception as err:
            if idx == 0 and active is None:
                raise ValueError("invalid token encryption key format") from err

    return ParsedKeys(active=active, by_kid=by_kid, legacy_key=legacy)


def _derive_hybrid_aes_key(x25519_ss: bytes, mlkem_ss: bytes, *, kid: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"kycai-hybrid-v2:{kid}".encode(),
    ).derive(x25519_ss + mlkem_ss)


def _encrypt_legacy(token: str, raw_key: bytes) -> bytes:
    nonce = os.urandom(12)
    ct = AESGCM(raw_key).encrypt(nonce, token.encode("utf-8"), None)
    return _LEGACY_PREFIX + base64.urlsafe_b64encode(nonce + ct)


def encrypt_token(token: str, key: bytes) -> bytes:
    """Encrypt token using active key material.

    - Hybrid keys emit ``hybrid-v2`` envelopes.
    - Legacy 32-byte keys emit ``pqc-v1`` envelopes.
    """
    parsed = _parse_keys(key)
    if parsed.active is None:
        if parsed.legacy_key is None:
            raise ValueError("no usable encryption key")
        return _encrypt_legacy(token, parsed.legacy_key)

    material = parsed.active
    eph_priv = x25519.X25519PrivateKey.generate()
    eph_pub = eph_priv.public_key().public_bytes_raw()
    recipient_pub = x25519.X25519PublicKey.from_public_bytes(material.x25519_public)
    ecdh_ss = eph_priv.exchange(recipient_pub)

    kem_ct, kem_ss = ml_kem_768.encrypt(material.mlkem_public)
    aes_key = _derive_hybrid_aes_key(ecdh_ss, kem_ss, kid=material.kid)

    nonce = os.urandom(12)
    aad = material.kid.encode("utf-8")
    ct = AESGCM(aes_key).encrypt(nonce, token.encode("utf-8"), aad)

    payload = {
        "kid": material.kid,
        "epk": _b64e(eph_pub),
        "kem": _b64e(kem_ct),
        "n": _b64e(nonce),
        "ct": _b64e(ct),
    }
    return _HYBRID_PREFIX + base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    )


def _decrypt_legacy(ciphertext: bytes, raw_key: bytes) -> str:
    blob = base64.urlsafe_b64decode(ciphertext[len(_LEGACY_PREFIX) :])
    nonce, ct = blob[:12], blob[12:]
    plain = AESGCM(raw_key).decrypt(nonce, ct, None)
    return plain.decode("utf-8")


def _decrypt_hybrid(ciphertext: bytes, keys: ParsedKeys) -> str:
    if not keys.by_kid:
        raise ValueError("no hybrid private keys available")

    payload_raw = base64.urlsafe_b64decode(ciphertext[len(_HYBRID_PREFIX) :])
    payload = json.loads(payload_raw.decode("utf-8"))
    kid = payload["kid"]
    material = keys.by_kid.get(kid)
    if material is None:
        raise ValueError(f"unknown key id: {kid}")

    eph_pub = x25519.X25519PublicKey.from_public_bytes(_b64d(payload["epk"]))
    recipient_priv = x25519.X25519PrivateKey.from_private_bytes(material.x25519_private)
    ecdh_ss = recipient_priv.exchange(eph_pub)
    kem_ss = ml_kem_768.decrypt(material.mlkem_private, _b64d(payload["kem"]))
    aes_key = _derive_hybrid_aes_key(ecdh_ss, kem_ss, kid=kid)

    plain = AESGCM(aes_key).decrypt(
        _b64d(payload["n"]),
        _b64d(payload["ct"]),
        kid.encode("utf-8"),
    )
    return plain.decode("utf-8")


def decrypt_token(
    ciphertext: bytes,
    key: bytes,
    *,
    decryption_keys: list[bytes] | None = None,
) -> str:
    """Decrypt ciphertext using active key plus optional rotation keyring."""
    keys = _parse_keys(key, decryption_keys)

    if ciphertext.startswith(_LEGACY_PREFIX):
        if keys.legacy_key is None:
            raise ValueError("legacy key unavailable for pqc-v1 payload")
        return _decrypt_legacy(ciphertext, keys.legacy_key)
    if ciphertext.startswith(_HYBRID_PREFIX):
        return _decrypt_hybrid(ciphertext, keys)
    raise ValueError("unknown ciphertext format")


def rotate_token(
    ciphertext: bytes,
    active_key: bytes,
    previous_keys: list[bytes] | None = None,
) -> bytes:
    """Re-wrap ciphertext with current active key (supports key rotation)."""
    token = decrypt_token(ciphertext, active_key, decryption_keys=previous_keys)
    return encrypt_token(token, active_key)
