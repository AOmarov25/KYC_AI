"""Unit tests for kycai.research.extract — the per-source claim
extractor with schema-validated guided JSON output.

We mock the LLM client at the resolver level so no real network is
involved. Three categories of test:

  * happy path → returns parsed cards
  * malformed output → returns []
  * post-validator drops invented quotes / mismatched URLs
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kycai.research import extract as E


class _FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeChoice:
    def __init__(self, content: str) -> None:
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self.choices = [_FakeChoice(content)]


class _FakeChatCompletions:
    def __init__(self, content: str = "") -> None:
        self._content = content
        self.last_messages: list | None = None
        self.last_kwargs: dict | None = None

    async def create(self, *, messages, user=None, tools=None, **kwargs) -> Any:
        self.last_messages = messages
        self.last_kwargs = kwargs
        return _FakeResponse(self._content)


class _FakeClient:
    def __init__(self, content: str = "") -> None:
        self.chat = type(
            "C", (), {"completions": _FakeChatCompletions(content)}
        )()


def _install_client(monkeypatch: pytest.MonkeyPatch, content: str) -> _FakeClient:
    client = _FakeClient(content)

    def _resolve(api_key, settings=None):
        return client, False

    monkeypatch.setattr(E, "_resolve_client", _resolve)
    return client


@pytest.mark.asyncio
async def test_extract_happy_path_returns_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "claims": [
            {
                "claim": "Kant lectured at Königsberg from 1755 onwards.",
                "kind": "factual",
                "confidence": "high",
                "source_url": "https://en.wikipedia.org/wiki/Kant",
                "quote": "Kant lectured at Königsberg",
                "page_or_section": None,
                "contradicts": [],
                "entities": ["Kant", "Königsberg"],
            }
        ]
    }
    _install_client(monkeypatch, json.dumps(payload))
    cards = await E.extract_claims_from_source(
        source_url="https://en.wikipedia.org/wiki/Kant",
        source_title="Immanuel Kant",
        source_content="Kant lectured at Königsberg from 1755 to 1796.",
        entities=["Kant", "Königsberg"],
        research_question="Kant in Königsberg",
        user_id="tg:1",
        api_key=None,
    )
    assert len(cards) == 1
    assert cards[0].kind == "factual"
    assert cards[0].confidence == "high"


@pytest.mark.asyncio
async def test_extract_drops_invented_quote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "claims": [
            {
                "claim": "A long-enough claim about something invented.",
                "kind": "factual",
                "confidence": "high",
                "source_url": "https://x.test/page",
                "quote": "This text is NOT in the source content.",
                "contradicts": [],
                "entities": [],
            }
        ]
    }
    _install_client(monkeypatch, json.dumps(payload))
    cards = await E.extract_claims_from_source(
        source_url="https://x.test/page",
        source_title="t",
        source_content="The actual source talks about coffee.",
        entities=["coffee"],
        research_question="anything",
        user_id="tg:1",
        api_key=None,
    )
    assert cards == []


@pytest.mark.asyncio
async def test_extract_drops_url_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "claims": [
            {
                "claim": "A long-enough claim from the wrong URL.",
                "kind": "factual",
                "confidence": "medium",
                "source_url": "https://invented.test/forged",
                "quote": None,
                "contradicts": [],
                "entities": [],
            }
        ]
    }
    _install_client(monkeypatch, json.dumps(payload))
    cards = await E.extract_claims_from_source(
        source_url="https://x.test/page",
        source_title="t",
        source_content="anything",
        entities=[],
        research_question="anything",
        user_id="tg:1",
        api_key=None,
    )
    assert cards == []


@pytest.mark.asyncio
async def test_extract_returns_empty_on_malformed_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_client(monkeypatch, "this is not json {{{")
    cards = await E.extract_claims_from_source(
        source_url="https://x.test/p",
        source_title="t",
        source_content="anything",
        entities=[],
        research_question="anything",
        user_id="tg:1",
        api_key=None,
    )
    assert cards == []


@pytest.mark.asyncio
async def test_extract_returns_empty_on_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "claims": [
            {
                "claim": "x",  # too short — fails pydantic min_length
                "kind": "factual",
                "confidence": "high",
                "source_url": "https://x.test/p",
            }
        ]
    }
    _install_client(monkeypatch, json.dumps(payload))
    cards = await E.extract_claims_from_source(
        source_url="https://x.test/p",
        source_title="t",
        source_content="anything",
        entities=[],
        research_question="anything",
        user_id="tg:1",
        api_key=None,
    )
    assert cards == []


@pytest.mark.asyncio
async def test_extract_returns_empty_on_llm_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Boom:
        async def create(self, **kwargs):
            raise RuntimeError("vLLM offline")

    class _BoomClient:
        chat = type("C", (), {"completions": _Boom()})()

    monkeypatch.setattr(
        E, "_resolve_client", lambda api_key, settings=None: (_BoomClient(), False)
    )
    cards = await E.extract_claims_from_source(
        source_url="https://x.test/p",
        source_title="t",
        source_content="anything",
        entities=[],
        research_question="anything",
        user_id="tg:1",
        api_key=None,
    )
    assert cards == []


@pytest.mark.asyncio
async def test_extract_uses_response_format_with_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sanity: the call kwargs include response_format=json_schema with
    the right name. Locks the contract with vLLM's xgrammar backend."""
    client = _install_client(monkeypatch, '{"claims": []}')
    await E.extract_claims_from_source(
        source_url="https://x.test/p",
        source_title="t",
        source_content="anything",
        entities=[],
        research_question="anything",
        user_id="tg:1",
        api_key=None,
    )
    kw = client.chat.completions.last_kwargs
    assert kw is not None
    rf = kw.get("response_format")
    assert rf and rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "kycai_research_claims"
    assert kw["tool_choice"] == "none"
    # thinking disabled to save the reasoning-prefix tokens
    extra = kw.get("extra_body") or {}
    assert extra["chat_template_kwargs"]["enable_thinking"] is False
