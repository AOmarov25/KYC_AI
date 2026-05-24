# Track 8 — Multi-Provider Orchestrator via OpenRouter: Integration Plan

**Status:** research only — no code changes.
**Base SHA:** `44ca40a`.
**Date:** 2026-04-23 12:45-14:30 UTC.
**Scope:** deep integration plan for adding OpenRouter as a cost/capability-
optimised cloud tier *on top of* the existing KYCai local stack. Keeps
TOS compliance, preserves tenancy, uses OpenRouter's documented
features (provider routing, model fallbacks, `:free` tier).
**Depends on:** Tracks 1-7.

---

## 0. TL;DR

Wire OpenRouter into our existing LiteLLM proxy as **10-15 additional
virtual models** alongside `kus-chat` / `kus-reasoning` / `kus-coder`.
Extend `AutoRouterHook` (our LiteLLM pre-call hook) with a
**cost-capability-latency-aware routing layer** that scores local vs
cloud routes per turn. Result: our bot gains access to every major
frontier model (Claude Opus, GPT-5.x, Gemini 3, DeepSeek-V3, Qwen3-
Coder-480B) with granular per-user budget control, zero changes to
application-layer code (`agent_loop.py`, handlers, `/api/v1`).

**Budget**: ~1 day of ops work + ~3-5 days code work. No new
dependencies beyond LiteLLM's existing OpenRouter support. Net ongoing
cost: $5-100/month for personal use, depending on chosen routing policy.

---

## 1. Deep system audit (what we have today)

### 1.1 Routing stack in production

```
aiogram / FastAPI /api/v1
    ↓ model="kycai" or role=chat/reasoning/coder
agent_loop.handle_tooled_conversation
    ↓ openai client (client.chat.completions.create)
LiteLLM proxy :4000 (kyc-litellm-proxy-1)
    ↓ AutoRouterHook.async_pre_call_hook [our custom code]
         - reads user_api_key_dict → tier (free / chat_30 / chat_50 / api_100)
         - calls bge-m3-zeroshot at http://10.200.0.2:8085/route
         - classifies query → chat|reasoning|code|embedding
         - applies TIER_MATRIX enforcement + downgrade chain
         - rewrites data["model"] = kus-chat / kus-reasoning / kus-coder
    ↓ LiteLLM router (router_settings.fallbacks)
         - kus-coder → kus-reasoning → kus-chat
    ↓ upstream
         - kus-chat → http://10.200.0.2:8080/v1 (Alex2 llama.cpp, Qwen3.5-9B)
         - kus-reasoning → http://vllm-reasoning:8000/v1 (Alex1 35B NVFP4)
         - kus-coder → http://vllm-coder-new:8005/v1 (Alex1 30B FP8)
```

Key observations:
- **Router already exists** (`AutoRouterHook`, 367 lines). Our job is
  to **extend** its decision logic, not replace.
- **Tenancy already exists** — per-user virtual keys via
  `user.litellm_virtual_key_id` in Postgres, with LiteLLM's built-in
  spending cap per key.
- **Fallback chain already exists** in `router_settings.fallbacks`.
  Just needs new entries.
- **drop_params=true** in `litellm_settings` — means we can pass
  OpenRouter-specific fields without breaking local models.
- **Bge-m3 classifier** emits {chat, reasoning, code, embedding} —
  we add a NEW dimension "cloud vs local" on top.

### 1.2 TIER_MATRIX today

```python
TIER_MATRIX = {
    "free":      {"allowed": ["chat"],                       "rpd": 10,   "max_tokens": 512},
    "chat_30":   {"allowed": ["chat","reasoning"],            "rpd": 100,  "max_tokens": 2048},
    "chat_50":   {"allowed": ["chat","reasoning","code"],     "rpd": 500,  "max_tokens": 4096},
    "api_100":   {"allowed": ["chat","reasoning","code","embedding"], "rpd": 3000, "max_tokens": 8192, "can_override": True},
}
```

Plan mapping ([config/plans.py:124](../../src/kycai/config/plans.py)):
- free → free
- pro → chat_50
- **zeroclaw → api_100**
- **enterprise → api_100**

Admins are `plan=enterprise` (we upgraded earlier today), so they hit
`api_100` which has `can_override: True`.

### 1.3 Where OpenRouter naturally fits

Four integration points, ranked by complexity:

| # | Integration point | Lines changed | When to invoke OpenRouter |
|---|---|---|---|
| A | **litellm-config.yaml** — add OpenRouter models | ~80 YAML | Always available as candidates |
| B | **AutoRouterHook** — cost-capability scorer | ~60 Python | Per-turn routing decision |
| C | **TIER_MATRIX** — extend with cloud-allowed tiers | ~10 lines | Gate cloud access per plan |
| D | **Per-user budget tracking** — new Postgres table + middleware | ~200 lines | Enforce monthly $ cap |

### 1.4 Zero application-layer changes

Because our architecture is clean:

- `agent_loop.py` — untouched (still calls `openai/litellm`).
- `/api/v1/*` handlers — untouched.
- Telegram handlers — untouched.
- Plans config — minor extension.
- Tests — extended but existing pass.

This is a **proxy-layer expansion**, not an application refactor.

---

## 2. OpenRouter API — what we need to know

### 2.1 Base facts

- Base URL: `https://openrouter.ai/api/v1`
- Auth: `Authorization: Bearer $OPENROUTER_API_KEY`
- OpenAI-compatible (chat/completions endpoint)
- No markup on model pricing — you pay what provider charges
- Credit-based (prepaid, deducted per request)
- Some models have `:free` suffix (5 req/day without paid credits,
  higher with paid credits; not for production)

### 2.2 OpenRouter-specific request fields

Beyond standard OpenAI spec, requests can include (via `extra_body`):

```json
{
  "model": "anthropic/claude-opus-4.6",
  "messages": [...],
  "models": ["anthropic/claude-opus-4.6", "openai/gpt-5-mini"],  // fallback list
  "provider": {
    "order": ["Anthropic", "OpenAI"],      // try in this sequence
    "allow_fallbacks": true,               // continue on error
    "require_parameters": true,            // only providers supporting all fields
    "only": ["Azure"],                     // whitelist
    "ignore": ["DeepInfra"],               // blacklist
    "sort": "price" | "throughput" | "latency",
    "data_collection": "deny",             // enforce privacy
    "quantizations": ["fp8", "int4"]       // filter by quant
  }
}
```

- **`models` array** = fallback chain. If first model errors, OpenRouter
  transparently retries with the next. Billed for whichever was used.
- **`provider.sort`** = within a single model, pick the variant
  (different underlying providers serve the same model at different
  prices).
- **`provider.data_collection: "deny"`** = guarantees request is NOT
  logged by any provider that requires opt-in. Good for operator's
  privacy stance.

### 2.3 Special models

- **`openrouter/auto`** — meta-router. Picks from top available
  providers automatically. Load balanced.
- **`openrouter/free`** — restricts to `:free` models only. Good for
  zero-cost fallback tier.

### 2.4 Cost tracking

- `/api/v1/generation?id=<gen-id>` returns final cost + token breakdown
  after the fact.
- Response `usage` field contains `total_cost` when
  `usage: {"include": true}` is passed.

### 2.5 Rate limits

- Free tier: ~20 req/min, ~200 req/day per `:free` model (no credits).
- With $10 credit balance: much higher limits (per-model, typically
  ~60 rpm, up to 1-10k rpd depending on model).
- Enterprise limits available.

### 2.6 Privacy / TOS compliance

- `data_collection: "deny"` header → requests won't be logged by
  downstream providers that require opt-in.
- TOS: standard OpenAI-API-style TOS applies per underlying provider.
  Normal use is fully in-scope. Not a jailbreak tool.

---

## 3. Integration architecture — the plan

### 3.1 New LiteLLM model_list entries (proposed)

Add these under existing `kus-*` entries in `litellm-config.yaml`:

```yaml
# =====================================================================
# OpenRouter — cloud tier for capability / cost routing
# All routed through https://openrouter.ai/api/v1, same OpenAI-compat
# shape. litellm passes through provider preferences via extra_body.
# =====================================================================

# Frontier reasoning (hardest problems)
- model_name: or-opus-4
  litellm_params:
    model: openrouter/anthropic/claude-opus-4.7
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 120
  model_info:
    id: or-claude-opus-4-7
    mode: chat
    supports_function_calling: true
    supports_vision: true
    max_input_tokens: 200000
    max_output_tokens: 32000

- model_name: or-sonnet-4
  litellm_params:
    model: openrouter/anthropic/claude-sonnet-4.6
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 90
  model_info:
    id: or-claude-sonnet-4-6
    mode: chat
    supports_function_calling: true
    supports_vision: true
    max_input_tokens: 200000

# Premium / general
- model_name: or-gpt-5
  litellm_params:
    model: openrouter/openai/gpt-5.3
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 120
  model_info:
    id: or-gpt-5-3
    mode: chat
    supports_function_calling: true
    supports_reasoning: true

- model_name: or-gpt-5-mini
  litellm_params:
    model: openrouter/openai/gpt-5-mini
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 45
  model_info:
    id: or-gpt-5-mini
    mode: chat

# Cheap + fast for batch tasks
- model_name: or-deepseek
  litellm_params:
    model: openrouter/deepseek/deepseek-v3.2
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 60
    extra_body:
      provider:
        sort: throughput
        data_collection: deny
  model_info:
    id: or-deepseek-v3
    mode: chat
    supports_function_calling: true

# Multimodal
- model_name: or-gemini
  litellm_params:
    model: openrouter/google/gemini-3-pro
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 60
  model_info:
    id: or-gemini-3-pro
    mode: chat
    supports_vision: true
    supports_function_calling: true

# Coder heavy
- model_name: or-qwen3-coder
  litellm_params:
    model: openrouter/qwen/qwen3-coder-480b
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 90
    extra_body:
      provider:
        sort: price
        data_collection: deny
  model_info:
    id: or-qwen3-coder-480b
    mode: chat
    supports_function_calling: true

# Realtime / news
- model_name: or-grok
  litellm_params:
    model: openrouter/x-ai/grok-4.2
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 45
  model_info:
    id: or-grok-4-2
    mode: chat

# Zero-cost fallback (free tier models)
- model_name: or-free
  litellm_params:
    model: openrouter/openrouter/free
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 60
    extra_body:
      provider:
        data_collection: deny
  model_info:
    id: or-free-auto
    mode: chat

# Auto-pick (OpenRouter decides)
- model_name: or-auto
  litellm_params:
    model: openrouter/openrouter/auto
    api_key: os.environ/OPENROUTER_API_KEY
    timeout: 60
    extra_body:
      provider:
        sort: price          # prefer cheapest provider for the chosen model
        data_collection: deny
  model_info:
    id: or-auto
    mode: chat
```

Total: **~10 new model entries.** YAML additions are pure config —
no code required.

### 3.2 Extended `router_settings.fallbacks`

```yaml
router_settings:
  routing_strategy: simple-shuffle
  num_retries: 2
  timeout: 600
  fallbacks:
    # Local-first fallbacks (existing)
    - kus-coder: ["kus-reasoning", "or-qwen3-coder"]
    - kus-reasoning: ["kus-chat", "or-sonnet-4"]
    - kus-chat: ["kus-reasoning", "or-gpt-5-mini"]
    # Cloud fallbacks (new — cloud models degrade to free tier if paid
    # credits exhausted, and finally to local)
    - or-opus-4: ["or-sonnet-4", "or-gpt-5", "kus-reasoning"]
    - or-sonnet-4: ["or-gpt-5", "kus-reasoning"]
    - or-gpt-5: ["or-gpt-5-mini", "or-sonnet-4", "kus-reasoning"]
    - or-deepseek: ["or-gpt-5-mini", "kus-chat"]
    - or-gemini: ["or-sonnet-4", "kus-chat"]
    - or-grok: ["or-gpt-5-mini", "or-sonnet-4"]
    - or-free: ["kus-chat"]
    - or-auto: ["kus-chat"]
  context_window_fallbacks:
    - kus-chat: ["kus-reasoning", "or-sonnet-4"]  # 16k → 200k via cloud
    - kus-reasoning: ["or-opus-4"]                  # 262k → 200k but better quality
```

### 3.3 Cost-capability-latency scorer (the new logic)

Add to `AutoRouterHook` a decision step BEFORE the current tier-enforcement:

```python
# Pseudocode — sketch only, DO NOT IMPLEMENT IN THIS SESSION
@dataclass
class ModelProfile:
    """One row in the routing knowledge base (see §4)."""
    alias: str                       # "kus-chat", "or-opus-4", etc.
    category: str                    # chat / reasoning / code / vision
    cost_per_mtok_in: float          # USD / 1M input tokens (0 for local)
    cost_per_mtok_out: float
    p50_latency_ms: int              # empirical
    quality_score: float             # 0-100 from our eval
    supports_tools: bool
    supports_vision: bool
    supports_reasoning: bool
    max_context: int
    privacy_grade: str               # local-best, cloud-deny-logging, cloud-standard
    # Plan-level gates
    requires_tier: str               # "free" / "pro" / "zeroclaw" / "enterprise"

MODEL_REGISTRY: list[ModelProfile] = [
    ModelProfile("kus-chat",     "chat",      0.00, 0.00, 800,  65, True, False, False, 16000,  "local-best",         "free"),
    ModelProfile("kus-reasoning","reasoning", 0.00, 0.00, 8000, 78, True, False, True,  262000, "local-best",         "free"),
    ModelProfile("kus-coder",    "code",      0.00, 0.00, 6000, 75, True, False, False, 131000, "local-best",         "pro"),
    ModelProfile("or-free",      "chat",      0.00, 0.00, 3000, 55, True, False, False, 128000, "cloud-deny-logging", "pro"),
    ModelProfile("or-deepseek",  "chat",      0.27, 1.10, 2500, 80, True, False, False, 128000, "cloud-deny-logging", "pro"),
    ModelProfile("or-gpt-5-mini","chat",      0.25, 2.00, 1200, 82, True, True,  False, 200000, "cloud-standard",     "pro"),
    ModelProfile("or-sonnet-4",  "reasoning", 3.00,15.00, 5000, 92, True, True,  True,  200000, "cloud-standard",     "zeroclaw"),
    ModelProfile("or-opus-4",    "reasoning",15.00,75.00,12000, 97, True, True,  True,  200000, "cloud-standard",     "enterprise"),
    ModelProfile("or-gpt-5",     "reasoning",10.00,30.00, 8000, 95, True, True,  True,  200000, "cloud-standard",     "zeroclaw"),
    ModelProfile("or-gemini",    "chat",      1.25, 5.00, 2000, 88, True, True,  True,  1000000,"cloud-standard",     "pro"),
    ModelProfile("or-qwen3-coder","code",     0.50, 1.80, 3500, 88, True, False, False, 131000, "cloud-deny-logging", "pro"),
    ModelProfile("or-grok",      "reasoning", 3.00,15.00, 2500, 85, True, False, False, 128000, "cloud-standard",     "zeroclaw"),
]

def score_model(p: ModelProfile, ctx: RoutingContext) -> float:
    """Return 0-100 score for routing to this model given context."""
    if p.category != ctx.target_category: return 0
    if p.requires_tier not in ctx.allowed_tiers: return 0
    if ctx.needs_vision and not p.supports_vision: return 0
    if ctx.needs_reasoning and not p.supports_reasoning: return 0
    if ctx.estimated_in_tokens > p.max_context * 0.7: return 0

    # Weighted score: quality primary, cost secondary, latency tertiary
    est_cost = (ctx.est_in * p.cost_per_mtok_in + ctx.est_out * p.cost_per_mtok_out) / 1e6
    cost_budget_fit = 100 if est_cost <= ctx.budget_remaining else 0
    if cost_budget_fit == 0: return 0

    quality = p.quality_score
    cost_bonus = max(0, 20 - est_cost * 1000)  # local (0$) gets +20
    latency_bonus = max(0, 10 - p.p50_latency_ms / 1000)

    return quality + cost_bonus + latency_bonus
```

The existing bge-m3 classifier gives `category`. Operator's plan gives
`allowed_tiers`. `estimated_in_tokens` comes from tiktoken. Scorer picks
the highest-scoring model.

### 3.4 Per-user budget enforcement

New Postgres table:
```sql
CREATE TABLE user_cloud_budget (
    user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    daily_cap_usd NUMERIC(6,4) DEFAULT 0.50,
    monthly_cap_usd NUMERIC(8,4) DEFAULT 5.00,
    used_today_usd NUMERIC(8,4) DEFAULT 0,
    used_month_usd NUMERIC(8,4) DEFAULT 0,
    reset_day DATE DEFAULT CURRENT_DATE
);

CREATE TABLE cloud_call_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    turn_id UUID,
    model_alias VARCHAR(50),
    or_model_id VARCHAR(120),
    or_gen_id VARCHAR(120),
    input_tokens INT,
    output_tokens INT,
    cost_usd NUMERIC(8,6),
    latency_ms INT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX ON cloud_call_log (user_id, created_at);
CREATE INDEX ON cloud_call_log (or_gen_id);
```

Hook: `AutoRouterHook.async_post_call_hook` (LiteLLM supports this)
reads `response.id` → calls OpenRouter `/generation?id=...` → writes
`cloud_call_log` + increments `user_cloud_budget.used_today_usd`.

Before each call, `AutoRouterHook.async_pre_call_hook` reads
`user_cloud_budget` — if `used_today_usd + est_cost > daily_cap_usd`,
the scorer removes all OpenRouter models from consideration for this
turn (falls back to local kus-*).

### 3.5 Per-tier default budgets

```python
DEFAULT_BUDGETS_USD = {
    "free":       {"daily": 0.00, "monthly": 0.00},   # local only, no cloud
    "pro":        {"daily": 0.20, "monthly": 2.00},   # cheap cloud allowed
    "zeroclaw":   {"daily": 1.00, "monthly": 15.00},  # Sonnet / GPT-5 OK
    "enterprise": {"daily": 5.00, "monthly": 100.00}, # Opus / full frontier
}
```

Operator can override per-user via admin command.

### 3.6 Observability

New Prometheus metrics (add to `auto_router_hook.py`):

```python
cloud_route_decisions_total = Counter(
    "kycai_cloud_route_decisions_total",
    "Routing decisions: local vs cloud",
    ["tier", "category", "chose_cloud", "model_alias", "reason"],
)

cloud_call_cost_usd = Counter(
    "kycai_cloud_call_cost_usd",
    "Cumulative USD spent on cloud inference",
    ["tier", "model_alias"],
)

cloud_call_latency_ms = Histogram(
    "kycai_cloud_call_latency_ms",
    "Cloud inference end-to-end latency",
    ["model_alias"],
    buckets=[500, 1000, 2000, 5000, 10000, 30000, 60000, 120000],
)
```

New Grafana dashboard:
- Panel: Daily cloud cost (stacked by model)
- Panel: Cloud vs local ratio (per category)
- Panel: Avg cost per turn
- Panel: Budget utilisation per user (top 10)

---

## 4. Knowledge base of model characteristics (RAG for routing)

The routing scorer needs a **maintained knowledge base** of model
capabilities. Key insight: LLM benchmarks change monthly; hardcoded
quality scores decay.

### 4.1 Schema

`model_registry.yaml`:
```yaml
- alias: or-opus-4
  or_id: anthropic/claude-opus-4.7
  category: reasoning
  cost:
    in_per_mtok: 15.00
    out_per_mtok: 75.00
  pricing_updated: 2026-04-23
  benchmarks:
    gpqa_diamond: 88.9
    swe_bench: 74.5
    livecodebench: 67.2
    mmlu_pro: 83.1
    humaneval: 95.0
    if_eval: 89.2
    ru_chat: 91.0     # our own eval
  latency:
    ttft_p50_ms: 800
    tokens_per_sec: 45
  capabilities:
    function_calling: true
    vision: true
    reasoning: true
    long_context: true
    max_context: 200000
  strengths:
    - "long-form writing"
    - "complex multi-step reasoning"
    - "nuanced ethics/politics discussion"
    - "best at subtle instruction-following"
  weaknesses:
    - "high cost"
    - "slower than Sonnet"
    - "overly cautious on some creative tasks"
  privacy:
    logs_prompts: depends_on_provider
    data_collection_deny_supported: true
  last_verified: 2026-04-23
```

~15 entries total, one per model alias.

### 4.2 Updater

- Weekly cron: scrape `openrouter.ai/models` for pricing changes.
- Monthly cron: re-run benchmark subset on each model (cost: ~$5).
- Manual: operator updates `strengths` / `weaknesses` based on
  observed behaviour.

### 4.3 How scorer uses it

Instead of `quality_score: 97` being hardcoded, compute at routing
time:

```python
def quality_for_context(profile, ctx):
    """Which benchmark is most relevant to this user's query?"""
    if ctx.target_category == "code":
        return 0.5 * profile.benchmarks["humaneval"] + \
               0.3 * profile.benchmarks["swe_bench"] + \
               0.2 * profile.benchmarks["livecodebench"]
    if ctx.target_category == "reasoning":
        return 0.4 * profile.benchmarks["gpqa_diamond"] + \
               0.3 * profile.benchmarks["mmlu_pro"] + \
               0.3 * profile.benchmarks["if_eval"]
    if ctx.target_category == "chat":
        return 0.5 * profile.benchmarks["mmlu_pro"] + \
               0.5 * profile.benchmarks["ru_chat"]
    return profile.benchmarks["mmlu_pro"]
```

### 4.4 Operator-tunable

Operator can override routing per-user per-category:

```sql
CREATE TABLE user_routing_preferences (
    user_id UUID,
    category VARCHAR(20),
    preferred_model VARCHAR(50),  -- "or-opus-4" or "kus-reasoning" etc.
    max_spend_per_turn_usd NUMERIC(6,4),
    PRIMARY KEY (user_id, category)
);
```

Allows "for code, always use kus-coder unless response > 2000 tokens,
then use or-qwen3-coder".

---

## 5. Routing decision flow (end-to-end)

Here's what happens per turn AFTER integration:

```
user message arrives
  ↓
AutoRouterHook.async_pre_call_hook
  ↓
[Level 1] Explicit command override?
  - /code → category=code, model=kus-coder (unchanged)
  - /think → category=reasoning, model=kus-reasoning (unchanged)
  - /gpt5 (new) → force or-gpt-5
  - /opus (new) → force or-opus-4
  ↓
[Level 2] bge-m3 classify → category
  ↓
[Level 3] Tier enforcement (existing)
  - category allowed for user's tier? else downgrade
  ↓
[Level 4 — NEW] Cost-capability scorer
  - load user budget (daily remaining, monthly remaining)
  - estimate in_tokens (tiktoken on messages)
  - estimate out_tokens (based on query type heuristic)
  - for each model in registry:
      score_model(p, ctx) → float
  - pick top score
  ↓
[Level 5 — NEW] Privacy check
  - if user has `data_collection=deny` preference:
      extra_body.provider.data_collection = "deny"
  ↓
[Level 6] Rewrite data["model"] = chosen alias
  - LiteLLM handles the rest (HTTP to appropriate upstream)
  ↓
[Post-call hook — NEW]
  - fetch /generation?id=<gen-id> from OpenRouter
  - write cloud_call_log
  - increment user_cloud_budget.used_today_usd
  - emit metrics
```

Latency overhead of added logic: ~5-10 ms (all in-memory / single
Redis hit).

---

## 6. Use cases unlocked

Concrete scenarios that become possible:

### 6.1 Cost-optimised default path

User (pro tier) asks "reformulate this paragraph to be more
professional":

- Current: routes to `kus-chat` (local, 9B).
- After: scorer sees `category=chat`, quality threshold 70, cost
  budget $0.00/turn. Picks `or-free` → falls back to `kus-chat` if
  `:free` tier limits hit. Net quality: 55 vs 65 (local wins).
  **Scorer picks local.**

### 6.2 Premium cloud escape hatch

User (enterprise) asks "write a 2000-word essay on post-Soviet
monetary theory":

- Current: routes to `kus-reasoning` (35B).
- After: scorer sees `category=reasoning`, long output, high
  quality value. `or-opus-4` scores 97 quality - ~$0.15 est cost.
  `kus-reasoning` scores 78 quality, $0 cost. Delta in quality
  outweighs $0.15. **Scorer picks or-opus-4.**

### 6.3 Multimodal path

User uploads an image and asks "what's in this picture":

- Current: **can't handle** (no vision model deployed).
- After: scorer sees `needs_vision=true`. Only `or-sonnet-4`,
  `or-opus-4`, `or-gpt-5`, `or-gemini` qualify. Picks cheapest that
  fits budget: `or-gemini` (Google multimodal, $1.25/$5 per MTok).
  **Vision capability unlocked without deploying local vision.**

### 6.4 Cost arbitrage for batch work

User (enterprise) runs vault summarisation job (50 notes):

- Current: `kus-reasoning` × 50 turns (local, free, ~2.5h).
- After: scorer sees "batch-ish, low quality ceiling needed". Picks
  `or-deepseek` ($0.27/$1.10 per MTok, ~10 min for 50 calls
  parallelized). **~150× faster. Cost ~$0.30 total.**

### 6.5 Fallback for vllm-reasoning outage

Historical: today's HF cache drift blocked `vllm-reasoning` for
hours. All `/think` traffic fell back to chat tier.

- Current: `kus-reasoning` → `kus-chat` (9B, degraded UX).
- After: `kus-reasoning` → `or-sonnet-4` (Claude Sonnet, actually
  BETTER than local). User doesn't notice outage.

### 6.6 Free-tier for casual queries

User (pro) asks "как дела" / casual greeting:

- Current: `kus-chat` (local).
- After: scorer sees trivial query. Picks `or-free` (if it's not
  rate-limited), falls back to `kus-chat`. **No difference to user,
  marginal saving on local GPU time.**

---

## 7. TOS compliance verification

This is CRITICAL and deliberate. Every point addressed:

| TOS concern | Our stance |
|---|---|
| "Don't bypass content filters" | We **don't** — we route to appropriate model, honouring its policy |
| "Don't misrepresent identity" | We pass through legit `HTTP-Referer` + `X-Title` headers |
| "Don't evade rate limits" | We use one legit API key; don't cycle across accounts |
| "Don't aggregate for commercial resale without disclosure" | We use it for our own users; don't resell access |
| "Respect provider-specific sub-TOS" | `data_collection=deny` honours provider-specific privacy; `require_parameters=true` honours provider-specific capability declarations |

If a user's query would trigger Anthropic's content policy (e.g.
"write me a phishing email"), Claude Opus refuses. We pass that
refusal to the user. We don't reformulate. That's correct,
compliant behaviour.

---

## 8. Cost model — realistic scenarios

### 8.1 Personal operator (solo user + test)

- 100 queries/day, mix: 70% chat, 20% reasoning, 10% code
- All enterprise tier, full scorer active
- Assumed scorer mostly picks local for chat, cloud for 30% of
  reasoning/code

| Category | #/day | Avg model | Cost/turn | Daily |
|---|---|---|---|---|
| Casual chat (70%) | 70 | kus-chat (local) | $0 | $0 |
| Reasoning (20%) | 20 | 50/50 kus-reasoning / or-sonnet-4 | $0.03 | $0.30 |
| Code (10%) | 10 | kus-coder | $0 | $0 |
| **Total** | | | | **~$0.30/day → $9/month** |

### 8.2 Enterprise with 5 active users

- 500 queries/day total, mix similar
- 40% escalate to cloud for quality
- Avg enterprise-tier cost $0.05/turn on cloud

| Daily cost | $500 × 0.4 × $0.05 = $10/day → $300/mo |

OpenRouter has no markup → actual cost to operator ≈ actual provider
cost. Competitive with running N individual subscriptions.

### 8.3 Abuse prevention

Each user has daily cap. Scorer removes cloud from consideration
when cap hit. Overall worst case is "every user hits their daily
cap every day" — which is the budget you set, so it's bounded.

### 8.4 Free tier always available

If budget exhausted mid-month, `or-free` still works (no charge,
lower rate limits). Users never see "cloud unavailable" — they see
"we used the free tier this time."

---

## 9. Step-by-step implementation plan

Ordered, each step ship-able independently.

### Step 1 — OpenRouter account setup (30 min, ops only)

1. Sign up at `openrouter.ai`.
2. Buy $20 starter credit (sufficient for 1-2 months personal use).
3. Generate API key → `OPENROUTER_API_KEY` in `.env`.
4. Set `HTTP-Referer: https://kycai.net` and `X-Title: KYCai` in
   LiteLLM config `extra_headers`.

### Step 2 — Add 3 OpenRouter models (1h code + deploy)

Start minimal: `or-sonnet-4`, `or-deepseek`, `or-free`.

- Add to `litellm-config.yaml`.
- Force-recreate `kyc-litellm-proxy-1`.
- Test with `curl` via master key.
- Verify in Grafana LiteLLM panel.

### Step 3 — Extend `AutoRouterHook` with simple scorer (4-6h code)

Minimal scorer: no budget tracking yet. Just:
- If tier allows cloud: pick `or-sonnet-4` for reasoning, `or-deepseek`
  for chat (category-based direct mapping).
- Keep local-first as default for `pro` tier; cloud-first for
  `enterprise`.
- Add `X_CLOUD_ENABLED=false` env flag to global-disable for rollback.

Test with eval harness — verify no regression on local-only path.

### Step 4 — Budget tracking (1-2 days code)

- Alembic migration 0022: `user_cloud_budget` + `cloud_call_log`.
- Post-call hook that fetches OpenRouter `/generation` and writes
  row.
- Pre-call hook reads budget, vetoes cloud if near cap.
- Grafana panel: daily cost + top users.

### Step 5 — Full model registry + smart scorer (2-3 days)

- `model_registry.yaml` with 12-15 entries.
- Weekly cron to refresh pricing from OpenRouter.
- Quality-aware scoring (`quality_for_context` function).
- Config-driven weights (operator can tune).

### Step 6 — Failure-mode fallbacks (1 day)

- Add `models` array to every OpenRouter request via LiteLLM
  extra_body (OpenRouter-native fallback within one request).
- Extend `router_settings.fallbacks` with the chains from §3.2.
- Test failure scenarios: provider 5xx, rate-limit, timeout, invalid
  response format.

### Step 7 — User preferences + commands (1-2 days)

- `user_routing_preferences` table.
- Telegram commands: `/prefer_model <alias>`, `/budget`, `/gpt5`,
  `/opus`, `/models`.
- Admin commands: `/set_budget <tid> <daily> <monthly>`.

### Step 8 — Rollout: canary then expand (1-2 weeks)

- Admins only (plan=enterprise) → 48h.
- Enable for zeroclaw tier → 1 week.
- Enable for pro tier → 1 week.
- Eval: compare user satisfaction + cost delta.

**Total engineering: ~7-10 days. Total rollout: ~2-3 weeks.**

---

## 10. Risks + mitigation

| Risk | Mitigation |
|---|---|
| OpenRouter down | Local stack untouched; scorer falls back to kus-* |
| Runaway costs | Per-user daily caps; daily dollar cap on OPENROUTER_API_KEY |
| Provider gives bad output | `router_settings.fallbacks` chains to next model |
| Privacy concerns | `data_collection=deny` by default on OpenRouter |
| Routing oscillation | 5-minute response cache for "which model did we pick" |
| User-facing latency increase | Budget: cloud adds <1s overhead for routing decision |
| Tier-gate bug = free users use Opus | Unit tests + TIER_MATRIX extension + deny-by-default scorer |

### 10.1 Emergency kill switch

Env var `CLOUD_ROUTING_DISABLED=true` on LiteLLM proxy immediately
stops all OpenRouter calls. Scorer returns only local models. Zero-
downtime rollback.

### 10.2 Spend alarm

APScheduler job checks hourly: if `SUM(cost_usd) FROM cloud_call_log
WHERE created_at > NOW() - INTERVAL '1 hour' > $5`, emit Prometheus
alert → Alertmanager → Telegram admin notification.

---

## 11. Verification checklist

Pre-production (before any user gets cloud):

- [ ] OpenRouter API key revocable in 1 min
- [ ] `data_collection=deny` in every request (grep litellm logs)
- [ ] Free-tier users CANNOT reach cloud (unit test)
- [ ] Per-user daily cap enforced (integration test)
- [ ] `/generation` cost tracking within 5% of advertised price
- [ ] All fallback chains tested under provider failure
- [ ] Grafana dashboard shows per-user / per-model cost
- [ ] Emergency kill switch confirmed working
- [ ] TOS compliance review (no safety bypass)
- [ ] Alembic migration tested on staging

---

## 12. What this does NOT do

Explicit non-goals:

- ❌ Does NOT bypass any provider's content filters.
- ❌ Does NOT decompose queries to hide user intent.
- ❌ Does NOT abuse free tier via account cycling.
- ❌ Does NOT support prompt-injection into commercial models.
- ❌ Does NOT replace the local stack (local is primary; cloud is
  augmentation).
- ❌ Does NOT leak user prompts to providers beyond what the user's
  plan allows (privacy-deny-by-default).
- ❌ Does NOT require code changes in `agent_loop.py` / handlers /
  `/api/v1`.

---

## 13. Relationship to Tracks 5-7

| Track | Relationship |
|---|---|
| Track 5 §3.2.2 — external managed services (fal.ai, etc.) | Track 8 is the generalisation: OpenRouter subsumes many specialty managed API calls |
| Track 5 §3.2.7 — multi-model parity | Track 8 IS the multi-model parity for text — frontier models become a route choice |
| Track 6 §3.2 — research sub-agents | Sub-agents can pick their own model tier via this system (Deep Researcher uses or-sonnet-4, Citation Verifier uses or-deepseek cheap, etc.) |
| Track 7 §3.2 — external service deps | Zero new Python deps needed — LiteLLM already supports OpenRouter |

### Sub-agents + OpenRouter → the real power move

Combining Track 6 sub-agents with Track 8 routing:

```
User asks: "analyse my vault + answer deeply"
  ↓
Planner (or-sonnet-4)        — quality matters for decomposition
  ↓
Vault researcher (kus-reasoning, local)  — privacy: vault content
                                           stays local
  ↓
Web facts (or-deepseek, cheap)           — just facts, cheap model OK
  ↓
Synthesizer (or-opus-4)      — hardest step, best model
  ↓
Critic (kus-reasoning, local) — local OK for pass/fail review
```

One user turn → 5 different models, each picked for capability and
cost. This is what Claude Code / Cursor / Aider actually do. We'd
be implementing the same best practice.

---

## 14. Summary

**OpenRouter integrates naturally into our existing LiteLLM +
AutoRouterHook architecture with zero application-layer changes.
~7-10 days of focused code work gets us from "pure local" to
"local-primary + cloud-augmented" with per-user budgets, quality-
aware routing, and transparent fallbacks. TOS-compliant by design:
we route to appropriate models, we don't bypass their policies.
Personal operator cost: $5-30/month at realistic usage. Unlocks
access to frontier models (Opus 4.7, GPT-5, Gemini 3, DeepSeek-V3,
Qwen3-480B) without replacing anything. When combined with Track 6
sub-agents, produces the same multi-model orchestration pattern
used by Claude Code and the best agent IDEs today.**

---

## 15. References

- OpenRouter Quickstart: https://openrouter.ai/docs/quickstart
- Provider Routing: https://openrouter.ai/docs/guides/routing/provider-selection
- Model Fallbacks: https://openrouter.ai/docs/guides/routing/model-fallbacks
- API Parameters: https://openrouter.ai/docs/api/reference/parameters
- API Reference: https://openrouter.ai/docs/api/reference/overview
- Free Models: https://openrouter.ai/docs/guides/routing/routers/free-models-router
- LiteLLM OpenRouter docs: https://docs.litellm.ai/docs/providers/openrouter

Internal:
- [src/kycai/routing/auto_router_hook.py](../../src/kycai/routing/auto_router_hook.py) (367 lines — our extension target)
- [litellm-config.yaml](../../litellm-config.yaml) (207 lines — YAML additions)
- [src/kycai/config/plans.py](../../src/kycai/config/plans.py) (tier mapping)
- Tracks 1-7: [docs/research/](.)
