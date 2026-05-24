#!/usr/bin/env python3
"""Warm-up всех 3 LLM после старта — JIT kernels, KV cache init."""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
import httpx


@dataclass
class Endpoint:
    name: str
    url: str
    model: str
    prompt: str
    think: bool = False


ENDPOINTS = [
    Endpoint("chat", os.environ.get("KYCAI_CHAT_URL", "http://10.200.0.2:8003/v1"),
             "kus-chat", "Скажи 'привет' одним словом.", False),
    Endpoint("reasoning", os.environ.get("KYCAI_REASONING_URL", "http://10.200.0.1:8001/v1"),
             "kus-reasoning", "Сколько будет 12*7? Только число.", True),
    Endpoint("coder", os.environ.get("KYCAI_CODER_URL", "http://10.200.0.1:8002/v1"),
             "kus-coder", "Напиши python print('hello').", False),
]


async def ping_health(client, ep):
    try:
        r = await client.get(f"{ep.url.replace('/v1', '')}/health", timeout=10)
        return r.status_code == 200
    except Exception:
        return False


async def warmup_one(ep: Endpoint):
    async with httpx.AsyncClient() as client:
        print(f"\n🔥 {ep.name.upper():<10} ({ep.url})")
        for i in range(1, 31):
            if await ping_health(client, ep):
                print(f"   ✅ health OK (try {i})")
                break
            print(f"   ⏳ waiting... ({i}/30)", end="\r")
            await asyncio.sleep(10)
        else:
            print("   ❌ health never OK")
            return

        body = {
            "model": ep.model,
            "messages": [{"role": "user", "content": ep.prompt}],
            "max_tokens": 32,
            "stream": False,
            "extra_body": {
                "chat_template_kwargs": {"enable_thinking": ep.think},
            },
        }
        for i in range(1, 4):
            t0 = time.time()
            try:
                r = await client.post(f"{ep.url}/chat/completions", json=body, timeout=300)
                if r.status_code == 200:
                    reply = r.json()["choices"][0]["message"]["content"][:80]
                    print(f"   ✅ inference in {time.time()-t0:.1f}s → {reply!r}")
                    return
                print(f"   ⚠️  HTTP {r.status_code}: {r.text[:200]}")
            except Exception as e:
                print(f"   ⚠️  try {i}/3: {e}")
            await asyncio.sleep(5)
        print("   ❌ warmup failed")


async def main():
    print("=" * 60)
    print("KycAI · Warm-up")
    print("=" * 60)
    await asyncio.gather(*(warmup_one(e) for e in ENDPOINTS), return_exceptions=True)
    print("\n✨ Done")


if __name__ == "__main__":
    asyncio.run(main())
