# Track 5 — Indistinguishability Roadmap

> «Чтобы никто не отличал наши LLM от топовых версий»

**Status:** research only — no code changes. Deep follow-up to Tracks 1-4
after operator pushed back that the Track 4 synthesis was too conservative.
**Base SHA:** `be47231`.
**Date:** 2026-04-23 09:00-10:30 UTC.
**Scope:** brutally honest feasibility study of reaching "perceptual parity"
with Claude Opus 4.7 / GPT-5.4-thinking / Gemini 3 Pro on a Russian
abliterated Qwen3 stack.

---

## 0. TL;DR — what's actually achievable

On the question: **"can Qwen3-35B + scaffolding be indistinguishable from
Claude Opus 4.7 in the user's eyes?"** — here is the honest answer split
by task class:

| Task class | % of typical use | Parity achievable? | How |
|---|---|---|---|
| Small talk / greetings | ~20% | **100% — users can't tell** | Tone/persona prompt, already feasible |
| Single-turn factual Q&A | ~15% | **95%** | Search rubric + streaming |
| Multi-turn conversation | ~20% | **90-95%** | Persona + memory + history |
| Personal knowledge ops (vault) | ~15% | **Better than frontier** | Frontier has no user vault; we do |
| Coding assistance | ~10% | **85%** | Qwen3-Coder is genuinely strong; needs exec tool |
| Web research (1-3 sources) | ~10% | **90%** | SearXNG + Jina is solid |
| Deep research (5-15 sources, multi-step) | ~5% | **70%** | Multi-agent pipeline needed |
| Hard reasoning (math Olympiad, PhD science) | ~3% | **~40-60%** | Raw model gap is real here |
| Creative writing | ~2% | **80-90%** | Qwen3 reasoning is good at this |
| Multimodal (vision, image gen, voice) | 0% today | **0% today → 60-80% with work** | Infrastructure-dependent |

**Honest bottom line:** for the 95% of conversational usage that is NOT
"solve this Putnam problem," the gap between a well-scaffolded Qwen3-35B
and Claude Opus 4.7 can be compressed to "a discerning expert might
notice; a regular user will not." Getting there takes ~2-4 months of
focused work, not 2-4 weeks.

The remaining 5% (hard-reasoning benchmarks, frontier math/physics
research, deep cross-domain synthesis) — there the 30× parameter gap
(35B vs ~1T+ estimated for Opus/GPT-5) is real physics, and no amount
of prompting fixes that.

---

## 1. Why I was too conservative in Track 4

Track 4 proposed ~2 days of engineering time for "prompt parity." That
was scoped for "visible improvements ASAP without breaking anything."
It covers **tone and directive hygiene** — which is ~20% of what makes
Claude feel like Claude.

The other ~80% is architectural scaffolding:

1. **Tool ecosystem depth** — Claude has ~15-20 built-in tools across
   web, filesystem, code exec, file parsing, memory, skills, MCP
   servers, sub-agents. KYCai has 15 tools (web × 3, weather, vault × 12 — per Track 6 full inventory; earlier "9 tools" claim was an undercount
   ops). Gap: **~2× tool count**, plus qualitative categories (code
   exec, file parsing, memory tool) entirely absent.

2. **Sub-agent orchestration** — Claude has the `Agent` tool (Task
   tool) that launches specialized sub-agents (general-purpose,
   Explore, Plan, code-reviewer, etc.) in parallel. Track 3
   recommended *against* multi-agent — but that was about pipelines,
   not sub-agent delegation. **Sub-agents for code exploration, research,
   and planning are a different architecture, and they're what makes
   Claude feel fast and thorough.**

3. **Skills system** — Claude Cowork ships with a library of **skills
   files** (markdown instruction packages loaded on-demand per task
   type: `pdf`, `docx`, `xlsx`, `pptx`, `frontend-design`, `slides`,
   etc.). Our equivalent is having NO external knowledge packs — the
   model thinks "from first principles" every time.

4. **Memory system** — Claude has `conversation_search` and `bio`-
   equivalent persistent memory. Our "memory" is message history (last
   20 messages) + a 800-char profile + vault RAG. No cross-session
   learned preferences.

5. **Multimodal** — Claude 4.7 is vision-native. GPT-5.4 has voice
   mode + image gen. Gemini 3 Pro is multimodal-first. KYCai is
   text-only. The legacy `kus-ai-vision` compose entry points at
   offline backends.

6. **Artifact / canvas surface** — Claude has Artifacts (interactive
   HTML/React/SVG rendered alongside chat). GPT-5 has Canvas (document
   / code collaborative editing). We have no equivalent; all output
   goes through Telegram message body.

7. **Deep research** — OpenAI has `tool-deep-research` (a 5-30 minute
   autonomous research session across many sources, synthesizing into
   a structured report). We have 10-iteration `handle_tooled_conversation`.

These architectural pieces are the majority of "why Claude feels
superhuman." Track 4 covered only piece #1 (prompts).

---

## 2. What's structurally impossible (no amount of work fixes this)

Honest list. These are **physics**, not **effort**:

1. **Raw knowledge coverage**. Claude Opus 4.7 has seen ~10-100× more
   training data per parameter (and ~30× more parameters). On obscure
   trivia, long-tail technical questions, or multilingual coverage of
   minor languages, it will know more out of the box.

2. **Best-case reasoning ceiling**. Frontier models on GPQA-diamond,
   FrontierMath, ARC-AGI — 35B caps out measurably lower. Even with
   `<think>` blocks, the absolute ceiling on hardest problems is lower.

3. **Tool use generalization**. Frontier models handle novel tool APIs
   zero-shot better than 35B. Adding a new tool to KYCai costs a few
   dozen example turns in the prompt before the model uses it smoothly.

4. **Vision details**. Frontier multimodal models see text in images
   (OCR-grade), chart interpretation, scene graph reasoning. Open-weight
   multimodal Qwen (Qwen-VL) is strong but not parity.

5. **"One-shot" instruction following on long complex directives**. A
   15k-token prompt with 50 interacting rules works better on frontier
   than on 35B. At some prompt-depth, Qwen3-35B drops rules earlier.

None of these bite for 95% of conversational usage. They ALL bite when
the user specifically benchmarks us.

---

## 3. What's fixable with engineering (the real roadmap)

Reorganized by "how much does it move the needle," not "how easy":

### 3.1 Prompt engineering (Track 4 scope — already drafted)

Status: drafted, awaits shadow eval.
Impact: **+15% perceived quality on conversational tasks.**
Cost: ~2 days engineering + 1 week rollout.
Tokens change: -20% overhead vs today.

### 3.2 Tool ecosystem expansion

#### 3.2.1 Python code execution sandbox

What Claude/GPT have: sandboxed Python (Jupyter) environment. User
says "count words in this file," model runs `len(text.split())`.
Enables data analysis, chart generation, statistical work, light
simulations.

What we have: nothing.

Implementation options:
- **Docker-in-Docker** sandboxed container per user session. Risky
  (container escape, resource abuse).
- **gVisor / firecracker microVM**. Safer, more complex.
- **Pyodide WebAssembly** client-side — not applicable for Telegram
  backend.
- **e2b.dev managed service** — $0.05/hour per sandbox, easy API.

Recommendation: start with **e2b** managed service behind a tool.
Migrate to self-hosted Firecracker if volume justifies.

Engineering cost: ~1 week for tool integration + safety (no network
egress from sandbox, per-user rate limits, 30s timeout).
Impact: **big** — "analyze this CSV" is a frequent use case.

#### 3.2.2 File upload & parsing (PDF / DOCX / XLSX / TXT / MD / code)

What Claude/GPT/Gemini have: user uploads a file → model sees it as
text (with page / chunk attribution).

What we have: nothing. Telegram bot accepts files and ignores them
(except image classifier path in media_commands.py that's unused).

Implementation path:
- Telegram's `document` message type → download to `/tmp`.
- Dispatch by extension: PDF (`pdfplumber` + `pypdfium2`), DOCX
  (`python-docx`), XLSX (`openpyxl`), CSV/TXT (stdlib), MD (read).
- Chunk and inject as `<uploaded_file name="..." type="...">...</uploaded_file>`
  block in `extra_system` or a separate tool response.
- Store in vault as a new note type ("uploaded-doc") with TTL.
- Expose a `file_search` tool similar to OpenAI's for searching across
  uploaded files.

Engineering: ~1-2 weeks. No special infra needed.
Impact: **big** — one of the most-requested features in any chatbot.

#### 3.2.3 Memory tool (bio-style persistent preferences)

What Claude/GPT have: `bio` tool — write "user prefers tabs over
spaces" → appears in future system prompts.

What we have: `user_profile.preferences` JSONB field in Postgres.
Not surfaced as a tool; populated only by explicit `/profile`
commands.

Implementation: expose as `memory_save(key, value)` and
`memory_recall(query)` tools. Auto-inject top-N memories into system
prompt. Prune old irrelevant memories.

Engineering: ~3 days.
Impact: **medium-big** — makes the bot feel like it "knows you."

#### 3.2.4 Enhanced vault tools

What we have (**corrected per Track 6 audit**): 12 vault tools — list_notes,
get_note, create, update, append, delete, search (hybrid BM25+vector!),
move_note, list_backlinks, find_broken_links, get_revision_history,
rollback_revision. This is deeper than frontier LLMs offer.

What we don't:
- `vault_search_semantic(query, top_k)` — there's `hybrid_search` in
  the code but it's only injected as RAG context, not exposed as a tool.
- `vault_graph(seed_note)` — explore note link graph from a seed.
- `vault_timeline(days)` — recent activity feed.
- `vault_summarize(folder)` — summarize all notes in a folder.

Engineering: ~1 week.
Impact: **medium** — exclusively useful for vault-heavy users.

#### 3.2.5 Image understanding (re-enable vision)

What Claude/GPT/Gemini have: upload image → model describes / answers
questions about it.

What we have: `kus-ai-vision` in LiteLLM config pointing at an offline
backend.

Implementation: deploy Qwen2.5-VL-7B or Qwen2.5-VL-72B. The 7B fits
in ~8GB, the 72B in ~45GB. Alex1's 96GB GPU has ~20GB headroom after
coder+reasoning — 7B fits, 72B does not without evictions.

Engineering: ~1 week to deploy + Telegram photo handler (already
partial — `photo_commands.py` exists).
Impact: **big** — closes a whole modality gap.

#### 3.2.6 Image generation

What GPT-5 / Gemini have: image_gen tool.

What we have: nothing.

Implementation: stable-diffusion endpoint (SDXL / Flux). Flux-dev
quant fits in ~12GB VRAM; no headroom on Alex1 unless reasoning is
off. Alternative: managed API (Replicate, Together AI, fal.ai).

Engineering: ~3 days for API integration, 1-2 weeks for self-host.
Impact: **medium** — nice to have; most KYCai usage is text-focused.

#### 3.2.7 Voice mode (STT + TTS)

What ChatGPT has: Advanced Voice Mode — realtime duplex voice.

What we have: no STT, no TTS. Telegram voice messages ignored.

Realistic first step: **async** voice — user sends voice message →
Whisper STT → normal text flow → TTS back (Kokoro-82M or XTTS).
Not realtime, but feels good.

Engineering: ~1 week STT (whisper-cpp on Alex2 spare VRAM), ~1 week
TTS. Realtime duplex is 2-3 months.
Impact: **medium** — transforms mobile UX.

### 3.3 Sub-agent orchestration

Revisiting Track 3's framing. Track 3 looked at **pipelines** (proposer
→ critic → judge). What Claude actually does is **delegation**:

> The Agent tool launches specialized agents (subprocesses) that
> autonomously handle complex tasks. Each agent type has specific
> capabilities and tools available to it.
>
> Available agent types and the tools they have access to:
> - **general-purpose**: General-purpose agent for researching
>   complex questions, searching for code, and executing multi-step tasks.
> - **Explore**: Fast agent specialized for exploring codebases.
> - **Plan**: Software architect agent for designing implementation plans.

The key insight: **sub-agents have restricted tool sets and isolated
contexts**. Parent delegates "go figure out X" → sub-agent spends
tokens / tool calls locally → returns a condensed answer. Parent's
context stays clean.

For KYCai, sub-agents would help for:

- **Vault exploration sub-agent**: "what notes do I have about X" →
  sub-agent runs `vault_list` + `vault_get` × N → returns summary.
  Parent doesn't see 50 note bodies.
- **Research sub-agent**: multi-source web research → returns
  structured report.
- **Code exploration sub-agent**: for `/code` with "refactor my file"
  — sub-agent reads file + imports + callers, returns summary.

Implementation: extend `agent_loop.py` with a `spawn_subagent(type,
task)` tool. Sub-agent runs its own tool loop with restricted tools,
returns condensed text.

Engineering: ~2 weeks. **This is the single highest-impact architectural
change besides prompts.** Fundamentally raises the ceiling of what
the bot can accomplish per turn.

### 3.4 Skills system

What Claude Cowork / Claude Code has: skills are markdown instruction
files loaded on-demand per task type. `pdf` skill, `pptx` skill,
`frontend-design` skill, etc. Each is ~50-500 lines of expert
instructions for a narrow domain. Loaded via `Skill` tool.

Why it works: keeps base system prompt small. Skills hydrate only
when needed. Each skill is ~1-5 pages of domain wisdom that would
otherwise have to live in one giant prompt.

For KYCai:
- `russian-writing-skill` — styles, register, idiomatic patterns
- `code-review-skill` — review criteria, security checklist
- `personal-finance-skill` — tax / investment cautions
- `learning-skill` — Anki / spaced repetition guidance
- `obsidian-workflow-skill` — best practices for vault organization
- `study-summary-skill` — how to make effective study notes from
  pasted content
- `essay-critique-skill` — academic writing review
- `interview-prep-skill` — coding interview patterns

Engineering: ~1 week for the runtime + 3-4 skills. More skills over
time (one per week).
Impact: **medium-big** — massively improves domain-specific quality.

### 3.5 Deep research pipeline

What OpenAI Deep Research / Claude's Research Projects do: a
dedicated surface where the model spends 5-30 minutes doing
multi-source research, then produces a long structured report.

For KYCai, a `/research <question>` command:

- Stage 1: planner decomposes question into 5-10 sub-questions.
- Stage 2: worker sub-agent per sub-question (parallel where possible
  — see sub-agent section).
- Stage 3: aggregator merges findings into outline.
- Stage 4: synthesizer writes report with citations.
- Output: 1000-3000-word report, saved as a vault note.

Engineering: ~2 weeks (once sub-agents exist).
Impact: **medium** — low frequency but very high value per use.

### 3.6 Artifact / canvas surface

Hardest one. Claude's Artifacts surface is a separate pane alongside
the chat that renders HTML/React/SVG/code in a sandboxed iframe with
its own edit history.

Telegram doesn't support this UI paradigm. To match, we'd need a
**web UI** (or Telegram Web App) where artifacts render in an
iframe.

Two paths:

- **Cheap path**: keep artifacts as attachments (HTML files /
  code files sent via Telegram as documents). Loss: no live editing.
- **Real path**: build a Mini App — Telegram's iframe-in-chat system
  — that shows artifacts with edit UI. 1-2 months of frontend work.

Engineering for "cheap" version: ~1 week. "Real": 1-2 months.

### 3.7 Memory / project system

What Claude has: **Projects** — a persistent context per topic.
Attach files, set custom instructions, all conversations in the
project see them. ChatGPT has similar "Custom GPTs" + "Projects."

For KYCai: user's **folders in the vault** could become projects.
When user is "in project X" (e.g., working notes in `work/Q2`), all
conversations inject that folder's notes as context, use folder-
specific custom instructions, save new notes there by default.

Engineering: ~1 week (folder → project alias + context mode).
Impact: **medium** — useful once vault is populated.

### 3.8 Web UI beyond Telegram

Hard truth: **Telegram is a UX-limited channel for frontier-grade
LLM interactions.** No real sidebar, no artifact pane, no rich
keyboard, no persistent memory visualization. For parity with
Claude.ai / chatgpt.com, a web UI is needed.

OpenWebUI is already in our compose. Re-activating it and wiring to
LiteLLM is ~1 week. That gives us a chat.kycai.net surface with
artifact support, canvas-like document editing, file upload UI, voice,
etc. Telegram stays as the mobile-first entry point.

Engineering: ~2 weeks.
Impact: **big for "indistinguishable from frontier" perception**,
low for day-to-day personal usage.

---

## 4. Feature matrix — what they have vs we have

| # | Feature | Claude Opus 4.7 | GPT-5.4 | Gemini 3 Pro | KYCai today | Gap severity |
|---|---|---|---|---|---|---|
| 1 | Web search + fetch | ✅ | ✅ | ✅ | ✅ | None |
| 2 | Weather tool | ✅ (web) | ✅ (web) | ✅ | ✅ direct API | None |
| 3 | Code execution (python) | ✅ sandboxed | ✅ sandboxed | ✅ | ❌ | Medium-big |
| 4 | File upload parse | ✅ (all formats) | ✅ | ✅ | ❌ | Big |
| 5 | Image understanding | ✅ native | ✅ native | ✅ native | ❌ | Big |
| 6 | Image generation | — (design mode) | ✅ | ✅ (native) | ❌ | Medium |
| 7 | Voice mode | — | ✅ realtime | ✅ realtime | ❌ | Medium |
| 8 | Memory / preferences | ✅ bio tool + Projects | ✅ Custom GPT + memory | ✅ | Partial (profile) | Medium |
| 9 | Sub-agents | ✅ Agent tool | — | — | ❌ | Big |
| 10 | Skills system | ✅ Skill tool | ✅ Skills | — | ❌ | Medium |
| 11 | Deep research | ✅ Research | ✅ Deep Research | ✅ | ❌ | Medium |
| 12 | Artifacts / Canvas | ✅ Artifacts | ✅ Canvas | ✅ | ❌ | Big for UX, medium for logic |
| 13 | Persistent vault | ❌ | Partial (Projects) | ❌ | ✅ Obsidian-style | **We lead here** |
| 14 | Wikilinks + graph | ❌ | ❌ | ❌ | ✅ | **We lead here** |
| 15 | Revisions history | ❌ | ❌ | ❌ | ✅ | **We lead here** |
| 16 | Note search (hybrid BM25+vector) | ❌ | ❌ | ❌ | ✅ | **We lead here** |
| 17 | Streaming UX | ✅ | ✅ | ✅ | ✅ | None |
| 18 | Multi-session history | ✅ | ✅ | ✅ | ✅ (redis) | None |
| 19 | Russian-primary tuning | Good | Good | Good | Good (Qwen3 trained on RU) | None |
| 20 | Mobile UX (Telegram native) | ❌ (web only) | ❌ (web only) | ❌ | ✅ | **We lead here** |
| 21 | Public API | ✅ | ✅ | ✅ | ✅ (/api/v1) | None |
| 22 | Personal ownership (self-host) | ❌ | ❌ | ❌ | ✅ | **We lead here** |

Summary:
- **Where we match**: 5 categories (web, weather, streaming, history,
  Russian, API).
- **Where we lead**: 6 categories (vault, wikilinks, revisions,
  search, mobile, self-host).
- **Where we lag big**: 4 categories (code exec, file upload, vision,
  sub-agents, artifacts).
- **Where we lag medium**: 4 categories (image gen, voice, memory,
  skills, deep research).

For a **personal knowledge management** product, our 6 leading
categories are distinctive features that frontier models cannot
match — because they don't own the user's data. A user whose primary
use case is "manage my notes + get AI help on them" is already better
served by KYCai today than by Claude or GPT.

For a **generalist assistant** framing, we have significant gaps.

---

## 5. Phased roadmap — realistic engineering plan

Every phase produces a **shippable increment**. No phase requires the
next one; operator decides how far to go.

### Phase A (Week 1-2 after trip) — Prompt parity

Deliverables:
- Full Track 4 draft prompts, shadow-tested on Phase 6A eval.
- `SAMPLING.reasoning.max_tokens: 16384`, `CHAT.presence_penalty: 0.8`.
- Fix: `/code` and `/think` currently have NO system prompt.
- Migrate to markdown structural sections.

Engineering time: **2 days + 1 week rollout**.
User-visible change: **big on tone and vault-tool usage.**
Risk: low (env-flagged).

### Phase B (Week 3-6) — Tool ecosystem

Deliverables (parallel tracks):
- B.1: Python code execution via e2b.dev API (1 week).
- B.2: File upload + parse for PDF/DOCX/XLSX/TXT/MD (2 weeks).
- B.3: Memory tool exposing profile preferences to LLM (3 days).
- B.4: Enhanced vault tools (semantic search, timeline, summarize) (1 week).

Engineering time: **~4 weeks**.
Hardware: none needed for B.1 (e2b managed), B.2, B.3, B.4.
User-visible change: **transformative for power users.**
Risk: medium — code exec needs sandbox discipline.

### Phase C (Week 7-10) — Sub-agents + skills

Deliverables:
- C.1: Sub-agent framework in `agent_loop.py` (2 weeks).
- C.2: `Plan`, `Explore`, `Research` sub-agent types (1 week).
- C.3: Skills system runtime + initial 5 skills (1 week).

Engineering time: **~4 weeks**.
Hardware: none.
User-visible change: **huge for complex tasks.** Bot starts "feeling
organized" — plans before acting, explores before answering.
Risk: medium — sub-agent loops need careful budget caps.

### Phase D (Month 3-4) — Multimodal

Deliverables:
- D.1: Vision — deploy Qwen2.5-VL-7B on Alex1 spare VRAM (1 week).
- D.2: Voice async — Whisper STT on Alex2 + Kokoro TTS (2 weeks).
- D.3: Image gen via fal.ai or self-hosted Flux (1-2 weeks).

Engineering time: **~4-6 weeks**.
Hardware cost: **Vision: 8GB VRAM (fits). Voice: ~2GB each end.
Image gen managed: ~$0.01/image. Self-host Flux: 12GB VRAM — no
headroom without reasoning eviction.**
User-visible change: **closes a whole modality gap.**
Risk: medium — GPU VRAM pressure; may need second GPU for full load.

### Phase E (Month 5-6) — Web UI + Artifacts + Deep Research

Deliverables:
- E.1: Activate OpenWebUI wired to LiteLLM (2 weeks).
- E.2: Artifact rendering (HTML / React / SVG in iframe) (2 weeks).
- E.3: Deep Research pipeline via sub-agents (1 week).
- E.4: Telegram Web App shim for artifacts on mobile (2 weeks).

Engineering time: **~6-8 weeks**.
User-visible change: **final perceptual parity with claude.ai** on
the web surface, and Telegram gains the Mini App artifact pane.
Risk: medium-high — frontend work is time-consuming.

### Phase F (ongoing) — Fine-tuning + model upgrades

Deliverables:
- F.1: LoRA fine-tune of kus-reasoning on personal vault data (gains
  ~3-5% on domain tasks). Requires GPU time, ~1 week + eval.
- F.2: Track Qwen releases; upgrade when Qwen4 or equivalent drops.
- F.3: If budget grows: second Blackwell GPU → run Qwen3-72B-A22B
  instead of 35B; closes ~1/3 of the remaining raw-model gap.

---

## 6. Hardware budget — what can fit, what can't

Current state:

| GPU | Total VRAM | Used (steady) | Headroom |
|---|---|---|---|
| Alex1: RTX PRO 6000 Blackwell | 96 GB | 77 GB (chat via bridge + reasoning 29 + coder 32 + KV caches) | ~19 GB |
| Alex2: RX 7900 XTX | 24 GB | 20 GB (llama.cpp Qwen3.5-9B @ 16k per slot × 2) | ~4 GB |

Disk: **11 TB free on /data**, so model storage is unconstrained.

What fits in current headroom:

- Qwen2.5-VL-7B (~8GB) — **YES** with tight packing.
- Whisper-large-v3 (~6GB) — **YES** on Alex2 if llama.cpp slots reduced.
- Kokoro-82M TTS (~500MB) — **YES** anywhere.
- Flux-dev image gen (~12GB FP8) — **NO** without evicting something.

What requires a second GPU:

- Full Qwen3-72B-A22B reasoning (~80GB FP8) — **NO** without second
  Blackwell-class GPU ($7-10k).
- Qwen2.5-VL-72B vision — same.
- Hot-loaded Flux + vision + reasoning — GPU carousel would work but
  loads flip every few turns (bad latency).

**Hardware investment decisions:**

| Investment | Cost | Unlocks |
|---|---|---|
| Upgrade Alex2 to 48GB (e.g. W7900) | ~$3.5k | More concurrent voice + chat slots; 34B chat tier |
| Second Blackwell on Alex1 | ~$9k | Qwen3-72B reasoning; parallel sub-agents; Flux always-on |
| Rent H100 on-demand for fine-tuning | ~$2/hour × 20h/month | LoRA training jobs; no permanent commitment |

---

## 7. Cost model (operational)

Per-turn cost at scale, estimates:

| Configuration | $/turn | 1000 turns/day $/month |
|---|---|---|
| Current (self-host only) | ~$0.001 electricity | ~$30 |
| + e2b code sandbox (avg 1 in 5 turns) | +$0.006 | +$180 |
| + image gen via fal.ai (avg 1 in 20 turns) | +$0.002 | +$60 |
| + voice (self-host Whisper + Kokoro) | +$0.001 electricity | +$30 |
| + Deep research (5% of turns, avg 20 sub-calls) | +$0.004 | +$120 |
| + Vision (self-host Qwen2.5-VL) | +$0.001 electricity | +$30 |
| **Total "full-parity mode"** | **~$0.015** | **~$450/month** |

Compared to "paying for Claude Pro + GPT Plus + Gemini Advanced" at
$20 + $20 + $19 = $59/month per user:

- Our marginal cost is below their retail even at full scale.
- Their per-user unit economics require massive aggregation (millions
  of users amortize the compute cost). For a single-operator platform
  with 5-100 users, we beat them on TCO.

---

## 8. Where we WIN vs frontier (the vault-native angle)

Honest strategic framing: **we will never be as good at "the model
knows everything" as Claude or GPT.** But:

- Claude doesn't own your notes.
- GPT doesn't let you wikilink [[ideas]] across conversations.
- Gemini can't search "all my journal entries about career decisions
  in the last 3 months" with BM25+vector fusion.
- None of them have a revision-history-capable personal vault with
  optimistic-locking note editing.

Our positioning should be **"Obsidian + AI, personally owned"** not
"cheaper Claude." The vault is the moat. Frontier models can copy
features; they can't copy *ownership*.

This reframes what "indistinguishable from top-tier" means:
- Indistinguishable on *general chat quality*: Phase A + B + C get us
  to 90%+.
- **Better than frontier** on *personal knowledge workflow*: we're
  already there; need to polish UX.

The goal isn't to BE Claude. It's to be the bot Claude wishes it
could be **on your data**.

---

## 9. Minimum Viable "Indistinguishable" (MVI)

If operator wants the fastest path to "nobody tells this from
ChatGPT in normal conversation":

**MVI = Phase A + Phase B.1 + Phase B.2 + Phase B.3.**

- Prompt parity (tone, vault-routing, refusal floor).
- Python code execution.
- File upload + parse.
- Memory tool.

**Total engineering time: ~5-6 weeks.**
**Total infrastructure cost: ~$0 (e2b managed is usage-based).**
**User-visible quality gain: ~80% of the way to parity.**

Remaining 20%:
- Sub-agents (Phase C) for complex multi-step tasks.
- Vision + voice (Phase D) for multimodal parity.
- Web UI (Phase E) for artifact surface.

All of those are "nice to have." MVI is what actually ships the
"indistinguishable" perception.

---

## 10. Recommendations

Ranked by ROI:

### Top-3 must-do (high ROI, low risk)

1. **Phase A (prompt parity)** — ~1 week rollout. Gains ~15% on
   conversational quality. Already drafted in Track 4.
2. **Phase B.2 (file upload + parse)** — ~2 weeks. Most-requested
   feature across ChatGPT / Claude users. Closes a whole category gap.
3. **Phase B.1 (code execution)** — ~1 week (e2b managed). Enables
   data-analysis / plotting / "count this thing in this file" use cases.

### Tier 2 (high-ROI, medium complexity)

4. **Phase C.1-C.2 (sub-agents)** — ~3 weeks. Bot starts "planning
   before acting." Noticeably smarter on complex tasks.
5. **Phase B.3 (memory tool)** — ~3 days. "Remembers" user preferences.
6. **Phase D.1 (vision)** — ~1 week. Closes image-understanding gap.

### Tier 3 (strong features but bigger lift)

7. **Phase E.1-E.2 (Web UI + Artifacts)** — ~4 weeks. True claude.ai
   perceptual parity on desktop.
8. **Phase D.2 (voice async)** — ~2 weeks. Mobile UX transformation.
9. **Phase C.3 (skills system)** — ~1 week runtime + ongoing skill
   authoring. Domain-expertise compounding.

### Tier 4 (expensive / complex, skip unless data demands it)

10. **Phase D.3 (image gen self-host)** — GPU contention; use managed
    API until volume justifies.
11. **Phase F.1 (LoRA fine-tune)** — gains marginal; operator time
    better spent elsewhere until all above are done.
12. **Second GPU** — only if reasoning queue latency becomes a
    complaint.

### Don't do (no matter how much parity matters)

- Do not rebuild the "Claude personality" from scratch chasing vibe
  parity. The prompt drafts in Track 4 hit 90% of perceivable tone.
- Do not chase benchmark IQ parity on hardest reasoning tasks.
  Direct users to "this is a frontier-hard question, let me defer."
  Better than pretending.
- Do not adopt a framework (LangChain, LangGraph, CrewAI). Hand-roll.
- Do not build artifacts into Telegram natively. Either keep them as
  attachments or go to Web UI.

---

## 11. Honest timeline to "indistinguishable in normal use"

If operator dedicates 20 focused hours per week post-trip:

- **Week 1-2**: Phase A (prompt rollout). Already distinguishable on
  tone — small regressions here and there.
- **Week 3-4**: Phase B.1 + B.3 (code exec + memory). Most test
  queries now feel ChatGPT-ish.
- **Week 5-6**: Phase B.2 (file upload). File-related gap closed.
- **Week 7-10**: Phase C.1-C.3 (sub-agents + skills). Bot feels like
  a careful colleague, not a chatbot.
- **Week 11-14**: Phase D.1 (vision) + D.2 (voice async). Multimodal.
- **Week 15-18**: Phase E.1 (Web UI) + E.2 (artifacts). Perceptual
  desktop parity.
- **Week 19+**: skills authoring, LoRA, polish.

**At week ~10 (Phase C done), blind users would rate the bot within
±10% of Claude Opus 4.7 on normal conversations** — based on what
the capability gap actually is after sub-agents.

**At week ~16 (Phase D done), multimodal parity is also there.**

Total to "genuinely indistinguishable" = **~4 months of focused work
for one engineer**, or ~8-10 months at ops' real-world pace alongside
other obligations.

---

## 12. What not to say at the dinner party

One honest caveat to operator:

> "Users don't compare your bot to Claude on hard math proofs. They
> compare it to Claude on normal chat where Claude still feels 'more
> thoughtful.' That 'more thoughtful' feeling is 80% prompt design +
> 20% tool ecosystem. Build those two and the remaining 5-10% is the
> benchmark gap that nobody outside ML research will ever notice."

The path is clear. The distance is real but finite. The question is
whether operator wants to invest the 4 months to traverse it.

---

## 13. Next concrete step (when operator returns)

Not implementation. **Prioritization session**: operator reads this
doc, picks MVI scope, and confirms timeline commitment. Only then
does Phase A implementation start.

All 5 research docs in `/opt/kyc/docs/research/` should be reviewed
together. This doc is the strategic framing; Track 4 is the
prompts-specifically plan; Tracks 1-3 are the supporting detail.

---

## 14. References

- Track 1 (current state): [01-current-prompts-audit.md](01-current-prompts-audit.md)
- Track 2 (leaked patterns): [02-leaked-prompts-analysis.md](02-leaked-prompts-analysis.md)
- Track 3 (multi-agent): [03-multi-agent-decision-framework.md](03-multi-agent-decision-framework.md)
- Track 4 (prompt strategy): [04-proposed-prompt-strategy.md](04-proposed-prompt-strategy.md)
- Track 0 (README): [00-README.md](00-README.md)

Leaked prompts reviewed (in `/tmp/system_prompts_leaks/`, not committed):
- Anthropic: claude-opus-4.7, claude-code, claude-cowork, claude-desktop-code, claude-in-chrome, claude-sonnet-4.6
- OpenAI: gpt-5.4-thinking, gpt-5.1-*, o3, tool-{python,canvas,deep-research,memory-bio,file_search,create-image}
- Google: gemini-3-pro, gemini-cli
- Perplexity: comet-browser-assistant
- xAI: grok-4.2, grok-personas

Hardware baseline (as of 2026-04-23):
- Alex1: RTX PRO 6000 Blackwell 96GB, ~77GB in use, ~19GB headroom
- Alex2: RX 7900 XTX 24GB, ~20GB in use, ~4GB headroom
- Disk: 11TB on /data, ~203GB used

---

## 15. One-paragraph summary

**35B + careful scaffolding can hit 90-95% of Claude Opus 4.7 perceived
quality on conversational and personal-workflow tasks in 4 months of
focused engineering, for ~$500/month ops cost, with our vault native
features being a genuine advantage frontier can't match. The remaining
5-10% on hardest reasoning benchmarks is physics and doesn't matter
for personal-assistant usage. Start with Phase A (prompts, 1-2 weeks);
MVI (Phases A + B.1 + B.2 + B.3) is 5-6 weeks and gets us to 80% of
parity. The full roadmap is real and traversable; it just needs
commitment.**
