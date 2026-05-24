"""Sampling параметры per role — из официальных Qwen3.6 / Qwen3-Coder model cards.

Использование:
    from kycai.llm.sampling import SAMPLING
    params = SAMPLING.reasoning
    kwargs = params.to_openai_kwargs()
    response = await client.chat.completions.create(messages=[...], **kwargs)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ModelSamplingParams:
    model: str
    temperature: float
    top_p: float
    top_k: int
    min_p: float = 0.0
    presence_penalty: float = 1.5
    repetition_penalty: float = 1.0
    max_tokens: int = 32768
    enable_thinking: bool = False
    preserve_thinking: bool = False

    def to_openai_kwargs(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "presence_penalty": self.presence_penalty,
            "max_tokens": self.max_tokens,
            "extra_body": {
                "top_k": self.top_k,
                "min_p": self.min_p,
                "repetition_penalty": self.repetition_penalty,
                "chat_template_kwargs": {
                    "enable_thinking": self.enable_thinking,
                    **({"preserve_thinking": True} if self.preserve_thinking else {}),
                },
            },
        }


# Qwen3.6 non-thinking general
# Phase A (Track 4 §8): presence_penalty tightened 1.5 → 0.8. The Qwen card
# lists 1.5 as upper bound for "Chinese/English free dialogue" but the
# empirical side-effect in long RU answers is token-dropping at the end of
# paragraphs. 0.8 keeps enough diversity while restoring sentence endings.
CHAT_DEFAULT = ModelSamplingParams(
    model="kus-chat",
    temperature=0.7,
    top_p=0.8,
    top_k=20,
    presence_penalty=0.8,
    repetition_penalty=1.0,
    max_tokens=32768,
    enable_thinking=False,
)

# Qwen3.6 thinking general
# Phase A (Track 4 §8): max_tokens reduced 81920 → 16384. The 80k ceiling
# was a safety valve for runaway thinking chains; in practice /think
# finishes under 8k in >99% of cases and the tall ceiling makes the server
# reserve VRAM it never uses.
# Phase F.4 2026-04-27: bumped 16384 → 32768. Reason: tool-call iterations
# that inline ~20 KB cloud-file content into a ``micro_write`` arg
# (CSV/JSON/log) need >16k tokens for {reasoning trace + tool-call JSON
# args}. Observed truncation: vLLM rejected with «Unterminated string at
# col 20626» when a Workout_Routine.csv (~20 KB) was being passed through
# cloud_read → micro_write. 32k is half what coder gets and matches what
# CSV-of-1k-rows-and-CSV+stdout chain typically uses.
REASONING_DEFAULT = ModelSamplingParams(
    model="kus-reasoning",
    temperature=1.0,
    top_p=0.95,
    top_k=20,
    presence_penalty=1.5,
    repetition_penalty=1.0,
    max_tokens=32768,
    enable_thinking=True,
    preserve_thinking=True,
)

# Qwen3.6 instruct reasoning (hard tasks)
REASONING_HARD = ModelSamplingParams(
    model="kus-reasoning",
    temperature=1.0,
    top_p=1.0,
    top_k=40,
    presence_penalty=2.0,
    repetition_penalty=1.0,
    max_tokens=81920,
    enable_thinking=True,
    preserve_thinking=True,
)

# Reasoning model used for structured-JSON tasks (research
# orchestrator). Same Qwen3.6 backbone as REASONING_DEFAULT but
# with thinking OFF so the entire context goes to the JSON
# payload. Reasoning model > chat model here because abliterated
# Heretic-Q4 (kus-chat) often code-switches to English mid-Russian
# response, breaking the language hard rule. Phase F.7.
RESEARCH_ORCHESTRATOR = ModelSamplingParams(
    model="kus-reasoning",
    temperature=0.7,
    top_p=0.8,
    top_k=20,
    presence_penalty=0.5,
    repetition_penalty=1.0,
    # Phase 4 (P8) — was 8192. The plan-emit response now has to
    # carry: report_title + summary + search_anchor + entities[] +
    # target_pages + target_sources + formatting_meta{8 fields} +
    # 8-12 plan steps (each title+description). With JSON overhead
    # the worst case is ~3-4k tokens; 8k headroom was tight enough
    # that one Russian course-work request truncated mid-array,
    # producing a parse failure that fell back to a 1-step «General
    # research» plan. 24k is comfortable for any plausible payload
    # and still leaves the 262k context window mostly empty.
    max_tokens=24576,
    enable_thinking=False,
)

# Phase C research-deep-overhaul — claim extractor. One LLM call per
# fetched source, schema-validated to a list[ClaimCard]. Lower temp
# than the orchestrator because we want deterministic JSON, not
# narrative variety. Thinking off — output is structured, not prose.
RESEARCH_CLAIM_EXTRACTOR = ModelSamplingParams(
    model="kus-reasoning",
    temperature=0.3,
    top_p=0.7,
    top_k=20,
    presence_penalty=0.0,
    repetition_penalty=1.0,
    max_tokens=4096,
    enable_thinking=False,
)

# Phase D research-deep-overhaul — adversarial audit. Different model
# (kus-coder, non-abliterated FP8) acts as the skeptic so the audit
# isn't running on the same backbone that may have made the claim.
RESEARCH_SKEPTIC = ModelSamplingParams(
    model="kus-coder",
    temperature=0.3,
    top_p=0.8,
    top_k=20,
    presence_penalty=0.0,
    repetition_penalty=1.05,
    max_tokens=8192,
    enable_thinking=False,
)

# Final report synthesis (deep-research style). 64k-token budget so
# the model can produce a proper 30-50 page document — not just a
# 2-paragraph summary. Thinking off because we want every token to
# go to the report body.
RESEARCH_SYNTHESIS = ModelSamplingParams(
    model="kus-reasoning",
    temperature=0.7,
    top_p=0.9,
    top_k=20,
    presence_penalty=0.3,
    repetition_penalty=1.0,
    max_tokens=65536,
    enable_thinking=False,
)

# Qwen3-Coder-30B-A3B-Instruct
CODER_DEFAULT = ModelSamplingParams(
    model="kus-coder",
    temperature=0.7,
    top_p=0.8,
    top_k=20,
    presence_penalty=0.0,
    repetition_penalty=1.05,
    max_tokens=65536,
    enable_thinking=False,
)

# Qwen3.6 thinking for precise coding (WebDev)
CODER_PRECISE = ModelSamplingParams(
    model="kus-coder",
    temperature=0.6,
    top_p=0.95,
    top_k=20,
    presence_penalty=0.0,
    repetition_penalty=1.0,
    max_tokens=65536,
    enable_thinking=False,
)


@dataclass
class SamplingProfiles:
    chat: ModelSamplingParams = field(default_factory=lambda: CHAT_DEFAULT)
    reasoning: ModelSamplingParams = field(default_factory=lambda: REASONING_DEFAULT)
    reasoning_hard: ModelSamplingParams = field(default_factory=lambda: REASONING_HARD)
    research_orchestrator: ModelSamplingParams = field(default_factory=lambda: RESEARCH_ORCHESTRATOR)
    research_claim_extractor: ModelSamplingParams = field(default_factory=lambda: RESEARCH_CLAIM_EXTRACTOR)
    research_skeptic: ModelSamplingParams = field(default_factory=lambda: RESEARCH_SKEPTIC)
    research_synthesis: ModelSamplingParams = field(default_factory=lambda: RESEARCH_SYNTHESIS)
    coder: ModelSamplingParams = field(default_factory=lambda: CODER_DEFAULT)
    coder_precise: ModelSamplingParams = field(default_factory=lambda: CODER_PRECISE)

    def by_role(self, role: str) -> ModelSamplingParams:
        key = role.lower().replace("-", "_")
        return {
            "chat": self.chat,
            "kus_chat": self.chat,
            "reasoning": self.reasoning,
            "kus_reasoning": self.reasoning,
            "reasoning_hard": self.reasoning_hard,
            "research_orchestrator": self.research_orchestrator,
            "research_claim_extractor": self.research_claim_extractor,
            "research_skeptic": self.research_skeptic,
            "research_synthesis": self.research_synthesis,
            "coder": self.coder,
            "kus_coder": self.coder,
            "coder_precise": self.coder_precise,
        }.get(key, self.chat)


SAMPLING = SamplingProfiles()
