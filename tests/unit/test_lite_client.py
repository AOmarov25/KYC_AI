"""Unit tests for kycai.llm.lite_client — multi-tenant routing (Gate 2).

We mock the openai AsyncOpenAI client at the chat.completions.create seam
so tests exercise the real resolve/fallback/attribution logic without the
network.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kycai.llm import lite_client


@pytest.fixture
def fake_settings():
    class S:
        litellm_proxy_url = "http://litellm-proxy:4000/v1"
        litellm_master_key = "sk-master"

    return S()


@pytest.fixture(autouse=True)
def _clear_client_cache():
    """AsyncOpenAI clients are LRU-cached by (key, base_url); clear between tests."""
    lite_client._client_for.cache_clear()
    yield
    lite_client._client_for.cache_clear()


def _fake_response(content: str = "ok", reasoning: str | None = None):
    """Mimic openai.types.chat.ChatCompletion surface used by handlers."""

    class _Msg:
        def __init__(self, c, r):
            self.content = c
            self.reasoning_content = r
            self.tool_calls = None

    class _Choice:
        def __init__(self, m):
            self.message = m

    class _R:
        def __init__(self, c, r):
            self.choices = [_Choice(_Msg(c, r))]

    return _R(content, reasoning)


# ── client resolution ─────────────────────────────────────────────────────────


def test_resolve_client_with_user_key_no_fallback(fake_settings):
    _, fallback = lite_client._resolve_client("sk-user-123", settings=fake_settings)
    assert fallback is False


def test_resolve_client_without_user_key_falls_back_to_master(fake_settings):
    _, fallback = lite_client._resolve_client(None, settings=fake_settings)
    assert fallback is True


def test_resolve_client_caches_by_key(fake_settings):
    a, _ = lite_client._resolve_client("sk-A", settings=fake_settings)
    b, _ = lite_client._resolve_client("sk-A", settings=fake_settings)
    c, _ = lite_client._resolve_client("sk-B", settings=fake_settings)
    assert a is b, "same key must return cached client"
    assert a is not c, "different key must get a different client"


# ── extra_body user attribution ───────────────────────────────────────────────


def test_extra_body_injects_user_alias():
    eb = lite_client._extra_body_with_user("tg:123")
    assert eb["metadata"]["user_api_key_alias"] == "tg:123"


def test_extra_body_preserves_existing_metadata():
    eb = lite_client._extra_body_with_user("tg:42", {"metadata": {"trace_id": "abc"}, "top_k": 20})
    assert eb["metadata"]["trace_id"] == "abc"
    assert eb["metadata"]["user_api_key_alias"] == "tg:42"
    assert eb["top_k"] == 20  # unrelated keys preserved


def test_extra_body_no_user_returns_dict_copy():
    eb = lite_client._extra_body_with_user(None, {"top_k": 20})
    assert eb == {"top_k": 20}
    assert "metadata" not in eb


# ── handle_auto wiring ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_handle_auto_passes_user_and_api_key(fake_settings):
    mock_create = AsyncMock(return_value=_fake_response("routed"))
    captured_key: dict = {}

    def fake_client_factory(key, base_url):
        captured_key["key"] = key
        client = AsyncMock()
        client.chat.completions.create = mock_create
        return client

    with (
        patch.object(lite_client, "_client_for", side_effect=fake_client_factory),
        patch.object(lite_client, "get_settings", return_value=fake_settings),
    ):
        result = await lite_client.handle_auto("hi", api_key="sk-user", user_id="tg:999")

    assert result == "routed"
    assert captured_key["key"] == "sk-user"
    # Called with user=tg:999 and metadata.user_api_key_alias=tg:999
    call_kwargs = mock_create.call_args.kwargs
    assert call_kwargs["user"] == "tg:999"
    assert call_kwargs["extra_body"]["metadata"]["user_api_key_alias"] == "tg:999"
    assert call_kwargs["model"] == "kycai"


@pytest.mark.asyncio
async def test_handle_auto_falls_back_to_master_when_no_key(fake_settings):
    captured_key: dict = {}

    def fake_client_factory(key, base_url):
        captured_key["key"] = key
        client = AsyncMock()
        client.chat.completions.create = AsyncMock(return_value=_fake_response("ok"))
        return client

    with (
        patch.object(lite_client, "_client_for", side_effect=fake_client_factory),
        patch.object(lite_client, "get_settings", return_value=fake_settings),
    ):
        await lite_client.handle_auto("hi", api_key=None, user_id="tg:999")

    assert captured_key["key"] == "sk-master"


# ── budget error translation ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_handle_auto_translates_budget_error(fake_settings):
    def fake_client_factory(key, base_url):
        client = AsyncMock()
        client.chat.completions.create = AsyncMock(
            side_effect=Exception("Error: BudgetExceededError - limit reached")
        )
        return client

    with (
        patch.object(lite_client, "_client_for", side_effect=fake_client_factory),
        patch.object(lite_client, "get_settings", return_value=fake_settings),
        pytest.raises(lite_client.BudgetExceededError),
    ):
        await lite_client.handle_auto("hi", api_key="sk-user", user_id="tg:1")


@pytest.mark.asyncio
async def test_handle_auto_propagates_non_budget_errors(fake_settings):
    def fake_client_factory(key, base_url):
        client = AsyncMock()
        client.chat.completions.create = AsyncMock(side_effect=RuntimeError("network down"))
        return client

    with (
        patch.object(lite_client, "_client_for", side_effect=fake_client_factory),
        patch.object(lite_client, "get_settings", return_value=fake_settings),
        pytest.raises(RuntimeError, match="network down"),
    ):
        # Non-budget error bubbles up as-is (not wrapped in BudgetExceededError)
        await lite_client.handle_auto("hi", api_key="sk-user", user_id="tg:1")


def test_is_budget_error_recognises_variants():
    assert lite_client._is_budget_error(Exception("BudgetExceededError: foo"))
    assert lite_client._is_budget_error(Exception("ExCeEdEd Max Budget"))  # case-insensitive
    assert lite_client._is_budget_error(Exception("rate_limit hit"))
    assert lite_client._is_budget_error(Exception("rpm limit breached"))
    assert lite_client._is_budget_error(Exception("max parallel requests"))


def test_is_budget_error_ignores_unrelated():
    assert not lite_client._is_budget_error(Exception("timeout"))
    assert not lite_client._is_budget_error(Exception("connection refused"))
    assert not lite_client._is_budget_error(RuntimeError("500 internal"))


# ── streaming handler carries attribution ─────────────────────────────────────


@pytest.mark.asyncio
async def test_handle_streaming_passes_user_attribution(fake_settings):
    async def _fake_stream(*_a, **_kw):
        async def gen():
            class _Delta:
                def __init__(self, c):
                    self.content = c

            class _Choice:
                def __init__(self, c):
                    self.delta = _Delta(c)

            class _Chunk:
                def __init__(self, c):
                    self.choices = [_Choice(c)]

            for part in ("hel", "lo"):
                yield _Chunk(part)

        return gen()

    captured_kwargs: dict = {}

    async def fake_create(**kwargs):
        captured_kwargs.update(kwargs)
        return await _fake_stream(**kwargs)

    def fake_client_factory(key, base_url):
        client = AsyncMock()
        client.chat.completions.create = fake_create
        return client

    with (
        patch.object(lite_client, "_client_for", side_effect=fake_client_factory),
        patch.object(lite_client, "get_settings", return_value=fake_settings),
    ):
        chunks = []
        async for c in lite_client.handle_streaming(
            "write hello", role="coder", api_key="sk-u", user_id="tg:55"
        ):
            chunks.append(c)

    assert "".join(chunks) == "hello"
    assert captured_kwargs["user"] == "tg:55"
    assert captured_kwargs["stream"] is True
    assert captured_kwargs["extra_body"]["metadata"]["user_api_key_alias"] == "tg:55"


# ── post-call model resolution (Stage 5 activation fix) ─────────────────────


def _fake_cloud_response(model: str = "or-deepseek-r1", hidden: dict | None = None):
    """Minimal response duck-type for _resolve_actual_model tests."""

    class _R:
        def __init__(self, m, h):
            self.model = m
            self._hidden_params = h

    return _R(model, hidden or {})


def test_resolve_actual_model_prefers_response_model_over_request():
    resp = _fake_cloud_response(model="or-deepseek-r1")
    assert lite_client._resolve_actual_model(resp, "kycai") == "or-deepseek-r1"


def test_resolve_actual_model_falls_back_to_hidden_model_id():
    resp = _fake_cloud_response(model="", hidden={"model_id": "or-sonnet-4"})
    assert lite_client._resolve_actual_model(resp, "kycai") == "or-sonnet-4"


def test_resolve_actual_model_last_resort_request_model():
    class _Empty:
        model = None
        _hidden_params = None

    assert lite_client._resolve_actual_model(_Empty(), "or-free") == "or-free"


def test_resolve_actual_model_all_missing_returns_none():
    class _Empty:
        pass

    assert lite_client._resolve_actual_model(_Empty(), None) is None


@pytest.mark.asyncio
async def test_record_cloud_if_applicable_uses_response_model_for_promoted_call():
    """Pre-hook promotes ``kycai`` → ``or-deepseek-r1``. Post-call writer
    must see the promoted alias, not the request's pre-hook ``kycai``."""
    resp = _fake_cloud_response(model="or-deepseek-r1")

    with patch("kycai.llm.cloud_cost.record_cloud_call", new=AsyncMock()) as m:
        await lite_client._record_cloud_if_applicable(
            resp, request_model="kycai", user_id="tg:44823716", start_monotonic=0.0
        )

    m.assert_awaited_once()
    assert m.call_args.kwargs["model_alias"] == "or-deepseek-r1"
    assert m.call_args.kwargs["user_id"] == "tg:44823716"


@pytest.mark.asyncio
async def test_record_cloud_if_applicable_honours_hidden_fallback():
    resp = _fake_cloud_response(model="", hidden={"model_id": "or-sonnet-4"})

    with patch("kycai.llm.cloud_cost.record_cloud_call", new=AsyncMock()) as m:
        await lite_client._record_cloud_if_applicable(
            resp, request_model="kycai", user_id="tg:1", start_monotonic=0.0
        )

    m.assert_awaited_once()
    assert m.call_args.kwargs["model_alias"] == "or-sonnet-4"


@pytest.mark.asyncio
async def test_record_cloud_if_applicable_still_called_for_local_model_but_short_circuits():
    """Non-cloud aliases reach record_cloud_call; that function filters via
    is_cloud_alias(). The wrapper's responsibility is just to hand the
    resolved alias forward — so for kus-* it still fires the call, but the
    writer is a no-op. We assert the resolved alias matches the response."""
    resp = _fake_cloud_response(model="kus-reasoning")

    with patch("kycai.llm.cloud_cost.record_cloud_call", new=AsyncMock()) as m:
        await lite_client._record_cloud_if_applicable(
            resp, request_model="kycai", user_id="tg:1", start_monotonic=0.0
        )

    m.assert_awaited_once()
    assert m.call_args.kwargs["model_alias"] == "kus-reasoning"


@pytest.mark.asyncio
async def test_record_cloud_if_applicable_no_model_anywhere_is_noop():
    class _Empty:
        pass

    with patch("kycai.llm.cloud_cost.record_cloud_call", new=AsyncMock()) as m:
        await lite_client._record_cloud_if_applicable(
            _Empty(), request_model=None, user_id="tg:1", start_monotonic=0.0
        )

    m.assert_not_awaited()


@pytest.mark.asyncio
async def test_record_cloud_swallows_record_exception():
    """Cost-tracking failures never leak to inference caller."""
    resp = _fake_cloud_response(model="or-deepseek-r1")

    async def _boom(**kw):
        raise RuntimeError("db down")

    with patch("kycai.llm.cloud_cost.record_cloud_call", side_effect=_boom):
        # Should not raise
        await lite_client._record_cloud_if_applicable(
            resp, request_model="kycai", user_id="tg:1", start_monotonic=0.0
        )
