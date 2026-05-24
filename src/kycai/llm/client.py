"""vLLM-compatible async LLM client via OpenAI-compatible API."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from httpx import Timeout as HttpxTimeout
from openai import APIConnectionError, APIError, APITimeoutError, AsyncOpenAI

from kycai.config.settings import Settings, get_settings

# ── exceptions ────────────────────────────────────────────────────────────────


class LLMError(Exception):
    """Base LLM error."""


class LLMTimeoutError(LLMError):
    """LLM request timed out."""


class LLMConnectionError(LLMError):
    """Cannot reach LLM backend."""


# ── client ────────────────────────────────────────────────────────────────────


class LLMClient:
    """Thin async wrapper around the OpenAI-compatible vLLM API."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._client = AsyncOpenAI(
            base_url=self._settings.vllm_base_url,
            api_key=self._settings.vllm_api_key or "no-key",
            timeout=HttpxTimeout(connect=5.0, read=120.0, write=10.0, pool=5.0),
            max_retries=0,
        )

    def _model(self, role: str) -> str:
        if role == "coder":
            return self._settings.model_coder
        return self._settings.model_chat

    # ── public API ────────────────────────────────────────────────────────────

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model_role: str = "chat",
        temperature: float = 0.7,
    ) -> str:
        """Send a non-streaming request; return the full reply text."""
        try:
            resp = await self._client.chat.completions.create(
                model=self._model(model_role),
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                stream=False,
            )
            return resp.choices[0].message.content or ""
        except APITimeoutError as exc:
            raise LLMTimeoutError(f"LLM timed out: {exc}") from exc
        except APIConnectionError as exc:
            raise LLMConnectionError(f"LLM connection failed: {exc}") from exc
        except APIError as exc:
            raise LLMError(f"LLM API error {exc.status_code}: {exc.message}") from exc

    async def stream(
        self,
        messages: list[dict[str, Any]],
        model_role: str = "chat",
        temperature: float = 0.7,
    ) -> AsyncGenerator[str, None]:
        """Yield text chunks from the model as they arrive."""
        try:
            response = await self._client.chat.completions.create(
                model=self._model(model_role),
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                stream=True,
            )
            async for chunk in response:
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except APITimeoutError as exc:
            raise LLMTimeoutError(f"LLM stream timed out: {exc}") from exc
        except APIConnectionError as exc:
            raise LLMConnectionError(f"LLM stream connection failed: {exc}") from exc
        except APIError as exc:
            raise LLMError(f"LLM stream API error: {exc}") from exc

    async def health(self) -> dict[str, Any]:
        """Check vLLM backend availability; never raises."""
        try:
            models = await self._client.models.list()
            return {"status": "ok", "models": [m.id for m in models.data]}
        except Exception as exc:
            return {"status": "error", "error": str(exc)}
