# Coverage report — 2026-04-20

**Overall**: 35% (5,159 statements, 3,180 missed).

Overall is deceptively low because ~1,800 statements are in modules with
**zero bot-path test coverage**: `zeroclaw/` (Docker orchestration),
`workspace/`, `rag/`, `referrals/`, `subscription/`, `streaming/`,
`voice.py`, `sandbox.py`. These are pre-Phase-5.3 features.

## Well-covered modules (≥ 80%)

| Module | Coverage | Notes |
|---|---|---|
| agents/agent_loop.py | 91% | L3 loop + L4 safety nets |
| agents/router_heuristic.py | 100% | pure regex |
| agents/system_prompts.py | 98% | |
| agents/tool_definitions.py | 100% | |
| agents/tool_executor.py | 93% | |
| tools/search.py | 82% | 4-provider + Trafilatura fallback |
| tools/weather.py | 96% | wttr.in + Open-Meteo |
| eval/dataset.py | 100% | |
| eval/scorer.py | 100% | |
| eval/adapters.py | ~85% | |
| security/guardrails.py | 100% | |
| security/quotas.py | 100% | |
| security/audit.py | 100% | |

## Medium coverage (40-80%)

| Module | Coverage |
|---|---|
| llm/lite_client.py | ~60% |
| telegram/handlers.py | ~50% |
| telegram/ai_commands.py | ~55% |
| telegram/bot.py | ~45% |
| observability/metrics.py | ~60% |

## Low coverage (<30%)

**Flagged RED** — modules with production weight but little safety net:

| Module | Coverage | Risk |
|---|---|---|
| telegram/streaming.py | 0% | streaming replies — blocks `/code` |
| telegram/subscription.py | 24% | billing path |
| telegram/referral_commands.py | 22% | referral flow |
| telegram/zeroclaw_commands.py | 33% | docker sandbox commands |
| zeroclaw/*.py | 0% (~300 LOC) | Docker orchestration, dormant |
| workspace/manager.py | 0% (~50 LOC) | dormant |
| tools/sandbox.py | 0% | Docker sandbox — not wired |
| tools/voice.py | 0% | voice — stubs |
| rag/*.py | low | RAG used but not deeply tested |

## Recommendations

- **Not in INT-1 scope** to fix coverage — too much scope. Flag in
  refactor proposals as a deliberate Phase 7+ hardening sweep.
- Coverage for 6A-touched modules (`eval/*`, `agents/*`, `tools/*`) is
  all ≥82% — new code has reasonable safety.
- Zero-coverage modules are mostly **dormant features** (voice,
  sandbox, zeroclaw) — low priority unless they're reactivated.

Report: `audit/coverage.json`.
