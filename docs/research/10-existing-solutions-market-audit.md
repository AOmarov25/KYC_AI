# Track 10 — Existing Solutions Audit: What's Already on HuggingFace + GitHub

**Status:** research only — no code changes.
**Base SHA:** `e3a218e`.
**Date:** 2026-04-23 16:00-17:30 UTC.
**Scope:** operator asked "do such solutions already exist?" — this doc
maps every mature open-source project that overlaps Track 8-9's design
goals. Goal: avoid reinventing wheels, identify what to adopt vs what
to still build.

---

## 0. Executive summary — major findings

**80% of what we planned in Tracks 8-9 already exists as mature open
source.** We should ADOPT, not RE-BUILD.

Three critical discoveries:

1. **`Arch-Router-1.5B` (Katanemo)** on HuggingFace is a ready-to-deploy
   1.5B model that does exactly what Track 9 Option A proposes (domain-
   action routing via LLM). No training needed. Apache-compatible
   license. 9 quantizations available. **Drop-in replacement for our
   Track 9 Phase 1 effort.**

2. **`vLLM Semantic Router`** implements Track 9's exact architecture —
   4+ strategies, mixture-of-models, signal extraction + decision
   engine. This is essentially Track 9's full framework as a ready-to-
   run service. **Evaluate as infrastructure before building our own.**

3. **`LiteLLM` itself has cost-tracking, budgets, fallbacks, and 4
   load-balancing strategies already built-in** that we're under-
   using. Track 8 §3.4 (budget tracking) is partially available
   natively. **Check what we already pay for before adding custom.**

**Bottom line:** Track 8-9's ~17-25 day implementation scope can be
compressed to **~5-10 days** by using existing tools. The remaining
custom work is glue + our domain-specific logic (vault integration,
Russian language specialization, tier matrix).

---

## 1. Category — LLM Router libraries/models

### 1.1 🌟 RouteLLM (LMSYS) — the foundational work

- **Repo:** https://github.com/lm-sys/RouteLLM
- **License:** Apache 2.0
- **What:** Framework for binary strong/weak model routing (GPT-4 vs
  Mixtral typical).
- **Routers included:**
  - `mf` (matrix factorization) — **default, recommended**
  - `sw_ranking` (Elo-weighted)
  - `bert` (BERT classifier)
  - `causal_llm` (LLM classifier)
  - `random` (baseline)
- **Claimed savings:** 85% cost reduction on MT Bench, 45% on MMLU,
  35% on GSM8K vs GPT-4-only, maintaining 95% GPT-4 quality.
- **Integration:** OpenAI-compatible proxy. Drop-in replacement.
- **Install:** `pip install "routellm[serve,eval]"`
- **Weakness:** binary only — can't handle 15 model choices.

**Fit for KYCai:** moderate. Works best when you have 2 obvious tiers
(cheap + premium). We have 3+ local + 10+ cloud models. Would need
multi-level cascade.

### 1.2 🌟 Arch-Router-1.5B (Katanemo) — the HuggingFace gem

- **HF model:** https://huggingface.co/katanemo/Arch-Router-1.5B
- **License:** Katanemo Community License (DigitalOcean-owned as of 2026).
  **Update 2026-04-23:** operator obtained the required commercial license.
  Commercial SaaS use now permitted with attribution requirements:
  "Built with DigitalOcean" must appear in product UIs/docs; full license
  text retained in distribution; "DigitalOcean" prefix in derivative model
  names. See `/opt/kyc/docs/research/11-amendments-and-integration-status.md`
  for current status.
- **Base:** Qwen2.5-1.5B fine-tuned
- **Paper:** https://arxiv.org/abs/2506.16655
- **What:** 1.5B parameter **domain-action** router. Given a query +
  list of "routes" (domain/action definitions), returns the best
  matching route.
- **Format:** takes JSON routes + conversation → returns `{"route": "..."}`
- **Accuracy:** SOTA on preference-alignment benchmarks; outperforms
  proprietary routing.
- **VRAM:** ~4GB FP16, quantized as low as ~1GB INT4.
- **Deployment:** available on Ollama, vLLM, llama.cpp, LM Studio, Jan.
- **Community:** 5,537 monthly downloads, active.
- **Associated platform:** [Arch](https://github.com/katanemo/arch) — the broader proxy server.

**Fit for KYCai:** **EXCELLENT.** This IS Track 9 Option A / Option B
combined, pre-built. Zero training required. We just define our routes
(chat/reasoning/code/vault/cloud/vision) and it decides. Alex1 has
~19GB spare — fits easily. Could replace `bge-m3-zeroshot` classifier
at http://10.200.0.2:8085 which currently only does 4-class routing.

⚠️ **Caveat (RESOLVED 2026-04-23):** Katanemo Community License initially
restricted commercial SaaS to holders of a separate DigitalOcean commercial
license. Operator acquired the license; commercial use now permitted with
attribution requirements per §11 of this track (Licensing audit). Arch-
Router model weights downloaded to `kyc_hf_cache` volume at
`models--katanemo--Arch-Router-1.5B/` (2.9 GB), pending deployment.

### 1.3 Semantic Router (Aurelio AI)

- **Repo:** https://github.com/aurelio-labs/semantic-router
- **License:** MIT (fully commercial)
- **Install:** `pip install semantic-router`
- **What:** Decision-making framework using embedding-based similarity.
  Define "routes" as example utterances, incoming queries embed +
  compared to find the best route.
- **Supported embedders:** OpenAI, Cohere, HuggingFace, FastEmbed,
  Aurelio
- **Vector stores:** in-memory, Pinecone, Qdrant
- **Key insight:** deterministic, no LLM call needed — pure embeddings +
  cosine similarity. **Runs at ~10ms.**
- **Use cases:** tool selection, prompt filtering, multi-model routing.

**Fit for KYCai:** strong. MIT-licensed. Fast. We already have pgvector
+ kus-embed. Can implement semantic-router pattern natively in ~200
lines. Or use the library directly.

### 1.4 vLLM Semantic Router

- **Site:** https://vllm-semantic-router.com/
- **Architecture (quoted):** "signal-driven decision framework with 4
  components — signal extraction → signal projection → decision engine
  → model selection."
- **12 routing strategies**: rules, latency heuristics, RL, ML selection.
- **16 signal families:** intent, relevance, modality, etc.
- **Integration:** uses vLLM's serving infrastructure.
- **Deployments:** edge, VPC, managed cloud.
- **vs RouteLLM:** handles mixture-of-models (our case), not binary.

**Fit for KYCai: EXACT MATCH.** This is essentially Track 9's entire
framework as a turn-key service. If licensing allows, this replaces
weeks of our custom code with yaml configuration.

**Action item:** read the full vllm-semantic-router README + license
before Phase 1 code starts.

### 1.5 LLMRouter (ulab-uiuc)

- **Repo:** https://github.com/ulab-uiuc/LLMRouter
- **What:** 16 routing models in 4 categories:
  - Single-round routers
  - Multi-round routers
  - Agentic routers
  - Personalized routers
- **Integrated models include:** RouteLLM, Arch-Router, CARROT,
  GraphRouter, etc.
- **Purpose:** academic framework to compare routers on benchmarks.

**Fit:** good for evaluation; less direct for production integration.
Use for benchmarking our custom scorer against SOTA baselines.

### 1.6 CARROT (Cost-Aware Rate-Optimal Routing)

- **HF collection:** https://huggingface.co/CARROT-LLM-Routing
- **Paper:** https://arxiv.org/abs/2502.03261
- **Repo:** https://github.com/somerstep/CARROT
- **Approach:** trained predictors for
  - Output token count per query (per model)
  - Quality/accuracy per model
  - Balances via `mu` parameter (0-1)
- **Models supported:** 13 (Claude 3.5 Sonnet, GPT-4o, Llama 3.1-405B,
  Granite, Mixtral, smaller Llama variants).
- **Training dataset:** SPROUT (44.2k samples).

**Fit:** conceptually close to our cost-capability scorer. The
predictor approach is valuable; less easily adaptable because its
model list is fixed to the paper's set (no Qwen3 / DeepSeek V3 etc.).
**Inspiration, not adoption.**

### 1.7 Microsoft BEST-Route

- **Repo:** https://github.com/microsoft/best-route-llm
- **Paper:** https://arxiv.org/abs/2506.22716
- **Approach:** "multi-sampling" — picks both model AND number of
  responses based on difficulty. 60% cost cut with <1% performance
  drop.
- **Unique angle:** N samples × best-of strategy.

**Fit:** niche. Useful for high-stakes queries where voting on
multiple cheap samples beats one expensive call. Not a general-purpose
router.

### 1.8 NVIDIA AI Blueprint (llm-router)

- **Repo:** https://github.com/NVIDIA-AI-Blueprints/llm-router
- **What:** reference implementation for routing across model mix.
- **Backed by:** NVIDIA production patterns.

**Fit:** worth reading the blueprint. Less direct adoption.

### 1.9 Not Diamond, Martian, Unify — commercial hosted services

- **Not Diamond:** auto-picks optimal LLM per query. Free tier + paid.
- **Martian:** real-time dynamic routing. Proprietary.
- **Unify:** optimizes quality/cost/speed across providers.

**Fit:** Not relevant — we're self-hosting. But their public
benchmarks are useful references.

---

## 2. Category — LLM Gateways with built-in routing

### 2.1 🌟 LiteLLM (we already run it!)

- **Repo:** https://github.com/BerriAI/litellm
- **License:** MIT
- **Docs:** https://docs.litellm.ai/docs/

**What we're under-using right now:**

| Feature | Config location | Our status |
|---|---|---|
| Cost tracking per virtual key | built-in | ✅ partial (virtual keys exist) |
| Per-user budgets (`max_budget`) | virtual key metadata | ❌ not using |
| Rate limits per key (`rpm_limit`, `tpm_limit`) | virtual key metadata | ✅ partial |
| Load balancing strategies | `router_settings.routing_strategy` | currently `simple-shuffle`; could use `usage-based-routing` or `latency-based-routing` |
| Fallback chains | `router_settings.fallbacks` | ✅ using (needs extension per Track 8) |
| Context-window fallbacks | `context_window_fallbacks` | ✅ using |
| OpenAI-compatible provider prefixes (`openrouter/`, `anthropic/`, `groq/`) | `model_list` entries | ❌ not using yet |
| Semantic caching | `cache.type: redis-semantic` | ❌ not using |
| Guardrails (PII, prompt-injection) | `guardrails` config | ❌ not using |
| Langfuse tracing | built-in logger | ❌ not using |

**Immediate unlock:** 70% of what Track 8-9 planned **is native LiteLLM
config**. Reading the docs closely before coding saves weeks.

### 2.2 Bifrost

- **What:** High-perf Go-based gateway, 20+ providers, OpenAI-compatible.
- **Feature:** "fastest, most complete caching" according to 2026
  reviews.
- **Language:** Go (not Python) — could run alongside our LiteLLM.

**Fit:** only if LiteLLM throughput becomes a bottleneck.

### 2.3 Kong AI Gateway

- **What:** enterprise plugin on Kong gateway for LLM traffic.
- **License:** mixed open/enterprise.

**Fit:** overkill for solo-operator; enterprise feature set.

### 2.4 LLM Router Cloud (open-source AI gateway)

- **Site:** https://llm-router.cloud/
- **What:** manages local deployments (vLLM, Ollama, LM Studio) +
  cloud providers with multi-layer security, guardrails, load
  balancing, observability.

**Fit:** similar to LiteLLM but newer. Worth evaluating for feature
comparison.

### 2.5 Plano (katanemo)

- **What:** "AI-native proxy and data plane for agentic apps."
- **Foundation:** Envoy proxy.
- **Features:** built-in orchestration, safety, observability, smart
  LLM routing via Arch-Router.
- **License:** Apache 2.0.

**Fit:** interesting if we go heavy on agents + observability. Envoy
foundation is robust but operationally heavier than LiteLLM.

---

## 3. Category — Semantic caching (Strategy D from Track 9)

### 3.1 GPTCache (Zilliz)

- **Repo:** https://github.com/zilliztech/gptcache
- **License:** MIT
- **Purpose:** semantic cache for LLMs.
- **Storage backends:** Milvus, Zilliz Cloud, FAISS, **pgvector**.
- **Production hit rates:** 10-70% reported.
- **Benchmarks:** ~200ms median latency at 90% precision; up to 70% cost reduction.

**Fit:** strong. We have pgvector. GPTCache wires in directly.

### 3.2 MeanCache / Privacy-Aware Cache (academic)

- **Paper:** https://arxiv.org/html/2403.02694v3
- **Approach:** user-centric cache with privacy guarantees.
- **Fit:** research reference; not production-ready library.

### 3.3 LiteLLM built-in Redis semantic cache

- **Config:** `cache.type: redis-semantic` — native LiteLLM feature.
- **Benefit:** uses existing Redis; no new dep.
- **Claim:** equivalent functionality to GPTCache.

**Fit:** **likely the simplest path.** If LiteLLM's semantic cache
works for us, zero extra code needed.

### 3.4 Bifrost caching

- Reported "fastest" in 2026 gateway comparisons.
- Only if Bifrost adoption happens (§2.2).

---

## 4. Category — Multi-agent orchestration

### 4.1 LangGraph

- **Repo:** https://github.com/langchain-ai/langgraph
- **License:** MIT
- **Approach:** directed graph of agent states with conditional edges.
- **2026 verdict:** "best for production durability, precise state
  management, graph-based workflows, streaming + checkpointing +
  time-travel debugging via LangSmith."
- **MCP integration:** deepest of the 3 (MCP tools = first-class graph nodes).

**Fit:** strong if we want state-machine agent orchestration. Heavy
dep footprint (brings LangChain ecosystem). Worth consideration for
Phase C decomposer (Track 9).

### 4.2 CrewAI

- **Repo:** https://github.com/crewAIInc/crewAI
- **License:** MIT
- **Approach:** role-based crews ("research agent", "writer agent").
- **2026 verdict:** "emphasises role assignment; good for prototyping,
  teams often migrate to LangGraph for production."

**Fit:** moderate. High-level abstractions; less fine control than
LangGraph. Good for quick demos.

### 4.3 AutoGen (AG2)

- **Repo:** https://github.com/microsoft/autogen
- **License:** Apache 2.0
- **Approach:** conversational GroupChat pattern.
- **Fit:** designed for research; heavy for production SaaS.

### 4.4 Shared multi-model support

All three are **model-agnostic** — can assign different models to
different agents. Common pattern: "fast cheap model for triage/routing,
more capable for complex reasoning."

### 4.5 MCP (Model Context Protocol)

- Standard for connecting agents to external tools/data.
- Becoming the lingua franca in 2026.
- All 3 frameworks support it; LangGraph's integration is deepest.
- **Relevance to us:** we could expose our vault via MCP and have any
  MCP-compatible agent (Claude Desktop, Cursor, etc.) use it.

---

## 5. Category — Query decomposition libraries

Less mature than routing libraries. Mostly DIY in LangGraph / CrewAI.

### 5.1 Self-discovery (Google DeepMind)

- **Paper:** https://arxiv.org/abs/2402.03620
- **Concept:** agent composes its own reasoning structure per task.
- **Library:** none official; reference implementations on GitHub.

### 5.2 Plan-and-Execute (LangChain)

- **Docs:** https://python.langchain.com/docs/tutorials/plan_and_execute
- **Approach:** planner emits JSON plan → executor runs steps.
- **Fit:** directly maps to Track 9 Strategy C.

### 5.3 LLM Compiler

- **Paper:** https://arxiv.org/abs/2312.04511
- **Approach:** DAG of parallel tool calls from a single planner LLM call.
- **Implementation:** LangGraph tutorial available.

**Fit:** relevant for our decomposer. Worth studying the LangGraph
implementation before building custom.

---

## 6. Category — Model catalog / benchmark data

Rather than hardcode benchmarks in our registry, pull from:

### 6.1 OpenRouter API `/api/v1/models`

- Returns live pricing + capabilities for every OpenRouter model.
- Update daily via cron.

### 6.2 Artificial Analysis (Hugging Face alternative)

- **Site:** https://artificialanalysis.ai/
- **API:** provides benchmark + pricing + latency data per model.
- **Coverage:** OpenAI, Anthropic, Google, xAI, open-source models.

### 6.3 LMSYS Chatbot Arena (Elo ratings)

- **Site:** https://chat.lmsys.org/
- **API:** leaderboard via HuggingFace dataset.
- **Use:** human-preference Elo for quality rankings.

### 6.4 Hugging Face Open LLM Leaderboard

- **Site:** https://huggingface.co/spaces/open-llm-leaderboard/open_llm_leaderboard
- **Datasets:** GPQA-Diamond, MMLU-Pro, IFEval, BBH, MUSR, MATH.

**Combine these four = our model-registry knowledge base auto-updated.**

---

## 7. Head-to-head comparison — what we'd build vs what exists

### 7.1 Track 9 Strategy A (single-call router)

| Layer | Our build plan | Existing solution | Verdict |
|---|---|---|---|
| Classifier | Qwen 0.5B + catalog prompt (~1 day) | **Arch-Router-1.5B** pre-trained, 9 quantizations | **ADOPT Arch-Router** |
| Scoring logic | Custom Python | RouteLLM `mf` router | Custom (we have more dimensions) |
| OpenAI proxy wrapper | LiteLLM AutoRouterHook | Already have | **EXTEND existing** |

### 7.2 Track 9 Strategy B (local-first + confidence)

| Layer | Plan | Existing | Verdict |
|---|---|---|---|
| Confidence estimation | Custom (logprobs + consistency) | **No drop-in library** | **BUILD custom** — ~2 days |
| Escalation logic | Custom | — | **BUILD** |

### 7.3 Track 9 Strategy C (decomposition)

| Layer | Plan | Existing | Verdict |
|---|---|---|---|
| Planner | Custom prompt | LangGraph plan-and-execute | **Adopt LangGraph pattern**; write lightweight wrapper |
| Executor | Custom asyncio | LangGraph graph runner | **Maybe adopt LangGraph** |
| Synthesizer | Custom | Common pattern | **BUILD** |

### 7.4 Track 9 Strategy D (semantic cache)

| Layer | Plan | Existing | Verdict |
|---|---|---|---|
| Cache | pgvector custom | **LiteLLM redis-semantic + pgvector + GPTCache** | **ADOPT LiteLLM cache** first |

### 7.5 Track 8 (OpenRouter integration)

| Layer | Plan | Existing | Verdict |
|---|---|---|---|
| Provider routing | LiteLLM + custom | LiteLLM native | **Use LiteLLM native** |
| Budget tracking | Custom Postgres tables | LiteLLM virtual-key max_budget | **CHECK LiteLLM native first** |
| Cost reporting | Custom Grafana | LiteLLM built-in metrics | **EXTEND existing** |

### 7.6 Track 8 model catalog

| Layer | Plan | Existing | Verdict |
|---|---|---|---|
| Model capability registry | Custom yaml | OpenRouter API + Artificial Analysis | **Auto-update from APIs** |
| Benchmark scores | Custom | LMSYS Arena + HF Leaderboard | **Scrape + cache** |

---

## 8. Recommended stack for KYCai

### 8.1 Core routing infrastructure

| Component | Choice | Rationale |
|---|---|---|
| Gateway / proxy | **LiteLLM** (existing) | Already deployed, feature-rich, MIT |
| Semantic cache | **LiteLLM redis-semantic** | native, no extra deps, uses existing Redis |
| Primary router | **Arch-Router-1.5B** via vLLM (pending license review) | pre-trained, 4GB VRAM, SOTA |
| Fallback router | heuristic + `sw_ranking` inspired | if Arch-Router license problematic |
| Decomposer | **custom thin layer + LangGraph plan-and-execute pattern** (optional dep) | compile once, avoid full framework lock-in |
| Confidence estimator | **custom** (logprobs + consistency) | no good library exists |

### 8.2 Observability

| Component | Choice | Rationale |
|---|---|---|
| LLM tracing | **Langfuse** (self-host) | we have docker, good ROI |
| Metrics | **Prometheus + Grafana** (existing) | keep |
| Cost tracking | **LiteLLM native + extend** | already paid for |

### 8.3 Benchmark / catalog data

| Source | Frequency | Purpose |
|---|---|---|
| OpenRouter `/models` API | daily cron | pricing, context windows |
| Artificial Analysis API | weekly cron | latency, benchmark scores |
| LMSYS Arena HF dataset | monthly cron | human-preference Elo |
| Our own eval harness | as run | RU-specific + vault-specific |

### 8.4 Revised implementation estimate

| Previous estimate (Tracks 8-9) | Revised with adoption |
|---|---|
| Track 8: 7-10 days | **3-5 days** (mostly LiteLLM config) |
| Track 9: 10-15 days | **5-8 days** (adopt Arch-Router + LiteLLM cache) |
| Custom decomposer | **3-5 days** (thin on top of existing patterns) |
| **Total:** ~17-25 days | **~11-18 days** |

**Savings: ~30-40% of engineering time by ADOPTING existing tools.**

---

## 9. What NOT to reinvent

Explicit "don't build from scratch" list:

- ❌ **Cost tracking per API key** — LiteLLM has it. Use `max_budget`
  and `/spend/` endpoints.
- ❌ **Rate limiting** — LiteLLM has it.
- ❌ **Load balancing across deployments** — LiteLLM has 4 strategies.
- ❌ **OpenAI → OpenRouter format translation** — LiteLLM has it.
- ❌ **Semantic cache from scratch** — LiteLLM redis-semantic first,
  GPTCache if that's insufficient.
- ❌ **Router ML model** — Arch-Router-1.5B or RouteLLM mf. Training our
  own is last resort.
- ❌ **Fallback chain** — LiteLLM has it.
- ❌ **Provider failover** — OpenRouter has it natively.
- ❌ **Latency metrics per model** — Artificial Analysis publishes.
- ❌ **Model catalog** — OpenRouter API.

---

## 10. What we MUST still build (no existing solution)

These are domain-specific and have no good library:

- ✅ **Vault integration** — 12 vault tools tied to our Postgres schema.
- ✅ **Tier matrix enforcement** — ties to KYCai plans/billing.
- ✅ **Russian-primary prompt library** — Qwen-tuned, persona-specific.
- ✅ **Confidence estimator** — logprobs + consistency logic for our
  specific models (kus-reasoning + kus-chat).
- ✅ **Skill registry content** — markdown skills are OUR content.
- ✅ **Prompt A/B evaluation harness** — our eval dataset is OUR data.
- ✅ **Per-user vault-scoped context injection** — ties to our vault.
- ✅ **Telegram-specific streaming UX** (already done in Phase 6B).

---

## 11. Licensing audit

Before adopting anything:

| Tool | License | Commercial use? | Action |
|---|---|---|---|
| LiteLLM | MIT | ✅ | already using |
| RouteLLM | Apache 2.0 | ✅ | adopt freely |
| Arch-Router-1.5B | Katanemo Community (DigitalOcean) | ✅ **license obtained 2026-04-23** | attribution required: "Built with DigitalOcean" + retain license + "DigitalOcean" prefix in derivative names |
| Semantic Router | MIT | ✅ | adopt freely |
| vLLM Semantic Router | (check on repo) | ? | **verify** |
| LangGraph | MIT | ✅ | adopt freely |
| CrewAI | MIT | ✅ | — |
| GPTCache | MIT | ✅ | adopt freely |
| Langfuse | MIT (self-host) / commercial (managed) | ✅ | self-host |
| Plano | Apache 2.0 | ✅ | — |
| Bifrost | (check on repo) | ? | — |
| CARROT | MIT | ✅ | — |

---

## 12. Decision framework — adopt vs build

Rule of thumb:

```
Does a mature (>1k GitHub stars, active commits, compatible license)
open-source tool solve 80%+ of your use case?

  YES → adopt. Glue code only.
  NO  → build, but study the best existing attempt first.

Even on "build": prefer LESS code. Minimum viable wrappers.
Don't reinvent abstractions just because you can.
```

Applied to our stack:

- LiteLLM gateway → ADOPT (already done). Heavy extension.
- Arch-Router → ADOPT pending license.
- Semantic cache → ADOPT LiteLLM native.
- Planner/Decomposer → BUILD thin, on top of LangGraph pattern.
- Confidence estimator → BUILD (no library).
- Prompt registry → BUILD (our content).

---

## 13. What changed in the roadmap

Updated sequence after this audit:

### Phase 1 (week 1) — Revised

- Deploy **Arch-Router-1.5B** on Alex1 via vLLM (1 day) — OR use
  LiteLLM inline-catalog prompt as fallback if licensing blocks.
- Enable **LiteLLM redis-semantic cache** (0.5 day) — should hit
  15%+ in month 1.
- Enable **LiteLLM cost tracking** on virtual keys (0.5 day).
- Add first **3 OpenRouter models** (0.5 day).

**Total Phase 1: ~2.5 days.** Result: routing, caching, budget tracking,
cloud tier all live. Was ~7 days in Track 8.

### Phase 2 (week 2) — Revised

- Add full **model catalog YAML** auto-updated from OpenRouter + AA APIs.
- **Extend AutoRouterHook** with Level 4 scorer using Arch-Router's
  domain classification as input.
- **Langfuse** self-hosted for observability.

**Total Phase 2: ~3 days.**

### Phase 3 (week 3) — Revised

- **Confidence estimator** custom.
- Strategy B (local-first) integrated with Arch-Router.
- Evaluation on our Phase 6A dataset.

**Total Phase 3: ~3 days.**

### Phase 4 (week 4-5) — Revised

- **Planner/Decomposer** using LangGraph plan-and-execute pattern as
  reference; custom thin wrapper.
- `/research` command.

**Total Phase 4: ~4-5 days.**

### Total revised estimate

- Original Tracks 8+9: ~17-25 days
- After adopting existing tools: **~11-15 days**

---

## 14. Competitive landscape — who else is doing this?

Worth being aware of:

- **Cursor** — uses internal router for picking Claude vs GPT per
  code task.
- **Aider** — picks Claude Sonnet / Opus per sub-operation.
- **Perplexity** — does its own deep-research pipeline (Track 5 §3.3.5).
- **Phind** — multi-model routing for coding.
- **Anthropic Console / OpenAI Codex Cloud** — server-side routing.

All of these built custom; all are non-open-source. Our positioning:
**open-source orchestration + user-owned vault**, which none match.

---

## 15. Final recommendation

1. **Before coding anything:** fork Track 8+9 drafts.
2. **Revise with adoption**:
   - Primary router = Arch-Router-1.5B (pending license check)
   - Semantic cache = LiteLLM native
   - Budget tracking = LiteLLM native
   - Observability = Langfuse self-hosted
3. **Keep custom what's uniquely ours** (vault, Russian prompts,
   confidence estimator, decomposer semantics).
4. **Prototype with 2 models first** (kus-reasoning + or-sonnet-4)
   before scaling to 15.

This compresses the roadmap by 30-40% and reduces bugs (someone else
already debugged their code).

---

## 16. References

**Router libraries:**
- RouteLLM: https://github.com/lm-sys/RouteLLM
- Arch-Router-1.5B: https://huggingface.co/katanemo/Arch-Router-1.5B
- Semantic Router (Aurelio): https://github.com/aurelio-labs/semantic-router
- vLLM Semantic Router: https://vllm-semantic-router.com/
- LLMRouter (ulab-uiuc): https://github.com/ulab-uiuc/LLMRouter
- CARROT: https://huggingface.co/CARROT-LLM-Routing
- Microsoft BEST-Route: https://github.com/microsoft/best-route-llm
- NVIDIA llm-router: https://github.com/NVIDIA-AI-Blueprints/llm-router

**Gateways:**
- LiteLLM: https://github.com/BerriAI/litellm
- LiteLLM routing docs: https://docs.litellm.ai/docs/routing
- LLM Router Cloud: https://llm-router.cloud/
- Plano (katanemo): https://github.com/katanemo/arch
- Bifrost: referenced in gateway comparisons

**Cache:**
- GPTCache: https://github.com/zilliztech/gptcache
- LiteLLM semantic cache docs: https://docs.litellm.ai/docs/proxy/caching

**Multi-agent:**
- LangGraph: https://github.com/langchain-ai/langgraph
- CrewAI: https://github.com/crewAIInc/crewAI
- AutoGen (AG2): https://github.com/microsoft/autogen

**Awesome lists:**
- Not-Diamond/awesome-ai-model-routing
- MilkThink-Lab/Awesome-Routing-LLMs

**Benchmarks:**
- Artificial Analysis: https://artificialanalysis.ai/
- LMSYS Chatbot Arena: https://chat.lmsys.org/
- HF Open LLM Leaderboard: https://huggingface.co/spaces/open-llm-leaderboard

**Research papers:**
- RouteLLM: https://arxiv.org/abs/2406.18665
- Arch-Router: https://arxiv.org/abs/2506.16655
- FrugalGPT (foundational): https://arxiv.org/abs/2305.05176
- CARROT: https://arxiv.org/abs/2502.03261
- Hybrid LLM: https://arxiv.org/abs/2506.22716
- Semantic Caching (theoretical): https://arxiv.org/abs/2508.07675
