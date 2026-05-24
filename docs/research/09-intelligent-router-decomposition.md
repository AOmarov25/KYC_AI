# Track 9 — Intelligent Router + Query Decomposition (Cost-Optimal)

**Status:** research only — no code changes.
**Base SHA:** `da8515d`.
**Date:** 2026-04-23 14:30-16:00 UTC.
**Scope:** design the "local-first smart routing" architecture that
operator asked about — how local model decides what to handle itself,
what to delegate to which cloud model, and when to decompose. Directly
extends Track 8.

---

## 0. Answer to operator's three questions

### Q1: «Does OpenRouter already do this?»

**No.** OpenRouter's `openrouter/auto` picks the best provider *within
OpenRouter's catalog* for ONE model. It does NOT:

- Know about our local `kus-*` models
- Decompose queries into subtasks
- Route subtasks to different models
- See user's vault / history / profile
- Apply cost budgets per-user
- Prefer local-first to save money

**All of the above is OUR layer** on top of OpenRouter.

### Q2: «If we train / load docs into our LLM to split queries — will it work?»

**Yes, but not 'train' in the fine-tuning sense yet.** Start with:
- Prompt-engineering (inline model catalog in local router's prompt)
- RAG (semantic search over model-registry yaml for routing decisions)
- Fine-tune LoRA only if volume >10k turns/day makes it worth it

### Q3: «Local first, then cloud for gaps — right architecture?»

**Idea is right; pure 'always try local first' implementation is
naive.** Three problems:

1. **Double latency for hard queries.** 15s wasted on local attempt
   that fails, then +20s escalating to cloud = 35s user wait instead
   of direct-to-cloud 20s.
2. **"Knowing what you don't know" is hard.** Local model may confidently
   hallucinate; critic to detect this needs equally capable model.
3. **Simple queries don't need critic.** "Как дела" never needs escalation.

The right architecture: **classify upfront which of 4 strategies to use**,
THEN pick model within that strategy. Not "always try local first."

---

## 1. The 4 routing strategies

Every incoming query falls into exactly one strategy:

### Strategy A — Tier-classify upfront (single-call)

Used for 80% of typical conversation (greetings, simple factoids,
obvious coding tasks, casual chat).

**Flow:**
```
Query → classifier (bge-m3 or local 3B) → category + complexity
      → scorer picks one model
      → single LLM call → return
```

**Latency:** 1× main call + ~50-200ms classification overhead.
**Cost:** whatever the single call costs (usually local = $0).
**Accuracy:** 85-95% right-tier picked.

### Strategy B — Local-first + confidence check

Used for "could go either way" queries where local MIGHT be enough
but we want a safety net.

**Flow:**
```
Query → local attempt → local confidence assessment (self-score)
     ├─ if confidence >= 0.8: return local answer
     └─ else: escalate to cloud → return cloud answer
```

**Latency:** 1× local call + maybe 1× cloud if escalation.
Expected ~1.3× local latency on average.
**Cost:** 0 for 70% of queries, cloud cost for 30%.
**Accuracy:** limited by confidence judgment quality.

Use when: medium-complexity queries, RAG-grounded answers, factoid
answers that might be stale.

### Strategy C — Decomposition with per-subtask routing

Used for queries that NATURALLY split into independent subtasks
(batch work, long documents, multi-source research).

**Flow:**
```
Query → Planner (cheap cloud or local) → emits subtask plan (JSON)
     → for each subtask, run in parallel where possible:
          subtask → scorer → pick optimal model → execute
     → Aggregator / Synthesizer → merge → return
```

**Latency:** max(subtask_latency) + aggregator — often FASTER than
monolithic since subtasks parallelise.
**Cost:** can be 10-20× cheaper than monolithic when subtasks hit
cheap tiers.
**Accuracy:** each subtask done by specialist → often HIGHER quality
than single generalist.

Use when: PDFs, multi-file analysis, multi-step research, "do N things
with this data," vault-wide operations.

### Strategy D — Cache-first escalation chain

Used when we expect exact-or-near-duplicate queries (FAQ-style,
reusable reasoning, canned factoids).

**Flow:**
```
Query → hash → semantic cache lookup (pgvector similarity > 0.92)
     ├─ cache hit → return cached answer instantly
     └─ miss → apply Strategy A/B/C → cache result
```

**Latency:** ~5-50ms on hit, normal otherwise.
**Cost:** 0 on hit.

Applies transparently to A/B/C as a wrapper.

---

## 2. Query → strategy classification

How does the system decide which strategy to use?

### 2.1 Simple heuristics (ship first)

```python
def pick_strategy(query, context):
    # Strategy D always wraps others — check cache first
    if semantic_cache_hit(query): return "D_cache_hit"

    tokens = estimate_tokens(query + context)

    # Strategy C — clearly batch
    if tokens > 5000 and has_document_upload(context):
        return "C_decompose"
    if looks_like_batch_task(query):  # "analyse all my notes"
        return "C_decompose"

    # Strategy A — obviously simple or obviously hard
    if is_greeting(query) or is_trivial(query):
        return "A_single_call_local"
    if has_hard_reasoning_markers(query):  # "prove", "design", "analyse deeply"
        return "A_single_call_cloud"

    # Strategy B — everything else (default middle path)
    return "B_local_first_with_critic"
```

All heuristics are regex + token-count. Zero LLM calls to decide
strategy. ~1-3ms.

### 2.2 LLM-based strategy selector (upgrade)

When heuristics aren't enough, upgrade to a **tiny classifier LLM**
(Qwen 0.5B or 1.5B, ~300ms per call):

```python
SYSTEM_PROMPT = """You classify user queries into routing strategies.
Return JSON: {strategy: "A"|"B"|"C"|"D", confidence: 0-1, reason: "..."}.

Strategies:
- A: single clear call to one model (greetings, factoids, code snippets)
- B: local first, verify, escalate if weak (vault Q&A, medium tasks)
- C: decompose into subtasks (PDFs, multi-step, batch)
- D: semantic cache lookup (repeated query pattern)

Model catalog: [... brief model info ...]
User query: {query}
Context: {rag_summary}
"""
```

Cost: ~$0 (local) or ~$0.0001 if using cloud classifier.
Latency: ~300ms.
Accuracy: ~90% correct strategy pick.

---

## 3. Making local model smart for routing — 3 approaches

### 3.1 Option A — Prompt-engineering + inline catalog (ship first)

Small local model gets a condensed catalog as system prompt:

```
You are KYCai's model router. Pick the best model for this query.

MODEL CATALOG (cost per 1M tok input / output in USD):
- kus-chat (local, 9B, $0/$0, 800ms): casual chat, greetings, Russian
  small talk. Strong RU. Limit: 16k context.
- kus-reasoning (local, 35B, $0/$0, 8s): medium reasoning, vault Q&A,
  concept explanation. Good RU. 262k context.
- kus-coder (local, 30B, $0/$0, 6s): code generation in Python/JS/SQL.
  131k context.
- or-sonnet-4 (cloud, $3/$15, 5s): Anthropic Claude Sonnet 4.6. Strong
  writing, long-form, 200k context, multimodal vision.
- or-opus-4 (cloud, $15/$75, 12s): Claude Opus 4.7. Best reasoning,
  use for hardest problems only. 200k context.
- or-gpt-5 (cloud, $10/$30, 8s): GPT-5.3. Strong reasoning + tools.
- or-gpt-5-mini (cloud, $0.25/$2, 1.2s): GPT-5 mini. Fast cheap chat.
- or-deepseek (cloud, $0.27/$1.10, 2.5s): DeepSeek V3.2. Cheap
  agentic tasks, code, extraction. Strong.
- or-gemini (cloud, $1.25/$5, 2s): Gemini 3 Pro. Multimodal primary,
  1M context.
- or-qwen3-coder (cloud, $0.50/$1.80, 3.5s): Qwen3-Coder 480B. Best
  open coder.
- or-free (cloud, $0/$0, 3s): free-tier router, rate-limited.

Rules:
1. Prefer local ($0) unless quality gap matters.
2. For Russian casual chat: always kus-chat.
3. For vault-related: prefer kus-reasoning (privacy).
4. For code > 500 lines: or-qwen3-coder or or-gpt-5.
5. For vision: must pick or-gemini or or-sonnet-4.
6. For hardest reasoning ('prove', 'design complex system'): or-opus-4.
7. Budget remaining: {daily_budget_remaining}. If low, fallback to local.

Output JSON:
{model: "alias", confidence: 0-1, strategy: "A|B|C|D", est_cost_usd: float}
```

Works with existing kus-chat or a new tiny `kus-router` (Qwen 0.5B).

**Cost:** ~0 (reuses existing local tier).
**Latency:** 500-1500ms for Qwen 0.5B, ~2s for Qwen 1.5B.
**Accuracy:** estimated 80-88% correct routing.
**Engineering:** ~1 day.

### 3.2 Option B — RAG-augmented router (upgrade later)

Same small model, but instead of inline catalog → semantic search over
`model_registry.yaml` with detailed profiles.

We already have the embedding infrastructure:
- `kus-embed` (llama.cpp Qwen3-Embedding-0.6B on Alex2)
- `pgvector` extension in Postgres

Workflow:
```python
1. Embed user query via kus-embed.
2. Semantic search over model_registry embeddings (pre-computed per
   model: benchmarks + strengths + weaknesses + example queries).
3. Retrieve top-5 matching model profiles.
4. Feed to router prompt alongside query.
5. Router picks among the 5.
```

**Benefits over Option A:**
- Richer per-model profiles (not squeezed into 200 tokens).
- Can include example queries per model ("Opus wins at: 'write a
  3000-word essay on X with citations'").
- New model addition = just append to registry, no prompt edit.

**Engineering:** ~2-3 days.
**Accuracy:** ~85-92%.

### 3.3 Option C — Fine-tune LoRA (only at scale)

If volume justifies it (>10k routing decisions/day):

1. Collect routing-decision dataset:
   - query + chosen_model + actual_cost + user_satisfaction_signal
   - 500-2000 labeled examples minimum
2. LoRA fine-tune Qwen 0.5B or 1.5B on `{query} → {model_alias}` task.
3. Deploy as `kus-router`, dedicated endpoint.

**Engineering:** ~1 week + GPU hours.
**Cost:** ~$20-50 on rented H100 for training.
**Accuracy:** ~92-96%.

**Recommendation:** DON'T start here. Start with Option A. Move to B
when operator wants to add 5+ new models. Move to C only if manual
review of routing logs shows persistent mistakes.

---

## 4. Local-first with confidence — the honest details

### 4.1 How to estimate local-model confidence

Four practical methods, ranked by accuracy / cost:

1. **Self-report (cheapest).** After answering, ask model "rate your
   confidence 1-10." Known to be poorly calibrated — models say 9/10
   for hallucinations. Useful as ONE signal, not the only one.

2. **Log-probability signals.** Take log-probs of generated tokens.
   Very low probabilities on key tokens = model was unsure. Requires
   provider to expose logprobs (vLLM does; llama.cpp does).

3. **Consistency check.** Generate answer twice (temp=0.7).
   Semantic similarity <0.7 = model is guessing. Cost: 2× local call.

4. **Critic model.** Separate small critic reads question + answer,
   returns pass/fail. Requires critic tuned to spot hallucinations.

Hybrid recommended: **logprobs + semantic consistency**, skip self-
report (unreliable), skip critic for Strategy B (too expensive).

### 4.2 Thresholds

```python
# After local answer:
confidence = 0.4 * logprob_min_on_keywords + 0.6 * consistency_score

if confidence >= 0.80: return local_answer  # high confidence
if confidence >= 0.60: return local_answer + caveat  # medium
if confidence <  0.60: escalate_to_cloud()
```

Target distribution in production:
- 70% high confidence → return local, no escalation.
- 20% medium → return local with "may have gaps" note.
- 10% low → actually escalate.

Total extra cost for Strategy B: ~10% of turns × cloud cost ≈ ~$0.005
per turn average.

---

## 5. Decomposition — the economics in detail

### 5.1 When it pays (numeric examples)

**Example 1: Long PDF analysis**
Query: "Analyse this 50-page financial report, extract every metric
about Apple, write Russian summary"

| Approach | Tokens in | Tokens out | Model | Latency | Cost |
|---|---|---|---|---|---|
| Monolith (Opus) | 60k | 3k | or-opus-4 | 60s | $1.13 |
| Decomposed | 50 × 1.2k (parallel) + 5k aggregator + 3k writer | 50 × 0.5k + 2k + 3k | or-deepseek × 50 (parallel) + or-deepseek + kus-reasoning | 15s (parallel) | $0.06 |

**20× cheaper, 4× faster.** Quality is equal or better (extraction
specialist + writing specialist > generalist).

**Example 2: Code review across 20 files**

| Approach | Cost |
|---|---|
| Monolith (one long Opus call) | ~$0.85 |
| Decomposed (parallel or-qwen3-coder per file + synthesizer) | ~$0.12 |

**7× cheaper, 3× faster.**

**Example 3: Single reasoning chain** (solving math problem)

| Approach | Cost |
|---|---|
| Monolith (Opus) | $0.04 |
| Decomposed (planner + worker + critic) | $0.07 |

**Decomposition LOSES here** — task doesn't split. Planner + Critic
overhead exceeds benefit.

**Example 4: Casual chat** ("как дела?")

Don't decompose. Strategy A, kus-chat, 0$. Done.

### 5.2 Decomposition decision heuristic

```python
def should_decompose(query, context, est_tokens):
    # Decompose if:
    if est_tokens > 5000 and has_splittable_structure(query): return True
    if count_subquestions(query) >= 3: return True
    if is_batch_operation(query): return True  # "for each", "all my notes"
    if has_multiple_artifacts(context): return True  # multiple files uploaded

    # Don't decompose:
    if is_single_reasoning_chain(query): return False  # "prove", "why"
    if est_tokens < 3000: return False  # too small to benefit
    return False
```

### 5.3 Decomposition framework

```python
# Pseudocode — not implementation

class DecompositionResult:
    plan: list[SubtaskSpec]
    merge_strategy: "concatenate" | "synthesize" | "vote" | "rank"

class SubtaskSpec:
    id: str
    description: str
    needs_global_context: bool
    needs_vision: bool
    estimated_tokens: int
    dependencies: list[str]  # other subtask ids
    cost_tier: "local" | "cheap_cloud" | "premium_cloud"

async def run_plan(plan: DecompositionResult) -> str:
    results = {}
    # Respect dependencies — parallel where possible
    for batch in topological_batches(plan.plan):
        results_batch = await asyncio.gather(*[
            run_subtask(s, results) for s in batch
        ])
        for s, r in zip(batch, results_batch):
            results[s.id] = r
    return merge(plan, results)
```

~200 lines of code in a new `src/kycai/agents/decomposer.py`.

---

## 6. Combined architecture — the final picture

```
User message
    ↓
[Step 1: Strategy classifier]
  Heuristics → A / B / C / D
    ↓
┌──────────────────────────────────────────────────────────────┐
│ Strategy A — single call                                      │
│   ↓                                                            │
│  Router LLM (Qwen 0.5B local) + catalog prompt                │
│   ↓ picks model (cost + capability + budget + privacy)        │
│  Call chosen model → return                                    │
└──────────────────────────────────────────────────────────────┘
┌──────────────────────────────────────────────────────────────┐
│ Strategy B — local first + confidence                         │
│   ↓                                                            │
│  kus-reasoning local attempt                                  │
│   ↓                                                            │
│  Confidence = f(logprob_keywords, consistency)                │
│   ├─ >= 0.80: return                                          │
│   ├─ 0.60-0.80: return + caveat                               │
│   └─ < 0.60: escalate → Strategy A with cloud-tier model      │
└──────────────────────────────────────────────────────────────┘
┌──────────────────────────────────────────────────────────────┐
│ Strategy C — decompose                                        │
│   ↓                                                            │
│  Planner LLM → plan JSON                                      │
│   ↓                                                            │
│  Executor: parallel-where-possible subtasks                   │
│   ↓ each subtask gets Strategy A recursively                  │
│  Synthesizer → merge → return                                 │
└──────────────────────────────────────────────────────────────┘
┌──────────────────────────────────────────────────────────────┐
│ Strategy D — cache wrapping                                   │
│   Wraps A/B/C. Check pgvector semantic cache FIRST.           │
│   Cache returns answer if similarity > 0.92.                  │
│   Else execute A/B/C, cache result.                           │
└──────────────────────────────────────────────────────────────┘
```

Default routing decision budget:
- Strategy D check: ~5ms
- Strategy classifier: ~3ms
- Router LLM (Strategy A): ~500-1500ms
- Planner (Strategy C): ~2-5s

Total overhead for routing: ~1-2 seconds on complex queries. Accepts
latency trade for dramatic cost savings.

---

## 7. Implementation on top of Track 8

Track 8 designed the cost/capability scorer. Track 9 adds:

1. **Strategy classifier** (new, ~1 day).
2. **Local router LLM with catalog prompt** (new, ~1-2 days).
3. **Confidence estimator** for Strategy B (new, ~1-2 days).
4. **Decomposer** for Strategy C (new, ~3-5 days).
5. **Semantic cache** for Strategy D (new, ~2-3 days).
6. **Decision tree** tying them together (new, ~1 day in AutoRouterHook).

Total: **~10-15 days** on top of Track 8's ~7-10 days.

**Incremental ship path:**

### Phase 1 (week 1): Strategy A, Option A router
- Heuristic strategy classifier (just for A vs everything else)
- Inline-catalog router prompt on kus-chat (no new model)
- Replace current bge-m3-only classification with bge-m3 → router
- Ship

### Phase 2 (week 2): Strategy D — semantic cache
- pgvector table for cached prompts + answers
- TTL 7 days; invalidate on explicit user "refresh" command
- Cache hit rate target: 10-15% after 1 month

### Phase 3 (week 3-4): Strategy B — confidence check
- Logprobs extraction from vLLM
- Consistency check via second-pass
- Escalation path

### Phase 4 (week 5-6): Strategy C — decomposition
- Planner sub-agent (ties into Track 6)
- Per-subtask executor
- Synthesizer
- Ship `/research` command as first decomposition use case

### Phase 5 (week 7): Option B — RAG router
- Embed model-registry into pgvector
- Upgrade router to use RAG instead of inline catalog
- Operator can tweak registry without code change

### Phase 6 (month 2+): Option C — fine-tune (if justified by metrics)
- Collect routing log
- Label + train
- Deploy dedicated `kus-router` endpoint

---

## 8. Cost projections (solo operator, realistic)

Assume 100 queries/day, mix:
- 60 casual (greetings, vault Q&A, simple factoids)
- 25 medium (code help, analysis)
- 10 complex reasoning
- 5 document / batch work

### Without Track 8+9 (baseline — all local now)

- All 100 local. Cost: $0. Quality: limited by 9B/35B.

### With Track 8 only (scorer routes to cloud when quality matters)

- 60 casual → local (kus-chat) $0
- 25 medium → 15 local + 10 or-gpt-5-mini ($0.05 avg) = $0.50
- 10 complex → 7 or-sonnet-4 ($0.05) + 3 or-opus-4 ($0.20) = $0.95
- 5 batch → 5 or-opus-4 monolithic ($1.00) = $5.00

Daily: ~$6.45, Monthly: ~**$200**

### With Track 9 (smart routing + decomposition + cache)

- 60 casual → local + 15% cache hit = $0
- 25 medium → Strategy B, 70% stay local, 30% escalate to or-gpt-5-mini
  = 7.5 × $0.02 = $0.15
- 10 complex → Strategy A, 2 opus + 5 sonnet + 3 local-with-caveat
  = $0.40 + $0.25 + $0 = $0.65
- 5 batch → Strategy C decomposed = 5 × $0.08 = $0.40

Daily: ~$1.20, Monthly: ~**$36**

**Track 9 saves ~82% vs Track 8 alone, while providing equal or
higher quality on average.**

---

## 9. Risks + mitigation

### 9.1 Router LLM is the bottleneck
If router decision takes 2s and user asks 100 queries, routing overhead
alone is 200s of user-perceived delay.

Mitigation:
- For Strategy A, use heuristics first; only invoke router LLM when
  heuristics are ambiguous.
- Use small model (Qwen 0.5B); aim for <500ms p95.
- Cache routing decisions for 5 min per normalized query.

### 9.2 Router picks wrong tier
Routes simple greeting to Opus → $0.03 wasted.

Mitigation:
- Per-tier upper-bound: casual category NEVER routes to opus even if
  scorer suggests it.
- Operator audits routing log weekly; adjusts registry.

### 9.3 Decomposer over-decomposes
Takes 5 subtasks for a problem that's really 1 → extra latency+cost.

Mitigation:
- Planner prompt: "prefer monolith for reasoning chains; decompose
  only when task naturally splits."
- Cap subtask count (e.g., max 10).
- Monitor: alert if avg plan size > 7 subtasks.

### 9.4 Cache returns stale or irrelevant
User asks "current BTC price" → cache returns yesterday's answer.

Mitigation:
- Don't cache queries with time-sensitive markers ("сейчас", "текущий",
  "latest", "today").
- Short TTL (24h for facts, 5min for news-ish queries).
- Cache key includes session context fingerprint.

### 9.5 Decomposition hides the "no, actually need full context" case
Subtasks that need global context → decomposer mis-splits.

Mitigation:
- Planner must emit `needs_global_context: bool` per subtask.
- If any subtask needs it, skip decomposition; do monolithic.

---

## 10. Comparison matrix: strategies + models

| Query type | Recommended strategy | Primary model | Fallback |
|---|---|---|---|
| "Привет" | A | kus-chat | or-free |
| "Как погода в Казани?" | A (with weather tool) | kus-reasoning + tool | or-gemini |
| "Напиши функцию сортировки" | A | kus-coder | or-qwen3-coder |
| "Что я писал про Достоевского?" | A (vault) | kus-reasoning + vault tool | - |
| "Поясни концепцию монад" | B (local confident) | kus-reasoning | or-sonnet-4 |
| "Докажи что √2 иррационально" | A (cloud) | or-opus-4 | or-gpt-5 |
| "Проанализируй этот PDF" | C | decomposer | - |
| "Найди все мои заметки о X и сделай резюме" | C (vault-batch) | decomposer | - |
| "Исправь баг в этом 300-строчном коде" | A or B | or-qwen3-coder | kus-coder |
| "Что на этой картинке?" | A (vision required) | or-gemini | or-sonnet-4 |
| "Повторю предыдущий запрос" | D | cache | - |

---

## 11. Summary

**Local-first routing with smart strategy classification and query
decomposition cuts cloud spend by ~80% vs dumb "always route by
capability." OpenRouter does none of this — it routes within its own
catalog only, doesn't know about local, doesn't decompose. Our 4-
strategy architecture (single-call / local-first-with-confidence /
decomposition / semantic-cache) layers on top of Track 8's scorer
with ~10-15 days of additional code work. Start simplest: Strategy A
heuristic + Option A inline-catalog router = 2 days for 60% of the
value. Decomposition (Strategy C) delivers 10-20× cost reduction on
batch/document tasks and pays for itself the first week. Semantic
cache (Strategy D) is nearly free to add and hits 10-15% of queries
with zero quality loss. Fine-tune (Option C) only when volume justifies
the training infrastructure — likely never for a personal operator.**

---

## 12. References

- Track 5 — Indistinguishability roadmap
- Track 6 — Agent catalog (Planner / Critic / Decomposer map here)
- Track 7 — Dependencies (no new deps for Track 9)
- Track 8 — OpenRouter integration (Track 9 extends)
- OpenRouter docs (Track 8 references)
- Self-confidence in LLMs: "Calibrated Uncertainty" (Kadavath et al. 2022)
- Decomposition economics: inspired by Fireworks "Composable LLM" patterns
- Semantic caching: GPTCache (Zilliz) reference design
