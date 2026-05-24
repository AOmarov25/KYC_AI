# Conversation Summarization — Best Practices 2026

## TL;DR Recommended Pattern

- **Sliding-window-with-rolling-summary** is the consensus production pattern in 2026 (LangGraph `SummarizationNode`, LlamaIndex `ChatSummaryMemoryBuffer`, OpenAI Realtime cookbook, Anthropic server-side `compact_20260112`, AWS chat-history reference architecture). All converge on the same shape: keep last N turns verbatim, replace everything older with a single rolling summary, refresh the summary by feeding `previous_summary + dropped_messages` back to an LLM.
- **Trigger on a token budget, not a turn count.** Industry default is to compact at ~70-80% of the model's effective context window; for small-context deployments LangGraph's `max_tokens_before_summary` and LlamaIndex's `0.75 × context_window` heuristic are the canonical numbers.
- **Preserve recent 2-6 turns verbatim**, target a ~10:1 compression ratio on the rest, and persist `(rolling_summary, last_N_messages)` as the durable conversation state. Use Redis for hot state and Postgres for the audit log / long-term durable copy.

## Trigger threshold

The dominant 2026 practice is a token-based trigger, sized to the deployment's smallest model:

- **Anthropic `compact_20260112`** — default trigger `input_tokens = 150,000`, minimum 50,000. Server-side. Single configurable knob.
- **Claude Code** — auto-compact at ~83-95% of the 200K window; community guidance says run `/compact` manually at ~60% to avoid quality drop ("context rot"). `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` lets you set 1-100%.
- **LlamaIndex `ChatSummaryMemoryBuffer`** — `token_limit` defaults to `0.75 × LLM context_window` (or 2,000 if no LLM bound). Triggers when accumulated tokens would exceed the limit.
- **LangGraph `SummarizationNode` / LangMem `summarize_messages`** — explicit `max_tokens_before_summary`; demo uses 256, production deployments scale this to the model.
- **OpenAI Realtime cookbook** — `SUMMARY_TRIGGER = 2_000` in the demo, "production deployments typically use thresholds between 20,000-32,000 tokens".
- **AWS reference architecture** — message-count trigger, summarizes every 20 messages.

Practical rule: **trigger at 60-70% of the smallest backend model's max context**, not 95%. Quality of long-context recall degrades long before the hard limit ("context rot" / "lost-in-the-middle"). Leave headroom for the model's own response and for the summarization call itself (Anthropic notes the compaction iteration's own token cost).

## Recent-window size

Strong consensus on a small verbatim tail:

- OpenAI Realtime cookbook: `KEEP_LAST_TURNS = 2`.
- LangGraph `SummarizationNode` documented pattern: keep last 2 exchanges.
- LlamaIndex `ChatSummaryMemoryBuffer`: keeps as many recent messages as fit in the token budget after the summary is reserved (variable, typically 4-10).
- mem0 / production guidance: "summarize everything older than 20 messages while keeping the last 10 messages verbatim".
- Claude Code: compressed summary + the **5 most recently accessed files** + hot tail of recent tool results.

For chat-style workloads (no tool calls), **2-6 user/assistant pairs verbatim** is the sweet spot. For tool-using agents, the verbatim window should be bigger because tool outputs carry state that's hard to summarize losslessly.

## Summary token budget

- LangMem demo: `max_summary_tokens = 128` against `max_tokens_before_summary = 256` — a 50% allocation, but at toy scale.
- LlamaIndex: implicit, the summary occupies whatever part of the 75%-of-context budget is not spent on recent verbatim messages.
- OpenAI Agents SDK Sessions: `max_tokens` for summary defaults to ~400.
- Production rule of thumb (mem0, Pieces, VerticalServe): aim for **~10:1 compression**.

For our stack (32K-context backends): a **800-1,500 token rolling summary** plus 2,000-4,000 tokens of verbatim recent messages is a reasonable working set, leaving ~25K for the system prompt, RAG context, and the model's response.

## Summarization prompt template

There is no single "industry standard" template, but the convergent design across Anthropic, OpenAI, LangChain, and Claude Code is a **structured checklist** that explicitly enumerates what to preserve.

**Anthropic's default `compact_20260112` prompt** (verbatim from the platform docs):

> "You have written a partial transcript for the initial task above. Please write a summary of the transcript. The purpose of this summary is to provide continuity so you can continue to make progress towards solving the task in a future context, where the raw history above may not be accessible and will be replaced with this summary. Write down anything that would be helpful, including the state, next steps, learnings etc. You must wrap your summary in a `<summary></summary>` block."

**Claude Code's compaction prompt** is a structured checklist requiring:

- User intent (what was requested, what changed)
- Key technical decisions and concepts
- Files touched and their importance
- Errors encountered and resolutions
- Pending tasks and current state
- Next step matching recent user intent

with the closing line: *"This session is being continued from a previous conversation that ran out of context… Please continue the conversation from where we left it off without asking the user any further questions."*

**LangChain's incremental update prompt** (still used by `ConversationSummaryBufferMemory`):

> "Given the existing conversation summary and the new messages, generate a new summary of the conversation. Ensuring to maintain as much relevant information as possible.\n\nExisting conversation summary:\n{existing_summary}\n\nNew messages:\n{old_messages}"

**LlamaIndex's minimal prompt:**

> "The following is a conversation between the user and assistant. Write a concise summary about the contents of this conversation."

**OpenAI Realtime cookbook prompt:**

> "Summarise in [language] the following conversation in one concise paragraph so it can be used as context for future dialogue."

**Recommended template for our chatbot** (synthesis of the above, optimized for "preserve goals / decisions / persistent state / outstanding tasks", language-agnostic for RU+EN):

```
You are condensing a chat between a user and an assistant so the
assistant can continue the conversation later without seeing the raw
transcript. You will be given the previous running summary (may be
empty) and the messages that are about to be dropped.

Produce an updated summary in the SAME language(s) as the user, with
these labelled sections. Skip a section if it has no content. Omit
small talk, greetings, and clarifications that have already been
resolved.

GOALS — what the user is trying to achieve, in their own words.
PREFERENCES — stated likes/dislikes, style, tone, format choices.
DECISIONS — concrete choices already made and not to be revisited.
STATE — names, IDs, file paths, URLs, numbers, dates, code symbols
   the user has mentioned and may refer back to.
OPEN TASKS — anything pending or promised; mark blocking items.
OPEN QUESTIONS — anything the assistant asked and the user has not
   answered.

Keep the result under {budget} tokens. Do not invent facts. If a fact
is uncertain, prefix it with "UNVERIFIED:".
```

This mirrors Anthropic's "state, next steps, learnings", Claude Code's checklist, and the OpenAI Agents SDK guidance for "structured chunking, contradiction detection, hallucination guards (mark UNVERIFIED), and explicit blockers".

## Summarization model choice

- **OpenAI Realtime cookbook**: uses `gpt-4o-mini` for the summarization call, not the realtime main model. Cheap auxiliary is the dominant pattern.
- **Anthropic**: server-side compaction uses the same model that's serving the conversation (Opus 4.5/4.6). The reasoning: the summarizer needs to understand the same domain depth as the answerer.
- **LibreChat user-memory agent**: runs on every chat request, typically configured to a cheaper model than the answer model.
- **LangChain**: any chat model works; community guidance is to use a small fast model for cost reasons.

For our stack the **reasoning model (kus-reasoning, Qwen3.6-35B-A3B-NVFP4 on Alex1)** is overkill and slow. Use **kus-chat (Qwen3.6 GGUF on Alex2)** as the summarizer: it's already warm, it's fast, and it sees the same Russian/English mix the conversation contains. Avoid the coder model — it's tuned for code generation.

## Caching / persistence

The reference architecture (AWS sample, LangGraph checkpointer, mem0 production guidance) is a **two-tier hybrid**:

- **Redis** — hot path. Stores `(rolling_summary, last_N_messages)` keyed by `chat_id`. TTL 24-72 hours of inactivity. Sub-ms reads on every turn. This is what AWS does (Redis stack of recent messages) and what LangGraph's Redis checkpointer ships with.
- **Postgres** — durable. Stores the full message log (`chat_messages` already exists in our schema), plus the running summary as a column on `user_chats`, plus historical summary versions for audit/rollback. No TTL.

**Invalidation triggers** (when to *reset* the rolling summary instead of incrementally extending):

- New chat / `/chat new` — start empty.
- Explicit topic shift — trivial heuristic: if the last user message has < 10% token overlap with the running summary's STATE section, invalidate. Or simply expose a `/forget` command.
- After idle gap > N hours/days — optional. The OpenAI cookbook and Claude Code do *not* reset on time, only on token pressure, but for Telegram bots with multi-day gaps the rolling summary can drift; consider a soft "compress further" pass when a chat is reopened after >48h.
- Migration / model swap — invalidate, since prompt-injected style of one model's summary can confuse another.

**TTL strategy**: Redis as a write-through cache over Postgres. Read = Redis hit, miss → Postgres → repopulate Redis. Writes = Postgres first (durability), then Redis (latency). 7-day Redis TTL is the common default.

## Pitfalls and anti-patterns

- **Naive `len(text) // 4` token counting on Qwen3.** The Qwen team's own guidance: 2,244 characters → 472 tokens (≈4.75 char/tok), but this varies wildly between Russian (Cyrillic BPE is denser, often 1.5-2 char/tok), code, and English. Our stack supports Russian + English mixed — `len // 4` will under-count by 30-50% on Russian and over-count on Chinese. Use the actual `transformers.AutoTokenizer.from_pretrained("Qwen/Qwen3-...")` for the budget calculation. The token-counting cost is negligible (< 1 ms per turn).
- **Re-summarizing every turn** instead of only when threshold is crossed — burns tokens, adds latency, drifts. Only summarize when token budget is breached.
- **Summarizing with a much-smaller model than the answerer.** Loses domain depth. mem0's recursive-summary paper found that recursive summary errors stay <10% of content when the same-class model is used; cheap models compound errors.
- **Flat single-shot summary of the entire history every time.** Quadratic token cost. Use *incremental* update (`previous_summary + dropped_messages → new_summary`) — the LangChain pattern.
- **Including the rolling summary inside `messages[]` as a system message and forgetting to deduplicate**, so on restart you get summary-of-summary-of-summary. Store summary in dedicated state, inject it as a single system block at prompt assembly time only.
- **Triggering at 95% of context.** Quality drops long before the hard limit; aim for 60-70%.
- **No invalidation hook.** Stale summaries are worse than no summaries when the user pivots topics.
- **Summarizing tool calls / RAG retrieval blocks**. They're already context-managed elsewhere; summarize *user* and *assistant* turns only, drop tool noise (Anthropic's `clear_tool_uses_20250919` strategy).

## Recursive vs flat summary

- **Flat (single-shot) summary** every K messages: simple, predictable, easy to debug. Drift accumulates linearly. Good for short conversations or stateless support bots.
- **Recursive / incremental** summary (Wang et al., 2023, "Recursively Summarizing Enables Long-Term Dialogue Memory", arXiv 2308.15022): feeds `previous_summary + new_chunk → new_summary`. Better long-term coherence, observed >10× more engaging responses than flat. Errors stay <10% of summary content.
- **When to re-summarize the summary itself** ("compact the summary"): when the rolling summary itself approaches its own budget (e.g., 1,500 tokens). Then run the same prompt against `(summary, "")` with a tighter budget. Anthropic's `pause_after_compaction` exposes this hook.

Recommendation: **incremental recursive update is the default** for our use case; trigger a "compact the summary" pass when the summary exceeds 1,500 tokens.

## Specific recommendations for our stack

Given Russian + English mixed, Qwen3.6-35B reasoning + Qwen3-Coder + llama.cpp chat, Redis + Postgres, Telegram multi-session multi-day, ~50-200 messages/day per user:

1. **Trigger**: rolling summary kicks in when `tokens(system + summary + recent_messages) > 6,000`. That's 60% of an 8K effective working budget, leaving 2K for response and reserved headroom. Token count via `transformers.AutoTokenizer` for `Qwen/Qwen3.6-35B-A3B`, cached per process.
2. **Recent window**: keep **last 6 messages verbatim** (3 user + 3 assistant turns). Always start the verbatim block on a user message (LlamaIndex's safeguard).
3. **Summary budget**: **1,200 tokens** initial cap, 1,500 hard ceiling before re-compacting the summary itself.
4. **Summarizer model**: `kus-chat` (Qwen3.6 Heretic GGUF on Alex2) — already warm, RU+EN native, 16K context, fast. Use the LiteLLM `kus-chat` alias, `temperature=0.3`, no thinking. Skip the reasoning and coder models.
5. **Prompt**: the labelled-sections template above (GOALS / PREFERENCES / DECISIONS / STATE / OPEN TASKS / OPEN QUESTIONS), explicitly bilingual ("in the same language(s) as the user"). Include the existing summary so it's an *incremental* update.
6. **Storage**:
   - Redis: `chat:{chat_id}:summary` (string, 7-day TTL), `chat:{chat_id}:recent` (list, 7-day TTL).
   - Postgres: `user_chats.rolling_summary TEXT`, `user_chats.summary_version INT`, plus `note_revisions`-style history table for rollback. `chat_messages` already there.
7. **Invalidation**: on `/chat new`, on `/forget`, and (soft) on >72h gap — re-compress with a "this conversation is being resumed after a long gap" hint.
8. **Telegram-specific**: each Telegram chat is one conversation by default; the existing `user_chats` + `active_chat_id` model already maps cleanly. The summary lives on `user_chats`, not on the user — so per-project / per-chat context_prompts (Phase 18) compose naturally above the rolling summary in the prompt assembly.
9. **Measurement**: log `(input_tokens_before_compact, summary_tokens_after, time_ms)` to Prometheus. Alert if compaction frequency exceeds 1 per 10 turns (means the budget is too tight) or if summary growth crosses 1,500 tokens repeatedly (means the user shifts topics fast — consider auto-rotating chats).
10. **Don't use `len // 4`.** With RU/EN mixed Qwen3 BPE, the heuristic is 30-50% wrong on Russian. Real tokenizer is cheap.

## Sources

- [Anthropic — Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- [Anthropic — Compaction (platform docs)](https://platform.claude.com/docs/en/build-with-claude/compaction)
- [Anthropic — Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- [OpenAI cookbook — Context Summarization with Realtime API](https://developers.openai.com/cookbook/examples/context_summarization_with_realtime_api)
- [OpenAI cookbook — Short-Term Memory Management with Sessions](https://developers.openai.com/cookbook/examples/agents_sdk/session_memory)
- [LangChain — ConversationSummaryBufferMemory legacy reference](https://api.python.langchain.com/en/latest/memory/langchain.memory.summary_buffer.ConversationSummaryBufferMemory.html)
- [LangGraph — Add memory (modern API)](https://docs.langchain.com/oss/python/langgraph/add-memory)
- [LangMem — Manage long context with summarization](https://langchain-ai.github.io/langmem/guides/summarization/)
- [LlamaIndex — ChatSummaryMemoryBuffer source](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/memory/chat_summary_memory_buffer.py)
- [LlamaIndex — Chat Summary Memory Buffer example](https://developers.llamaindex.ai/python/examples/agent/memory/summary_memory_buffer/)
- [Aurelio — Conversational Memory in LangChain](https://www.aurelio.ai/learn/langchain-conversational-memory)
- [Pinecone — Conversational Memory for LLMs with LangChain](https://www.pinecone.io/learn/series/langchain/langchain-conversational-memory/)
- [LibreChat — User Memory docs](https://www.librechat.ai/docs/features/memory)
- [LibreChat — PR #7760 User Memories implementation](https://github.com/danny-avila/LibreChat/pull/7760)
- [Open WebUI — Memory & Personalization](https://docs.openwebui.com/features/chat-conversations/memory/)
- [Open WebUI — Issue #1866 truncating/summarizing](https://github.com/open-webui/open-webui/issues/1866)
- [AnythingLLM — Configuration](https://docs.anythingllm.com/configuration)
- [AWS samples — Managing chat history at scale](https://github.com/aws-samples/managing-chat-history-and-context-at-scale-in-generative-ai-chatbots)
- [mem0 — LLM Chat History Summarization Best Practices (2025)](https://mem0.ai/blog/llm-chat-history-summarization-guide-2025)
- [Maxim AI — Context Window Management Strategies](https://www.getmaxim.ai/articles/context-window-management-strategies-for-long-context-ai-agents-and-chatbots/)
- [Decode Claude — Inside Claude Code's Compaction System](https://decodeclaude.com/compaction-deep-dive/)
- [Wang et al. 2023 — Recursively Summarizing Enables Long-Term Dialogue Memory (arXiv 2308.15022)](https://arxiv.org/abs/2308.15022)
- [Pieces — Building long-term memories using hierarchical summarization](https://pieces.app/blog/hierarchical-summarization)
- [QwenLM — Token counting discussion #1254](https://github.com/QwenLM/Qwen3/discussions/1254)
- [Microsoft devblogs — Managing Chat History for LLMs (Semantic Kernel)](https://devblogs.microsoft.com/semantic-kernel/managing-chat-history-for-large-language-models-llms/)
- [Redis — LangGraph & Redis: smarter AI agents with memory & persistence](https://redis.io/blog/langgraph-redis-build-smarter-ai-agents-with-memory-persistence/)
- [Product Talk — Context Rot: Why AI gets worse the longer you chat](https://www.producttalk.org/context-rot/)
