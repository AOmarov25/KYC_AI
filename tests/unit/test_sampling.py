"""Unit tests for src/kycai/llm/sampling.py.

Each preset must produce an OpenAI-compatible kwargs dict that LiteLLM /
vLLM will accept. Values must match the Qwen3.6 / Qwen3-Coder official
model cards (see pyproject references in CLAUDE.md).
"""

from __future__ import annotations

import pytest

from kycai.llm.sampling import (
    CHAT_DEFAULT,
    CODER_DEFAULT,
    CODER_PRECISE,
    REASONING_DEFAULT,
    REASONING_HARD,
    SAMPLING,
    SamplingProfiles,
)


# ── official model-card values ────────────────────────────────────────────────


def test_chat_default_matches_qwen_non_thinking():
    p = CHAT_DEFAULT
    assert p.model == "kus-chat"
    assert p.temperature == 0.7
    assert p.top_p == 0.8
    assert p.top_k == 20
    # Phase A (Track 4 §8) tightened presence_penalty 1.5 → 0.8 to stop
    # RU long-answer token drops at paragraph endings.
    assert p.presence_penalty == 0.8
    assert p.enable_thinking is False


def test_reasoning_default_matches_qwen_thinking():
    p = REASONING_DEFAULT
    assert p.model == "kus-reasoning"
    assert p.temperature == 1.0
    assert p.top_p == 0.95
    assert p.top_k == 20
    assert p.presence_penalty == 1.5
    # Phase A (Track 4 §8) — 81920 was a runaway-chain safety valve; the
    # reserved VRAM was wasted since /think finishes <8k in >99% of runs.
    assert p.max_tokens == 32768
    assert p.enable_thinking is True
    assert p.preserve_thinking is True


def test_coder_default_matches_qwen3_coder():
    p = CODER_DEFAULT
    assert p.model == "kus-coder"
    assert p.temperature == 0.7
    assert p.top_p == 0.8
    assert p.top_k == 20
    assert p.repetition_penalty == 1.05  # Qwen3-Coder official
    assert p.enable_thinking is False


# ── to_openai_kwargs produces valid OpenAI-compatible dict ────────────────────


@pytest.mark.parametrize(
    "preset",
    [CHAT_DEFAULT, REASONING_DEFAULT, REASONING_HARD, CODER_DEFAULT, CODER_PRECISE],
)
def test_to_openai_kwargs_shape(preset):
    kw = preset.to_openai_kwargs()
    # Required top-level keys
    for k in ("model", "temperature", "top_p", "presence_penalty", "max_tokens", "extra_body"):
        assert k in kw, f"{preset.model}: missing {k}"
    # Types that OpenAI / LiteLLM expect
    assert isinstance(kw["model"], str)
    assert isinstance(kw["temperature"], float)
    assert 0.0 < kw["temperature"] <= 2.0
    assert 0.0 < kw["top_p"] <= 1.0
    assert kw["max_tokens"] > 0
    assert isinstance(kw["extra_body"], dict)


@pytest.mark.parametrize(
    "preset",
    [CHAT_DEFAULT, REASONING_DEFAULT, REASONING_HARD, CODER_DEFAULT, CODER_PRECISE],
)
def test_extra_body_has_vllm_fields(preset):
    eb = preset.to_openai_kwargs()["extra_body"]
    for k in ("top_k", "min_p", "repetition_penalty", "chat_template_kwargs"):
        assert k in eb, f"{preset.model}: extra_body missing {k}"
    assert isinstance(eb["chat_template_kwargs"], dict)


def test_thinking_passed_through_chat_template_kwargs():
    ct = REASONING_DEFAULT.to_openai_kwargs()["extra_body"]["chat_template_kwargs"]
    assert ct["enable_thinking"] is True
    assert ct["preserve_thinking"] is True

    ct = CHAT_DEFAULT.to_openai_kwargs()["extra_body"]["chat_template_kwargs"]
    assert ct["enable_thinking"] is False
    assert "preserve_thinking" not in ct  # absent when disabled


# ── SamplingProfiles.by_role ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("role", "expected_model"),
    [
        ("chat", "kus-chat"),
        ("kus_chat", "kus-chat"),
        ("kus-chat", "kus-chat"),  # dash normalized to underscore
        ("reasoning", "kus-reasoning"),
        ("kus_reasoning", "kus-reasoning"),
        ("reasoning_hard", "kus-reasoning"),
        ("coder", "kus-coder"),
        ("coder_precise", "kus-coder"),
        ("kus_coder", "kus-coder"),
    ],
)
def test_by_role_lookup(role, expected_model):
    p = SAMPLING.by_role(role)
    assert p.model == expected_model


def test_by_role_unknown_falls_back_to_chat():
    p = SAMPLING.by_role("completely-made-up")
    assert p.model == "kus-chat"


# ── invariants ────────────────────────────────────────────────────────────────


def test_all_presets_have_thinking_flag_consistent():
    """enable_thinking=False means preserve_thinking=False too (not leaked)."""
    for name in ("chat", "coder", "coder_precise"):
        p = SAMPLING.by_role(name)
        assert p.enable_thinking is False
        assert p.preserve_thinking is False


def test_singleton_sampling_is_profiles_instance():
    assert isinstance(SAMPLING, SamplingProfiles)


def test_model_params_are_frozen():
    """ModelSamplingParams is frozen — mutations should raise FrozenInstanceError."""
    from dataclasses import FrozenInstanceError

    with pytest.raises(FrozenInstanceError):
        CHAT_DEFAULT.temperature = 999.0  # type: ignore[misc]
