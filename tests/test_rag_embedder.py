from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest

from kycai.config.settings import get_settings
from kycai.rag.embedder import embed_text


@pytest.mark.asyncio
async def test_embedder_uses_remote_litellm_response() -> None:
    os.environ["RAG_EMBEDDER_PROVIDER"] = "litellm"
    os.environ["RAG_EMBEDDER_ALLOW_HASH_FALLBACK"] = "false"
    get_settings.cache_clear()

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": [{"embedding": [0.1, 0.2, 0.3]}]}

    mock_post = AsyncMock(return_value=_Resp())
    with patch("httpx.AsyncClient.post", mock_post):
        vec = await embed_text("hello")

    assert vec == [0.1, 0.2, 0.3]
