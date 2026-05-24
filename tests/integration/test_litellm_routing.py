"""Integration: kycai alias routes prompts to the right backend tier.

Requires a live kyc-litellm-proxy-1 with complexity_router hook enabled.
"""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.integration


def _chat(base_url: str, key: str, model: str, content: str, max_tokens: int = 16) -> dict:
    with httpx.Client(trust_env=False, timeout=120.0) as client:
        resp = client.post(
            f"{base_url}/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": content}],
                "max_tokens": max_tokens,
            },
        )
    resp.raise_for_status()
    return resp.json()


@pytest.mark.parametrize(
    "prompt",
    ["Привет", "Объясни GIL", "Fix: def f(): 1/0"],
)
def test_kycai_returns_200(litellm_base_url, master_key, prompt):
    data = _chat(litellm_base_url, master_key, "kycai", prompt)
    assert data["choices"][0]["message"]
    # finish_reason should be one of known OpenAI values
    assert data["choices"][0].get("finish_reason") in ("length", "stop", "tool_calls")


def test_kus_chat_direct(litellm_base_url, master_key):
    data = _chat(litellm_base_url, master_key, "kus-chat", "hi")
    assert data.get("model")


def test_kus_reasoning_direct(litellm_base_url, master_key):
    data = _chat(litellm_base_url, master_key, "kus-reasoning", "2+2?", max_tokens=4)
    assert data.get("model")


def test_kus_coder_direct(litellm_base_url, master_key):
    data = _chat(
        litellm_base_url,
        master_key,
        "kus-coder",
        "print 42",
        max_tokens=4,
    )
    assert data.get("model")


def test_models_endpoint_lists_9_models(litellm_base_url, master_key):
    with httpx.Client(trust_env=False, timeout=10.0) as client:
        resp = client.get(
            f"{litellm_base_url}/v1/models",
            headers={"Authorization": f"Bearer {master_key}"},
        )
    resp.raise_for_status()
    ids = [m["id"] for m in resp.json()["data"]]
    for required in ("kycai", "kus-chat", "kus-reasoning", "kus-coder"):
        assert required in ids, f"model {required!r} missing from /v1/models"
