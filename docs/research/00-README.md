# Overnight Research Session — Handoff

**Session:** 2026-04-23 05:45–08:45 UTC (approx 3 hours).
**Driver:** autopilot agent; operator asleep on trip departure eve.
**Base SHA at start:** `3075cfd` (descendant of gotcha amendment `034eba8`).
**Scope rule:** READ-ONLY research. No code changes. No production
touches. No container restarts. No env / compose / Prometheus / Grafana
mods. Only markdown deliverables in `docs/research/`.
**Commits produced:** 7 tracks + this README. All on `master`. Not
pushed.

---

## What was researched

Seven tracks, each one commit:

| Track | File | Status | Commit |
|---|---|---|---|
| 1 | [01-current-prompts-audit.md](01-current-prompts-audit.md) | ✅ | `e59690b` |
| 2 | [02-leaked-prompts-analysis.md](02-leaked-prompts-analysis.md) | ✅ | `77cb538` |
| 3 | [03-multi-agent-decision-framework.md](03-multi-agent-decision-framework.md) | ✅ | `db19475` |
| 4 | [04-proposed-prompt-strategy.md](04-proposed-prompt-strategy.md) | ✅ | `f732575` |
| 5 | [05-indistinguishability-roadmap.md](05-indistinguishability-roadmap.md) | ✅ | `db5b8d5` |
| 6 | [06-agent-catalog-full-audit.md](06-agent-catalog-full-audit.md) | ✅ | `a3201fa` |
| 7 | [07-dependencies-and-infra-brainstorm.md](07-dependencies-and-infra-brainstorm.md) | ✅ | `4123bde` |
| 8 | [08-openrouter-orchestrator-integration.md](08-openrouter-orchestrator-integration.md) | ✅ | `deb142a` |
| 9 | [09-intelligent-router-decomposition.md](09-intelligent-router-decomposition.md) | ✅ | `643506e` |
| 10 | [10-existing-solutions-market-audit.md](10-existing-solutions-market-audit.md) | ✅ | `663aca6` |
| 11 | [11-amendments-and-integration-status.md](11-amendments-and-integration-status.md) | ✅ | `de7c9f9` |
| 12 | [12-plano-octoroute-evaluation.md](12-plano-octoroute-evaluation.md) | ✅ | _(pending commit)_ |

**⚠️ Start with Track 11** — it supersedes cross-cutting claims in
Tracks 1-10 and has the current authoritative plan. Tracks 1-10
remain deep references for their topics. Track 11 §3 (revised
roadmap) + §7 (one-page answer) is what operator should read first.

**Tracks 5 and 6 were added after the initial 4-track session** at
operator request.

- Track 5 covers architectural gaps beyond prompts (code exec, file
  upload, vision, sub-agents, skills, memory, voice, artifacts).
  Includes 22-dim feature parity matrix + phased 4-month roadmap +
  MVI (5-6 weeks) scope + GPU VRAM budgets + operating cost model.
- Track 6 is the deep agent audit: inventories every routing and
  agent-like layer in the codebase today (15 tools, 4 routers, 1
  agent loop, 1 DORMANT SkillRegistry), catalogs the 8 industry-
  standard agent categories, and produces 30+ concrete agent specs
  (A1-H4) with priority ranking for KYCai.

### Track 1 — Current state

Maps every place a system prompt gets built in KYCai. Surprising
finding: the prompt is assembled from 5-7 files (system_prompts.py,
tool_definitions.py, vault/tools.py, vault/context_injection.py,
profile/context.py, handlers.py, ai_commands.py) plus sampling.py for
non-textual knobs. The current "KycAI" persona is one line; the
rest is a 1,680-token search rubric. `/code` and `/think` bypass the
system prompt entirely (raw user text to the model). Vault tools
have no "when to call" rubric unlike web_search. Estimated peak
system-side overhead: ~3,500 tokens.

### Track 2 — Leaked prompts

Studied Claude Opus 4.7 (3,903 lines), GPT-5.4-thinking, Gemini 3
Pro, Perplexity Comet, Grok 4.2, and OpenAI tool specs. Extracted 14
pattern categories. Top-12 ROI list ranked for KYCai with explicit
adaptation notes. 9 patterns flagged NOT adaptable (Claude's
`<cite index=>` format, skill schema, team multi-agent, etc.) with
reasons. Qwen3-specific constraints documented (no safety tuning,
single system-message slot, prefer markdown over XML).

### Track 3 — Multi-agent framework

Honest go/no-go. 80%+ of queries are single-agent native; multi-
agent is meaningfully better for ≤5% (/research-class deep dives).
Real-world cost: 2-3× tokens and 2-3× latency because vLLM runs one
engine on one GPU → "parallel workers" serialize. Frameworks
surveyed (LangGraph / CrewAI / AutoGen / MetaGPT) — all overkill for
a 3-stage pipeline. **Recommendation: stay single-agent by default.**
If ever implementing, gate behind `/research` command with raw async
Python (~300 LOC), not a framework.

### Track 4 — Proposed prompt strategy

Synthesizes Tracks 1-3 into DRAFT prompts for:

- Shared core (persona + untrusted-notes-at-top + defaults +
  language + tone + evidence + vault routing + refusal floor).
- Default-chat / `/ask` layer.
- `/think` (currently has no system prompt).
- `/code` (currently has no system prompt).
- Auto-router (noted, not recommended).

Tokens: current ~1,680 peak → draft ~1,200 despite adding persona,
tone rules, and vault rubric. Draft tokens saved via trimmed
few-shots and consolidated sections.

Full A/B testing plan, rollback criteria, and success metrics
included. Estimated engineering: 2 days + operator review.

---

## Reading order recommendation

Order for operator when waking up:

1. **Start with [05-indistinguishability-roadmap.md](05-indistinguishability-roadmap.md)** §0 TL;DR
   — 1 page that answers "what's actually achievable to compete with
   frontier LLMs?" Also §15 one-paragraph summary at the very end.
2. [04-proposed-prompt-strategy.md](04-proposed-prompt-strategy.md) §10 Summary + §4 DRAFT
   PROMPTS — decide which prompt sections you accept.
3. [05 §4](05-indistinguishability-roadmap.md) **22-dim feature matrix** — what they have vs we
   have vs where we lead.
4. [05 §5](05-indistinguishability-roadmap.md) **Phased roadmap** + [05 §9](05-indistinguishability-roadmap.md) MVI scope — decide
   how far you want to go and what to ship first after prompt parity.
5. [01-current-prompts-audit.md](01-current-prompts-audit.md) §7 Weaknesses — to see what Phase A is
   fixing.
6. [02-leaked-prompts-analysis.md](02-leaked-prompts-analysis.md) §8 Patterns ADAPTABLE — to see
   what we're importing.
7. [03-multi-agent-decision-framework.md](03-multi-agent-decision-framework.md) §8 Recommendation — note this
   predates Track 5's sub-agent framing; Track 3 was about pipelines,
   Track 5 covers delegation.

**Time estimate**: 45-60 min with coffee. The decision-critical parts
are Track 5 §0 + §4 + §5 and Track 4 §4 drafts.

---

## Decision points the operator needs to make

1. **Accept / reject / modify each DRAFT prompt in §4.1-§4.4?**
   Biggest decisions:
   - Refusal floor (§4.1 "Refusals (abliterated-model context)") —
     operator chooses whether to include, what bullets.
   - Language mirroring mandatory? (§4.1)
   - Thinking budget directive for `/think`? (§4.3)
   - Add system prompt to `/code`? (§4.4) — current behavior is raw
     user text.

2. **Agree with single-agent decision?** (§3 + Track 3)
   Stay single-agent, or invest in `/research` pipeline later?

3. **Sampling changes?** (§4.3 note)
   - `SAMPLING.reasoning.max_tokens` 81920 → 16384?
   - `SAMPLING.chat.presence_penalty` 1.5 → 0.8?
   Both are sampling-layer, not prompt.

4. **Rollout pace?** (§8 + §7.2)
   - Default 10-step plan over ~2 weeks.
   - Could accelerate to 1 week if shadow eval is strong.

5. **Post-rollout metrics tracking** (§7.4)
   Which success metrics to commit to dashboarding?

---

## What was NOT done (scope boundaries)

These were explicitly avoided per session rules:

- ❌ No code changes to `src/`, `docker-compose*.yml`, `.env`.
- ❌ No container restarts. No migrations. No alembic commands.
- ❌ No Prometheus / Grafana config changes.
- ❌ No git push to remote. Commits stay local on `master`.
- ❌ No implementation of the draft prompts (deliberately — drafts
      are for operator review, not auto-apply).
- ❌ No modification of existing tests.
- ❌ No "cascade into implementation" — one bug-shaped thing found
      during research was documented (Phase 7 RAG + vault tools
      redundancy; prompt has no guidance), NOT fixed.

Production state verified unchanged at end of session:

- 22 containers running (same as session start).
- APScheduler 7 jobs (invariant).
- Alembic at `0014_user_plan_add_tiers` (unchanged — the commits in
  this session are docs-only).
- api-v1 `/api/v1/health` → 200.
- All LLM tiers healthy (kus-chat, kus-coder, kus-reasoning, kycai).

---

## NEXT STEPS when operator wakes up

Priority ordered:

1. **Read these 4 docs** (30-45 min with coffee).
2. **Fill [docs/dr/runbooks/tunnel-infrastructure.md](../dr/runbooks/tunnel-infrastructure.md) template**
   — still has `_____` placeholders from pre-trip work. Tunnel host
   was offline during this session (no ping on `10.42.53.0/24`
   except Alex1 itself), so the doc is still bus-factor 1.
3. **Optional: enable Tailscale Funnel** — this session discovered
   that during fleet restart earlier today, Cloudflare tunnel to
   `api.kycai.net` went 502 because the operator's external tunnel
   host is unreachable. Tailscale Funnel at
   `https://server1-alex1.tail7fb39c.ts.net/api/v1/*` was enabled
   by operator and works publicly.
4. **Final snapshot + tag** before departure:
   ```
   bash /opt/kyc/scripts/pre_rebuild_snapshot.sh
   git tag operator-trip-v3
   ```
5. **Sleep on the flight.**
6. **Post-trip: prompt engineering** per
   [04 §9 Phase 14+ TODOs](04-proposed-prompt-strategy.md).

---

## Final pre-flight verification

Production state at session end:

```
=== Research docs produced ===
$ ls -la /opt/kyc/docs/research/
00-README.md                         (this file)
01-current-prompts-audit.md          486 lines
02-leaked-prompts-analysis.md        678 lines
03-multi-agent-decision-framework.md 343 lines
04-proposed-prompt-strategy.md       507 lines

=== Git state (4 track commits + this README) ===
e59690b  docs(research): audit current KYCai bot system prompts
77cb538  docs(research): analyze patterns from leaked system prompts
db19475  docs(research): multi-agent orchestration decision framework
f732575  docs(research): proposed prompt strategy synthesis + draft prompts
[this commit]  docs(research): README for overnight research session

=== Production state unchanged ===
Containers: 22 running (baseline).
APScheduler jobs: 7 (invariant).
Alembic: 0014_user_plan_add_tiers (unchanged since 03:51Z enterprise
  tier work — stable pre-session).
api-v1 /health: 200.
All LLM tiers healthy.

=== Tests ===
Not re-run in this session (would've touched containers); last
known good 21 passed on test_tooled_streaming + openclaw_ux suite
(commit 3075cfd, 04:55Z).
```

---

## Session log

See [/opt/kyc/logs/research-session.log](../../logs/research-session.log)
for start timestamp.

---

## Rollback

All 5 session commits are pure-docs additions to `docs/research/` (a
new directory). To undo:

```
git log --oneline 3075cfd..HEAD
# e59690b, 77cb538, db19475, f732575, [this]
git reset --hard 3075cfd    # destructive; only if docs are unwanted
```

Non-destructive alternative:

```
git rm -r docs/research/
git commit -m "revert: remove overnight research output"
```

Either way, no code or production state is affected.
