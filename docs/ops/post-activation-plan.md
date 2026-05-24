# Post-Marathon Activation Plan

**Context:** Phases A → B.3 shipped за overnight autopilot session (19 commits).
Все features за feature flags, default OFF. Этот документ — authoritative checklist
как активировать их безопасно с canary → expand последовательностью.

**Prerequisites:**
- Clean production state
- 1228 tests passing
- 24 containers healthy
- Alembic at `0015_cloud_budget_and_log`
- Все snapshots на месте в `logs/backups/postgres/pre-rebuild/`

---

## Activation sequence (в этом порядке, НЕ менять)

### Stage 1 — Prompts v2 activation
### Stage 2 — Skills system admin canary
### Stage 3 — Hybrid routing admin canary
### Stage 4 — Cache verification (уже live, verify работает)
### Stage 5 — Cloud routing (prereqs shipped 2026-04-24; admin-canary ready)
### Stage 6 — Sub-agent framework (Phase C.0, framework shipped, planner-only)

---

## Stage 1 — Prompts v2

**Status:** shadow eval показал v2 близко к v1 с 1 regression на list.popular_js.
Нужен full 33-case eval до promotion.

### Step 1.1 — Run full 33-case eval

```bash
cd /opt/kyc

# Check eval runner exists
ls src/kycai/eval/runner.py

# Run v1 baseline
PROMPT_REVISION=v1 python -m kycai.eval.runner --full > logs/eval-v1-baseline.jsonl

# Run v2 candidate
PROMPT_REVISION=v2 python -m kycai.eval.runner --full > logs/eval-v2-candidate.jsonl

# Side-by-side diff
python -m kycai.eval.compare \
    --baseline logs/eval-v1-baseline.jsonl \
    --candidate logs/eval-v2-candidate.jsonl \
    > logs/eval-v2-comparison.md
```

### Step 1.2 — Human review

Open `logs/eval-v2-comparison.md`, manually score каждый case 1-5.

**Promotion criteria:**
- ✅ Overall v2 score ≥ v1 score
- ✅ No case regressed more than 1 point
- ✅ list.popular_js regression resolved OR acceptable (≤ 1 point)
- ✅ Language mirroring works correctly across RU/EN/ES/ZH samples
  (no RU bias drift — the wrap-session fix removed the RU-primary
  persona, this is a regression guard on the live prompt)

**Если criteria met** → proceed Step 1.3
**Если не met** → document regressions, iterate на prompts_v2.py, re-run

### Step 1.3 — Admin canary

```bash
# Edit .env
PROMPT_REVISION=v2_admin_only

# Or via per-user override if admin-only env logic implemented
# (check prompts_v2.py rollout path)

docker compose build telegram-bot
docker compose up -d --force-recreate telegram-bot
```

**Monitor 48 hours:**
- Bot responses quality
- Any RU→EN drift
- Vault tool call rate (should improve toward 15-20% on vault-intent queries)
- Length of responses (should trend shorter without content loss)

### Step 1.4 — Expand rollout

**Day 3-4:** Pro tier
**Day 7-10:** Free tier (last, highest volume)

**Rollback:** `PROMPT_REVISION=v1` → force-recreate → done

---

## Stage 2 — Skills system

**Status:** SkillRegistry wired, 5 skill files shipped, SKILLS_ENABLED=false.

### Step 2.1 — Admin canary

```bash
# Edit .env
SKILLS_ENABLED=true
SKILLS_ADMIN_ONLY=true

docker compose up -d --force-recreate telegram-bot
```

### Step 2.2 — Verify injection

Send test queries triggering each skill:

- "помоги с русской фразировкой" → russian-writing hit
- "review my code please" → code-review hit
- "как организовать заметки в Obsidian" → obsidian-workflow hit
- "инвестирую ли я правильно" → personal-finance hit
- "как учить новый язык" → learning-habits hit

Check Prometheus:
```bash
curl --noproxy '*' -sf http://localhost:9090/api/v1/query \
    --data-urlencode 'query=kycai_skills_injected_total'
```

Expected: counter incrementing for each matched skill.

### Step 2.3 — Observe behavior quality

**Questions to answer в 48 hours admin testing:**
- Skill content actually helpful? Или noise?
- Skills conflict with each other? (multiple match)
- `SKILLS_MAX_PER_TURN=2` adequate?
- Any skill feels off / needs editing?

**Edit skills as needed:**
```bash
# /opt/kyc/skills/*.md — edit, commit, no rebuild needed
# SkillRegistry re-reads на each turn
```

### Step 2.4 — Pro tier expansion

После admin comfortable:
```bash
SKILLS_ADMIN_ONLY=false
docker compose up -d --force-recreate telegram-bot
```

All tiers see skills (because skill tier gates set to `free` — accessible к all).

---

## Stage 3 — Hybrid routing (Arch-Router)

**Status:** kus-router service running, AutoRouterHook имеет rule fast-path +
arch-router backend wired. `ROUTER_BACKEND=bge-m3` default.

### Step 3.1 — Verify rule fast-path activity

Already live! Check metrics:

```bash
curl --noproxy '*' -sf http://localhost:9090/api/v1/query \
    --data-urlencode 'query=router_rule_hits_total'
```

Rule hit rate должен быть visible даже без activation.

**Expected production rate:** 30-50% of queries hit rules (lower than 89% smoke
biased sample).

### Step 3.2 — Admin canary arch-router

```bash
# .env
ROUTER_ADMIN_TIDS=44823716
ROUTER_ADMIN_BACKEND=hybrid

docker compose up -d --force-recreate litellm-proxy
```

**Что происходит:**
- Admin queries: rules first → if miss, arch-router classifies
- Non-admin: unchanged (bge-m3)

### Step 3.3 — Compare accuracy

Monitor 48 hours admin queries:

```bash
# Arch-router decisions
curl --noproxy '*' -sf http://localhost:9090/api/v1/query \
    --data-urlencode 'query=router_backend_decisions_total{backend="hybrid"}'

# Latency distribution
curl --noproxy '*' -sf http://localhost:9090/api/v1/query \
    --data-urlencode 'query=histogram_quantile(0.95, router_latency_ms)'
```

**Expected:**
- Rule hits: <1ms (excellent)
- Arch-router misses: 300-500ms
- Bge-m3 misses (fallback): 200-400ms

### Step 3.4 — Quality check

Спекулятивно send edge-case queries где bge-m3 ошибается:

- Mixed language RU/EN
- Code blocks без fenced markdown
- "Напиши функцию для парсинга новостей" (trap: не news, code)
- "объясни что делает этот регексп" (code, не reasoning)

Compare routing decisions между bge-m3 и arch-router. Document which is better.

### Step 3.5 — Decision: expand or stay admin

**Если arch-router materially better:**
```bash
ROUTER_BACKEND=hybrid  # global
ROUTER_ADMIN_TIDS=  # empty, no special admin logic
docker compose up -d --force-recreate litellm-proxy
```

**Если не materially different:**
Оставить bge-m3 default. Arch-router остаётся available для specific use cases
(manual `model: kus-router` requests). Free up ~10 GB VRAM если хочешь
(stop vllm-router).

---

## Stage 4 — Cache verification

**Status:** уже live (Phase B.1). Просто verify work в production.

```bash
# Cache stats from Redis
docker exec kyc-redis-1 redis-cli INFO memory | grep used_memory_human
docker exec kyc-redis-1 redis-cli DBSIZE

# Cache keys breakdown
docker exec kyc-redis-1 redis-cli --scan --pattern 'litellm:*' | wc -l
```

**Monitor week 1:** cache hit rate в LiteLLM logs
```bash
docker logs kyc-litellm-proxy-1 2>&1 | grep -iE "cache (hit|miss)" | \
    tail -200 | awk '/hit/{h++} /miss/{m++} END {print "Hit rate:", h/(h+m)}'
```

**Expected:** 5-10% hit rate в first month (plain Redis, exact-match only).

**Если hit rate < 3%:** возможно TTL слишком short или queries too diverse.
Consider upgrade к `redis-stack-server` для semantic matching (filed as
follow-up в REFACTOR_AUDIT Phase 4.X).

---

## Stage 5 — Cloud routing (OpenRouter)

**Status (updated 2026-04-24 Level-1 session):** Stage 5.0 prerequisites
shipped. `CLOUD_ROUTING_ENABLED=true` is now safe to flip on an admin
canary with small caps. The three shipped pieces:

- **Post-call cost writer** — `kycai.llm.cloud_cost.record_cloud_call()`
  (commit `55c9657`). Wired into `lite_client.handle_role / handle_reasoning
  / handle_agentic` after every `chat.completions.create`. Reads
  `_hidden_params.response_cost` (LiteLLM-enriched) with `ModelProfile`
  fallback. Atomic daily + monthly reset embedded in one INSERT..ON
  CONFLICT DO UPDATE — no cron job required.
- **Pre-call budget gate** — `kycai.llm.cloud_budget.check_budget()`
  (this commit). `AutoRouterHook` consults it before cloud promotion;
  over-budget callers fall back to the local alias silently. Fail-closed
  on DB errors so a DB outage doesn't unlock unlimited spend.
- **Prometheus coverage** — `kycai_cloud_call_cost_usd_total`,
  `kycai_cloud_call_latency_ms`, `kycai_cloud_call_skipped_total`,
  `kycai_cloud_budget_blocked_total`.

Still required **before actually flipping the flag**: an `OPENROUTER_API_KEY`
with non-trivial balance in `.env` (already present from Phase B.3), and
at least one canary user whose plan has a non-zero
`daily_cap_usd` in `TIER_CLOUD_MATRIX` (pro/zeroclaw/enterprise — free
is zero by design).

Historical note: the block below was the Stage 5.0 implementation brief
written when this was deferred work. It's retained as a record of the
design rationale; the actual shipped code is documented above with
commit references.

### Stage 5.0 — Budget enforcement implementation (1-2 days work)

**Что нужно добавить:**

```python
# src/kycai/routing/auto_router_hook.py
async def async_post_call_hook(self, user_api_key_dict, response_obj, ...):
    model_alias = response_obj.model
    if not model_alias.startswith("or-"):
        return  # skip local models

    gen_id = response_obj.id

    # Fetch cost from OpenRouter /generation
    async with httpx.AsyncClient() as client:
        for attempt in range(3):  # retry с backoff
            try:
                resp = await client.get(
                    f"https://openrouter.ai/api/v1/generation?id={gen_id}",
                    headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"},
                    timeout=5.0
                )
                if resp.status_code == 200:
                    break
                await asyncio.sleep(2 ** attempt)
            except Exception as e:
                if attempt == 2:
                    # Fallback: estimate from usage
                    cost_usd = self._estimate_from_usage(
                        model_alias,
                        response_obj.usage
                    )
                    break
        else:
            data = resp.json()["data"]
            cost_usd = data["total_cost"]

    # Atomic budget update (row-level lock)
    async with db.transaction():
        await db.execute("""
            UPDATE user_cloud_budget
            SET used_today_usd = used_today_usd + $1,
                used_month_usd = used_month_usd + $1,
                updated_at = NOW()
            WHERE user_id = $2
        """, cost_usd, user_id)

        await db.execute("""
            INSERT INTO cloud_call_log
            (user_id, model_alias, or_gen_id, input_tokens, output_tokens,
             cost_usd, latency_ms, api_surface)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """, ...)

    # Prometheus metric
    cloud_call_cost_usd.labels(
        tier=user_tier,
        model_alias=model_alias
    ).inc(cost_usd)
```

**Также необходимо:**
- Nightly reset job для `used_today_usd` (APScheduler)
- Monthly reset для `used_month_usd`
- Pre-call check: если `used_today_usd + est_cost > daily_cap_usd` → fallback local
- Handle gen_id timing (OpenRouter sometimes delays /generation by 1-2s)

**Tests:**
- Cost fetch success path
- Cost fetch 404 (fallback to estimate)
- Budget increment atomic (race condition с concurrent requests)
- Budget exceeded → next turn blocks cloud
- Daily reset correct at midnight UTC

### Stage 5.1 — Prometheus dashboards

Grafana panel для `logs/grafana/cloud-routing-dashboard.json`:
- Daily cost stacked by model
- Cloud vs local ratio per category
- Per-user budget utilization (top 10)
- Cost per turn distribution
- Failure rate (cloud calls returning error)

### Stage 5.2 — Admin canary с $1 daily cap

```bash
# Set admin budget low initially
docker exec kyc-postgres-1 psql -U kycai -d kycai -c "
    UPDATE user_cloud_budget
    SET daily_cap_usd = 1.00, monthly_cap_usd = 10.00
    WHERE user_id = (SELECT id FROM users WHERE telegram_id = 44823716);
"

# Flip flag
CLOUD_ROUTING_ENABLED=true
ROUTER_ADMIN_TIDS=44823716
docker compose up -d --force-recreate telegram-bot
```

### Stage 5.3 — Monitor 72 hours

**Watch:**
- Actual spend vs estimates
- `/generation` endpoint reliability
- Budget enforcement (hit cap → fallback works?)
- OpenRouter rate limiting behavior
- Model selection choices (scorer picking expected tiers?)

**Red flags stop:**
- Spend delta > 2× estimate (scorer bug)
- Budget didn't enforce (race condition, double-spend)
- OpenRouter 5xx > 10% (provider issues)

### Stage 5.4 — Gradual tier expansion

**Week 2:** zeroclaw tier ($1/day default)
**Week 3:** pro tier ($0.20/day default)
**Week 4+:** evaluate whether free tier should have `or-free` access

---

## Stage 6 — Sub-agent framework (Phase C.0)

**Status:** framework + planner specialist shipped behind
`SUBAGENTS_ENABLED=false`. Alembic head `0016_subagent_runs`. No wiring
into production tool surface until the flip below.

The planner's job is to turn a complex user query into a 3–8 step plan
in isolated context; the parent agent sees only the condensed JSON
output, not the planner's internal reasoning. One specialist ships in
this phase — additional specialists (vault_explorer, critic, …) are
deliberately deferred until planner behavior is observed in production.

### Step 6.1 — Admin canary

```bash
# .env
SUBAGENTS_ENABLED=true
SUBAGENTS_ADMIN_ONLY=true

docker compose up -d --force-recreate telegram-bot
```

Verify tool surface picked up the gate flip:

```bash
docker exec kyc-telegram-bot-1 python3 -c "
import os
os.environ['SUBAGENTS_ENABLED']='true'
os.environ['SUBAGENTS_ADMIN_ONLY']='true'
from kycai.agents.tool_definitions import get_all_tools
names = [t['function']['name'] for t in get_all_tools(enable_subagents=True)]
print('tools:', names)
assert 'spawn_subagent' in names
"
```

### Step 6.2 — Trigger the planner

Send admin queries that warrant multi-step reasoning:

- `Compare Python vs Go for backend microservices in terms of perf + carbon footprint`
- `Find all my notes about investing and summarize the key ideas`
- `Plan a research trip to São Paulo covering food, transit, and 3 neighborhoods`

Watch the runtime counters:

```bash
curl --noproxy '*' -sf http://localhost:9090/api/v1/query \
  --data-urlencode 'query=kycai_subagent_runs_total'
```

Expected: `type="planner"` counter incrementing with `success="true"` on
well-formed outputs and (ideally rarely) `"false"` on JSON malformation
at the second iteration.

### Step 6.3 — Verify plan quality

Best-effort DB persistence lands in `subagent_runs` when the caller
supplies a session_factory. The agent_loop path does not yet pass one
(framework ships default-safe), so the signal today is
structlog + Prometheus. Grep the bot logs for plan outcomes:

```bash
docker logs kyc-telegram-bot-1 --since 30m 2>&1 \
  | grep -E 'subagent_spawn|subagent_done|subagent_json_parse_failed' \
  | tail -40
```

**Questions to answer over 24–48h of observation:**
- Do plans land in the 3–8 step range?
- Do they reference real tools (`web_search`, `vault_search`, …) or
  fabricated ones?
- Does `complexity` ratings match the actual user query?
- Is latency acceptable (<5s for typical queries)?
- What's the JSON-malformation rate? (Retry eats one iteration; if >20%
  need retry, tighten the system prompt.)

### Step 6.4 — Decision: expand, iterate, or disable

**If planner reliably helps:** consider Phase C.1 specialists in a
follow-up session — `vault_explorer`, `critic`, `code_explorer`. None
of those ship in C.0; adding them requires new brief + operator
approval.

**If planner output is weak:** iterate on `PLANNER_SYSTEM_PROMPT` in
`src/kycai/agents/subagents/planner.py`. A prompt rework is expected
work, not a regression — framework correctness is independent.

**If planner actively harms turn quality:** disable and back out.

### Rollback

```bash
# .env
SUBAGENTS_ENABLED=false

docker compose up -d --force-recreate telegram-bot
```

No DB rollback needed; `subagent_runs` is additive and kycai-owned.
If a full code rollback is ever required:

```bash
git revert <phase-c0-commit-range>
bash scripts/pre_rebuild_snapshot.sh phase-c0-rollback
docker exec -w /app kyc-telegram-bot-1 alembic \
  -c src/kycai/db/alembic/alembic.ini downgrade -1
docker compose up -d --force-recreate telegram-bot
```

---

## Deferred — Vision / Voice / Image Generation

**Status:** planned but not scheduled. Infrastructure specs documented в
`docs/research/05-indistinguishability-roadmap.md` §3.2.5-3.2.7.

Pre-requisites when ready:
- Vision: needs ~10GB VRAM (fits after ArchRouter coexistence verified)
- STT/TTS: needs Alex2 headroom (~6GB) + ffmpeg apt install
- Image gen: managed fal.ai account ($20 credit initial)

**Trigger к planning:**
- User requests "what's in this image" repeatedly
- Request for "voice mode" arrives
- User wants image generation

Until then — focus on text excellence.

---

## Rollback master reference

**Stage 1 (prompts v2):**
```bash
# .env: PROMPT_REVISION=v1
docker compose up -d --force-recreate telegram-bot
```

**Stage 2 (skills):**
```bash
# .env: SKILLS_ENABLED=false
docker compose up -d --force-recreate telegram-bot
```

**Stage 3 (hybrid routing):**
```bash
# .env: ROUTER_BACKEND=bge-m3, ROUTER_ADMIN_TIDS=
docker compose up -d --force-recreate litellm-proxy
```

**Stage 4 (cache):**
Cache is low-risk. Disable only если memory issues:
```bash
# litellm-config.yaml — comment out cache block
docker compose up -d --force-recreate litellm-proxy
```

**Stage 5 (cloud):**
```bash
# .env: CLOUD_ROUTING_ENABLED=false
docker compose up -d --force-recreate telegram-bot
```

**Full marathon rollback (nuclear):**
```bash
git checkout   # e.g., d6976a6
git clean -fd
docker compose up -d --build --force-recreate
pg_restore --clean --if-exists
```

---

## Post-activation observation period

После full rollout (Stage 1-4 completed, Stage 5 waiting):

**Month 1 observation:**
- Accumulate real usage data
- Note которые tool calls most valuable
- Identify gaps (queries where current setup struggles)

**Month 2 decisions:**
- Evaluate Phase C start (sub-agents) based on accumulated friction
- Budget Phase D multimodal если vision requests frequent
- Consider Phase E (web UI) если desktop users request it

**Not before Month 2:** no Phase C/D/E work without real data.
