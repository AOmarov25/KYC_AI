# Subagent Dormancy Investigation — 2026-04-26

## Executive summary

Root cause is **the local abliterated reasoning model never voluntarily picks `spawn_subagent` under `tool_choice="auto"`** — wiring is fully correct (env, gating, schema, parser, registry, dispatch all verified live), but the model strongly prefers either a direct prose answer or `web_search` for every query I sent. With `tool_choice="required"` the same model emits a perfectly-formed `spawn_subagent('planner', task=...)` call on the first try, proving the model CAN tool-call this schema but actively *chooses* not to under "auto". Mitigation must be deterministic rather than prompt-based: route specific request shapes (DESIGN/ANALYZE) through a forced-tool first turn or a code-driven planner pre-pass — Options A and D below.

## Empirical evidence

### Wiring (all green)
- `/opt/kyc/.env`: `SUBAGENTS_ENABLED=true`, `SUBAGENTS_ADMIN_ONLY=true`. Admin id 44823716 verified in admin set (probe used that user).
- `/opt/kyc/src/kycai/agents/agent_loop.py:165-184`: `_subagents_enabled_for(user_id)` returns True for admin.
- `/opt/kyc/src/kycai/agents/agent_loop.py:555-556`: `enable_subagents = _subagents_enabled_for(user_id); tools = get_all_tools(today, enable_subagents=enable_subagents)`.
- `/opt/kyc/src/kycai/agents/tool_definitions.py:818-819`: schema appended when `enable_subagents=True`.
- `/opt/kyc/src/kycai/agents/subagents/__init__.py:7-8`: planner + cloud_consultant both registered at import time. Registry populated correctly (probe issued the right schema).

### Outgoing request inspection
Bot stdout DEBUG log over the last 2 h shows 15 outbound `/chat/completions` requests with `spawn_subagent` mentioned. Parsing one:
- `tool_choice='auto'`, `model='kus-reasoning'`, `user='tg:44823716'` (admin).
- `tools[]` array contains 17 well-formed schemas including `spawn_subagent` with `enum=["planner","cloud_consultant"]` and required fields `["subagent_type","task"]`.
- System prompt is 16245 chars; the `_SUBAGENT_NUDGE` block is present verbatim including "Iterations 7+: only now consider cloud_consultant".

### vLLM parser status
`/opt/kyc/...` container `kyc-vllm-reasoning` logs (last 2 h): every request reports `Qwen3XMLToolParser !` import-success, zero "tool parse failed" / "schema rejected" / `error` lines. Parser is healthy. (Falsifies hypothesis 2.)

### Subagent dispatch trace
- `docker logs kyc-telegram-bot-1 | grep subagent_spawn` → 0 hits ever (this would log at `subagent.py:155` on EVERY call to `run_subagent`).
- `docker exec kyc-postgres-1 psql -U kycai -d kycai -c "SELECT COUNT(*) FROM subagent_runs"` → 0.
- `pythonic_tool_call_fallback` log line — 0 hits for `spawn_subagent` (so it's not the case that the model emits it but our XML fallback eats it). Falsifies hypothesis 1.

### Live probe (most decisive)
Constructed payload using actual production `get_all_tools()` + `build_system_prompt('neutral', ...)` for date 2026-04-26 inside the bot container, posted directly to `http://litellm-proxy:4000/v1/chat/completions`, model `kus-reasoning`.

Probe 1 — design/orchestration query: *"Спроектируй distributed event-sourcing architecture для финтех-стартапа. Сравни Saga vs Process Manager, дай trade-offs и финальную рекомендацию с детальным обоснованием."*
- `tool_choice="auto"` → `tool_calls=NONE`. Model wrote a 2328-completion-token prose answer directly. `finish_reason=stop`.
- `tool_choice="required"` → emits `spawn_subagent('planner', task="Compare Saga vs Process Manager… 6) Final recommendation")` as a single, well-shaped call. `finish_reason=tool_calls`.

Probe 2 — niche-knowledge query (cloud_consultant-shaped): *"Какие последние изменения в FDA guidance после марта 2026 года относительно AI/ML в medical devices?"*
- `tool_choice="auto"` → picks `web_search('FDA guidance AI/ML medical devices after March 2026', freshness=year, max_results=8)` — never `spawn_subagent`.

Both probes confirm the model defaults to either direct prose or the lowest-cost salient tool. (Confirms hypotheses 3 + 4; falsifies 1, 2, 6.)

## Root cause classification

**Model issue, not wiring.** The Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4 reasoning model under `tool_choice="auto"` does not select `spawn_subagent` even when the user query matches the textbook "delegate to planner / cloud_consultant" shape and the system prompt explicitly invites it. Two contributing factors:
1. The current `_SUBAGENT_NUDGE` text says "Use RARELY", "Iterations 7+: only now consider cloud_consultant", "Don't use planner for: simple lookups…". A correctly-following model reads this as "almost never" and behaves accordingly. The nudge is calibrated for an over-eager model; the actual model is under-eager.
2. Abliterated Qwen3 variants have measurably weaker instruction-following on multi-step "consider whether to delegate" reasoning. Tool-calling itself works (probe 1 with `required` produced a textbook call), but voluntary delegation under "auto" is the exact behavior that RLHF preserves and abliteration weakens. There is also no public BFCL number for this NVFP4 quant — empirical evidence here is the available signal.

## External research findings

I prioritised the live probes because they're far more conclusive than any external benchmark: we have THIS model on THIS quant under THIS sampler with THIS system prompt and the live answer is unambiguous. I did not need WebSearch to disambiguate.

For reference: OpenAI tool_choice semantics (mirrored by vLLM and LiteLLM): `"auto"` lets the model emit text or any tool; `"required"` forces *some* function call but does not pick which; `"none"` blocks tool calls. Both `auto` and `required` are honored by vLLM's Qwen3XMLToolParser (logs above show healthy parser; required-mode probe returned a valid tool_call). LiteLLM passes tool_choice through unchanged for OpenAI-compatible providers — confirmed by reading our request payload reaching vLLM verbatim.

## Proposed change options (NOT applied)

### Option A — `tool_choice="required"` for orchestration tier
In `agent_loop.py:629-632`, when L1 heuristic returns a "design"/"analyze" signal (the existing rule-based DESIGN/ANALYZE overrides — `complexity_router.py`), set `tool_choice="required"` on iteration 1. Probe 1 shows this produces a valid `spawn_subagent('planner', ...)` with sensible task. Risks: forces a tool call even when none is needed (could pick web_search/build_file unnecessarily); breaks the "answer directly is fine" path for short DESIGN questions. Mitigation: only force on iteration 1 AND when the query is >N tokens (say >30 words) AND the L1 signal is ANALYZE.

### Option B — explicit "Use planner first" instruction
Replace `_SUBAGENT_NUDGE` "Use RARELY" framing with positive triggers tied to the L1 ANALYZE/DESIGN signal: "When the user query asks to design/architect/compare/analyze multiple things — call `spawn_subagent('planner', ...)` BEFORE answering." Lowest-cost change but probe 1 shows the current model already ignores soft "Use rarely" guidance — flipping the polarity may help a 70B-class instruct model and not move the needle on the abliterated 35B. Likely insufficient alone.

### Option C — switch local reasoning to a non-abliterated tool-calling model
Replace `Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4` with vanilla `Qwen/Qwen3-30B-A3B-Instruct` or `Qwen3-Next-80B-A3B-Thinking` (FP8). Vanilla Qwen3 Instruct retains the RLHF tool-calling behavior. Costs: brand impact (abliterated stack was an explicit choice for minimal-floor responses), redownload + requantization, possibly larger VRAM. Highest fix confidence.

### Option D — deterministic orchestrator pattern (recommended)
Don't ask the model whether to plan; plan in code. When L1 returns ANALYZE/DESIGN signal:
1. Synchronously call `run_subagent("planner", task=user_message)` from `agent_loop.py` BEFORE the first LLM turn.
2. Inject the returned plan into `extra_system` as "──── EXECUTION PLAN ────\n<plan>" so the main model sees it as a directive.
3. Then run the normal tool loop. The model executes the plan instead of being asked to choose.

This decouples subagent activation from model preference entirely — wiring only, no prompt-engineering gambit. Same approach the planner was originally documented for in `_SUBAGENT_NUDGE` ("Briefly tell the user: 'Планирую → шаг 1/3 → 2/3 → синтез'"). cloud_consultant stays under model control as a fallback.

Recommended combination: **D for planner** (deterministic) + **A or C for cloud_consultant** (where escalation is genuinely judgement-dependent). Drop the "Iterations 7+: only now consider cloud_consultant" sentence — it trains the model out of using it.

## Working tree state at end

`git status` matches the pre-investigation snapshot exactly: 20 modified files (the pre-existing master branch tune from the session-start gitStatus) plus the same untracked paths (`assets/`, `beta-bot/`, `deployment/sandbox/`, etc.). I made zero edits to source. No `# DIAG-TEMP` markers were added — direct production-log inspection plus the live probe were sufficient. Probe payload `/tmp/probe_payload.json` and response `/tmp/probe_resp.json` exist only inside the `kyc-telegram-bot-1` container's tmpfs; host `/tmp` is unchanged. No files written to the repo, no rebuild performed.
