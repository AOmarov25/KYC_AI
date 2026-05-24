# Claude Code Tooling Inventory

Snapshot of installed skills, subagents, slash commands, and MCP servers
available to Claude Code when working on this repo. Reference for which
tools to reach for in which situation.

Last updated: 2026-04-20.

## MCP servers (9 connected, 1 pending auth)

| Server | Source | What it does | When to use on this project |
|---|---|---|---|
| `serena` | `git+oraios/serena` | Semantic code nav via LSP (`find_symbol`, `find_references`, `replace_symbol_body`, `rename_symbol`) | Refactoring src/kycai/. 50-80 % token saving vs Grep+Read for navigation tasks. Use for Phase 3 `kus-ai-*` decommission follow-up. |
| `context7` | `@upstash/context7-mcp` | Just-in-time library docs (`resolve-library-id` → `query-docs`) | Anytime working with FastAPI/aiogram/pydantic/vLLM API — better than web search, up-to-date. |
| `plugin:claude-mem:mcp-search` | claude-mem@thedotmack v12.1.0 | Persistent cross-session memory search — "did we solve X last time?" | Continuing work after a session break; finding prior commit-message rationale. |
| `memory` | `@modelcontextprotocol/server-memory` | Structured knowledge graph (entities + relations) | Track "which service depends on which" as facts across sessions. |
| `filesystem` | `@modelcontextprotocol/server-filesystem` | Scoped file access outside repo (/home/alex1) | Reading/editing host-level configs outside the repo. |
| `sequential-thinking` | `@modelcontextprotocol/server-sequential-thinking` | Structured step-by-step reasoning | Complex planning (Phase 3 audits, migration plans). |
| `ssh-manager` | `mcp-ssh-manager` | Managed SSH sessions, tunnels, file transfer, group exec | Alex2 work — `ssh alex2` can also work from Bash, but ssh-manager is better for batch ops and file transfer. |
| `vllm` | `vllm-mcp-server` (local venv) | vLLM container lifecycle + inference tests (`list_vllm_containers`, `vllm_chat`, `run_benchmark`) | Direct way to test / benchmark vllm-reasoning/coder without `docker exec`. |
| `playwright` | `@playwright/mcp@latest` | Headless browser automation + console + network capture | E2E tests against Grafana UI, OpenWebUI smoke tests. |
| `claude.ai Google Drive` | claude.ai hosted | Google Drive access | Not currently authenticated; not used by this project. |

Removed as broken in Phase 2: `hex-line`, `hex-ssh`, `linux`.

## User-level subagents (19)

Under `~/.claude/agents/`:

| Agent | Most useful for |
|---|---|
| `code-reviewer` | Review each refactor commit — already used through Phase 2/3 |
| `code-simplifier` | Phase 3 `kus-ai-*` decommission, dead-code removal |
| `critic` | Pre-merge double-check of risky structural changes |
| `test-engineer` | Wrote EN-3 test suite — future: add more integration cases |
| `writer` | README / runbook / CLAUDE.md authoring — used in EN-1/2/4 |
| `debugger` | Production incident triage (OOM, latency, Alex2 outage) |
| `security-reviewer` | Before publishing to external users; abliterated-model disclaimer check |
| `qa-tester` | Interactive tmux-based testing — useful for Telegram bot manual QA |
| `architect` | Design decisions (e.g. scale-out options in maintenance-scale-out.md) |
| `planner` | Phase 1 audit — strategic planning |
| `analyst` | Pre-planning consultation (requirements) |
| `tracer` | Evidence-driven causal tracing for incidents |
| `git-master` | Atomic commits, rebasing, history management |
| `explore` | Codebase search — now superseded by `serena` MCP for code |
| `document-specialist` | External docs lookup (when context7 doesn't cover) |
| `executor` | Focused task execution |
| `verifier` | Evidence-based completion checks |
| `scientist` | Data analysis (e.g. MTP acceptance measurement → disable decision) |
| `designer` | UI/UX — not currently relevant (Telegram-only surface) |

## Project-local subagents

Under `deployment/.claude/agents/`:

| Agent | Purpose |
|---|---|
| `alex1-operator` | Docker / nvidia-smi / vLLM ops on Alex1 (updated in QW-2 to use integration compose) |
| `alex2-operator` | SSH-only ops on Alex2 (rocminfo, llama.cpp) |

## Project-local slash commands

Under `deployment/.claude/commands/` (invoked via `/<name>`):

| Command | Purpose | Status |
|---|---|---|
| `/healthcheck` | Quick health check of all components | Live, uses root `.env` after QW-6 |
| `/warmup` | JIT kernel warmup + smoke inference | Live |
| `/prefetch-models` | Orchestrate HF downloads | Live |
| `/quantize-coder` | BF16 → FP8 quantization | Historical — unused since official FP8 (REFACTOR_AUDIT.md §3.2) |
| `/deploy-alex2` | Bootstrap Alex2 chat | Live |

`/deploy-alex1` was removed in QW-2 (integration mode made it obsolete).

## User-level skills (34)

Under `~/.claude/skills/`. Groups relevant to this project:

**Planning / orchestration** — `autopilot`, `ralph`, `team`, `ultrawork`,
`ultraqa`, `deep-dive`, `deep-interview`, `ralplan`, `project-session-manager`
**Code ops** — `ai-slop-cleaner`, `learner`, `self-improve`, `sciomc`
**Memory / knowledge** — `graphify`, `wiki`, `writer-memory`
**Tooling setup** — `mcp-setup`, `setup`, `omc-setup`, `omc-doctor`, `skill`
**Workflow** — `ask`, `ccg`, `external-context`, `trace`, `visual-verdict`
**Misc** — `release`, `cancel`, `hud`, `configure-notifications`

### Plugin-provided skills (loaded via claude-code-workflows)

- `claude-mem:mem-search`, `make-plan`, `do`, `knowledge-agent`, `smart-explore`,
  `timeline-report`, `version-bump`
- `vllm-skills:vllm-bench-serve`, `vllm-prefix-cache-bench`, `vllm-deploy-*`,
  `vllm-bench-random-synthetic`
- `python-development:*` — 12 skills (async, observability, resilience, testing,
  packaging, etc.)
- `backend-development:*` — feature-development, event-store-design,
  microservices-patterns, saga-orchestration, etc.
- `llm-application-dev:*` — langchain, rag-implementation, prompt-optimize, etc.
- `observability-monitoring:*` — grafana-dashboards, prometheus-configuration,
  slo-implementation, distributed-tracing
- `cloud-infrastructure:*` — cost-optimization, mtls, istio, linkerd, etc.
- `security-scanning:*` — SAST, STRIDE analysis, attack trees
- `kubernetes-operations:*` — helm, gitops, manifest-generator

## Recommended tooling per workflow

| Task | Primary tool |
|---|---|
| Read a symbol body | `mcp__serena__find_symbol --include_body` |
| Rename across codebase | `mcp__serena__rename_symbol` |
| Check for callers of a function | `mcp__serena__find_referencing_symbols` |
| Learn FastAPI / pydantic v2 API | `mcp__context7__resolve-library-id` → `query-docs` |
| Resume after session break | `claude-mem:mem-search` |
| Remote on Alex2 | `mcp__ssh-manager__ssh_execute` (batch) or Bash `ssh alex2 ...` |
| Benchmark vLLM | `vllm-skills:vllm-bench-serve` skill |
| New Grafana dashboard | `observability-monitoring:grafana-dashboards` skill |
| Write a runbook | `writer` subagent + this inventory as template |
| Audit diff before commit | `code-reviewer` subagent |
| Kill dead code (like legacy `kus-ai-*`) | `ai-slop-cleaner` skill + `serena` nav |

## Not installed — would help if added

Short-list of MCP / tooling gaps for future work. **NOT installing auto** —
ask first.

1. **GitHub MCP** (`@modelcontextprotocol/server-github`) — PR / issue ops
   from inside the session, useful when the refactor branch is pushed for
   review. Trivial to add.

2. **ast-grep MCP** (if it exists) — structural multi-language code rewrites.
   Useful for Phase 3 `kus-ai-*` decommission which spans 6 files in
   different roles.

3. **Grafana MCP** — manage dashboards/alerts declaratively. Currently we
   import JSON via API; an MCP would let `/code-review` and similar see
   alerts without shell.

None of these are blockers. The 9 installed MCPs cover 90 %+ of this
project's needs.

## Maintenance

- Remove broken MCPs: `claude mcp remove <name> -s user`
- Add a new MCP: `claude mcp add <name> --scope user -- <command args>`
- Inspect: `claude mcp list` and `claude mcp get <name>`
- Reload without restart: not possible — new MCPs require a fresh session.
