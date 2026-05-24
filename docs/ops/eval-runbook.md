# Phase 6A — Eval Pipeline Runbook

## What this is

Daily automated quality check against a 40-query golden dataset.
Runs at 06:00 UTC via ofelia (`kyc-eval-cron`), writes a per-run JSON
report to `/var/log/kycai/eval/`, pushes per-category accuracy gauges
to Prometheus via Pushgateway. Alerts fire when accuracy drops.

## Baseline (2026-04-20)

| Category | Baseline | Alert floor |
|---|---|---|
| overall | 70% | 60% |
| crypto  | 50% | 40% |
| weather | 70% | 60% |
| fact   | 100% | 90% |
| static  | 50% | 40% |
| list    | 83% | 73% |

Thresholds were calibrated as "baseline − 10pp", **not** the original
Phase 6 spec's 85% universal floor — static / crypto gaps reflect
current bot behaviour and are expected to move upward once Phase 6B
(conversation memory) lands. When a new floor is observed, update
[prometheus/rules/phase_6a_eval.yml](../../prometheus/rules/phase_6a_eval.yml)
`expr:` thresholds accordingly.

## Alert → action map

### `KycAIEvalAccuracyDropped` — overall < 60%

Warning, fires after 10m.

1. Read the most recent `/var/log/kycai/eval/<ts>.json` on the host:
   ```bash
   ls -t /var/log/kycai/eval/ | head -3
   cat /var/log/kycai/eval/<ts>.json | jq '.summary'
   ```
2. Identify which category tanked:
   ```bash
   jq '.summary.per_category' /var/log/kycai/eval/<ts>.json
   ```
3. Filter failing cases:
   ```bash
   jq '.cases[] | select(.passed == false) | {id, category, reason}' \
     /var/log/kycai/eval/<ts>.json
   ```
4. Common root causes:
   - Tool backend outage (SearXNG, Jina, wttr.in, CoinGecko). Cross
     check `KycAITool*` alerts in the same window.
   - Prompt drift after a recent `system_prompts.py` edit —
     `git log --oneline src/kycai/agents/system_prompts.py` for last
     change, compare to last-green report date.
   - Model sampling regression (e.g. temperature bump) — look at
     `src/kycai/llm/sampling.py` history.

### `KycAIEvalCategoryFailure` — single category < 40%

Warning, fires after 10m, labelled by category.

- `crypto`: CoinGecko rate limit / Jina fetch failing / LLM parroting
  stale snippets. Re-run a single query manually:
  ```bash
  docker exec kyc-telegram-bot-1 python3 -c "
  import asyncio
  from kycai.agents.agent_loop import handle_tooled_conversation
  from redis.asyncio import from_url
  async def main():
      r = await from_url('redis://kyc-redis:6379/0', decode_responses=True)
      print(await handle_tooled_conversation('debug', 'Какой курс биткоина?', redis=r, force_tool_use=True))
  asyncio.run(main())
  "
  ```
- `weather`: wttr.in geo-block or Open-Meteo quota. Hit
  `docker exec kyc-telegram-bot-1 python3 -c "from kycai.tools.weather import weather_fetch; import asyncio; print(asyncio.run(weather_fetch('Kazan')))"`.
- `fact`: knowledge drift. Update the keyword tuple in
  `src/kycai/eval/dataset.py::FACT_CASES` when a role holder actually
  changes.
- `static`: Wikipedia API stale OR bot answering in different language
  than the wiki extract. Quick fix: widen keyword overlap in
  `kycai.eval.scorer.score_static`.
- `list`: prompt regression on LIST-MODE rule. Check recent changes to
  `src/kycai/agents/system_prompts.py`.

### `KycAIEvalStale` — no run for 36h

Warning, fires after 5m.

1. Check ofelia scheduler:
   ```bash
   docker logs kyc-eval-cron --tail 40
   ```
2. If job is registered but never firing, ofelia likely lost the
   docker.sock mount — `docker compose up -d --force-recreate eval-cron`.
3. If cron is running but the eval subprocess crashes on start:
   ```bash
   docker exec kyc-telegram-bot-1 python3 -m kycai.eval 2>&1 | head -50
   ```

## Manual run

```bash
docker exec kyc-telegram-bot-1 python3 -m kycai.eval
```

Exit code:
- `0` = accuracy ≥ `min_accuracy` (default 0.85, configurable by editing
  `kycai.eval.runner.run_all` default).
- `1` = below threshold. Script still writes the report and pushes
  metrics — only the exit code differs.

## Updating the golden dataset

`src/kycai/eval/dataset.py` — edit `FACT_CASES` when a role holder
changes; add `WEATHER_CASES` / `CRYPTO_CASES` / `LIST_CASES` as needed.
`id` must remain unique across the file. Re-run tests:
```bash
uv run --python 3.14 --with-editable '.[dev]' pytest tests/unit/test_eval_*.py -q
```

## Re-calibrating thresholds

When Phase 6B lands and lifts the baseline:

1. Run `docker exec kyc-telegram-bot-1 python3 -m kycai.eval` and
   record the per-category numbers.
2. Edit [`prometheus/rules/phase_6a_eval.yml`](../../prometheus/rules/phase_6a_eval.yml)
   constants to `new_baseline − 0.10`.
3. Update the baseline snapshot comment at the top of the file.
4. `docker compose up -d --force-recreate prometheus` (bind-mount inode
   trap — restart not enough).

## Grafana

Dashboard: `Phase 6A — Eval Trends` (UID `phase-6a-eval-trends`).
5 panels — overall accuracy trend, per-category bargauge, cumulative
failures, last-run age, 24h failure rate.

## Pushgateway

Batch-job metrics land in `kyc-pushgateway:9091`. Inspect:
```bash
docker exec kyc-prometheus-1 wget -qO- http://prometheus-pushgateway:9091/metrics | grep kycai_eval
```

Delete a stale job (e.g. after a manual test):
```bash
docker exec kyc-telegram-bot-1 python3 -c "
import httpx; httpx.delete('http://prometheus-pushgateway:9091/metrics/job/<job_name>', timeout=10)
"
```
