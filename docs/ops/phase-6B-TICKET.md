# Phase 6B — Conversation Memory (TICKET — not started)

**Status**: Open, not started. Picks up after 6A CLOSED.
**Scope**: 6 commits, Redis-backed per-chat memory with 2h TTL, 10-msg
window, 2000-token budget guard. Skip memory injection on `/code` and
on strong_yes search queries.

## Gate 2 acceptance

- +27 unit tests green
- 3-turn integration test passes
- **Memory regression check**: re-run Phase 6A golden dataset with
  memory injection active; accuracy must not drop >3pp vs 6A baseline.
  (6A baseline: 70% overall; Gate 2 minimum = 67%.)
- Manual Telegram smoke: 3-turn conversation, `/reset` clears, next
  turn independent
- Redis `kycai:memory:*` keys reasonable size in Grafana

## Commit plan (per Phase 6 brief)

1. `feat(memory): Redis-backed ConversationMemory class`
2. `feat(memory): context injection in agent_loop`
3. `feat(handlers): /reset and /forget commands`
4. `fix(handlers): pass chat_id from Telegram update`
5. `feat(tests): memory regression suite`
6. `docs(dev): memory architecture`

## Known design bets (from Phase 6 brief, not design-reviewed)

- Scope = per-chat (not per-user). Group chats share memory.
- 2h sliding TTL, no long-term storage.
- Skip injection when `is_code_command` OR `signal == "strong_yes"`.
- Metric names: `kycai_memory_hits_total`,
  `kycai_memory_tokens_injected`, `kycai_memory_evictions_total`.
