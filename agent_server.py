"""Minimal agent runtime on FastAPI.

Receives user message and forwards it to LiteLLM-compatible /v1/chat/completions.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="kycai-agent", version="0.1.0")

LITELLM_URL = os.getenv("LITELLM_URL", "http://litellm-proxy:4000/v1")
MODEL = os.getenv("AI_MODEL", "kus-ai-8b")
LITELLM_KEY = os.getenv("LITELLM_API_KEY", "internal-key")


class MessageIn(BaseModel):
    message: str


@app.post("/message")
async def handle_message(payload: MessageIn) -> dict[str, Any]:
    if not payload.message.strip():
        raise HTTPException(status_code=400, detail="No message")

    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": payload.message}],
    }
    headers = {"Authorization": f"Bearer {LITELLM_KEY}"}

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{LITELLM_URL}/chat/completions", json=body, headers=headers)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM upstream error: {exc}") from exc

    reply = data["choices"][0]["message"]["content"]
    return {"reply": reply}


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
