"""Indexer tests — Phase 8B.

Exercises the embedding-call path and retry behaviour with a mocked
httpx client. The DB-touching index_note/tombstone paths are covered
in the integration suite against live Postgres (Commit 4).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from kycai.vault.indexer import (
    EMBEDDING_DIM,
    EmbeddingServiceError,
    _embed_batch,
)


def _mock_response(payload: dict, status: int = 200) -> MagicMock:
    """Return a non-async MagicMock shaped like ``httpx.Response``."""
    resp = MagicMock()
    resp.status_code = status
    resp.json = MagicMock(return_value=payload)
    if status >= 400:
        resp.raise_for_status = MagicMock(
            side_effect=httpx.HTTPStatusError("bad", request=MagicMock(), response=resp)
        )
    else:
        resp.raise_for_status = MagicMock(return_value=None)
    return resp


@pytest.mark.asyncio
async def test_embed_batch_empty_returns_empty():
    assert await _embed_batch([]) == []


@pytest.mark.asyncio
async def test_embed_batch_mocked_success():
    payload = {
        "data": [
            {"embedding": [0.1] * EMBEDDING_DIM},
            {"embedding": [0.2] * EMBEDDING_DIM},
        ]
    }
    post_mock = AsyncMock(return_value=_mock_response(payload))
    with patch("httpx.AsyncClient.post", post_mock):
        result = await _embed_batch(["text1", "text2"])
    assert len(result) == 2
    assert len(result[0]) == EMBEDDING_DIM
    assert len(result[1]) == EMBEDDING_DIM
    # Called exactly once — no retries on the happy path.
    assert post_mock.await_count == 1


@pytest.mark.asyncio
async def test_embed_batch_wrong_dim_raises():
    payload = {"data": [{"embedding": [0.1] * 512}]}  # deliberately wrong dim
    post_mock = AsyncMock(return_value=_mock_response(payload))
    with (
        patch("httpx.AsyncClient.post", post_mock),
        patch("asyncio.sleep", new_callable=AsyncMock),  # skip backoff
    ):
        with pytest.raises(EmbeddingServiceError, match=str(EMBEDDING_DIM)):
            await _embed_batch(["text"])
    # Dim mismatch is treated as transient → retried MAX_RETRIES=3 times.
    assert post_mock.await_count == 3


@pytest.mark.asyncio
async def test_embed_batch_length_mismatch_raises():
    # Endpoint returns fewer vectors than inputs — treated as bad response.
    payload = {"data": [{"embedding": [0.1] * EMBEDDING_DIM}]}
    post_mock = AsyncMock(return_value=_mock_response(payload))
    with (
        patch("httpx.AsyncClient.post", post_mock),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        with pytest.raises(EmbeddingServiceError, match="Expected 2"):
            await _embed_batch(["t1", "t2"])


@pytest.mark.asyncio
async def test_embed_batch_retries_then_succeeds():
    good_resp = _mock_response(
        {"data": [{"embedding": [0.1] * EMBEDDING_DIM}]}
    )
    call_count = 0

    async def side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise httpx.ConnectError("boom")
        return good_resp

    with (
        patch("httpx.AsyncClient.post", new=AsyncMock(side_effect=side_effect)),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        result = await _embed_batch(["text"])

    assert call_count == 3
    assert len(result) == 1
    assert len(result[0]) == EMBEDDING_DIM


@pytest.mark.asyncio
async def test_embed_batch_exhausts_retries_on_persistent_http_error():
    post_mock = AsyncMock(side_effect=httpx.TimeoutException("slow"))
    with (
        patch("httpx.AsyncClient.post", post_mock),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        with pytest.raises(EmbeddingServiceError):
            await _embed_batch(["text"])
    assert post_mock.await_count == 3


@pytest.mark.asyncio
async def test_embed_batch_backoff_is_exponential():
    """Verify backoff schedule: BASE * 2**attempt for failed attempts."""
    post_mock = AsyncMock(side_effect=httpx.ConnectError("down"))
    sleep_mock = AsyncMock()
    with (
        patch("httpx.AsyncClient.post", post_mock),
        patch("asyncio.sleep", sleep_mock),
    ):
        with pytest.raises(EmbeddingServiceError):
            await _embed_batch(["text"])
    # Backoff is only taken between retries, not after the final failed
    # attempt → MAX_RETRIES - 1 = 2 sleeps.
    assert sleep_mock.await_count == 2
    # First sleep uses attempt=0 → 2 * 2**0 = 2.0
    # Second uses attempt=1 → 2 * 2**1 = 4.0
    delays = [call.args[0] for call in sleep_mock.await_args_list]
    assert delays == [2.0, 4.0]
