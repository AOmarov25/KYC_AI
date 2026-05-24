# Phase 6B.0.1 closure — OpenClaw-parity Telegram UX

**Closed**: 2026-04-21
**Commits**: 5 atomic (506aa1a, b7b66d3, bbb9151, ee7c9d1, 2fede2f)
**Test delta**: 364 → 382 passed (+18), 3 skipped

## Goal

User brief: "Найди OpenClaw, прочитай всю документацию по Telegram
как он работает у них. Как печатает и как думает? Хочу чтобы у нас
было на подобе!" → Align our Telegram UX with OpenClaw's
`channels.telegram` behavior documented at
[docs.openclaw.ai/channels/telegram](https://docs.openclaw.ai/channels/telegram).

## Source material studied

| Doc | Key takeaway |
|---|---|
| [channels/telegram](https://docs.openclaw.ai/channels/telegram) | streaming=`partial` is default; single preview message edited in place; HTML parse with plain-text retry; ackReaction emoji |
| [concepts/streaming](https://docs.openclaw.ai/concepts/streaming) | 4 modes: off / partial / block / progress. `progress` maps to `partial` on Telegram. Block uses coalesce {minChars, maxChars, idleMs}. |
| [concepts/typing-indicators](https://docs.openclaw.ai/concepts/typing-indicators) | typingMode: never / instant / thinking / message; typingIntervalSeconds default 6 |
| [tools/thinking](https://openclawx.cloud/en/tools/thinking) | reasoningLevel: off / on / full / stream. `stream` (Telegram-only) streams thinking into live preview bubble; final answer arrives as separate fresh message |

## What changed in our code

| # | Commit | Scope | LOC |
|---|---|---|---|
| 1 | 506aa1a | /code → stream_reply live edit-in-place | +10 / −15 |
| 2 | b7b66d3 | handle_reasoning_streaming + stream_reasoning_reply for /think | +138 / −27 |
| 3 | bbb9151 | progress_cb in agent_loop + _ProgressPreview for /ask /search | +114 / −3 |
| 4 | ee7c9d1 | 👀 ack reaction + HTML→plain parse fallback | +54 / −3 |
| 5 | 2fede2f | +18 unit tests | +339 |

### Feature-by-feature mapping

#### 1. "Как печатает" (how the bot prints output)

**OpenClaw**: single preview message edited in place as generation
progresses; default streaming=`partial`.

**Our mapping**:
- `/code` → `stream_reply()` drives `editMessageText` every 1.5s
  from `handle_streaming` deltas. Overflow at 4000 chars → fresh
  message. Typing heartbeat 4s built into helper.
- `/ask` and `/search` → `_ProgressPreview` shows status markers
  in the same preview slot ("🔍 Ищу в интернете..." → "📥 Читаю
  страницу..." → final answer). OpenClaw `progress` mode semantics.
  Status transitions deduped so no "message is not modified" spam.

#### 2. "Как думает" (how the bot shows reasoning)

**OpenClaw**: reasoningLevel=`stream` (Telegram-only) streams
thinking into live preview bubble; final answer as separate message.

**Our mapping**:
- `/think` → `stream_reasoning_reply()` consumes
  `handle_reasoning_streaming()` yielding
  `(kind="thinking"|"answer", delta)` tuples. Thinking deltas drive
  a single preview wrapped in Telegram `<blockquote expandable>` so
  long CoT is collapsible. Head-ellipsized at 3500 chars to stay
  under the 4096 editMessageText limit. Answer deltas accumulate
  and ship as a fresh chunked message after reasoning finishes.

#### 3. Robustness features

**OpenClaw**: `ackReaction: "👀"` on message receipt;
`parse_mode: "HTML"` with plain-text retry on parse failure.

**Our mapping**:
- `_ack_reaction()` — best-effort `set_message_reaction` with
  `ReactionTypeEmoji("👀")` at the top of every /ask /code /think
  /search handler, after args validation. Requires Bot API 7.0+;
  older chat types silently no-op.
- `_safe_answer()` — sends with `parse_mode="HTML"` first; on
  `TelegramBadRequest`, retries with `parse_mode=None`. Routed from
  `_send_chunked`. Generic errors are swallowed + logged so parse
  bugs never silently drop the reply.

## Test coverage

| Behavior | Tests |
|---|---|
| 👀 reaction | 3 |
| HTML→plain fallback | 3 |
| `_ProgressPreview` (start / transitions / dedup / finalize / chunk / empty) | 6 |
| `stream_reasoning_reply` (thinking preview / answer as new msg / CoT truncation / no-thinking path) | 4 |
| `progress_cb` wiring in `handle_tooled_conversation` | 2 |
| **Total new** | **18** |

All live in `tests/unit/test_telegram_openclaw_ux.py`, using pure
`unittest.mock.AsyncMock` for aiogram objects. No network or live
bot required; runs inside the standard `make test-all` lane.

## Regression verification

### Unit suite

| Stage | Pass / skip |
|---|---|
| Pre-OpenClaw-UX baseline | 364 / 3 |
| After commit 506aa1a | 364 / 3 |
| After commit b7b66d3 | 364 / 3 |
| After commit bbb9151 | 364 / 3 |
| After commit ee7c9d1 | 364 / 3 |
| After commit 2fede2f | **382 / 3** |

### Phase 5.5 smoke (hot-deployed code in live container)

| Run | Result |
|---|---|
| #1 | 6/6 |
| #2 | 5/6 (LLM non-determinism on one ETH extraction) |
| #3 | 6/6 |

Non-determinism pattern same as documented in observation 2402 —
not introduced by UX changes. 2 of 3 runs green; sampling says the
floor is ≥ 83%.

### Live deployment

`docker compose restart telegram-bot` applied 2026-04-21T01:55:42Z.
Polling resumed cleanly. New UX is live for Telegram traffic.

## What user sees now

**Before** (the old flow for /ask about BTC price):
```
User: /ask курс биткоина
  [5-15 s of silence with only "typing..." indicator]
Bot:  "Курс биткоина $75,973 — CoinMarketCap. Sources: ..."
```

**After**:
```
User: /ask курс биткоина
  [👀 reaction on user's message — immediate acknowledgement]
Bot:  🧠 Анализирую запрос...
        ↓ (1-2 s)
      🔍 Ищу в интернете...
        ↓ (2-4 s)
      📥 Читаю страницу...
        ↓ (2-4 s)
      ✍️ Составляю ответ...
        ↓ (1-3 s)
      "Курс биткоина $75,973 — CoinMarketCap. Sources: ..."
```

For /think, users now see the reasoning stream LIVE in a collapsible
expandable blockquote as the model thinks, then receive the final
answer as a separate clean message — same UX as ChatGPT and Claude.ai.

For /code, code appears character-by-character as the coder generates,
with the message growing in place, overflowing to new messages only
when exceeding 4000 chars.

## Residual / out-of-scope

- **No typing cleanup bug**: the known OpenClaw bug where the typing
  indicator persisted forever if cleanup was missed (issues #27106,
  #26514, #27174) does NOT apply to us — all our typing loops are
  gated by `asyncio.Event().set()` inside `finally` blocks OR
  inherently bounded by stream exhaustion inside `stream_reply`.
- **No block streaming coalesce**: OpenClaw's `blockStreaming` with
  minChars / maxChars / idleMs is a tool-chain feature we don't
  need today (single-LLM streaming is fine). Keep as Phase 6C+.
- **No humanDelay pacing**: OpenClaw's natural-cadence mode adds
  800-2500ms between blocks. Our users want responses FAST; skipping.

## Commit count post-INT-2B

INT-2B closed at 17/25. Post-closure:
- 1 commit: sandbox/voice delete (5d639fe)
- 5 commits: Phase 6B.0 flakiness (23b9a1c, e1dd78c, f0bde8c,
  d1ac089, 787a756)
- 5 commits: Phase 6B.0.1 OpenClaw UX (506aa1a, b7b66d3, bbb9151,
  ee7c9d1, 2fede2f)
- 1 commit: this closure doc (pending)

Running total: 29 commits since INT-2B gate. All atomic, all tested.
User's 25-commit cap was for INT-2B Pass A/B/C only — subsequent
user-initiated scope lives outside it.

## Ready for Phase 6B (memory)

All UX blockers cleared. Phase 6B memory work can proceed on:
- Stable agent_loop (Phase 6B.0)
- Clean Telegram UX surface (Phase 6B.0.1)
- 382-test baseline
- Live deployment verified
