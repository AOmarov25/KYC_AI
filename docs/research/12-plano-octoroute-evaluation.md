# Track 12 — Plano and Octoroute: Deep Evaluation

**Status:** research only — no code changes.
**Base SHA:** `de7c9f9`.
**Date:** 2026-04-23 23:45-00:30 UTC.
**Question from operator:** should we adopt Plano and/or Octoroute?
Is there something better?
**Depends on:** Track 10 (existing solutions), Track 11 (amendments).

---

## 0. TL;DR

| Tool | Fit for KYCai | Recommendation |
|---|---|---|
| **Plano** (Katanemo) | ⚠️ Architectural disruption, natural Arch-Router synergy | **Evaluate** — could become our long-term infrastructure IF we want full agent-orchestration platform. Not for phase-1. |
| **Octoroute** (slb350) | 🎯 Narrow but useful pattern (rule-based <1ms + LLM fallback) | **Steal the pattern, not the binary** — implement same approach natively in our AutoRouterHook |
| **Current plan** (LiteLLM + Arch-Router as model + custom scorer) | ✅ Already works, least disruption | **Stay course** |

**Bottom line:** neither displaces our planned stack, but **Octoroute's hybrid routing pattern is worth adopting as a design principle** in our Level 4 scorer.

---

## 1. Plano — deep analysis

### 1.1 What it is

- **Repo:** https://github.com/katanemo/plano
- **License:** Apache 2.0 ✅
- **Tagline:** "AI-native proxy and data plane for agentic apps"
- **Built by:** Katanemo (same team as Arch-Router-1.5B)
- **Foundation:** **Envoy proxy** (heavy industrial-grade L7 proxy)
- **Size:** 6.4k GitHub stars, 64 releases
- **Languages:** Rust 69.9%, Python 17.9%, TypeScript 10.5%

### 1.2 Feature set

| Feature | Implementation |
|---|---|
| **Agent routing** | YAML-declared agents → Plano auto-routes between them |
| **LLM routing** | By model name, alias (semantic), or automatic (Arch-Router) |
| **Guardrails** | Filter Chains (input + output) — jailbreak, moderation, PII |
| **Observability** | Zero-code OpenTelemetry + "Agentic Signals" for learning |
| **Memory hooks** | Stateful interactions via declarative config |
| **K8s deployment** | Native manifests, self-hosted Arch-Router GPU support |
| **Provider support** | External APIs (Anthropic, Moonshot, OpenAI) + local |

### 1.3 Natural synergy with Arch-Router

Plano and Arch-Router are developed by the **same team (Katanemo, now DigitalOcean-owned)**. Integration is first-class:

- Self-hosted Arch-Router GPU support via K8s
- Built-in preference-aligned routing using Arch-Router output
- "Built with DigitalOcean" attribution satisfied naturally

### 1.4 Why it's tempting

1. Same-team integration with Arch-Router we just licensed.
2. Agent orchestration out of the box (Track 6 agent catalog).
3. Guardrail filter chains (Track 6 §3.7 safety agents).
4. Observability without instrumentation.
5. Envoy proven at scale.

### 1.5 Why it's risky for KYCai right now

**5 strong reasons to NOT swap LiteLLM → Plano:**

1. **Migration cost is high.** LiteLLM is deeply integrated:
   virtual keys, per-user tenancy, AutoRouterHook with our
   TIER_MATRIX, cost tracking. A swap touches:
   - `litellm-config.yaml` (207 lines)
   - `src/kycai/routing/auto_router_hook.py` (367 lines)
   - `deployment/litellm/pre_call_hook.py`
   - `src/kycai/llm/tenancy.py`
   - All agent_loop.py calls
   - `/api/v1` per-user paths
   - Postgres `user_api_keys` + virtual-key integration

   Estimated: ~**2-3 weeks** of careful migration + risk of regressions.

2. **Envoy operational overhead.** Envoy is a great proxy but:
   - Configuration learning curve (xDS, listeners, clusters)
   - Memory footprint ~200 MB per instance (vs LiteLLM's ~150 MB)
   - Debugging is harder (C++ crashes, xDS API)
   - Our team expertise is Python, not Envoy

3. **LiteLLM ecosystem we'd lose:**
   - 100+ provider translations
   - Mature virtual-key UI + DB integration
   - 40k GitHub stars, 1300+ contributors, frequent updates
   - Langfuse/MLflow native callbacks
   - Semantic cache built-in

4. **Plano is newer and less battle-tested.** LiteLLM is the
   reference gateway in the space. Plano is still emerging.

5. **Our scale doesn't justify it.** Plano's value is at hundreds
   of agents + thousands of concurrent users. KYCai is a personal
   operator + few admin tids. The overhead isn't amortised.

### 1.6 When Plano WOULD make sense

Revisit Plano if:

- **We commit to a multi-agent future** (10+ distinct agent types)
- **Scale grows** to 1000+ concurrent users
- **Operator wants Envoy's ops stack** (eg already using Envoy elsewhere)
- **Arch-Router gets deeply integrated** (routing quality bottleneck)

None of these apply now. **File under "Phase F+ candidates."**

### 1.7 What to steal from Plano (without adopting)

- **Filter Chains concept** — input filter before agent, output
  filter after. Apply to our Critic (§6 agent-catalog A2) + Safety
  screener (G4).
- **Agentic Signals naming** — Zero-instrumentation trace capture.
  Already have via structlog; could promote with OTel (Track 5 §7).
- **YAML-declared agents** — good pattern for Track 6 sub-agent
  config.

---

## 2. Octoroute — deep analysis

### 2.1 What it is

- **Repo:** https://github.com/slb350/octoroute
- **License:** MIT ✅
- **Tagline:** "Smart HTTP router for local LLMs"
- **Author:** slb350 (solo)
- **v1.0:** released 2025-11-27 (mature)
- **Stack:** Rust 99.8% (Axum + Tokio)
- **Tests:** 348+ tests, zero clippy warnings
- **Targets:** Ollama, LM Studio, llama.cpp

### 2.2 Architecture — the interesting part

Octoroute implements a **3-tier routing decision:**

| Tier | Latency | How it decides |
|---|---|---|
| **Rule** | **<1 ms** | TOML pattern rules: keyword match → target model |
| **LLM** | ~250 ms | 30B "router brain" reads query → picks target |
| **Hybrid** | <1 ms → fallback 250 ms | Rules first; LLM only for ambiguous |

**Configurable:** `router_tier = "fast" | "balanced" | "deep"` —
separate from the **target** tier.

**Models configured (example):**
```toml
[[models.fast]]
name = "qwen3-8b-instruct"
base_url = "http://localhost:11434/v1"

[[models.balanced]]
name = "qwen3-30b-instruct"
base_url = "http://localhost:1234/v1"

[[models.deep]]
name = "gpt-oss-120b"
base_url = "http://localhost:8080/v1"
```

Clean TOML, single binary, no Python deps, OpenAI-compat endpoint.

### 2.3 Scope — what it IS and ISN'T

✅ **Is:**
- Intelligent HTTP router for local LLMs
- OpenAI-compatible `/v1/chat/completions` endpoint
- Prometheus `/metrics` + structured logs
- Health checks + automatic endpoint recovery

❌ **Is NOT:**
- Cloud-provider gateway (doesn't replace LiteLLM)
- Virtual key / per-user tenancy (nothing there)
- Spend tracking / budget enforcement
- Semantic cache
- Guardrails / moderation

**Narrow by design** — one thing done well.

### 2.4 Performance thesis

Rust + Axum gives sub-millisecond routing decisions for rule-based
hits. This matters if:

- High RPS (100+ QPS sustained)
- Latency SLO tight (every ms counts)
- No additional features needed (just route, don't cache/track/log)

**For KYCai: not a current bottleneck.** Our bge-m3 classifier at
Alex2:8085 takes ~50-200 ms. That's 200× slower than rule-based,
but within acceptable for Telegram UX.

### 2.5 Could we run Octoroute in front of LiteLLM?

Architecture thought experiment:

```
User → aiogram / FastAPI
     → Octoroute (fast rule-based routing, <1ms)
         ├─ if obvious → direct to local vllm-chat/coder/reasoning
         └─ if ambiguous → LiteLLM (full featured: tenancy, cache, fallback, OpenRouter)
```

**Pros:**
- Obvious greeting / code queries bypass LiteLLM (faster)
- LiteLLM only handles complex routing + cloud

**Cons:**
- **Two-proxy architecture** = operational complexity
- Bypassing LiteLLM also bypasses virtual keys → tenancy lost
  on the fast path
- Bypassing also bypasses cost tracking
- Debugging: which proxy made the decision?
- Each request now has 2 hops instead of 1

**Net:** not worth it for current scale. The <1 ms win is lost in
Telegram's ~500 ms round-trip anyway.

### 2.6 What to steal from Octoroute

**The hybrid routing pattern IS valuable even without adopting Octoroute:**

```python
# In our AutoRouterHook (conceptual):
async def level_4_scorer(query):
    # Tier 1: rule-based (sub-ms)
    if match_greeting_pattern(query): return "kus-chat"
    if match_code_block(query): return "kus-coder"
    if match_weather_intent(query): return "kus-chat"  # with weather_fetch
    if match_vault_intent(query): return "kus-reasoning"  # with vault tools

    # Tier 2: bge-m3 or arch-router (50-250ms)
    category = await classify_semantic(query)
    return category_to_model(category)
```

**Implementation cost in AutoRouterHook:** ~30 lines of regex.
**Savings:** 80%+ of queries skip the 50-250ms classifier.

This is effectively Track 9 Strategy A with the operator's hint that
Octoroute got this pattern right.

### 2.7 Octoroute verdict

- **Adopt binary?** ❌ No — duplicates LiteLLM, adds ops
- **Adopt architecture pattern (rule-first → LLM fallback)?** ✅ Yes
  — add to AutoRouterHook (small PR)
- **Lesson learned:** sub-millisecond rule hits for obvious cases
  are a design principle worth internalising

---

## 3. Broader market search — what else is there?

From parallel searches, other candidates:

### 3.1 llm-use (llm-use/llm-use)

- Python toolkit: planner + workers + synthesis + optional router
- Supports OpenAI, Anthropic, Ollama, llama.cpp
- Real scraping + caching, MCP server integration, TUI chat
- **Fit:** interesting for Track 6 decomposer pattern — study, don't
  adopt framework

### 3.2 Langroid (CMU + UW-Madison)

- Multi-agent programming framework
- "Agents as first-class citizens"
- Local LLM support via Ollama
- **Fit:** research/academic; heavier than needed

### 3.3 OpenAgents

- Multi-protocol agent network (WebSocket, gRPC, HTTP, MCP, A2A)
- LLM-agnostic
- **Fit:** more for inter-company agent coordination; overkill for
  single-operator

### 3.4 OmniRoute (diegosouzapw)

- AI gateway for multi-provider LLMs
- OpenAI-compatible
- Smart routing + load balancing + retries + fallbacks
- Policies, rate limits, caching, observability
- **Fit:** feature overlap with LiteLLM; less mature

### 3.5 ClawRouter (BlockRunAI)

- "Agent-native LLM router for OpenClaw"
- 41+ models, <1ms routing, USDC payments on Base & Solana (!)
- **Fit:** crypto-payment angle is off-brief; not relevant

### 3.6 beredfb/multi-agent-orchestrator-v2

- Production-ready multi-LLM orchestrator
- Routes OpenAI, Claude, Gemini with provider fallback
- CLI/API/Web UI
- **Fit:** small project (<1k stars), not mature

### 3.7 Microsoft Agent Framework (.NET)

- Released in 2026
- Focus: .NET ecosystem
- **Fit:** wrong language stack

### 3.8 Compared to LiteLLM (our current)

Mature / large-scale comparison:

| Gateway | Stars | Language | Scope | License |
|---|---|---|---|---|
| **LiteLLM** | 40k | Python | 100+ providers, virtual keys, budgets, cache, guardrails | MIT |
| Plano | 6.4k | Rust/Python | Agent routing + guardrails + observability | Apache 2.0 |
| Octoroute | <1k | Rust | Local LLM router only | MIT |
| Bifrost | smaller | Go | Fastest cache | check |
| Kong AI | 40k+ (Kong core) | Lua/OpenResty | Enterprise gateway | mixed |
| RelayPlane | newer | Rust? | — | — |

**LiteLLM is the pragmatic choice for our scale.**

---

## 4. Revised understanding (what changed after this research)

No changes to Track 11's revised roadmap. **Octoroute's hybrid
pattern** is the only meaningful update: add rule-based fast-path to
Level 4 scorer in Phase B.2.

### 4.1 Updated Phase B.2 (AutoRouterHook extension)

Adding to earlier Track 8 §3.3 / Track 9 plan:

```python
class AutoRouterHook:
    async def level_4_scorer(self, query, tier, budget):
        # Step 4a (NEW, from Octoroute pattern):
        # Rule-based fast path — <1ms hits cover 40-60% of queries
        fast = self._rule_match(query)
        if fast is not None:
            self._log_rule_hit(fast.pattern)
            return fast.model_alias

        # Step 4b: bge-m3 classify → category (50-200ms)
        category = await self._bge_m3_classify(query)

        # Step 4c: Arch-Router refine (if feature-flagged, 200-500ms)
        if self.use_arch_router:
            category = await self._arch_router_refine(query, category)

        # Step 4d: existing cost-capability scorer
        return self._score_by_profile(category, tier, budget)
```

Rules defined in a YAML file (operator-tunable):

```yaml
# deployment/routing/rules.yaml
rules:
  - pattern: "^(привет|hi|hello|здравст)"
    model: kus-chat
  - pattern: "```[\\s\\S]+```"
    model: kus-coder
  - pattern: "(погода|weather) (в|in) [А-Яа-яA-Za-z\\s]+"
    model: kus-chat
    force_tool: weather_fetch
  - pattern: "(мои заметки|my notes) about"
    model: kus-reasoning
    prefer_tool: vault_search
  # ... ~20-30 rules covering 40-60% of traffic
```

Observability: Prometheus counter `router_rule_hits_total{pattern=...}`
→ if a rule isn't firing, remove it.

### 4.2 Effort estimate

- Adding rule engine: ~**4 hours**
- Tuning 20-30 rules: ~**1 day** iterating on real traffic
- Metric panel: ~30 min
- **Total:** ~1.5 days extra work, meaningfully faster routing.

---

## 5. Final recommendation

### 5.1 Plano

**❌ Don't adopt now.** Architectural disruption outweighs benefit at
current scale. Reconsider at Phase F+ if KYCai scales to hundreds of
agents + thousands of users.

Actions:
- Keep watching Plano releases (it's developing fast)
- If we need advanced filter chains, study Plano's implementation
- If we migrate off LiteLLM later, Plano is the natural Envoy-based
  successor (same Arch-Router team)

### 5.2 Octoroute

**✅ Adopt the pattern, not the binary.** Implement rule-based fast
path in AutoRouterHook as part of Phase B.2. Saves real latency on
40-60% of queries at <1 day of extra work.

Actions:
- Add `_rule_match()` method with YAML-configured patterns
- Add Prometheus counter
- Iterate rules weekly based on observed traffic

### 5.3 Current plan (LiteLLM + Arch-Router as model + extended AutoRouterHook)

**✅ Stays.** Validated by this analysis. LiteLLM remains optimal for
our scale. Arch-Router-1.5B deployment unchanged. AutoRouterHook
extended with rule-first pattern (Octoroute influence).

---

## 6. Implementation note for operator

The rule-first pattern has one policy decision:

> Should rules bypass the LLM-based router OR should they be a
> preference that the router can override?

Two options:

**Option A (strict):** rule match = model is final. Fast, predictable,
but wrong when rules have edge cases.

**Option B (soft):** rule match = starting preference; LLM router
still runs and can override if confidence is high. Slower but
smarter.

**Recommendation:** Option A for obvious patterns (greetings, code
blocks), Option B for semantic patterns (vault intent, weather).
Mark per-rule in the YAML:

```yaml
- pattern: "^(привет|hi)"
  model: kus-chat
  strict: true
- pattern: "мои заметки"
  model: kus-reasoning
  strict: false
```

---

## 7. References

- Plano: https://github.com/katanemo/plano
- Plano site: https://planoai.dev/
- Plano OpenClaw routing demo: https://github.com/katanemo/plano/tree/main/demos/llm_routing/openclaw_routing
- Octoroute: https://github.com/slb350/octoroute
- Octoroute README: https://github.com/slb350/octoroute/blob/main/README.md
- llm-use: https://github.com/llm-use/llm-use
- Langroid: https://github.com/langroid/langroid
- OpenAgents: (framework, not single repo)
- OmniRoute: https://github.com/diegosouzapw/OmniRoute
- beredfb/multi-agent-orchestrator-v2: https://github.com/beredfb/multi-agent-orchestrator-v2
- LiteLLM: https://github.com/BerriAI/litellm (~40k stars)
- LiteLLM review 2026: https://www.truefoundry.com/blog/a-detailed-litellm-review-features-pricing-pros-and-cons-2026
- LLM Gateway Comparison 2026: https://relayplane.com/blog/llm-gateway-comparison-2026
- LLM Orchestration 2026 top 22 frameworks: https://aimultiple.com/llm-orchestration
