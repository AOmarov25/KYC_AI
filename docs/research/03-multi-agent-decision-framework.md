# Track 3 — Multi-agent vs Single-agent: Decision Framework for KYCai

**Status:** research only — no code changes.
**Base SHA:** `3075cfd`.
**Date captured:** 2026-04-23 07:00-07:30 UTC.
**Scope:** an honest go/no-go on whether KYCai should add multi-agent
orchestration, what it would cost, and where (if anywhere) it pays off.

---

## 1. Single-agent baseline — what KYCai actually does today

From Track 1's audit, KYCai's default flow is a **single-agent
tool-calling loop**:

```
user → prompt-assembler → one model instance (kus-{chat,reasoning,coder})
        ↓ iterates up to 10 times
        ├─ tool_call → execute → append result
        └─ content  → return as answer
```

Honest assessment of what this *single-agent* design already handles
well:

| Capability | Status | Evidence |
|---|---|---|
| Multi-step tool chains (search → fetch → answer) | ✅ | [agent_loop.py:305](../../src/kycai/agents/agent_loop.py) |
| Dedup across iterations (same query, same URL) | ✅ | agent_loop.py seen_search_queries / seen_fetch_urls |
| Short-circuit on weather intent | ✅ | Mode A short-circuit |
| Short-circuit on quota denial | ✅ | Mode B refuse |
| Different sampling / model per role | ✅ | sampling.py CHAT/REASONING/CODER |
| Tool choice (required vs auto vs none) | ✅ | force_tool_use, synthesis step |
| Vault context injection | ✅ | context_injection.py |
| Plan-tier gated features (RAG, vault) | ✅ | plans.py get_vault_feature |

What it *can* do but doesn't:

- Issue parallel tool calls within one iteration (the loop is serial).
- Call a "critic" or "verifier" agent on the draft answer.
- Spawn child reasoning tasks that run in parallel, merge at the end.
- Choose a different model mid-turn (it's fixed via router once the
  turn begins).

The honest limitations (things a single-agent can't do without
multi-agent scaffolding):

1. **Long-horizon planning > 10 steps.** Complex research tasks that
   require 20-30 coordinated actions (e.g., "draft a 10-page market
   report with 15 sources") do not fit in the 10-iteration budget.
2. **Debate / disagree-with-self.** Harder reasoning benefits from
   "proposer + critic" separation, but a single model critiquing its
   own output is weaker than two independent passes.
3. **True specialisation.** Even though router picks coder vs
   reasoning per turn, within a turn it cannot split "decompose the
   problem" (reasoning) from "write the code" (coder).

---

## 2. Multi-agent patterns surveyed

### 2.1 Sequential pipeline

Pattern: `Stage A → Stage B → Stage C`, each stage is a separate
model call with different prompt / sampling / model.

Libraries: plain async Python is enough. LangGraph, Haystack, DSPy
give graph runners. CrewAI gives agent role vocabulary. AutoGen has
it built in.

Example use: `/research` command — "research (analyze) → synthesize
(write) → critique (check)". Three serial calls to the reasoning
tier, each ~5-20s on 35B NVFP4 at ~40 tok/s.

KYCai today has a proto-pipeline inside the agent loop: "plan via
strong_yes prompt" → "search/fetch iterations" → "synthesize on
tool_choice=none". But the synthesis turn shares the same prompt as
the planning turn — no specialisation.

### 2.2 Debate / critique / judge

Pattern: `Proposer → Critic → Judge` — one model drafts, another
critiques the draft, a judge (usually the same as proposer) revises.

Literature: constitutional-AI-style self-critique (Anthropic), SPIN
(self-play fine-tuning), MAD (Multi-Agent Debate, Liang et al. 2023).

Cost: 2-3× tokens for the same final answer. Measurable quality
gain on math/reasoning benchmarks (5-15% on GSM8K, HumanEval,
depending on paper). Less measurable gain on open-ended chat.

Example use: `/think` with a "verify your answer" pass. Or `/code`
with "lint your own output" pass.

### 2.3 Hierarchical planner-worker

Pattern: `Planner decomposes → Workers execute sub-tasks in parallel
→ Planner synthesizes`. Frameworks: LangGraph, CrewAI.

Classic example: "Write a report on X" → planner generates outline →
workers research each section in parallel → planner stitches.

Cost: Many workers = many inference calls. Latency: max(worker_time)
+ planner_time. Tokens: sum(worker_tokens) + 2× planner_tokens (for
plan and synthesis).

Rarely a win for conversational UX (planner adds startup latency
even on simple queries). Common win for batch jobs / long documents.

### 2.4 Peer ensemble / voting

Pattern: Run the same query through N models in parallel, take the
majority/best answer.

Cost: N× tokens. Latency: max(N_latencies). Quality gain depends on
model diversity (2-3% on ensembles of similar-capability models).

For KYCai this would mean "ask both kus-chat and kus-reasoning, pick
one." Noise > signal at the capability gap KYCai operates (9B vs
35B); ensemble only helps when models are comparably good.

### 2.5 Long-running autonomous agent (GPT-engineer, devin style)

Pattern: one agent that tries very hard (retries, self-prompts, uses
memory) to complete a task that might take minutes-hours.

Libraries: AutoGPT, BabyAGI, GPT-engineer.

Zero fit for a Telegram chat bot (user expects <10s response). Fits a
`/research` deep-mode command maybe.

---

## 3. KYCai query-type matrix — does multi-agent help?

Honest by-query-type breakdown:

| Query type | % of volume (guess) | Single-agent fit | Multi-agent fit | Verdict |
|---|---|---|---|---|
| Greeting / small talk ("привет", "как дела") | ~25% | ✅ excellent | ❌ latency overkill | **Single** |
| Factual lookup ("какой курс биткоина") | ~20% | ✅ good (web tools) | ❌ unnecessary | **Single** |
| Conceptual Q ("что такое рекурсия") | ~15% | ✅ excellent | ❌ unnecessary | **Single** |
| Vault search ("что у меня про X") | ~15% | ✅ (with vault RAG) | ❌ | **Single** |
| /code — implement function | ~10% | ✅ | 🤔 maybe with critic pass | Single, maybe lint-critic |
| /think — deep reasoning | ~5% | 🤔 ok-ish | ✅ real gain from proposer/critic | **Hybrid candidate** |
| "Compare my notes on X and Y" | ~3% | 🤔 ok-ish | ✅ gain from split decompose/retrieve/synthesize | Hybrid candidate |
| "Summarise this 50-page doc" | ~3% | 🤔 ok if fits context | ✅ gain from chunk-map-reduce | Hybrid candidate |
| /research — multi-source deep dive | ~2% | ❌ 10-iter cap bites | ✅ proper fit for planner/worker | **Multi-agent** |
| Multi-turn agentic task ("plan my trip") | ~2% | ❌ state management weak | ✅ proper fit for orchestrator | Multi-agent (future) |

**80% of queries are single-agent-native.** Multi-agent is
meaningfully better for at most 10-15% of volume and arguably only
for ≤5%.

---

## 4. Cost / latency analysis

Reference point: kus-reasoning generates ~40 tok/s on Blackwell
NVFP4; kus-chat ~70 tok/s on llama.cpp ROCm; kus-coder ~55 tok/s
NVFP4. Round-trip including tool latency adds 200-2000ms per tool
call.

Estimated cost for a "/think medium-complexity" question
(~500 tok prompt → ~1500 tok answer, one `<think>` block of ~2000
tokens internal):

| Path | LLM calls | Tokens I/O | Latency | Notes |
|---|---|---|---|---|
| Current single-agent | 1-2 | ~2k in / ~3.5k out | ~10-20s | Includes thinking block |
| Multi-agent proposer→critic→synth | 3 | ~8k in / ~7k out | ~25-45s | Critic re-reads proposer's output → 2nd pass reads everything |
| Multi-agent planner+2 workers | 4+ | ~10k in / ~8k out | ~30-60s | Best case parallel 2 workers; worst case still sequential due to the serial vLLM queue |

The sequential vLLM queue is the latency killer: kus-reasoning has
one engine; two workers that "parallelize" are actually serialised
by the engine. To get real parallelism you would need two
vllm-reasoning containers on two GPUs, which we don't have.

So the realistic multi-agent option for KYCai is **sequential
pipeline**, not parallel hierarchy. Pipelines at 2-3 stages cost
roughly 2-3× tokens and 2-3× latency.

On a $30/month subscription cost model (see plans.py `pro` tier):
- Single-agent average query costs well under $0.01 in compute.
- Multi-agent 3-stage would cost ~$0.02-0.03 per query.
- Over the pro tier's 3000 requests/day cap, that's $30-45/day vs
  $10-15/day. Margins are fine but not invisible.

---

## 5. Implementation complexity

Estimates for **adding a pipeline** (not a full orchestrator):

| Component | Lines | Complexity | Test cost |
|---|---|---|---|
| Pipeline stage dataclass (prompt, model, tool set, temp) | ~40 | low | mock one call, 3 tests |
| Pipeline runner (async, passes state between stages) | ~80 | low-med | async tests for sequencing, 5 tests |
| Prompt files per stage (researcher, critic, synthesizer) | ~200 (text, not code) | low | manual review |
| Telegram `/research` command | ~60 | low | mock bot, 3 tests |
| Progress UI ("stage 1 of 3…") via StreamingEditor extension | ~40 | low | mock editor, 2 tests |
| Metrics for per-stage latency / tokens | ~40 | low | metric assertion, 1 test |
| Documentation | - | - | - |
| **Total** | **~300 + tests** | **low** | **~15 new tests** |

Adding a real **orchestrator** (LangGraph-style graph runner with
dynamic routing, retries, early termination) is 10× that — probably
2-3 weeks of focused work, and a whole new abstraction to maintain.

---

## 6. Debug / observability cost

The single-agent loop already has metrics for iterations,
heuristic signals, tool usage, budget enforcement. Tracing is
structured via `structlog.get_logger(__name__)` with `query_hash`
correlation ID.

Multi-agent multiplies trace volume. Each stage needs:

- Its own `stage_id` in the correlation key.
- Per-stage token accounting (cost attribution).
- Stage-level failure modes (proposer failed, critic agreed, etc.).
- Aggregate cost visibility in Grafana.

Current observability has no concept of "stage" — all metrics are
per-turn. A multi-agent feature would require extending metrics
schemas *or* accepting that stage-level observability is a gap
until Phase 15+.

---

## 7. What frameworks would KYCai use (if any)?

Survey of mainstream Python multi-agent libs:

| Framework | Scope | Fit for KYCai |
|---|---|---|
| **LangGraph** (LangChain) | State machine / DAG of LLM nodes. Most popular. | Heavy dependency (langchain + langgraph + langsmith); overkill for 3-stage pipeline. |
| **CrewAI** | Role-based agents ("researcher", "writer"). High-level. | Cute abstraction but ties you to CrewAI's opinions; hard to interop with existing agent_loop. |
| **AutoGen** (Microsoft) | Conversational multi-agent with nested conversations. | Designed for research; heavy for production SaaS. |
| **MetaGPT** | Software-engineering-specialized multi-agent. | Out of scope. |
| **Raw async Python** | Just orchestrate tool calls from sampling.py and agent_loop.py. | Fits the codebase. Zero new deps. |

**Recommendation**: if pipelines are added, use raw async Python.
KYCai already has the building blocks (client factory, sampling
profiles, tool execution). A 80-line pipeline runner beats a 600kB
framework.

---

## 8. Recommendation

### 8.1 Do NOT implement blanket multi-agent

Reasons:

1. **80%+ of queries are single-agent native.** The overhead taxes
   the common case with no benefit.
2. **Latency is the operator's stated UX priority** (fixed today's
   streaming to improve exactly this). Multi-agent adds 2-3× latency.
3. **Cost scales linearly with agents.** Margins on a personal-SaaS
   plan would be squeezed.
4. **Observability is not ready.** Lack of stage-aware metrics would
   make debugging multi-agent regressions painful.
5. **Single-agent has unused headroom.** Track 1 identified weak spots
   in the prompt that cost more in practice than multi-agent would
   save. Fix prompts first.

### 8.2 IF implementing, gate behind explicit command

Recommended surface: `/research` (or `/deepthink`) as a separate
Telegram command that opts the user into the slower, more thorough
pipeline. UI should show stage progress ("🔎 Planning… → 📖
Researching… → ✍️ Synthesizing…" — already compatible with
`StreamingEditor`).

Default text, `/ask`, `/search`, `/think`, `/code`: keep single-agent.

### 8.3 Minimum viable pipeline design

If Phase 14+ goes this route, one concrete proposal:

```
/research <question>
  ↓
Stage 1 (kus-reasoning, tool_choice=required):
  "You are a research planner. Given the user's question, produce
   3-5 search queries that together answer it. Emit a JSON array."
  ↓
Stage 2 (parallel web_search + web_fetch on each query):
  collect findings into a structured context
  ↓
Stage 3 (kus-reasoning, tool_choice=none, no tools):
  "You have findings from 3-5 searches. Write a concise answer
   that integrates them. Cite sources."
  ↓
Stage 4 (OPTIONAL, kus-coder prompt-surgery version):
  "Review the answer for gaps / unsupported claims. If any,
   return to Stage 2 with one targeted follow-up. Max 2 rounds."
```

Budget: ≤3 model calls in the common case, ≤5 in the worst. User
waits ~30-60s. Progress UI streams stage markers.

### 8.4 Metrics for deciding later

Before implementing, track these on existing single-agent loop:

- % of `/think` and `/ask` turns that hit the 10-iteration cap
  (if > 5%, multi-agent pipeline wins here).
- Average final-answer length on `/think` (if answers are
  consistently >3k tokens, critic-pass might catch errors).
- Per-user retry rate (does user re-ask within 5 min? if > 20%,
  quality is failing).

If these thresholds don't trigger, stay single-agent.

---

## 9. Reference architectures

External reading (for post-trip follow-up):

- LangGraph docs — https://langchain-ai.github.io/langgraph/
- CrewAI docs — https://docs.crewai.com/
- AutoGen — https://microsoft.github.io/autogen/
- "Multi-Agent Debate" (Liang et al. 2023) — https://arxiv.org/abs/2305.14325
- Constitutional AI (Bai et al. 2022, Anthropic) — https://arxiv.org/abs/2212.08073

Internal reading:

- [docs/architecture/event-driven.md](../architecture/event-driven.md)
- [src/kycai/agents/agent_loop.py](../../src/kycai/agents/agent_loop.py)

---

## 10. Summary — one-sentence version

**KYCai stays single-agent by default. Consider a 3-stage
`/research` pipeline only after the prompt-strategy changes from
Track 4 are measured in production; multi-agent without good prompts
is lipstick on a pig.**
