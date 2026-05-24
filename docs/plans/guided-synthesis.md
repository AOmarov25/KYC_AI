# Guided-JSON synthesis — implementation plan

**Status:** approved 2026-04-27 by repo owner. Phase 0 sanity-check passed.
**Backup point before this work:** git tag `pre-guided-synthesis-20260427`,
docker image tag `kycai-telegram:pre-guided-synthesis-20260427` (image
ID `8d7087a47121`). Rollback: see `~/.claude/projects/-data-projects-kyc/
memory/project_pre_guided_synthesis_backup.md`.

---

## 1. Goal

Replace the free-form **synthesis turn** at the end of the reasoning-lane
agent loop with a structured-output (xgrammar/JSON-schema) call whose
result is **mechanically validated** against actually-succeeded tool
calls before being shown to the user.

This eliminates the entire class of "model claims it did X without
calling tool X" hallucinations on the reasoning lane (kus-reasoning,
abliterated Qwen3.6-35B NVFP4) without requiring a model swap.

## 2. Scope

| Lane | Apply guided synthesis? | Why |
|---|---|---|
| **Reasoning** (kus-reasoning) | **YES** | Abliterated, hallucinates aggressively. This is the target. |
| **Coder** (kus-coder, FP8 official) | NO | Streaming free-form is the UX (`/code`), and the model is non-abliterated → much less prone to fabrication. |
| **Chat** (kus-chat, llama.cpp on Alex2) | NO | Small-talk lane, no tools registered, no claims to verify. |

**Flag:** `GUIDED_SYNTHESIS_ENABLED` in `.env`, default **`false`** until
soak passes. Single env switch, requires container recreate.

**Rollout:** flip on for **all users at once** (not phased per-tier — owner's call).

## 3. Phase 0 result (pinned)

vLLM 0.19.2rc1 + xgrammar 0.1.33 + reasoning model verified working:

* `response_format={"type":"json_schema",...}` non-streaming → 1.2 s,
  content strictly conforms to schema (`tool: "cloud_delete"` from
  enum, no extra fields).
* `response_format=...` + `stream: true` → 1094 chunks streamed,
  content tokens emit valid JSON token-by-token.
* `--reasoning-parser qwen3` already on the vLLM cmdline → reasoning
  trace lands in separate `reasoning` field (free-form), `content`
  field is what gets schema-constrained. **Architecturally ideal.**
* Latency hit on synthesis turn: minimal IF reasoning is disabled
  for that one call (`chat_template_kwargs={"enable_thinking":false}`).
  Without disabling, ~5–9 s due to ~1000-token reasoning prefix —
  acceptable but noticeable.

## 4. Architectural decisions (final)

| # | Decision | Why |
|---|---|---|
| 1 | `verb` field is **free-form** RU/EN string (not enum) | Constraining is over-restrictive; we constrain `cite_tool` instead |
| 2 | `cite_tool` enum is **dynamically built per-turn** from this turn's registered tools | Smaller prompt, tighter constraint |
| 3 | `outcome_lines` is a **subset** of `tools_succeeded` (not equal) | Model can summarize what to mention; no force-include |
| 4 | Failed tool calls go into `context_lines` as descriptive prose, not `outcome_lines` | Keeps OutcomeLine semantics = "succeeded action" |
| 5 | Optional `refusal: str` field for "couldn't do" | If set, `outcome_lines` must be empty |
| 6 | **Disable thinking on synthesis turn** (`enable_thinking=false`) | First content token arrives ~immediately; no need for `<think>` on synthesis (agent loop already finished thinking through tool choices) |
| 7 | Phase 1 implementation: **wait for full JSON, render once** | Phase 2 enhancement = partial-JSON streaming for incremental render |
| 8 | **Single LLM call** (in-loop replacement), not two-stage | Saves latency; agent_loop swaps `response_format` when synthesis turn detected |
| 9 | JSON parse / validation failure → log + fall back to today's free-form path with honesty.py guard | Graceful degradation |
| 10 | **Honesty.py applies only to `context_lines[].text`** after migration | `outcome_lines` validated structurally; if context-line trips honesty regex → drop that line, don't rewrite the entire reply |
| 11 | Intent detectors (`_is_cloud_delete_intent`, `_micro_intent_tool`) **stay as-is** | They solve a different problem (force tool to actually be called); guided JSON only prevents lying about results |
| 12 | If everything dropped after validation → render generic fallback "не смог сформировать ответ" + log | Avoid blank reply |

## 5. Schema

```python
# src/kycai/agents/synthesis_schema.py

from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, Field, field_validator


class OutcomeLine(BaseModel):
    """One past-tense action claim. Must cite a tool call this turn."""

    verb: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "Past-tense verb in user language: «удалил», «saved», "
            "«создал», «moved». Free-form."
        ),
    )
    object: str = Field(
        ...,
        max_length=512,
        description=(
            "What was acted on: filename / folder / target. May be "
            "empty for actions like 'listed your cloud root'."
        ),
    )
    cite_tool: str = Field(
        ...,
        description=(
            "EXACT name of the tool that backs this claim. Must be a "
            "tool that succeeded this turn — schema enum is built "
            "dynamically per call."
        ),
    )
    detail: str | None = Field(
        default=None,
        max_length=256,
        description="Optional addendum: «28 KB», «as backup.zip».",
    )


class ContextLine(BaseModel):
    """One descriptive narrative line. NO past-tense first-person
    action claims (those go in outcome_lines)."""

    text: str = Field(..., min_length=1, max_length=2000)


class SynthesisOutput(BaseModel):
    """Complete validated synthesis-turn output."""

    outcome_lines: list[OutcomeLine] = Field(default_factory=list)
    context_lines: list[ContextLine] = Field(default_factory=list)
    refusal: str | None = Field(
        default=None,
        max_length=1000,
        description=(
            "Set ONLY when the user's request could not be fulfilled. "
            "When set, outcome_lines must be empty."
        ),
    )

    @field_validator("refusal")
    @classmethod
    def _refusal_excludes_outcomes(cls, v, info):
        if v is not None:
            outcomes = info.data.get("outcome_lines") or []
            if outcomes:
                raise ValueError(
                    "refusal must be empty when outcome_lines is non-empty"
                )
        return v


def build_dynamic_schema(succeeded_tools: list[str]) -> dict:
    """Materialize the json_schema for one turn — cite_tool enum is
    constrained to the tools that actually succeeded this turn (subset
    relation; honest claims only)."""
    base = SynthesisOutput.model_json_schema()
    tool_field = (
        base["$defs"]["OutcomeLine"]["properties"]["cite_tool"]
    )
    tool_field["enum"] = succeeded_tools or [""]
    if not succeeded_tools:
        # Edge case: no tools succeeded — outcome_lines must be empty
        # too. Tighten the array constraint.
        base["properties"]["outcome_lines"]["maxItems"] = 0
    return base
```

## 6. Renderer

```python
# src/kycai/agents/synthesis_schema.py (continued)

# Bullet emojis per tool family — visual signal to the user.
_TOOL_EMOJI: dict[str, str] = {
    "cloud_delete": "🗑️",
    "cloud_write": "💾",
    "cloud_save_attachment": "💾",
    "cloud_archive": "📦",
    "cloud_extract": "📂",
    "cloud_list": "📋",
    "cloud_read": "📖",
    "cloud_search": "🔍",
    "vault_create_note": "📝",
    "vault_update_note": "✏️",
    "vault_delete_note": "🗑️",
    "micro_run": "▶️",
    "micro_write": "💾",
    "build_file": "📄",
    # default — see _format_outcome
}


def _format_outcome(line: OutcomeLine) -> str:
    emoji = _TOOL_EMOJI.get(line.cite_tool, "✅")
    base = f"{emoji} {line.verb} {line.object}".rstrip()
    if line.detail:
        base += f" ({line.detail})"
    return base


def render_synthesis(out: SynthesisOutput) -> str:
    """Convert validated SynthesisOutput → user-facing text."""
    if out.refusal:
        return out.refusal

    parts: list[str] = []
    for ol in out.outcome_lines:
        parts.append(_format_outcome(ol))
    if out.outcome_lines and out.context_lines:
        parts.append("")  # blank line separator
    for cl in out.context_lines:
        parts.append(cl.text)

    if not parts:
        return (
            "Не смог сформировать ответ — повторите запрос явно "
            "(например, «удали папку archive»)."
        )
    return "\n".join(parts)
```

## 7. Implementation phases

### Phase 1 — Schema + renderer + tests (3 h)

* `src/kycai/agents/synthesis_schema.py` — pydantic models from §5
  + render function from §6
* `tests/unit/test_synthesis_schema.py` — happy path, refusal, empty,
  dynamic enum tightening, render with all tool emojis
* No integration with agent_loop yet

**Acceptance:** `pytest tests/unit/test_synthesis_schema.py -q` green.

### Phase 2 — Synthesis runner (3 h)

* `src/kycai/agents/synthesis_runner.py` — single function:

  ```python
  async def run_guided_synthesis(
      *, llm_client, messages, succeeded_tools, lane,
  ) -> tuple[str, dict]:
      """Returns (rendered_text, debug_info). Falls back to free-form
      on JSON parse/validation failure."""
  ```

* Builds dynamic schema, calls llm_client with
  `response_format={"type":"json_schema","json_schema":{"name":"synthesis","schema":<schema>}}`
  and `chat_template_kwargs={"enable_thinking":false}`.
* Parses, validates, renders. On any failure → falls back to a
  second free-form call + applies honesty.py.
* `tests/unit/test_synthesis_runner.py` with mock LLM client.

**Acceptance:** runner unit-tested, fallback path tested, smoke against
live vLLM passes.

### Phase 3 — Wire into agent_loop (3 h)

* In `src/kycai/agents/agent_loop.py` synthesis turn detection:
  * When iteration's response is text-only (no tool_calls), AND
    `_lane == "reasoning"`, AND `tools_succeeded` non-empty, AND
    `settings.guided_synthesis_enabled` → call
    `run_guided_synthesis()` instead of returning raw content.
  * Otherwise → existing path.
* Honesty.py invocation moves AFTER guided synthesis (apply only on
  context_lines text + final fallback path).

**Acceptance:** full agent_loop integration tests pass; honesty
no longer reaches outcome_lines text.

### Phase 4 — Feature flag + config plumbing (1 h)

* `src/kycai/config/settings.py` — add `guided_synthesis_enabled: bool = False`
* `.env.example` — document the flag
* No changes to docker-compose (env passes through automatically)

**Acceptance:** `GUIDED_SYNTHESIS_ENABLED=true` flips behavior;
`=false` leaves agent_loop unchanged.

### Phase 5 — Cleanup of redundant guards (later, after soak) (2-3 h)

After ≥7 days of guided synthesis running with no rollback signal,
trim the now-redundant safety net:

* `src/kycai/agents/system_prompts.py` — remove paragraphs that
  exist solely to discourage fabrication:
  * "DO NOT REFUSE: phrases like 'у меня нет прямого доступа'…"
    (~200 tokens)
  * "If either step errors, surface the error verbatim — DO NOT
    fabricate success"
  * "Always do this chain when the user references a file 'in the
    cloud' — never claim micro_run can see cloud files directly"
* `src/kycai/agents/honesty.py` — collapse 6 categories to 1-2
  narrow safety-net regexes that only inspect `context_lines` text.
* Re-evaluate intent detectors `_is_cloud_delete_intent` /
  `_micro_intent_tool`. They serve a different problem (forcing the
  tool to actually be called) — likely keep, but trim the regex
  alts that whack-a-moled around hallucinations specifically.
* Bump history-keep limit (`agent_loop._truncate_history`) from 30 →
  50 messages on reasoning lane — model is more reliable, can hold
  more context.

**Net effect on reasoning lane:** ~−1500 tokens of system prompt,
longer history retention, fewer regex interactions to debug.

**Acceptance:** owner-approved cleanup commit; metrics still healthy
after 3 days.

### Phase 6 — Tests (2-3 h, parallel with phases 1-3)

Test files / coverage:

| File | Cases |
|---|---|
| `tests/unit/test_synthesis_schema.py` | dataclass parsing, invalid cite_tool rejected by enum, refusal+outcome_lines mutex, empty schema with no successes |
| `tests/unit/test_synthesis_runner.py` | mock vLLM returning valid JSON → rendered text, mock returning malformed JSON → fallback path, mock returning JSON with cite_tool not in succeeded → drop line |
| `tests/integration/test_agent_loop_guided.py` | (new) full agent_loop with guided synthesis enabled, mock model returns JSON, validates rendered text matches expectations |
| `tests/smoke/test_guided_smoke.py` | (new, marked `@pytest.mark.smoke`) hits live `kus-reasoning` over docker network, asserts JSON output validates |

Existing 166 tests must remain green.

### Phase 7 — Deploy + soak (production)

```bash
# 1. Build
docker compose build telegram-bot

# 2. Apply flag (default off)
echo 'GUIDED_SYNTHESIS_ENABLED=false' >> .env  # confirm or set

# 3. Recreate (synthesis OFF — should behave identical to today)
docker compose up -d --force-recreate telegram-bot

# 4. Verify health (no regression)
docker logs --tail 50 kyc-telegram-bot-1 | grep -E 'started|webhook|ERROR'

# 5. Smoke test owner's previous failure scenarios
#    (а) «покажи моё облако»
#    (б) «удали папку archive»
#    (в) «закинь в микро и запусти»
#    (г) «перенеси из workspace в облако»
#    All should still work as before (flag is off).

# 6. Flip the flag
sed -i 's/GUIDED_SYNTHESIS_ENABLED=false/GUIDED_SYNTHESIS_ENABLED=true/' .env
docker compose up -d --force-recreate telegram-bot

# 7. Re-run smoke. Expected: structured replies, no fabrication.

# 8. Soak — 24-48 h watching:
#    - kyc-telegram-bot logs for `agent_loop.guided_synthesis.*` events
#    - synthesis.schema_violation_rate, synthesis.json_parse_failures
#    - user-facing latency (no perceived regression)
```

**Rollback** at any point during phases 1-7:

```bash
# Code rollback (reverts ALL session work):
git reset --hard pre-guided-synthesis-20260427

# Image rollback:
docker tag kycai-telegram:pre-guided-synthesis-20260427 \
           kycai-telegram:latest
docker compose up -d --force-recreate telegram-bot

# Flag-only (keeps code, just disables the new path):
sed -i 's/GUIDED_SYNTHESIS_ENABLED=true/GUIDED_SYNTHESIS_ENABLED=false/' .env
docker compose up -d --force-recreate telegram-bot
```

## 8. Metrics (must instrument)

Add structlog events in `synthesis_runner.py`:

| Event | Fields | Purpose |
|---|---|---|
| `synthesis.guided_attempted` | user_id, lane, succeeded_tools_count | volume |
| `synthesis.guided_succeeded` | user_id, latency_ms, outcome_count, context_count | success rate |
| `synthesis.json_parse_failed` | user_id, raw_content_preview | xgrammar misbehavior canary |
| `synthesis.validation_dropped_line` | user_id, line_kind, reason, cite_tool | shows model trying to lie even with schema |
| `synthesis.empty_after_validation` | user_id | fallback frequency — should be ~0 |
| `synthesis.fallback_to_freeform` | user_id, reason | how often we lose the structural guarantee |

Prometheus counters wrapped around these (use existing
`kycai.observability.metrics` module).

**Success criteria after soak:**

* `synthesis.json_parse_failed` rate < 0.5%
* `synthesis.empty_after_validation` rate < 1%
* `honesty.fallback_rate` (existing) drops by ≥80% on reasoning lane
* P95 synthesis latency increase < 30%
* No new spikes in user-reported confusion / robotic-feel complaints

## 9. Open / future work

* **Phase 2 enhancement:** partial-JSON streaming with `partial-json-parser`
  — render `outcome_lines` as they complete, edit Telegram message in
  place. Adds ~3-4 h of work; do this only after Phase 7 soak proves
  the structural part is reliable.
* **Apply to coder lane** if ever observed lying — current data
  doesn't justify, but the path is identical.
* **Per-user opt-out** — currently global. If a user complains the
  reply feels too robotic, easy to add user_id allow/deny set.

## 10. File-by-file summary

| File | Phase | Action |
|---|---|---|
| `src/kycai/agents/synthesis_schema.py` | 1 | NEW |
| `src/kycai/agents/synthesis_runner.py` | 2 | NEW |
| `src/kycai/agents/agent_loop.py` | 3 | EDIT — synthesis turn dispatch |
| `src/kycai/agents/honesty.py` | 3 | EDIT — apply only to context_lines (post-validation) |
| `src/kycai/config/settings.py` | 4 | EDIT — add flag |
| `.env.example` | 4 | EDIT — document flag |
| `tests/unit/test_synthesis_schema.py` | 1, 6 | NEW |
| `tests/unit/test_synthesis_runner.py` | 2, 6 | NEW |
| `tests/integration/test_agent_loop_guided.py` | 3, 6 | NEW |
| `tests/smoke/test_guided_smoke.py` | 6 | NEW |
| `src/kycai/agents/system_prompts.py` | 5 (post-soak) | EDIT — trim redundant rules |
| `src/kycai/agents/honesty.py` | 5 (post-soak) | EDIT — collapse to safety net |

## 11. Decision log (for future-me reading this fresh)

* **Why not switch model?** Owner explicitly excluded that option
  this round (and OpenRouter routing). All fixes must work with the
  abliterated reasoning model.
* **Why not just two-stage (Variant 3)?** Phase 0 verified streaming
  + xgrammar both work — Variant 1 (in-loop replacement) preferred.
* **Why subset and not equality on outcome_lines?** Strict equality
  forces model to mention every tool, frequent regenerations.
  Subset gives natural summarization.
* **Why disable thinking on synthesis?** Reasoning trace is ~1000
  tokens for a synthesis turn, adds 5-9 s latency, contributes
  nothing — the model already finished thinking through the tool
  loop. Disabling it on synthesis only is the right scope.
* **Why feature flag rather than direct deploy?** Even with Phase 0
  passing, flag is a one-character flip to abandon the new path
  without touching code.
