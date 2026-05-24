# Auto-routing troubleshooting (Phase 7C)

Ops runbook for the `kycai.routing.auto_router_hook.AutoRouterHook` path.
Pair with [`phase-7C-autonomous-brief.md`](phase-7C-autonomous-brief.md) for
the design rationale.

---

## 1 · Quick sanity check

```bash
# 1. bge-m3-zeroshot classifier is up (Alex2:8085)
curl -sf http://10.200.0.2:8085/health
# {"status":"ok","model":"MoritzLaurer/bge-m3-zeroshot-v2.0","device":"cpu"}

# 2. LiteLLM proxy registered the hook
docker logs --tail 200 kyc-litellm-proxy-1 | grep -i 'AutoRouter\|kycai.routing'

# 3. Metrics are incrementing (most authoritative signal)
curl -s http://localhost:4000/metrics/ | grep -E '^kycai_routing_decisions_total\{'
```

If any of the three fails, jump to the relevant section below.

---

## 2 · "My request went to the wrong model"

### 2.1 Read the decision

Every completion gets an `auto_routing` block written into `data["metadata"]`.
LiteLLM logs it as part of the request body when `json_logs: true` (default
in this deployment), so a grep against the proxy logs shows the full
decision:

```bash
docker logs kyc-litellm-proxy-1 2>&1 | grep -E '"classified":' | tail -5
```

The fields are:

| Field              | Meaning                                                                |
|--------------------|------------------------------------------------------------------------|
| `original_model`   | What the caller sent (`model` field pre-hook)                          |
| `classified`       | bge-m3 verdict OR explicit `/code`, `/think`, OR tier default fallback |
| `final_category`   | After TIER_MATRIX enforcement                                          |
| `final_alias`      | `kus-chat` / `kus-reasoning` / `kus-coder` / `kus-embed`               |
| `confidence`       | bge-m3 score (1.0 for explicit commands / tier-default fallback)       |
| `tier`             | Virtual-key tier at decision time                                      |
| `downgraded`       | `true` when tier enforcement moved `classified` down the chain         |
| `explicit_command` | `true` when the message started with `/code` or `/think`               |
| `latency_ms`       | End-to-end hook latency incl. bge-m3 round-trip                        |

### 2.2 Common mis-routes

| Symptom                                 | Most likely cause                                                         |
|-----------------------------------------|---------------------------------------------------------------------------|
| Code query went to chat                 | Caller is on `free` tier — code not allowed, downgraded. Check tier on key.|
| Russian query classified as chat        | Confidence below 0.5 — router fell back to tier default. See §4.         |
| `/think` went to chat                   | Tier doesn't allow reasoning (`free`). Upgrade to `chat_30` minimum.     |
| API user bypass not working             | Tier != `api_100` OR header `X-Auto-Route: false` not in request metadata.|
| All routes downgrading to chat          | Classifier unreachable. `docker logs kyc-router-service` on Alex2.       |

---

## 3 · Overriding auto-routing

### 3.1 `/code` and `/think` — user-visible hints

The hook short-circuits bge-m3 when the message **starts** with `/code` or
`/think`. It still runs tier enforcement on the hinted category:

- `free` user sending `/code ...`   →   downgraded to chat
- `chat_30` user sending `/code ...` →   downgraded to reasoning
- `chat_50` user sending `/code ...` →   stays on coder

### 3.2 API `X-Auto-Route: false`

Only `api_100`-tier virtual keys can opt out. Send the flag in the request
metadata plus the explicit model:

```bash
curl -X POST http://localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer $API_100_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "kus-coder",
    "messages": [{"role": "user", "content": "hi"}],
    "metadata": {"x-auto-route": "false"}
  }'
```

The hook validates the explicit choice is still in the tier's allowed set;
invalid choices fall through to normal auto-routing.

### 3.3 Master-key / ops calls

Admin calls (eval harness, operator scripts using `LITELLM_MASTER_KEY`)
bypass tier enforcement automatically — the hook sees `user_role ==
proxy_admin` and treats the tier as `api_100`. No header needed.

---

## 4 · Classifier health

### 4.1 Confidence distribution

The router-service exposes its own metrics at `http://10.200.0.2:8085/metrics`
and Prometheus scrapes them under `job="router-service"`:

```promql
sum by (confidence_bucket) (rate(kycai_router_requests_total[5m]))
```

`confidence_bucket` is one of `high (>=0.7)`, `medium (>=0.5)`, `low (<0.5)`.
A persistent low-confidence bucket means the candidate labels aren't
discriminating well for your traffic — see §4.3 to rewrite them.

### 4.2 Latency

```promql
histogram_quantile(0.95, sum by (le) (rate(kycai_router_latency_seconds_bucket[5m])))
```

Expected: 130–200 ms on CPU. Anything above 500 ms indicates CPU contention
on Alex2 (the service is pinned to a single uvicorn worker with ~3 GiB
resident).

### 4.3 Changing the label set

`router-service` uses zero-shot classification, so adding / rewriting
categories is a label edit, not a retrain:

1. Edit `CANDIDATE_LABELS` in
   [`deployment/alex2/router-service/router_service.py`](../../deployment/alex2/router-service/router_service.py).
2. `rsync` to Alex2 and `docker compose up -d --force-recreate router-service`.
3. Add the new category key to `CATEGORY_TO_ALIAS` and `DOWNGRADE_CHAIN` in
   [`src/kycai/routing/auto_router_hook.py`](../../src/kycai/routing/auto_router_hook.py)
   and to every `TIER_MATRIX` tier's `allowed` list as appropriate.
4. `docker compose up -d --force-recreate litellm-proxy`.

---

## 5 · Managing tiers

### 5.1 Creating a new virtual key with a tier

```bash
# Example: $50 tier
curl -X POST http://localhost:4000/key/generate \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "metadata": {"tier": "chat_50"},
    "max_budget": 50.00,
    "duration": "30d"
  }'
```

### 5.2 Backfilling tiers on existing keys

```bash
export LITELLM_MASTER_KEY=$(grep '^LITELLM_MASTER_KEY' .env | cut -d= -f2)
python scripts/migrate_tier_metadata.py           # dry-run
python scripts/migrate_tier_metadata.py --apply   # write
```

Budget → tier mapping: `>=$100 api_100`, `>=$50 chat_50`, `>=$30 chat_30`,
else `free`. Run after changing `USER_BUDGETS` or after plan-change
batches.

### 5.3 Adjusting the TIER_MATRIX

Edit `TIER_MATRIX` in
[`src/kycai/routing/auto_router_hook.py`](../../src/kycai/routing/auto_router_hook.py)
— the change ships with the next `docker compose up -d --force-recreate
litellm-proxy`. The unit suite at `tests/unit/test_auto_router_hook.py`
locks the current semantics; update the tests when you rebalance.

---

## 6 · Recovery scenarios

| Failure                                   | Recovery                                                                        |
|-------------------------------------------|---------------------------------------------------------------------------------|
| `kyc-router-service` OOMs                 | `docker stats` → raise memory limit in `docker-compose.alex2.yml`, recreate.    |
| bge-m3 download stuck on xet              | `HF_HUB_DISABLE_XET=1` already set; confirm by `docker exec … env`.             |
| Hook not loading                          | `docker exec kyc-litellm-proxy-1 python3 -c 'from kycai.routing.auto_router_hook import proxy_handler_instance'` — should print nothing; any exception is the root cause. |
| Config edit invisible                     | Bind-mount inode trap — always `docker compose up -d --force-recreate litellm-proxy` (or prometheus) after editing the file. |
| All routes returning chat for everyone    | `curl http://10.200.0.2:8085/health` — if red, restart router-service; if green, check `kycai_router_service_failures_total` rate. |
| Eval score tanked after deploy            | Master key routing defaults to api_100 now. If eval still regresses, bisect hook commits (`git log --oneline src/kycai/routing/`). |

---

## 7 · Dashboards

- Grafana **KycAI → Phase 7C Auto-Routing** — `/d/phase-7c-routing/`
- Prometheus targets — `http://localhost:9090/targets` (look for
  `job=router-service` and `job=litellm-proxy`)
