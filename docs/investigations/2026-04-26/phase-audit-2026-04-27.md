# Phase E + F Cumulative Audit — 2026-04-27

## Executive Summary

- **9 phases shipped** since `launch-v1` (E.16 → F.2). Of those, **3 are deployed-and-firing** (E.18 quotas, E.19 kus-* bypass, E.23 logger), **2 are deployed-and-correct-but-rarely-exercised** (E.21 budget reservation, E.22 recency triggers), **2 are deployed-but-fully-dormant** (E.17 canary removal — masked by `CLOUD_ROUTING_ENABLED=false`; E.20 planner pre-pass — masked by `SUBAGENTS_ENABLED=false`), **2 are partially-firing** (F.1 cloud intent detector — accurate; F.2 rolling summary — code wired but only 1 redis key exists, all from a test tid 99999991).
- **The biggest gap**: live production env has **`CLOUD_ROUTING_ENABLED=false`** and **`SUBAGENTS_ENABLED=false`** in the proxy and bot containers respectively. This means the entire cloud-promotion infrastructure (E.10–E.23 routing fixes, scoring, budget gate, race reservation) AND the planner pre-pass (E.20) are in shipped-but-shut-off state. Real cloud calls in production come from explicit `/opus`/cloud-pinned paths that bypass the auto-router; the auto-router itself never promotes anyone to cloud.
- The Phase F.2 summary compactor has been **wired into agent_loop and works on the test tid** but only **1 production user** has triggered it (admin probe tid 99999991, not a real Telegram id). 53 quota:* keys exist in Redis (E.18 firing); 455+ "kus-* alias respected" log lines (E.19 firing).
- **Top open issues**: (1) cloud routing dormant by env flag; (2) planner subagent dormant by env flag AND 30-word minimum filter that excludes textbook DESIGN/ANALYZE queries (~13–17 words); (3) ~30 modified files + 84 untracked files in working tree, including the entire `src/kycai/{cloud,memory,microsandbox,research,sandbox,chats}/` subtrees and 8 new alembic migrations (0019–0026), uncommitted; (4) `Python 2 except` syntax bug in `src/kycai/rag/embedder.py:79` is real on host Python 3.13 but accidentally accepted by container's Python 3.14 — portability landmine; (5) voice/photo handlers decline politely (no Whisper/OCR wired despite research reports); (6) only **1 failed** research_session in DB across all time.

## Phase-by-phase status table

| Phase | Hash | Intent | Status | Empirical evidence |
|---|---|---|---|---|
| E.16 | `f766534` | Anti-hallucination prompt nudge for recency queries | DEPLOYED + FIRING (prompt block in container, build_system_prompt verified) but **superseded** by E.22 mechanical force | `_ANTI_HALLUCINATION_NUDGE` present in `system_prompts.py:566`. Investigation report `anti-hallucination-failure-investigation.md` shows it sits at 73.6% prompt depth and is overridden by `likely_no` top-of-prompt directive — soft prompt alone is insufficient on abliterated model. |
| E.17 | `0d22651` | Remove Stage 5 admin-canary gate so paid tiers reach cloud | DEPLOYED, but **DORMANT in prod** (`CLOUD_ROUTING_ENABLED=false`) | `cloud_call_log` shows enterprise tid `7497103506` made 25 cloud calls (or-gpt5, $0.91) on 2026-04-26 — confirms code path works when the flag is on (presumably temporarily flipped during the marathon). Current proxy env: `CLOUD_ROUTING_ENABLED=false`. So the gate the commit removed doesn't matter today — the *master* gate is shut. |
| E.18 | `1ca234c` | Per-tier daily caps + 5/turn cap | DEPLOYED + FIRING | 53 `quota:*` keys in Redis (27 search + 26 fetch), distributed across many Telegram ids. `TOOLS_QUOTA_MATRIX` resolved correctly via `_resolve_cloud_tier`. Admin tids absent from redis (correct — admin row is `-1`/unlimited, short-circuits the increment write). |
| E.19 | `c90cad4` | Paid-tier explicit kus-* alias bypass | DEPLOYED + FIRING (heavy) | **455 occurrences** of "Auto-route bypassed (explicit kus-* alias respected)" in proxy log, mostly `tier=admin` and `tier=api_100`. This is the dominant routing path for /ask, /code in production. Side effect: classifier + cloud promotion never runs for these calls. |
| E.20 | `3238c9c` | Deterministic planner pre-pass for DESIGN/ANALYZE | **DEPLOYED BUT FULLY DORMANT** | `subagent_runs` table is **empty** (0 rows ever). Two reasons: (a) `SUBAGENTS_ENABLED=false` in bot env → `enable_subagents=False` → pre-pass branch is gated off; (b) `_looks_like_orchestration` requires ≥30 words AND a trigger keyword. Empirical: textbook prompts ("Спроектируй distributed event-sourcing… [13 words]", "Compare event sourcing vs CRUD… [17 words]") all return False on the heuristic. Even if the env flag flipped, real user queries rarely hit 30 words. |
| E.21 | `0e9cf3a` | Proportional race-window reservation (5%, $0.005–0.05) | DEPLOYED, code correct | `auto_router_hook.py:1067` — `_race_reservation = min(0.05, max(0.005, daily_cap * 0.05))`. Verified by reading. Cannot empirically observe firing because (a) cloud routing master flag is off, (b) admin tids 44823716 and 931625009 still show `used_today_usd=$0.95 / $2.34` (the 931625009 one is from 2026-04-25 — pre-rollover stale read, reset_day already past). |
| E.22 | `c76df26` | Recency + regulatory triggers force web_search | DEPLOYED + VERIFIED | Direct test on container: FDA query → `strong_yes` / reason=`recency_after_year_ru`; "GDPR amendments new rules 2026" → `strong_yes` / `regulatory_update`; non-recency control ("Как работает quicksort?") → `likely_no`. |
| E.23 | `4363b3a` | Wire `kycai.*` logger to proxy stdout | DEPLOYED + FIRING | 457 `[INFO kycai.*]` log lines visible in proxy stdout including `router rules loaded`, `AutoRouterHook initialized`, the 455 bypass lines. **Without this commit none of the empirical signals for the other phases would be observable.** |
| F.1 | `5202a37` | Mechanical force tool_choice for cloud commands | DEPLOYED + VERIFIED ACCURATE | Direct test: `_storage_intent('покажи моё облако') == 'cloud'`; `_storage_intent('что в моём облаке') == 'cloud'` (Phase F.1 locative case fix); `_is_cloud_delete_intent('удали sleep_analysis.py из облака') == True`; "очисти облако" / "wipe cloud" → True. Correctly distinguishes vault vs cloud for "удали заметку foo" (False on cloud-delete). |
| F.2 | `1fc6b56` | Rolling-summary memory compactor (all tiers) | **DEPLOYED, BARELY FIRING** | `compact_history` is wired into `agent_loop.py:1675-1697`. **Only 1 `chat:summary:*` Redis key exists** — for tid `99999991`, which is a synthetic test tid (real Telegram ids are 7-10 digit, not 8 with leading 9999). 0 production users have crossed the 6,000-token trigger yet. Bot logs show no `agent_loop.compact_history_failed` lines so it's not crashing — just not triggering. |

## Deployed but dormant

1. **E.17 cloud-canary removal** — masked by `CLOUD_ROUTING_ENABLED=false` in proxy env. The gate the commit removed (admin-tid allow-list) is downstream of a master flag that is currently off. Real cloud calls happening (65 user calls) come via explicit `/opus`/cloud aliases that hit `MODEL_REGISTRY` directly, not the auto-router scorer.
2. **E.20 planner pre-pass** — double-dormant: (a) `SUBAGENTS_ENABLED=false` in bot env, so `_subagents_enabled_for(user_id)` returns False, the pre-pass branch is skipped; (b) the `_looks_like_orchestration` heuristic requires ≥30 words, which excludes nearly every real-world DESIGN/ANALYZE query. `subagent_runs` is empty.
3. **cloud_consultant subagent** — pinned to `or-deepseek-r1-0528` (reasonable) but registered behind the same `SUBAGENTS_ENABLED=false` flag, plus the model is only ever invoked if the abliterated reasoning model voluntarily emits `spawn_subagent('cloud_consultant', …)` under `tool_choice="auto"`. The subagent-dormancy investigation already proved the model never does this voluntarily. Investigation Option C ("switch local reasoning to non-abliterated model") was NOT shipped.
4. **F.2 rolling summary** — code wired and probe-verified working (10,758 tokens saved on test tid per commit message), but in real production traffic only 1 ephemeral test summary exists. Either no real user has accumulated 6,000+ tokens of conversation, or the 30-message hard truncation safety net (`agent_loop.py:1711, _MAX_HISTORY_MSGS=30`) is firing first and dropping history before the compactor sees it. The hard cap was added 2026-04-26 and is in front of the F.2 trigger at line 1646.

## Open / unaddressed issues

1. **Anti-hallucination FDA fabrication** — partially fixed. E.22 closes the upstream classifier blind spot (recency_after_year_*, regulatory_update patterns force `strong_yes` → `tool_choice="required"` on iter 1). E.16 nudge is at 73.6% prompt depth and is investigation-confirmed insufficient on its own. The combination should fix the FDA case **on a clean session** (verified by E.22 unit test against the exact failing query). For poisoned-history sessions the abliterated model may still continue prior fabrication patterns — this is unfixable without model swap (investigation Option C).
2. **Subagent dormancy** — Option D (planner pre-pass) shipped as E.20 but rendered double-dormant by env flag and 30-word floor. Option C (swap to non-abliterated tool-calling model) NOT shipped. Operator decision pending.
3. **Cloud routing budget gate** — operator's main admin tid 44823716 was last unblocked by E.21's proportional reservation only in theory; current `used_today_usd=$0.948` from 2026-04-26 04:08 UTC, day-rolled by now. With `CLOUD_ROUTING_ENABLED=false` it's moot — the user can't reach the gate.
4. **F.1 storage-intent gate accuracy** — direct testing shows the regex is accurate (vault vs cloud disambiguation works, English+Russian both pass, edge cases pass). Verified safe.
5. **F.2 production firing** — needs an operator-driven probe with 6,000+ tokens of real history, OR removal of the `_MAX_HISTORY_MSGS=30` hard cap that is shadowing the trigger at the same call site.
6. **Cloud routing dormancy** — `kus-reasoning` is pinned by all `/ask` traffic via `_ROLE_TO_MODEL["reasoning"]` (`agent_loop.py:257`). E.19 then bypasses the classifier entirely. So the cloud-aware scorer (E.10–E.13 infrastructure) is **never invoked** for normal traffic — it lives only in the bypass-path-not-taken. This was raised in the brief and is confirmed: the entire scoring framework is effectively dead code in current production.
7. **Python 2 syntax in `embedder.py:79`** — `except httpx.HTTPError, ValueError:` — host Python 3.13 raises SyntaxError at compile time; container Python 3.14 silently parses it as `except (HTTPError, ValueError)` (verified). Not currently breaking production but a portability landmine — a Python 3.13 worker would crash at module import.
8. **Voice + photo handlers** — `media_commands.py:300-310` declines all voice/photo with a polite message. No Whisper, no OCR, despite research reports `whisper-asr-research-2026-04-26.md` and `ocr-models-research-2026-04-26.md` having been authored.
9. **/research feature** — Phase 14, wired into bot router (`bot.py:134`), 0019 migration applied (alembic version `0027`). Only **1** research_session in DB ever — and it `failed: empty materials` (931625009, 2026-04-25). Effectively unused.
10. **30+ uncommitted files in working tree** — 30 modified, 84 untracked. Modifications cover most of `telegram/`, `agents/system_prompts.py`, `chat/history.py`, `vault/`, `llm/tenancy.py`, etc. — i.e. parallel WIP not yet folded into commits. Untracked includes 11 new alembic migrations 0018–0027 implementing Phase 12 (Nextcloud), 13 (microsandbox), 14 (research), 15 (memory), 16 (chats), 17 (projects), 18 (context_prompts), 25 (sharing). Migrations are applied (alembic_version=0027) but the migration source files are untracked.
11. **LiteLLM Prisma schema-out-of-sync** — proxy logs `prisma schema out of sync with db` ERROR with 80+ DROP statements suggested at every startup. LiteLLM's prisma sees kycai's tables (audit_events, chat_invites, …) and wants to drop them. Cosmetic noise but an actual `prisma migrate` from inside the proxy would catastrophically wipe production data. Should add a guard.

## Documentation drift

- `subagent-dormancy-investigation.md` mentions Option D as "recommended"; commit message of `3238c9c` (E.20) says "shipped as Option D". The 30-word filter in `_looks_like_orchestration` was added during implementation and is never mentioned in the investigation report — gap between recommendation and ship.
- Investigation `cloud-routing-deadend-investigation.md` claims operator's admin tid 44823716 is unblocked by E.21. Current state: tid 44823716 has `used_today_usd=$0.948`, day-rolled (reset_day=2026-04-26, today=2026-04-27 → effectively zero on next read). Cannot independently verify the unblock without `CLOUD_ROUTING_ENABLED=true`.
- `CHANGELOG.md` is uncommitted (256 LoC of additions in working tree). Phases E.16–F.2 may not be reflected in the canonical changelog.
- `docs/onboarding/13-phase-history.md` has 272 LoC of uncommitted additions.

## Production health snapshot

- All 24 `kyc-*` containers Up. Bot recreated 21 min ago, healthy. Litellm-proxy 11h uptime, healthy.
- Total user cloud spend last 7 days: 65 calls, ~$4.36 (admin 931625009 = $2.34, admin 44823716 = $1.09, enterprise 7497103506 = $0.92). All on or-gpt5/or-sonnet-4/or-deepseek-r1.
- `cloud_call_log` shows 2076 anonymous (NULL user_id) calls from `eval-cron` running 730 sonnet-4 + 691 deepseek + 690 deepseek-r1 (continuous benchmark sweeps). Eval is the dominant cost driver right now, not real users.
- Bot DB: 8 users (3 admin/admin, 3 free, 2 enterprise). 383 chat_messages. 1 failed research_session.
- Redis: 53 quota:* keys, 1 chat:summary:* key.
- Subagent_runs: 0 rows (pre-pass dormant).
- audit_events / usage_events: 0 rows ever — these instrumentation tables exist but nothing writes to them.
- Alembic version: `0027_drop_user_cloud_budget_caps`.
- Known noisy log: bot polling docker for sandbox containers every 30s with full debug-level urllib3 logs (~120 lines/min of debug noise).

## What I'd recommend doing next

1. **Decide the cloud-routing posture.** Either flip `CLOUD_ROUTING_ENABLED=true` and let E.10–E.23 actually exercise, or document explicitly that the auto-router cloud path is intentionally off and remove the dormant code from prod load. The current state — code shipped, flag off, no traceability — is the worst of both worlds.
2. **Decide the subagent posture.** Same as above for `SUBAGENTS_ENABLED`. If staying off, mark E.20 as ship-on-toggle in CHANGELOG. If turning on, also lower the `_ORCHESTRATION_MIN_WORDS = 30` floor to ~15 — empirically real DESIGN queries are 13–17 words.
3. **Commit the working tree.** 30 modified files + 84 untracked + 11 unfolded alembic migrations + CHANGELOG drift = the audit trail is poisoned. Either commit the "live disk state" (the pattern used in E.18 / F.1 disclosures) or revert and re-ship cleanly.
4. **Fix `embedder.py:79`** — `except (httpx.HTTPError, ValueError):`. One-line fix, eliminates a portability landmine.
5. **Move `_MAX_HISTORY_MSGS = 30` BELOW the F.2 compactor** in `agent_loop.py`, so the rolling-summary trigger can fire on long histories before the hard cap nukes them.
6. **Remove or lower the `_ORCHESTRATION_MIN_WORDS = 30` floor** in `_looks_like_orchestration` — direct probe shows real DESIGN/ANALYZE queries don't reach 30 words.
7. **Wire voice/photo handlers** — the research reports were authored, but the code declines. Either delete the research reports or implement Whisper/OCR.
8. **Audit eval-cron volume** — 2076 cloud calls in 7 days from eval-cron is ~$140/month if rates hold. Confirm this is intentional. Add a $-cap and a daily summary.
9. **Add a guard against LiteLLM Prisma migrate** — the proxy logs the suggested DROP statements at every startup; if anyone ever runs `prisma migrate deploy` from inside the proxy container they would lose production data. Add a startup check that aborts if non-LiteLLM tables are present without a config override.

## Sources

Files read:
- `/opt/kyc/src/kycai/agents/agent_loop.py` (lines 250–315, 1600–1730)
- `/opt/kyc/src/kycai/agents/router_heuristic.py` (lines 230–310)
- `/opt/kyc/src/kycai/routing/auto_router_hook.py` (lines 615–640, 860–910, 1040–1080)
- `/opt/kyc/src/kycai/config/plans.py` (lines 295–330)
- `/opt/kyc/src/kycai/rag/embedder.py` (lines 75–82)
- `/opt/kyc/src/kycai/telegram/media_commands.py` (lines 295–315)
- `/opt/kyc/docs/investigations/2026-04-26/anti-hallucination-failure-investigation.md`
- `/opt/kyc/docs/investigations/2026-04-26/subagent-dormancy-investigation.md`
- `/opt/kyc/docs/investigations/2026-04-26/cloud-routing-deadend-investigation.md`

Commits inspected: `0d22651` E.17, `1ca234c` E.18, `c90cad4` E.19, `3238c9c` E.20, `0e9cf3a` E.21, `c76df26` E.22, `4363b3a` E.23, `5202a37` F.1, `1fc6b56` F.2, `f766534` E.16.

DB queries (`docker compose exec postgres psql -U kycai -d kycai`):
- `SELECT u.telegram_id, u.role, u.plan, COUNT(*), SUM(c.cost_usd), MAX(c.created_at) FROM cloud_call_log c JOIN users u ON c.user_id=u.id WHERE c.created_at > NOW() - INTERVAL '7 days' GROUP BY ...` — 3 users, 65 calls
- `SELECT subagent_type, COUNT(*) FROM subagent_runs WHERE created_at > NOW() - INTERVAL '7 days' GROUP BY ...` — 0 rows
- `SELECT * FROM user_cloud_budget` — 3 rows, admin 44823716 at $0.948, enterprise 7497103506 at $0.915
- `SELECT version_num FROM alembic_version` — `0027_drop_user_cloud_budget_caps`
- `SELECT count(*), state FROM research_sessions GROUP BY state` — 1 failed
- `SELECT model_alias, api_surface, COUNT(*) FROM cloud_call_log GROUP BY ...` — 2076 anon eval calls, 65 user calls

Redis queries (`docker compose exec redis redis-cli`):
- `--scan --pattern "quota:*"` — 53 keys (27 search + 26 fetch)
- `--scan --pattern "chat:summary:*"` — 1 key (test tid 99999991)

Container probes:
- `docker compose exec telegram-bot python3 -c 'from kycai.agents.router_heuristic import assess_search_need; ...'` — E.22 patterns confirmed
- `docker compose exec telegram-bot python3 -c 'from kycai.agents.agent_loop import _CLOUD_LIST_INTENT_RE, _is_cloud_delete_intent; ...'` — F.1 detectors confirmed accurate
- `docker compose exec telegram-bot python3 -c 'from kycai.agents.agent_loop import _looks_like_orchestration; ...'` — E.20 returns False on real DESIGN queries due to 30-word floor
- `docker compose exec telegram-bot env | grep -E '(SUBAGENT|CLOUD_ROUTING|...)'` — `SUBAGENTS_ENABLED=false`, `CLOUD_ROUTING_ENABLED=false`
- `docker compose exec litellm-proxy env | grep -E '(CLOUD_ROUTING|...)'` — `CLOUD_ROUTING_ENABLED=false`

Log greps:
- `docker compose logs litellm-proxy 2>&1 | grep -c "Auto-route bypassed"` — 455
- `docker compose logs litellm-proxy 2>&1 | grep -c "INFO kycai"` — 457
- `docker compose logs telegram-bot 2>&1 | grep -iE '(planner|orchestration|spawn_subagent|summary\.)'` — 0 hits
