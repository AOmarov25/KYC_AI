# Runbook — Auto-detection broken

**Alert**: `AutoDetectionBroken` (Prometheus rule in [prometheus/rules/phase_5_3_web_search.yml](../../../prometheus/rules/phase_5_3_web_search.yml))

## What triggered

`rate(kycai_search_missed_total[15m]) > 0.5/s` for 15 minutes.

That counter increments whenever the heuristic (L1) classifies a query
as `strong_yes` but the LLM (L3) returned a final answer WITHOUT calling
`web_search`. In healthy ops this fires 1-2 times an hour at most
(occasional off-key LLM decision); a sustained rate means something in
L2 (system prompt / tool description) has drifted.

## Triage checklist

### 1. Grab the last 20 offending queries from structured logs

```bash
docker compose logs telegram-bot 2>&1 \
  | grep 'agent_loop.strong_yes_no_search' \
  | tail -20
# each line has: user_id, query_hash, reason=<heuristic tag>
```

Patterns to look for:

- **Most `reason=year_mismatch_*`** → LLM disagrees with stale-year rule.
  Check `build_system_prompt` test output — is `_format_year_threshold`
  rendering the right years for the current date?
- **Most `reason=price_*`** → tool description weakened. Did someone
  tweak `build_web_search_tool` without bumping tests?
- **Mixed / scattered** → likely a model behaviour regression (vllm
  upgrade? sampling change?).

### 2. Verify prompt renders correctly

```bash
# Quick sanity from any container with the code mounted
docker exec kyc-telegram-bot-1 python3 -c "
from kycai.agents.system_prompts import build_system_prompt
p = build_system_prompt('strong_yes', reason='price_general_ru')
print(p[:1500])
"
```

Expected: MUST directive, YEAR MISMATCH RULE with 4 stale years
enumerated, 17 few-shot examples, Sources-block template.

### 3. Check kus-reasoning generation parameters

```bash
docker exec kyc-litellm-proxy-1 \
  cat /app/litellm-config.yaml \
  | grep -A 5 kus-reasoning
```

If someone changed `temperature` upward (>1.2) or dropped
`--enable-auto-tool-choice` on the vllm side, the model can answer
without offering tool calls.

### 4. Inspect a failing round-trip end-to-end

Find one `query_hash` from the log and replay via the test harness:

```bash
# local dev
uv run --python 3.14 pytest tests/integration/test_phase_5_3_e2e.py -xvs -k 'auto_detect'
```

Accuracy < 85% (18/20) is the tripwire for a real regression.

## Remediation paths

1. **Prompt regression** — `git bisect` on `src/kycai/agents/system_prompts.py`
   and `src/kycai/agents/tool_definitions.py`. Revert the bad commit,
   re-run B.1 / B.2 tests.

2. **Model regression** — check `docker compose logs vllm-reasoning | grep -i warn`
   for sampling overrides or parser mismatch. Roll back the vllm image
   tag to the last-known-good version (see `docker-compose.models.v2.yml`
   git history).

3. **Heuristic drift** — if the heuristic is firing `strong_yes` on
   queries that really shouldn't need search (new false positive),
   consider adding them to the likely_no override list in
   `router_heuristic._LIKELY_NO_PATTERNS` with a regression test.

## What NOT to do

- **Don't** lower the `AutoDetectionBroken` threshold to silence the alert.
- **Don't** set `force_tool_use=True` globally — kills concept/coding UX.
- **Don't** bump `tools_quota_search_daily` as a workaround; the issue is
  decisions, not quota.
