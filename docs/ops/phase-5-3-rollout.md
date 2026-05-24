# Phase 5.3 rollout notes

Timeline: audit → design → ship in one extended session on 2026-04-20.

## What landed

| # | Commit | What |
|---|---|---|
| 1 | `fix(vllm): switch both models to qwen3_xml tool-call parser` | `kus-reasoning` off `qwen3_coder` (CVE GHSA-79j6-g2m3-jgfw), `kus-coder` off broken `hermes`. Verified with `tool_choice:"auto"` probe returning structured `tool_calls` + `content_has_xml:false`. |
| 2 | `feat(security): guardrails + quotas + audit foundation` | `kycai.security.*` — harmful-query filter, SSRF with async DNS, PII masking (RU phones, Amex, RU passport), Redis-backed daily quotas, Prometheus counters. 42 tests. |
| 3 | `feat(agents): assess_search_need heuristic pre-router` | Dynamic year-mismatch (not hard-coded), RU coverage (who-is-now / fx-rate / "сколько стоит"), FP-disarming via `likely_no` override before `strong_yes`. 43 tests. |
| 4 | `feat(infra): deploy SearXNG + Valkey for internal search` | dated image tag `2026.4.17-e8299a4c3`, `dns: [1.1.1.1, 8.8.8.8]` bypass for host DNS sinkhole, cap_drop from first boot. 23 live results on probe. |
| 5 | `feat(tools): 4-provider web_search + Jina web_fetch` | search.py rewrite, ddgs + httpx[http2] deps, SearchUnavailable / FetchUnavailable errors never silent, `kycai_search_provider_wins_total` counter. 15 unit + 1 integ live. |
| 6 | `feat(agents): system prompts dispatched by search signal` | 4 variants, rolling year threshold with explicit enumeration, 17 few-shots with TRAP labels, reason leak only to strong_yes / likely_yes. 22 tests. |
| 7 | `feat(agents): tool definitions + executor with guardrails+quotas+audit` | OpenAI schemas with current_date baked in, executor pipeline with check-BEFORE / increment-AFTER quota pattern so backend outages don't burn quotas. 21 tests. |
| 8 | `feat(agents): agent loop with 4-layer auto-detection defense` | Public `handle_tooled_conversation` entry point, Sources auto-inject, `strong_yes + no_search → kycai_search_missed_total` alarm. 16 tests. |
| 9 | `feat(bot): Phase 5.3 delivery` (this commit) | `/ask` / `/search` commands, Grafana dashboard, 4 alert rules, 2 runbooks, E2E matrix. |

## Surprises during deploy

### DNS sinkhole (host-side)

The host runs systemd-resolved with some policy that sinkholes certain
public domains into the IANA TEST-NET-2 range (`198.18.0.0/15`). First
SearXNG boot looked healthy per `/healthz` but every upstream engine
probe timed out — `google.com` resolved to `198.18.0.72`.

**Fix**: explicit `dns: [1.1.1.1, 8.8.8.8]` on the `searxng` service in
compose. Documented in the runbook.

**Side effect**: the live Jina fetch integration test (`test_jina_fetch_live_github`)
needs `github.com` to resolve to a real IP. On sinkhole hosts `is_safe_url`
correctly refuses the private-range address. Test detects the condition
and marks itself skipped rather than failing.

### 2026.x SearXNG image architecture changed

Upstream issue #252 (first-run uwsgi.ini creation) referred to an older
image. The 2026.x image uses a single `searxng` binary; there's no
uwsgi.ini anywhere. We could hard-apply `cap_drop: ALL` + minimal
`cap_add` from first boot. The original compose comment that described
a two-phase rollout was removed.

### Ruff `ambiguous unicode` is picky

`−` (U+2212 minus sign) in docstrings and `×` (U+00D7 multiplication
sign) in comments both trip RUF002 / RUF003. Replaced with ASCII `-`
and `*` where they weren't semantically load-bearing.

### Python 3.14 `except` with tuple

`ruff --fix` happily rewrote `except (JSONDecodeError, TypeError):` to
`except JSONDecodeError, TypeError:` — PEP 758 paren-free form. Tests
passed. Future mental note: tuple-parens-around-exception is now
optional in 3.14+.

### Speculative decoding still disabled on NVFP4

`vllm#38106` notes `tool_choice="required"` + MTP breaks decode on Qwen
NVFP4. We disabled MTP after the 0/10060 acceptance measurement back in
Phase 2; it's still off. The agent loop emits a defensive INFO log when
`force_tool_use=True` so any future regression correlates to that path.

## Verification run (final)

```
Unit tests:
  router_heuristic          43/43
  security_guardrails       27/27
  security_quotas            9/9
  security_audit             6/6
  system_prompts            22/22
  tool_definitions           4/4
  tool_executor             17/17
  agent_loop                16/16
  search                    15/15
  sampling / lite_client / ... (pre-existing)
                          ─────────
                          159/159 Phase 5.3 + 5.1 unit suite

Integration (RUN_INTEGRATION=1):
  test_searxng_live_returns_results  PASS (23 results)
  test_jina_fetch_live_github        SKIP on sinkhole hosts
  test_auto_detection_matrix         20/20 PASS (100% — deterministic LLM stub)

Infrastructure:
  kyc-valkey   healthy (valkey:8-alpine)
  kyc-searxng  healthy (2026.4.17-e8299a4c3)
  parsers: both vLLM containers on qwen3_xml
```

## Rollback (per commit)

Each commit is independently revertable except where noted:

- `feat(infra):` — `docker compose stop valkey searxng; git revert <hash>; docker compose up -d`. Safe.
- `fix(vllm):` — git revert restores `qwen3_coder` / `hermes`; `docker compose up -d --force-recreate vllm-reasoning vllm-coder`. Safe, but coder tool-calls break again.
- `feat(tools):` — git revert; orphan search.py back. No bot callers yet prior to final C.1 commit, so this is isolated.
- Agent layers (security / heuristic / prompts / executor / loop) — all
  revertable in reverse order. Nothing downstream of the final handler
  commit (C.1) depends on them being active.
- Final handler commit (C.1) — `git revert` reverts to old `/ask` that
  used `handle_auto` (pre-agent-loop); users lose the new `/search`
  command. Low risk.
