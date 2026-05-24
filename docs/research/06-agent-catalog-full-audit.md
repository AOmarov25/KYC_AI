# Track 6 — Full Agent Catalog & Audit

**Status:** research only — no code changes.
**Base SHA:** `1dd6de2`.
**Date:** 2026-04-23 10:30-11:30 UTC.
**Scope:** comprehensive audit of every routing / orchestration / agent
layer in KYCai today + full catalog of agent types we can add with
concrete purpose per use case.

---

## 0. Executive summary

KYCai has **more routing infrastructure than I credited in Tracks 1-5**
but **zero actual sub-agent orchestration**. Key discoveries from this
audit:

1. We have **15 tools, not 9** — I undercounted vault tools (12, not 6).
2. We have **4 parallel routing layers** (intent, heuristic, complexity,
   auto-router-hook) that do different slicing of the same user message.
3. **`src/kycai/skills/loader.py` EXISTS** — a full SkillRegistry
   implementation with YAML-frontmatter markdown skill files — but it
   is **completely dormant**. No skill files on disk, no code wiring.
   This is a latent system waiting to be turned on.
4. **`bot_agent.py` exists as a LEGACY simpler path** parallel to the
   modern `agent_loop.py`. `SYSTEM_CHAT` and `SYSTEM_CODER` in that
   file are short ~150-char system prompts — closer to a proper
   persona than `build_system_prompt` ever gets.
5. There is **no sub-agent framework**. The 10-iteration `agent_loop`
   is the only orchestration layer. Claude's `Agent` tool pattern,
   OpenAI's skill-orchestrated delegation, LangGraph's graph
   runners — none are present.

**Implication for the frontier-parity question:** we have more
scaffolding than it seemed, but the biggest missing piece — **specialist
sub-agents** — is still missing. Adding 8-12 specialist agents is the
single highest-leverage next step.

---

## 1. Current state — every agent-like thing in the codebase

### 1.1 Routing layers (4 parallel)

| # | Layer | File:lines | Method | Purpose | Actually used? |
|---|---|---|---|---|---|
| 1 | **IntentRouter** (keyword) | [src/kycai/agents/intent_router.py](../../src/kycai/agents/intent_router.py) | Keyword match over `_CODER_KEYWORDS` set | Chat vs Coder binary | ⚠️ Legacy — bypassed by AutoRouterHook |
| 2 | **SearchSignalRouter** (heuristic) | [src/kycai/agents/router_heuristic.py](../../src/kycai/agents/router_heuristic.py) | Regex + year-mismatch | strong_yes / likely_yes / likely_no / neutral for web search | ✅ Used by agent_loop |
| 3 | **ComplexityRouter** (scoring) | [deployment/litellm/complexity_router.py](../../deployment/litellm/complexity_router.py) | 5-dim scoring (code, reasoning, technical, tokens, simple) | SIMPLE/MEDIUM/COMPLEX/REASONING/CODE tier | ✅ Used by LiteLLM |
| 4 | **AutoRouterHook** (LiteLLM) | [src/kycai/routing/auto_router_hook.py](../../src/kycai/routing/auto_router_hook.py) | Wraps #3 + tier-enforcement via plan config | Routes kycai → kus-chat/kus-reasoning/kus-coder | ✅ Primary production path |

Why 4: historical accretion. Each was added in a different phase.
IntentRouter looks obsolete but is still imported.

### 1.2 Agent loop (1, modern)

**`handle_tooled_conversation`** in [src/kycai/agents/agent_loop.py](../../src/kycai/agents/agent_loop.py):

- 638 lines of production code.
- 10-iteration tool-calling loop with dedup / quota / mode-A/B/C
  short-circuits.
- Supports streaming (post-Phase 11 work today).
- Injects `extra_system`: profile + RAG + vault RAG + system prompt.
- **Single-agent only.** No sub-process, no delegation.

### 1.3 Legacy orchestrators

- [src/kycai/agents/orchestrator.py](../../src/kycai/agents/orchestrator.py) (239 lines) — `Orchestrator` class.
  OpenTelemetry-wrapped, intent-routed, streaming-capable. Looks like
  the original abstraction that `agent_loop.py` replaced.
- [src/kycai/agents/bot_agent.py](../../src/kycai/agents/bot_agent.py) (163 lines) — `run_agent()`, the
  `SYSTEM_CHAT` / `SYSTEM_CODER` strings, `_ARCH_GUARDRAILS`. Simpler
  path that was probably `/chat` and `/code` before Phase 6B
  streaming + tool support. Still imported somewhere — worth
  verifying if safe to retire.

### 1.4 Tools — 15 total (corrected count)

**Web tools** (3):
1. `web_search` — SearXNG + freshness filter
2. `web_fetch` — Jina Reader for URL content
3. `weather_fetch` — wttr.in + Open-Meteo fallback

**Vault tools** (12):
4. `vault_list_notes`
5. `vault_get_note`
6. `vault_create_note`
7. `vault_update_note`
8. `vault_append_note`
9. `vault_delete_note`
10. `vault_search` — hybrid BM25+vector (HNSW) — **this is more
    powerful than I credited in Track 4**
11. `vault_move_note` — folder move
12. `vault_list_backlinks`
13. `vault_find_broken_links`
14. `vault_get_revision_history`
15. `vault_rollback_revision`

**Corollary:** the vault surface is deeper than Track 4 drafts gave
credit for. The operator has a well-developed graph + search + revision
primitive. The only missing vault tools are:

- `vault_graph(seed, depth)` — traverse wikilink graph N hops
- `vault_timeline(days)` — recent activity
- `vault_summarize(folder)` — aggregate summary
- `vault_tag_cloud()` — tag frequencies
- `vault_orphan_notes()` — notes with no backlinks

### 1.5 Dormant sub-systems

**`src/kycai/skills/loader.py`** (115 lines, tests in `tests/test_skills_loader.py`):
- `SkillMeta` dataclass — parses YAML frontmatter of markdown files
- `SkillRegistry(skills_dir)` — loads skills by keyword match, tier gate
- Supports `tier` and `plan`-gated skills
- **Not wired into production.** No skill files exist on disk. No
  importer calls `SkillRegistry()` in `agent_loop.py` or handlers.
- **To activate:** create `/opt/kyc/skills/*.md`, instantiate
  `SkillRegistry` in handlers, match by message, inject matched skill
  body into `extra_system`.

This is a one-day wiring job for a feature that Claude Cowork uses
as the backbone of its expertise system.

### 1.6 NOT present (confirmed absent after deep grep)

- ❌ Sub-agent framework (`Agent` tool / `Task` tool / spawn_subagent)
- ❌ Specialist agents (research / writer / reviewer / critic)
- ❌ Meta-agents (reflection / self-critique / verification)
- ❌ MCP (Model Context Protocol) — Claude's external tool standard
- ❌ Agent memory beyond message history
- ❌ Agent-to-agent communication channel
- ❌ Skills file library (the loader exists, files don't)
- ❌ Any "team" abstraction (Claude's team lead / implementer pattern)

---

## 2. Agent taxonomy — industry-wide catalog

Organised by **function** (what does the agent DO?), not framework.

### 2.1 Orchestration agents

Agents that shape the workflow, not do domain work themselves.

| Agent type | Role | Typical prompts | Real-world example |
|---|---|---|---|
| **Router** | Classify incoming request → dispatch | "Given the user message, return CHAT / CODE / RESEARCH / VAULT / CREATIVE" | OpenAI function-call router, Anthropic Opus routing Sonnet tasks |
| **Planner** | Decompose complex task into subtasks | "Break the user's goal into 3-8 ordered steps; emit JSON plan" | Claude's Plan sub-agent; LangGraph planners |
| **Critic** | Review a proposed answer for gaps, errors, biases | "Here is a draft answer to {question}. List 3 concrete issues or write 'APPROVED'" | Constitutional-AI critic pass; MAD (multi-agent debate) |
| **Judge** | Pick between N candidate answers | "Candidates: A, B, C. Pick best for criterion X" | Ensemble voting; N-best reranking |
| **Verifier** | Check a specific claim against sources | "Does sentence X follow from source Y?" | Fact-checking agents |
| **Coordinator** | Run N sub-agents and merge results | "Dispatch planner → workers → aggregator" | CrewAI's Crew; LangGraph graph |
| **Reflector** | Self-critique after the fact | "Look at the last 5 turns; what patterns went wrong?" | Self-RAG; agent memory curation |

### 2.2 Research / knowledge agents

Agents that gather information.

| Agent type | Role | Tools used | Use case |
|---|---|---|---|
| **Web researcher** | Multi-source web research with citation | web_search, web_fetch | "What's latest in X?" |
| **Deep researcher** | Long-running multi-step research | web_search, web_fetch, file_search, python | OpenAI Deep Research / Claude Research — reports on complex topics |
| **Fact-checker** | Verify specific claims | web_search, cross-reference | "Did this statement actually happen?" |
| **Source curator** | Evaluate source quality | heuristics, web_search | "Is this site a reliable source?" |
| **Vault researcher** | Search user's personal notes | vault_search, vault_list_backlinks | "Find my notes about X" |
| **RAG specialist** | Retrieve + rerank for context injection | vault_search + rerank model | Internal retrieval layer |
| **Memory retriever** | Surface relevant past-conversation context | conversation_search, bio tool | "You mentioned X last week..." |
| **Knowledge graph traversal** | Navigate wikilinks / entity graph | vault_graph, vault_backlinks | "Show me connections between these topics" |

### 2.3 Writing / creation agents

Agents that produce content.

| Agent type | Role | Typical prompts | Notes |
|---|---|---|---|
| **Writer** | Draft long-form content | "Write a 1000-word essay on X" | Often paired with Critic |
| **Editor** | Improve existing text | "Polish this draft for clarity" | Style-preserving |
| **Summarizer** | Condense | "Summarize X in N sentences / paragraphs" | Multiple abstraction levels |
| **Translator** | Cross-language | "Translate to Russian; preserve register" | Qwen3 is strong here |
| **Paraphraser** | Same meaning, different words | "Rewrite in simpler / more academic language" | Style transfer |
| **Outliner** | Structural skeleton | "Produce outline for {topic}" | Pre-drafting stage |
| **Slide deck composer** | Structured presentation | "Generate 10-slide deck with speaker notes" | Usually Canvas/Artifact output |
| **Poster / creative writer** | Poetry, fiction, RU-style creative | "Write in Dostoevsky style about X" | Qwen3 reasoning is surprisingly good |

### 2.4 Code agents

Agents focused on software engineering.

| Agent type | Role | Tools used | Use case |
|---|---|---|---|
| **Code writer** | Implement new feature | code_exec + editor | "Build me X" |
| **Code reviewer** | Find bugs, style issues | read + diff + lint tools | PR review |
| **Debugger** | Diagnose errors | code_exec + stack traces | "Why does this fail?" |
| **Refactorer** | Restructure code without changing behavior | read + edit multiple files | "Extract this into helpers" |
| **Test writer** | Produce unit / integration tests | code_exec + pattern matching | "Write tests for X" |
| **Documenter** | Generate docstrings, READMEs | read + summarize | "Document this module" |
| **Explorer** | Walk a codebase to understand it | file_search, grep, read | Claude's Explore sub-agent |
| **Performance analyst** | Profile + suggest optimizations | code_exec + timing | "Make this faster" |
| **Security auditor** | Find vulnerabilities | code_exec + CVE database | "Audit this for OWASP top 10" |
| **Migration agent** | Upgrade deps / API versions | diff + test | "Port from React 17 to 18" |
| **API designer** | Draft OpenAPI specs | templates + validation | "Design REST API for X" |

### 2.5 Data / analysis agents

Agents that process data.

| Agent type | Role | Tools used | Use case |
|---|---|---|---|
| **Data analyst** | Statistical / descriptive analysis | python + pandas | "Analyze this CSV" |
| **Chart maker** | Visualise data | python + matplotlib | "Plot X over time" |
| **SQL writer** | Generate queries from English | db schema + validate | "Write query to find Y" |
| **Data cleaner** | Fix messy data | python + regex | "Deduplicate this list" |
| **Spreadsheet handler** | XLSX operations | openpyxl | "Sort this by column" |
| **PDF extractor** | Parse PDF to structured data | pdfplumber | "Extract tables from this PDF" |
| **Image analyzer** | Vision model Q&A | vllm-vision | "Count objects in image" |
| **Audio transcriber** | STT | whisper | "Transcribe this" |

### 2.6 Workflow / task agents

Agents for longer procedures.

| Agent type | Role | Tools | Example |
|---|---|---|---|
| **Scheduler** | Plan tasks over time | calendar, reminders | "Plan my week" |
| **Project manager** | Break project into WBS | todo, decompose | "PM this project" |
| **Interview prepper** | Practice interview questions | Q&A generator | "Prep me for Google SWE interview" |
| **Language tutor** | Teach a language | grammar analysis + examples | "Teach me Russian verbs" |
| **Coach / accountability** | Track goals, prompt action | memory + calendar | "Hold me accountable to X" |
| **Therapist-adjacent** | Reflective listening (with care) | memory + empathy patterns | Not for clinical use |
| **Debate partner** | Argue opposite side | evenhandedness pattern | "Argue against my plan" |

### 2.7 Safety / quality agents

Agents that check output before user sees it.

| Agent type | Role | Output | Value |
|---|---|---|---|
| **Hallucination detector** | Flag unsupported claims | confidence score per statement | Especially for web research |
| **Citation verifier** | Check citations actually say what's claimed | pass/fail per cite | Reduces fabricated sources |
| **Tone reviewer** | Ensure response matches desired register | suggested rewrites | Before chat reply |
| **Safety screener** | Block disallowed content | allow / block / rewrite | Abliterated-model context |
| **Privacy scanner** | Detect PII leakage | redact / warn | Before sending responses with user data |
| **Legal cautioner** | Add disclaimers where needed | "This is not legal advice" pre-append | Financial / medical / legal |

### 2.8 Meta-agents

Agents about the agent system itself.

| Agent type | Role | When it runs |
|---|---|---|
| **Learner** | Update patterns from feedback | Batch job, weekly |
| **Memory curator** | Prune / compress long-term memory | Background job |
| **Skill author** | Write new skill markdown from examples | On demand |
| **Prompt optimizer** | A/B test prompt variants | Eval harness |
| **Tool inventor** | Propose new tools based on observed gaps | Human-reviewed |
| **Dashboard reporter** | Weekly "what the bot did" summary | Scheduled |

---

## 3. Agents catalog — 30+ concrete specs for KYCai

Each entry: **what it does**, **inputs/outputs**, **tools needed**,
**when to invoke**, **priority** (P0 = must-do, P1 = next, P2 = later,
P3 = niche). Priorities assume operator's stated goal of frontier-
parity perception.

### 3.1 Orchestration (5 agents)

#### A1. **Planner agent** (P0)
- **What**: Given a complex request, emit a 3-8 step JSON plan.
- **Inputs**: user message, conversation history.
- **Outputs**: `{steps: [{id, description, needs_tool}], estimated_turns}`.
- **Tools**: none (pure reasoning).
- **Invoked**: at start of any request router-classified COMPLEX / REASONING.
- **Model tier**: kus-reasoning.
- **Prompt essence**: "You are a task planner. Break the goal into
  discrete, verifiable steps. Each step either calls one tool or
  produces one piece of output."
- **Impact**: makes the bot look like it's *thinking*, not just *answering*.

#### A2. **Critic agent** (P1)
- **What**: Review a draft answer; return ISSUES[] or APPROVED.
- **Inputs**: original question, draft answer, context used.
- **Outputs**: `{verdict: "approved"|"revise", issues: [...]}`.
- **Tools**: none (pure reasoning).
- **Invoked**: on `/think` final answer before surfacing; on any
  output > 500 tokens; on responses with ≥3 cited sources.
- **Model tier**: kus-reasoning.
- **Prompt essence**: "Review this draft for: unsupported claims,
  logical gaps, unclear phrasing, missed caveats, factual errors.
  List max 5 concrete issues or say APPROVED."
- **Impact**: cuts hallucinations and half-formed answers.

#### A3. **Router agent** (P2 — we already have heuristic router)
- **What**: LLM replacement for rule-based complexity router.
- **Note**: **P2 not P0** — current rule-based router passes 5/5
  reference tests (Track 1 §4). Don't replace without measured
  improvement.
- **Impact**: only if we observe mis-routings.

#### A4. **Reflector agent** (P2)
- **What**: Monthly batch — reads 1000 recent conversations, emits
  "patterns observed" report.
- **Inputs**: conversation samples.
- **Outputs**: markdown report: common failures, successful patterns,
  prompt-regression signals.
- **Tools**: db read, file write.
- **Invoked**: APScheduler cron (monthly).
- **Impact**: feeds prompt iteration + skill authoring.

#### A5. **Coordinator agent** (P1)
- **What**: Drives multi-stage pipeline (planner → workers → synthesizer)
  for `/research`.
- **Tools**: spawn_subagent.
- **Invoked**: explicitly via `/research` command.
- **Impact**: enables deep research.

### 3.2 Research (6 agents)

#### B1. **Web researcher** (P0 — partly exists as agent_loop's web_* path)
- **What**: Multi-source research with citations.
- **Tools**: web_search, web_fetch.
- **Upgrade path from current**: already in `agent_loop`, but not a
  *distinct agent* — conflates with chat. Extract into a sub-agent
  that returns `{findings: [...], sources: [...]}`.
- **Impact**: cleaner context on main thread.

#### B2. **Deep researcher** (P1)
- **What**: 20-50 step autonomous research session → structured report.
- **Tools**: web_search, web_fetch, python_exec, vault_create_note.
- **Invoked**: `/research <topic>` command.
- **Output**: saved as vault note with full source bibliography.
- **Impact**: one of the most differentiated features we could ship.

#### B3. **Vault researcher** (P0)
- **What**: Answer "what's in my notes about X" with full vault search.
- **Tools**: vault_search, vault_list_backlinks, vault_get_note.
- **Invoked**: heuristic detection of "мои заметки", "у меня
  про", "my notes about", etc.
- **Output**: compressed summary + cited note IDs.
- **Impact**: realizes the full value of the vault. Currently
  under-used because vault_search isn't invoked enough.

#### B4. **Fact-checker** (P1)
- **What**: Verify ≥1 specific factual claim against sources.
- **Tools**: web_search, web_fetch, citation match.
- **Invoked**: after web-using turn on any statement containing
  dates, numbers, or proper nouns.
- **Output**: `{claims: [{text, verdict, source_url}]}`.
- **Impact**: measurable hallucination reduction.

#### B5. **Citation verifier** (P1)
- **What**: Check that each `<cite>` / "Sources:" URL actually
  supports the claim that cites it.
- **Tools**: web_fetch, match-text.
- **Invoked**: pre-return, on any output with ≥2 citations.
- **Impact**: trust on research-heavy responses.

#### B6. **Memory retriever** (P1)
- **What**: Pull relevant past-conversation context.
- **Tools**: conversation_search (new) — full-text search across all
  user's previous messages.
- **Invoked**: start of each turn.
- **Output**: 0-3 relevant past exchanges as context.
- **Impact**: "Claude remembers we talked about X last week" feel.

### 3.3 Writing (5 agents)

#### C1. **Summarizer** (P0 — easy win)
- **What**: Condense arbitrary text to N sentences / 1 paragraph /
  abstract / bullet points.
- **Inputs**: text + target_length + target_style.
- **Tools**: none.
- **Invoked**: user requests "суммируй", "summarize", "TL;DR", or
  on long fetched web content pre-user-display.
- **Impact**: baseline LLM feature but dedicated prompt improves quality.

#### C2. **Translator** (P1)
- **What**: Preserve-register translation between RU/EN/CN/etc.
- **Inputs**: text, source_lang (auto), target_lang, register
  (formal / casual).
- **Tools**: none.
- **Invoked**: user requests "переведи".
- **Impact**: better than general-purpose translation because the
  prompt can instruct register preservation.

#### C3. **Writer (long-form)** (P1)
- **What**: Essays, posts, articles 500-3000 words.
- **Inputs**: topic + outline + voice spec.
- **Tools**: vault_search (for reference).
- **Invoked**: explicit `/write` or "напиши статью".
- **Impact**: fills a gap; current bot struggles on long cohesive output.

#### C4. **Editor** (P1)
- **What**: Polish given draft without changing meaning.
- **Inputs**: draft + style spec (clarity, concision, formal, etc.).
- **Output**: edited text + change list.
- **Invoked**: user pastes text + says "improve" / "отредактируй".
- **Impact**: paired with Writer forms a write/edit loop.

#### C5. **Outliner** (P2)
- **What**: Structural skeleton before full writing.
- **Invoked**: complex writing tasks before C3 runs.

### 3.4 Code (7 agents)

These are highest impact **if** we ship code_execution (Track 5 §3.2.1).

#### D1. **Code writer** (P0 — already /code, but no system prompt)
- **Upgrade**: add Track 4 §4.4 system prompt; hook Python execution.

#### D2. **Code reviewer** (P1)
- **What**: Review a code snippet / PR → finding list.
- **Inputs**: code, file context (optional), review criteria.
- **Tools**: read, grep, code_exec (run linters).
- **Invoked**: `/review <file>` or paste.
- **Output**: `{severity: critical|high|medium|low, line, issue, fix}`.
- **Impact**: duplicates a key Claude Code feature.

#### D3. **Debugger** (P1)
- **What**: Given error + code, diagnose root cause.
- **Tools**: code_exec, web_search (for known issues).
- **Invoked**: user pastes stack trace.
- **Output**: hypothesis + verification step + fix.
- **Impact**: high. Users often paste errors.

#### D4. **Test writer** (P1)
- **What**: Generate unit / integration tests for given code.
- **Tools**: code_exec (verify tests run), vault_search (project conventions).
- **Invoked**: `/test <function>`.
- **Output**: test file with explanatory comments.
- **Impact**: high for dev users.

#### D5. **Explorer (codebase)** (P1)
- **What**: Walk a codebase, answer "how does X work?"
- **Tools**: glob, grep, read.
- **Invoked**: sub-agent call from code writer when context needed.
- **Model tier**: kus-coder.
- **Impact**: huge — stops the main thread from being polluted with 20
  file reads.

#### D6. **Refactorer** (P2)
- **What**: Restructure without behavior change.
- **Tools**: glob, grep, read, edit.
- **Invoked**: "refactor this" / "extract helper".
- **Impact**: medium — users do this less often than debugging.

#### D7. **Documenter** (P2)
- **What**: Generate docstrings / READMEs from code.
- **Tools**: read, vault_create_note.
- **Impact**: nice-to-have.

### 3.5 Data (5 agents)

#### E1. **Data analyst** (P0 — comes with code exec)
- **What**: `pd.read_csv` + describe / plot / aggregate.
- **Tools**: code_exec (python with pandas/matplotlib).
- **Invoked**: user uploads CSV / XLSX.
- **Impact**: huge feature gap filled.

#### E2. **File parser** (P0)
- **What**: PDF / DOCX / XLSX → structured text.
- **Tools**: file parsing libs (`pdfplumber`, `python-docx`, `openpyxl`).
- **Invoked**: Telegram document upload.
- **Impact**: see Track 5 §3.2.2.

#### E3. **SQL agent** (P3)
- **What**: English → SQL for user's DB connections.
- **Tools**: db connection tool + schema cache.
- **Niche**: not many KYCai users own databases yet.

#### E4. **Chart maker** (P1 — comes with E1)
- **What**: generate plots.
- **Tools**: code_exec (matplotlib).
- **Invoked**: "график", "plot", "chart".

#### E5. **Image analyzer** (P1 — needs vision)
- **What**: describe / Q&A over image.
- **Tools**: vllm-vision (new).
- **Invoked**: photo upload.
- **Impact**: multimodal gap closer.

### 3.6 Knowledge / learning (5 agents)

#### F1. **Language tutor** (P2)
- **What**: teach RU/EN/etc. with graded exercises.
- **Tools**: dictionary API, conjugation tables.
- **Invoked**: `/learn <language>`.
- **Impact**: niche but sticky usage pattern.

#### F2. **Flashcard maker** (P2 — Obsidian users love this)
- **What**: convert notes → Anki-style flashcards.
- **Tools**: vault_get_note, vault_create_note.
- **Invoked**: "make flashcards from my X notes".
- **Output**: Anki-importable CSV or new vault notes tagged `flashcard`.

#### F3. **Spaced repetition scheduler** (P3)
- **What**: remind user of old notes on SRS schedule.
- **Tools**: APScheduler hooks.
- **Invoked**: background job.

#### F4. **Book notes agent** (P2)
- **What**: user pastes book text / URL → structured notes.
- **Tools**: web_fetch, vault_create_note.
- **Output**: vault notes with key ideas + quotes + citations.

#### F5. **Research journal companion** (P2)
- **What**: ask clarifying questions Socratically.
- **Tools**: vault_search (prior journal entries).
- **Invoked**: `/journal` command.

### 3.7 Safety / quality (4 agents)

#### G1. **Hallucination detector** (P1 — pair with B4)
- **What**: per-sentence confidence score.
- **Invoked**: pre-return on any web-researched response.
- **Output**: annotation block for log; warn user if confidence low.
- **Impact**: safety net for factual claims.

#### G2. **Tone reviewer** (P2)
- **What**: ensure reply matches user's register.
- **Invoked**: pre-return on chat replies.
- **Impact**: small but consistent quality gain.

#### G3. **Privacy scanner** (P2)
- **What**: redact leaking user secrets in responses.
- **Invoked**: pre-return.
- **Impact**: important if KYCai ever has multi-user shared contexts
  (less relevant for personal-use today).

#### G4. **Safety screener** (P1)
- **What**: check for CSAM / weapons / self-harm instructions.
- **Invoked**: pre-return.
- **Impact**: **Critical for abliterated-model operation if the bot
  is ever exposed publicly.** Currently abliterated model has no
  refusal tuning.

### 3.8 Meta (4 agents)

#### H1. **Memory curator** (P2)
- **What**: background job summarising + pruning old conversation
  history, keeping top-N "memorable exchanges" per user.
- **Tools**: redis + summarization.
- **Invoked**: weekly cron.
- **Impact**: reduces redis bloat, enables long-term memory.

#### H2. **Skill author** (P2)
- **What**: drafts a new skill markdown from examples.
- **Invoked**: on demand (operator tooling).
- **Impact**: speeds up skills library growth.

#### H3. **Prompt A/B optimizer** (P2)
- **What**: compares N prompt variants on eval dataset.
- **Tools**: eval runner.
- **Invoked**: operator tooling.
- **Impact**: enables ongoing prompt improvement.

#### H4. **Tool inventor** (P3)
- **What**: weekly report of "tool calls that failed because no
  such tool exists" — suggests new tools.
- **Impact**: needs data first; track it going forward.

---

## 4. Agent integration patterns

### 4.1 Pattern A — **In-loop sub-agent call**

Parent agent's prompt has a tool `spawn_subagent(type, task)`. Parent
calls the tool; framework runs the sub-agent with a different prompt
and restricted tools; returns condensed output.

```
Parent (agent_loop):
  sees complex user request
  ├─ spawn_subagent("research", "look up X")
  │    └─ sub-agent_loop with web_search+web_fetch only
  │        → returns {findings, sources}
  ├─ spawn_subagent("writer", "draft answer from findings")
  │    └─ sub-agent_loop with no tools
  │        → returns draft
  └─ synthesize
```

**Implementation:** ~2 weeks. Start with this — replaces the 10-iter
loop for complex turns.

### 4.2 Pattern B — **Pre/post middleware agents**

Wrap the agent_loop with pre and post hooks:

```
user message
  → pre-hook agent: router / planner
  → agent_loop
  → post-hook agent: critic / fact-checker / privacy scanner
  → user
```

**Implementation:** ~1 week. Minimal disruption to current loop.

### 4.3 Pattern C — **Background / cron agents**

Agents that don't participate in a user turn directly:

```
Nightly:
  memory_curator runs → updates profile
  reflector runs → emits report
  skill_author processes pending drafts
```

**Implementation:** ~3 days per agent. Reuses APScheduler.

### 4.4 Pattern D — **Explicit-invocation agents**

User types `/research`, `/review`, `/test`, `/learn` etc. → specific
agent runs:

```
/research <topic> → deep_researcher (B2)
/review <file>    → code_reviewer (D2)
/test <function>  → test_writer (D4)
/flashcards <tag> → flashcard_maker (F2)
```

**Implementation:** ~3 days per command. No disruption to default path.

### 4.5 Pattern E — **Ensemble voting** (P3 — skip for now)

Run same query through N models, vote. Low ROI because kus-chat and
kus-reasoning are capability-asymmetric (9B vs 35B). Noise > signal.

### 4.6 Pattern F — **Skills hydration**

`SkillRegistry` (already exists!) loads matching skill files into
`extra_system` on each turn:

```
user asks about Python →
  registry matches "python-writing.md" skill →
  appended to system prompt for this turn only
```

**Implementation:** ~3 days to wire + 1 day per skill. The `SkillRegistry`
code is ready; just needs files and one import call.

---

## 5. Prioritization for KYCai — the ordered list

P0 = ship in Phase A/B (next 6 weeks). P1 = Phase C (next 10 weeks).
P2 = Phase D-E. P3 = only if data demands.

### P0 (must-do, part of MVI path)

1. **Planner agent** (A1) — pre-hook before complex turns.
2. **Vault researcher** (B3) — currently under-used; extract as
   dedicated sub-agent.
3. **Code writer + Explorer** (D1 + D5) — after code_exec landed.
4. **Data analyst + File parser + Chart maker** (E1+E2+E4) — after
   code_exec.
5. **Summarizer** (C1) — cheap, lifts many interactions.
6. **Skills hydration** (Pattern F) — the latent `SkillRegistry` is
   cheapest unlock in the codebase. Ship 5 initial skills.
7. **Safety screener** (G4) — required before any public launch.

### P1 (real frontier-parity work)

8. **Critic agent** (A2) — pre-return review.
9. **Coordinator + Deep researcher** (A5 + B2) — `/research` command.
10. **Fact-checker + Citation verifier** (B4 + B5).
11. **Memory retriever** (B6) — "you mentioned X last week".
12. **Translator + Writer + Editor** (C2 + C3 + C4).
13. **Code reviewer + Debugger + Test writer** (D2 + D3 + D4).
14. **Image analyzer** (E5) — after vision model deployed.
15. **Hallucination detector** (G1).

### P2 (nice-to-have, deferred)

16. LLM-based Router (A3) — measure need first.
17. Reflector (A4) — metrics first.
18. Outliner (C5).
19. Refactorer + Documenter (D6 + D7).
20. Tone reviewer + Privacy scanner (G2 + G3).
21. Memory curator (H1).
22. Skill author (H2).
23. Prompt A/B optimizer (H3).
24. Flashcard maker + Book notes agent + Research journal companion
    (F2, F4, F5).

### P3 (niche or speculative)

25. SQL agent (E3).
26. Language tutor + Spaced repetition (F1 + F3).
27. Tool inventor (H4).

---

## 6. The full picture — "what would KYCai look like with all P0-P1 shipped?"

### Today

```
user → IntentRouter → agent_loop (10 iter, 15 tools) → response
```

### After P0 (MVI + skills + safety)

```
user → Router (rule-based)
     → SkillRegistry (hydrate domain skill)
     → Planner (if COMPLEX)
         → agent_loop (15+3 tools: code_exec, file_parse, memory)
         → sub-agents (Vault researcher, Explorer)
     → Safety screener
     → response
```

### After P1 (full frontier parity)

```
user
  → Router
  → SkillRegistry
  → Planner
      → Coordinator (if /research)
          → [Deep researcher × N parallel] → aggregator
      → agent_loop (20+ tools)
          → sub-agents (Vault researcher, Explorer, Writer, Editor,
                        Debugger, Test writer, Data analyst, Image analyzer)
  → Critic
  → Fact-checker (if web-researched)
  → Citation verifier
  → Hallucination detector
  → Translator (if language mismatch)
  → Safety screener
  → response (streamed)
```

Hidden from user: 10-30 internal agent calls per complex turn. Visible
to user: a polished streamed reply with progress markers. Latency rises
from ~3-10s today to ~15-45s on complex queries — but quality ceiling
rises dramatically.

---

## 7. Engineering & infrastructure cost summary

Cumulative cost to ship all P0 + P1:

| Tier | Agents | Eng time | Infra |
|---|---|---|---|
| P0 | 7 agents + skills wiring | ~4 weeks | $0 (except e2b code_exec usage) |
| P1 | 8 agents + /research pipeline + vision model | ~5-7 weeks | Vision ~8GB VRAM; e2b ~$0.006/turn |
| **Total to frontier parity** | **~15 new specialist agents + pipeline framework** | **~9-11 weeks** | **~$180-450/month at scale** |

---

## 8. What NOT to build

Explicit "don't do" list to avoid scope creep:

- ❌ Don't build an LLM-based router until we see rule-based router
  mis-routing.
- ❌ Don't build ensemble / peer-voting. Capability asymmetry kills
  the signal.
- ❌ Don't build a "team of 10 agents debating each topic" pattern.
  Latency and token cost are not worth it for Telegram UX.
- ❌ Don't build per-tool-call logging agents. Structured logging via
  `structlog` already works.
- ❌ Don't build a dedicated "router LLM" — use heuristics + existing
  complexity_router which passes 5/5 tests.
- ❌ Don't rebuild legacy `orchestrator.py` / `bot_agent.py` — they're
  parallel paths from pre-Phase-6B; retire them, don't extend them.
- ❌ Don't go after parallel-tool-calls in agent_loop — complex
  refactor, modest gain.

---

## 9. Relationship to prior tracks

| Track 5 phase | Agents enabled |
|---|---|
| Phase A — prompt parity | Doesn't add agents; prepares ground for P0. |
| Phase B — tools | Unlocks D1, D5, E1-E5 (all need code_exec / file_parse). |
| Phase C — sub-agents | Enables A1, A2, A5, B1, B2, B3. |
| Phase C — skills | Enables Pattern F (15+ skills library over time). |
| Phase D — multimodal | Enables E5, F-agents that need vision/voice. |
| Phase E — Web UI + Artifacts | Doesn't add agents but surfaces their output (canvas). |

**Net:** Track 6 doesn't introduce a NEW phase — it populates Phases
B, C, D with 30+ concrete agent specs. Agents are the *content* of
those phases.

---

## 10. What to ship first (concrete next action)

If operator asks "where do I start":

1. **Write 5 skill markdown files** (1 day) — `russian-writing.md`,
   `code-review.md`, `personal-finance.md`, `learning-habits.md`,
   `obsidian-workflow.md`. Wire `SkillRegistry` into `agent_loop.py`.
2. **Extract Vault researcher** (2 days) — separate sub-agent that
   hits `vault_search` + `vault_list_backlinks` + `vault_get_note`,
   returns condensed summary. Replaces current "let model pick vault
   tools" behaviour.
3. **Write Planner agent** (3 days) — pre-hook on `agent_loop` that
   emits 3-8 step plan, streams to user as progress marker.
4. **Safety screener** (2 days) — 4-6 absolute-refusal regex/prompt
   floor before any response goes out.

**Total: 8 working days** for the P0 foundation. Everything else
builds on this.

---

## 11. Summary — one paragraph

**KYCai has mature tool infrastructure (15 tools, 4 routers, 1 agent
loop, 1 dormant skills system) but zero specialist sub-agents. Claude
Opus 4.7 feels superhuman largely because it delegates to 5-10
specialist sub-agents per complex task. Adding a sub-agent framework
and populating it with 10-15 specialist agents (Planner, Critic, Vault
researcher, Deep researcher, Code reviewer, Debugger, Explorer, Data
analyst, File parser, Image analyzer, etc.) is the single highest-
leverage change we can make after prompt parity. The `SkillRegistry`
code already exists — it just needs 5-10 markdown files and one
import call to activate Claude Cowork-style domain expertise.
Combined cost: ~9-11 weeks of focused engineering. Combined impact:
"user can't tell it apart from Claude on normal tasks."**

---

## 12. References

- Track 1-5 in this directory.
- Dormant skills system: [src/kycai/skills/loader.py](../../src/kycai/skills/loader.py),
  [tests/test_skills_loader.py](../../tests/test_skills_loader.py).
- Claude Agent SDK patterns: `/tmp/system_prompts_leaks/Anthropic/claude-code.md`
  §2.1 Agent (not committed).
- Claude Cowork skills: same repo, `claude-cowork.md` §8.1.
