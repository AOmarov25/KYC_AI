"""RAG text embedder with real model integration.

Primary mode uses an OpenAI-compatible embeddings endpoint (LiteLLM/OpenAI/vLLM).
Hash-based embeddings are retained only as explicit fallback for local development.
"""

from __future__ import annotations

import hashlib
import struct
from typing import Any

import httpx

from kycai.config.settings import get_settings


def _hash_embed(text: str, dims: int) -> list[float]:
    """Deterministic fallback vector for non-production local development."""
    digest = hashlib.sha256(text.encode()).digest()
    blocks: list[bytes] = []
    counter = 0
    need = dims * 4
    while len(b"".join(blocks)) < need:
        blocks.append(hashlib.sha256(digest + counter.to_bytes(4, "big")).digest())
        counter += 1

    raw = b"".join(blocks)[:need]
    raw_floats = list(struct.unpack(f">{dims}f", raw))
    cleaned = [f if f == f and abs(f) < 1e30 else 0.0 for f in raw_floats]
    max_abs = max((abs(v) for v in cleaned), default=1.0) or 1.0
    return [v / max_abs for v in cleaned]


async def _remote_embed(
    text: str, *, model: str, url: str, api_key: str, timeout_s: float
) -> list[float]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload: dict[str, Any] = {
        "model": model,
        "input": text,
    }
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        resp = await client.post(f"{url.rstrip('/')}/embeddings", json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    items = data.get("data", [])
    if not items:
        raise ValueError("embeddings response has no data")
    vector = items[0].get("embedding")
    if not isinstance(vector, list) or not vector:
        raise ValueError("embeddings response has invalid vector")
    return [float(x) for x in vector]


async def embed_text(text: str) -> list[float]:
    """Return embedding vector for *text* from configured provider.

    In production, failure to use real embeddings raises immediately.
    In non-production, optional hash fallback can be used for local runs/tests.
    """
    settings = get_settings()

    if settings.rag_embedder_provider == "hash":
        return _hash_embed(text, settings.rag_embedder_dims)

    try:
        return await _remote_embed(
            text,
            model=settings.rag_embedder_model,
            url=settings.rag_embedder_base_url,
            api_key=settings.rag_embedder_api_key,
            timeout_s=settings.rag_embedder_timeout_s,
        )
    except (httpx.HTTPError, ValueError):
        if settings.app_env == "production" or not settings.rag_embedder_allow_hash_fallback:
            raise
        return _hash_embed(text, settings.rag_embedder_dims)
