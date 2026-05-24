# Track 7 — Dependency Deep Research + Infrastructure Brainstorm

**Status:** research only — no code changes, no installs.
**Base SHA:** `de154b9`.
**Date:** 2026-04-23 11:30-12:45 UTC.
**Scope:** complete inventory of what packages, system libraries,
external services, model weights, docker services, infrastructure
changes, and schema evolutions are required to ship the agent
ecosystem proposed in Tracks 5-6.
**Why this exists:** operator asked for a pre-flight deep research on
everything that would need to be installed. This doc is the shopping
list with impact/risk notes per item.

---

## 0. Executive summary

To ship P0-P1 agent roadmap (Tracks 5-6), we need:

| Category | Count | Total cost |
|---|---|---|
| New Python packages | ~35 | 0$ (PyPI) |
| System-level packages (apt-get) | ~8 | 0$ |
| External managed services | 2-4 | $180-450/mo at scale |
| Model weights to download | 4 | ~80-120 GB disk (we have 11TB) |
| New docker-compose services | 5-7 | GPU + RAM budget concerns |
| Postgres migrations | 2-3 | low risk |
| Redis keyspace expansions | 3-4 | no schema concept; just new keys |
| Infrastructure hardening | misc. | sandbox isolation, sandboxing, network egress control |

**Key constraint:** Python 3.14 is bleeding edge (released Oct 2025).
Some ML libraries (matplotlib, pandas, torch, whisper-cpp wrappers)
may lag — compatibility audit per package below.

**Key win:** `pypdf` + `openpyxl` + `numpy` already installed →
**file-parser agent (E2) is ~80% ready dependency-wise.** Just needs
`python-docx` + `markdown-it-py` (already there) + handler code.

---

## 1. Current-state dependency inventory

### 1.1 Installed Python packages (actually running in bot container)

From `docker exec kyc-telegram-bot-1 pip list` — 114 packages.

**Core / used by every agent:**
- Python 3.14.4 (runtime)
- `fastapi` + `uvicorn[standard]` + `starlette` — web framework
- `pydantic` 2.12+ + `pydantic-settings` — schema
- `sqlalchemy[asyncio]` 2.0 + `asyncpg` + `psycopg[binary]` — Postgres
- `redis[hiredis]` — state cache
- `aiogram` 3.10 — Telegram SDK
- `openai` — LLM client (OpenAI-compat)
- `litellm` — routing layer
- `httpx[http2]` — HTTP (replaces requests in async)
- `structlog` — structured logging
- `alembic` — migrations
- `apscheduler` — scheduling

**Data / already-installed-gold:**
- ✅ `pypdf` (PDF parsing — no PyMuPDF dependency)
- ✅ `openpyxl` (XLSX reading/writing)
- ✅ `numpy` 2.4
- ✅ `tiktoken` (OpenAI BPE tokenization)
- ✅ `pgvector` (Postgres vector extension client)
- ✅ `trafilatura`, `courlan`, `htmldate`, `jusText`, `lxml`,
  `lxml_html_clean` — web content extraction
- ✅ `ddgs` — DuckDuckGo search (unused; we use SearXNG)
- ✅ `primp` — HTTP client (unused?)
- ✅ `transliterate` — RU↔EN character transliteration

**Security:**
- ✅ `cryptography` — symmetric/asymmetric crypto
- ✅ `pqcrypto` — post-quantum crypto (interesting — why did we add this?)
- ✅ `hvac` — HashiCorp Vault client

**Not installed:**
- ❌ `pandas` — data frames
- ❌ `matplotlib` / `seaborn` — plotting
- ❌ `Pillow` (PIL) — image manipulation
- ❌ `python-docx` — DOCX parsing
- ❌ `python-pptx` — PPTX
- ❌ `transformers` / `torch` — local ML (only needed if we run embedders in-bot; usually we'd delegate to vLLM)
- ❌ `whisper` / `faster-whisper` — STT
- ❌ `sentence-transformers` — local embedding (we use llama.cpp embedding tier instead)
- ❌ `pymupdf` (fitz) — richer PDF (we use pypdf)
- ❌ `opencv-python` — image processing
- ❌ `ffmpeg-python` — audio/video
- ❌ `scikit-learn` — classical ML
- ❌ `chromadb`, `qdrant-client`, `weaviate-client` — other vector DBs (we're pgvector-only; good)

### 1.2 Installed system packages (host + containers)

**Host (Alex1):**
- Docker 28.x
- `nvidia-smi` → driver 580.126.09
- CUDA available via containers
- `rocm-smi` not on Alex1 (Alex2's domain)

**Host packages we don't have (needed for some agents):**
- ❌ `ffmpeg` — audio decode/encode for voice agent (system + container)
- ❌ `tesseract-ocr` — OCR fallback (if we skip vision LLM)
- ❌ `poppler-utils` — `pdftotext`, better PDF text extraction
- ❌ `libreoffice-nogui` — convert anything to PDF
- ❌ `libmagic1` — file-type detection (python-magic wrapper)
- ❌ `cairo` / `libcairo2` — SVG rendering
- ❌ `fonts-noto` / `fonts-liberation` — font rendering for matplotlib/plots
- ❌ `imagemagick` — image manipulation CLI (alternative to PIL for some things)

**Container images:**
- `kycai-telegram:latest` (custom build)
- `kyc/api-v1:latest` (custom build)
- `ghcr.io/open-webui/open-webui:v0.5.10` (in compose, disabled profile)
- `openresty/openresty` (traefik)
- `postgres:16`, `redis`, `valkey`, `kafka`, `grafana`, `prometheus`,
  `blackbox-exporter`, `cadvisor`, `node-exporter`, `postgres-exporter`
- `vllm/vllm-openai:cu130-nightly` (2 instances — reasoning + coder)
- `searxng/searxng`, `readerlm` custom, `alertmanager`

### 1.3 Docker-compose services actually running

23 containers, baseline 77GB VRAM used on Alex1 Blackwell.

### 1.4 Model storage currently on disk

```
/data/models  65G   (coder + reasoning weights + hf-cache)
/data/        11T free
```

Plenty of room for more models.

---

## 2. Dependency plan per planned agent (from Track 6 P0-P1)

### 2.1 A1 — Planner agent (pre-hook)

- **Python:** none new. Uses existing `openai` / `litellm` calls.
- **Infra:** none.
- **Cost:** +1 LLM call per complex turn (~500 tokens, ~2-3s).
- **Risk:** none. Additive.

### 2.2 A2 — Critic agent (post-hook)

- **Python:** none new.
- **Infra:** none.
- **Cost:** +1 LLM call per final answer (~800-1500 tokens).
- **Risk:** low. Returns quickly; 30s hard timeout.

### 2.3 A5 — Coordinator (pipeline runner)

- **Python:** none new (raw `asyncio.gather`).
- **Infra:** none; reuses agent_loop.
- **Cost:** as many LLM calls as stages (typically 3-5).
- **Risk:** low if budget-capped.

### 2.4 B2 — Deep researcher

- **Python:** none new — reuses existing web tools.
- **Infra:** none.
- **Cost:** many LLM calls + web fetches (20-50 per /research run).
- **Risk:** web-scraping abuse (already handled via SearXNG rate limits
  + Jina Reader quotas).
- **Future optional:** add `playwright` (~300MB) for JS-heavy pages
  beyond Jina Reader's reach. Medium risk (browser automation is a
  surface area).

### 2.5 B3 — Vault researcher

- **Python:** none new. Uses `vault_search`, `vault_get_note` etc.
- **Infra:** none.
- **Cost:** 1-3 tool calls per invocation.
- **Risk:** zero — read-only vault ops.

### 2.6 B4 — Fact-checker / B5 — Citation verifier

- **Python:** none new if using web tools; optionally
  `sentence-transformers` for semantic citation-claim matching
  (~400MB dep, 2-4GB VRAM model).
- **Infra:** option to use our existing `kus-embed` (llama.cpp on
  Alex2) via LiteLLM — **no new deps needed.**
- **Recommendation:** reuse existing embedding tier.

### 2.7 B6 — Memory retriever

- **Python:** none new — uses `vault_search` or Redis scan.
- **New Postgres migration:** optional `conversation_chunks` table
  with pgvector column for full semantic search across user's
  message history. Alternative: extend existing `note_chunks` to
  cover conversations too.
- **Redis:** may need new keyspace `conv_digest:{tid}` for
  digests of old conversations.
- **Risk:** low; migration path exists (alembic).

### 2.8 C1 — Summarizer / C2 — Translator / C3 — Writer / C4 — Editor

- **Python:** none new. Pure prompt-engineering agents.
- **Cost:** +1 LLM call each when explicitly invoked.
- **Risk:** none.

### 2.9 D1 — Code writer (upgrade existing)

- **Python:** none new.
- **Infra:** **BIG DEPENDENCY — requires code execution sandbox**
  (see §3.1 below). Without it, code writer is the same as today.

### 2.10 D2-D7 — Code reviewer / Debugger / Test writer / etc.

- **Python:** optional `ast` stdlib + `rope` for refactoring (small).
- **Infra:** code sandbox (same as D1).
- **New dep recommendation:**
  - `tree-sitter-languages` (~50MB) — language-agnostic parsing
  - `radon` — cyclomatic complexity metrics
  - `ruff` (already in dev) — fast Python linter
  - `mypy` — type checking
  - `bandit` — security linter

### 2.11 E1 — Data analyst

- **Python (NEW, required):**
  - `pandas>=2.2` — ~10MB wheel, pulls in numpy (already have)
  - `matplotlib>=3.9` — ~30MB
  - `seaborn>=0.13` — ~5MB (statistical plots; optional)
  - `scipy>=1.14` — ~50MB
  - Optionally: `polars` (faster pandas alternative, ~50MB)
- **Infra:** code sandbox required (can't let bot container run
  arbitrary pandas code on user data unsafely).
- **Python 3.14 compat check:**
  - pandas 2.2+ has py3.14 wheels available as of late 2025 ✓
  - matplotlib 3.9.2+ supports py3.14 ✓
  - scipy 1.14+ supports py3.14 ✓

### 2.12 E2 — File parser (PDF/DOCX/XLSX/TXT/MD)

- **Python (NEW, required):**
  - ✅ `pypdf>=5.0` (already installed)
  - ✅ `openpyxl>=3.1` (already installed)
  - ❌ `python-docx>=1.1` — DOCX parsing
  - Optional: `pymupdf` (fitz, ~80MB, faster PDF with better layout)
  - Optional: `chardet` — encoding detection for messy TXT files
  - Optional: `python-pptx` — PPTX parsing (~5MB)
  - Optional: `ebooklib` — EPUB
  - Optional: `beautifulsoup4` — HTML parsing
  - Optional: `markdown` — markdown to HTML rendering
- **System:**
  - Optional: `poppler-utils` — `pdftotext` CLI fallback for weird PDFs
  - Optional: `libreoffice-nogui` — convert any format to PDF (~500MB!)
- **Recommended minimum:** `python-docx` + `python-pptx` + `chardet`
  (~20MB total). Others as needed.

### 2.13 E3 — Chart maker (paired with E1)

- **Python:** matplotlib (see E1).
- **System:** `fonts-liberation` or `fonts-noto` for Cyrillic labels
  (otherwise matplotlib renders boxes for Russian).
- **Fallback:** `plotly` (~5MB, produces HTML/JSON; renders in
  browser).

### 2.14 E5 — Image analyzer (needs vision model)

- **Python:**
  - `Pillow>=10.4` — image manipulation
  - Optional: `opencv-python-headless` (~70MB; heavy)
- **Infra (NEW REQUIRED):**
  - Deploy vision model as vLLM instance (see §4 below).
  - Qwen2.5-VL-7B recommended: ~15 GB disk, ~8-10 GB VRAM.
- **LiteLLM config:** new model_name `kus-vision` routing to new vllm.

### 2.15 G4 — Safety screener

- **Python:** none new if using LLM-based screening.
- **Optional for regex-based:** `profanity-check` (~20MB) or a
  custom regex library. Less reliable than LLM screen; skip.
- **Risk:** none.

### 2.16 Voice (D2 phase — Phase D in Track 5)

Not P0/P1, but listing for completeness:

- **Python:**
  - `faster-whisper>=1.0` — optimized Whisper (~200MB with model)
  - OR `openai-whisper` (~500MB with model) — reference impl
  - `soundfile` — audio I/O
  - `librosa` — audio feature extraction (optional)
- **System:**
  - `ffmpeg` — audio decode/encode (CRITICAL for whisper + output)
- **TTS options:**
  - `kokoro-onnx` (~500MB + 80MB model) — fast CPU TTS
  - `coqui-tts` / XTTS — higher quality, 4-5 GB model
  - Managed: ElevenLabs (~$0.18/1k chars), OpenAI TTS ($0.015/1k)

### 2.17 Skills system activation (Track 6 §1.5)

- **Python:** none new — `SkillRegistry` is dormant but complete.
- **Additional needs:**
  - `python-frontmatter` (~50KB) — cleaner YAML frontmatter parsing
    (current implementation in `loader.py` is manual — works).
  - **Nothing else.** Just need to create 5-10 `*.md` skill files on
    disk and import `SkillRegistry` into `handlers.py`.

---

## 3. External managed services — buy vs build

Decision matrix for each service we might outsource:

### 3.1 Code execution sandbox

| Option | Cost | Security | Perf | Recommendation |
|---|---|---|---|---|
| **e2b.dev** (managed) | $0.05-0.10/hr per sandbox; $0.006/turn avg | Excellent (Firecracker microVMs) | ~500ms spawn, unlimited concurrency | **RECOMMENDED FIRST** |
| Self-host Firecracker | one-time infra cost + $0 ongoing | Excellent if configured right | Fastest (local) | Phase E when scale demands it |
| Docker-in-Docker | $0 | Poor (container escape risk) | OK | NOT RECOMMENDED |
| gVisor | $0 (self-host) | Very good | OK | Alternative to Firecracker |
| Pyodide (browser WASM) | $0 | Excellent | OK, limited libs | Only for Web UI client-side |

**Dep impact:** `httpx` client only (already have).

### 3.2 Managed LLM for specific tasks

Sometimes calling a better model for a single high-stakes turn makes sense:

| Use case | Provider | Cost | When |
|---|---|---|---|
| Claude Opus 4.7 for hard reasoning on /think escape hatch | Anthropic API | $15/MTok in, $75/MTok out | User pays premium |
| GPT-5 for code-gen on hardest tasks | OpenAI API | $10-30/MTok | User pays premium |
| Gemini 3 Pro vision for tough image tasks | Google AI | free tier generous | Fallback |

**Dep impact:** `anthropic` Python SDK (~5MB), optional; all 3
providers support OpenAI-compatible endpoints so `openai` (already
installed) is sufficient.

**Philosophy:** KYCai should stay self-sovereign by default; managed
LLMs only as explicit escape hatches.

### 3.3 Image generation

| Option | Cost | Quality | Speed |
|---|---|---|---|
| **fal.ai** (FLUX.1 / SD3) | ~$0.01-0.05/image | Excellent | 2-5s |
| **Replicate** | ~$0.002-0.02/image | Variable | 5-15s |
| **Together AI** | ~$0.01/image | Good | 3-6s |
| Self-host Flux.1-dev FP8 | $0 ongoing, ~12GB VRAM | Excellent | 4-8s |
| Self-host SDXL Turbo | $0, ~8GB VRAM | Good | 1-2s |

**Recommendation:** fal.ai managed for Phase D start; self-host when
volume justifies the VRAM. **Self-host blocked by current GPU
constraints** (only 19GB headroom on Alex1; Flux-dev wants 12-20GB).

**Dep impact:** `httpx` only for managed.

### 3.4 Voice / STT

| Option | Cost | Quality | Languages |
|---|---|---|---|
| **Local whisper-large-v3** | $0 electricity | Very good | 99 incl RU |
| OpenAI Whisper API | $0.006/min | Same quality | 99 |
| Deepgram | $0.004/min | Excellent | 30+ |
| Google STT | $0.024/min | Very good | 100+ |

**Recommendation:** self-host Whisper large on Alex2 spare VRAM.
Requires `faster-whisper` + `ffmpeg`.

### 3.5 TTS

| Option | Cost | Quality (RU) |
|---|---|---|
| **Kokoro-82M ONNX** self-host | $0 | Decent |
| **XTTSv2** self-host | $0 (~5GB VRAM) | Very good, voice-clonable |
| OpenAI TTS | $0.015/1k chars | Excellent |
| ElevenLabs | $0.18/1k chars | Best, voice-cloning |
| Silero TTS (Russian-specialist) | $0 CPU | Very good RU specifically |

**Recommendation for RU primary:** Silero TTS (CPU, specialised on
Russian). Very lightweight (~100MB model). Dep: `torch` CPU build
(~200MB) + `silero` (~100MB). Option B: XTTSv2.

### 3.6 Web scraping (enhancement)

Current: SearXNG + Jina Reader.

| Enhancement | Cost | When |
|---|---|---|
| Browserless.io / ScrapingBee (JS render) | $50-200/mo | If lots of queries fail on JS-rendered pages |
| Playwright self-host | $0 | 300MB dep, adds attack surface |
| Firecrawl | $29/mo starter | Alt to Jina |

Dep: optional, wait for observed failures.

### 3.7 Observability (if we go deep)

- LangSmith / LangFuse for LLM tracing. $0-$100/mo.
- Current: structlog + prometheus — **sufficient for now.**

---

## 4. Model weights — what to download

Ordered by priority (matching Track 5 phase):

### 4.1 Phase B-C models (no new weights)

Most P0/P1 agents reuse current models. Zero new downloads.

### 4.2 Phase D models

| Model | Size | VRAM | Purpose | Download from |
|---|---|---|---|---|
| **Qwen2.5-VL-7B-Instruct** | ~15GB | ~10GB | Vision | huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct |
| **Whisper-large-v3** (ct2) | ~3GB | ~6GB | STT | huggingface.co/Systran/faster-whisper-large-v3 |
| **Silero TTS ru_v4** | ~100MB | CPU | RU TTS | github.com/snakers4/silero-models |
| Optional: **FLUX.1-dev** (FP8) | ~12GB | ~12GB | Image gen | blocked by VRAM; use fal.ai instead |

**Disk:** ~20GB total. Well within 11TB /data.

### 4.3 Phase F optional model upgrades

| Model | Size | Impact |
|---|---|---|
| **Qwen3.6-72B-A22B-NVFP4** | ~45GB | Reasoning 35B → 72B; need 2nd GPU |
| **Qwen3-Coder-480B** | 280GB | Outrageous; only on huge cluster |

### 4.4 Managed alternatives (no download)

- **fal.ai** / **Replicate** for image gen
- **Groq** for fast inference (they host Qwen, Llama)
- **Together AI** for various
- **Anthropic / OpenAI / Google APIs** for premium fallback

---

## 5. New docker-compose services proposed

### 5.1 Phase B additions (MVI)

**`vllm-vision`** (Phase D actually, but plan now):
```yaml
vllm-vision:
  image: vllm/vllm-openai:cu130-nightly
  runtime: nvidia
  environment:
    VLLM_MODEL: Qwen/Qwen2.5-VL-7B-Instruct
  command: --max-model-len 32768 --gpu-memory-utilization 0.10
  networks: [kus-internal]
```
VRAM: ~10GB (fits in Alex1 spare).

**`whisper`** (Phase D):
```yaml
whisper:
  image: ghcr.io/stt-whisper/faster-whisper-server:latest
  environment:
    WHISPER_MODEL: large-v3
  profiles: ["voice"]
  networks: [kus-internal]
```
Runs on Alex2 or Alex1 CPU (large-v3 can do CPU inference at ~0.3x realtime).

**`sandbox-manager`** (new, Phase B):
A proxy that talks to e2b.dev and mediates sandbox lifecycle per user session. ~100 lines of code; tiny footprint.

**`langfuse`** (optional, tracing):
If we want LLM request tracing during rollout.

### 5.2 Potential new services brainstorm

- `playwright-browser` — headless browser for JS-heavy scraping
- `tesseract-ocr` — OCR fallback
- `qdrant` / `chromadb` — alternative vector DB (NOT needed; pgvector works)
- `ollama` — alternative LLM server (NOT needed; vLLM is better)
- `weaviate` — vector + graph (NOT needed)
- `neo4j` — knowledge graph (the vault IS already a graph via wikilinks; skip)
- `tts-server` — standalone TTS service
- `minio` — S3-compatible object store for uploaded files

### 5.3 Network + security

- All agent subsystems inside `kus-internal` docker network.
- Code sandbox egress: BLOCKED by default (e2b handles this; if self-host, firewall rules).
- File upload size limit: 25MB (Telegram max).
- Per-user rate limits on expensive tools (code exec, image gen).

---

## 6. Postgres migrations

### 6.1 Phase B additions

| Migration | Purpose |
|---|---|
| `0015_uploaded_files` | Store user-uploaded docs (metadata, storage path, TTL) |
| `0016_agent_runs` | Log multi-agent orchestration runs (for observability) |
| `0017_memory_tool_entries` | bio-style persistent preferences (key-value, embedding) |

### 6.2 Phase C additions

| Migration | Purpose |
|---|---|
| `0018_skill_invocations` | Track which skills were hydrated (eval tool) |
| `0019_subagent_runs` | Per-sub-agent budget accounting |

### 6.3 Phase D additions

| Migration | Purpose |
|---|---|
| `0020_voice_transcriptions` | Cache Whisper outputs (avoid re-STT) |
| `0021_image_attachments` | User-uploaded images |

Total: 7 migrations over 3 phases. All additive; no destructive changes.

---

## 7. Redis keyspace expansions

| Prefix | Purpose |
|---|---|
| `agent_state:{user}:{agent_id}` | Ongoing multi-turn agent state |
| `sandbox:{user}:{session_id}` | Active sandbox handles |
| `upload:{user}:{file_id}` | File upload temp metadata |
| `plan:{user}:{turn_id}` | Ongoing plan (if planner output is ephemeral) |
| `skill_match_cache:{message_hash}` | Cache skill matches |

No schema concerns — Redis is schemaless. Just document TTLs.

---

## 8. Compatibility matrix — Python 3.14

Concerning packages and their py3.14 status as of 2026-04-23:

| Package | Earliest py3.14 wheel | Status |
|---|---|---|
| pandas | 2.2.3 | ✅ Installed ecosystem ready |
| matplotlib | 3.9.2 | ✅ OK |
| scipy | 1.14.1 | ✅ OK |
| Pillow | 10.4.0 | ✅ OK |
| python-docx | 1.1.2 | ✅ (pure Python) |
| python-pptx | 0.6.23 | ✅ (pure Python) |
| faster-whisper | 1.0.3 | ⚠️ Wheels through 3.13; needs source build |
| openai-whisper | (source) | ⚠️ Requires torch; torch has 3.14 wheels as of 2.5+ |
| torch | 2.5.0+ | ✅ (with cu130/cu131) |
| transformers | 4.45.0+ | ✅ |
| opencv-python-headless | 4.10.0 | ✅ |
| ffmpeg-python | 0.2.0 | ✅ |
| tree-sitter-languages | | ⚠️ Check before adding |
| playwright | 1.48.0+ | ✅ |
| python-frontmatter | 1.1.0 | ✅ (pure Python) |

**Action:** before any install, pin versions tested on py3.14.

**Mitigation:** if a library lacks py3.14 wheels, use Docker
microservice instead of in-bot import. E.g., `whisper-service` as
its own container avoids the bot container having torch.

---

## 9. Installation plan (phased)

### 9.1 Phase A (week 1-2) — prompt parity

No new deps.

### 9.2 Phase B1 (week 3) — Code sandbox

**Python:**
- `httpx` already installed (client for e2b API).

**Env var:**
- `E2B_API_KEY=<key>`

**Code:** new tool `code_exec` that talks to e2b.

**Test:** 1 e2b account → ~$0.006/turn average.

### 9.3 Phase B2 (week 4-5) — File parser

**apt-get (host / build):**
```
apt-get install -y \
    poppler-utils \
    libmagic1 \
    fonts-noto-cjk \
    fonts-liberation
```

**Python (add to pyproject.toml):**
```
python-docx>=1.1
python-pptx>=0.6
python-magic>=0.4
chardet>=5.2
markdown>=3.7
beautifulsoup4>=4.12
```

~8MB total.

**Dockerfile:** extend bot + api-v1 images with apt-get lines.

### 9.4 Phase B3 (week 6) — Memory tool

**Postgres migration:** `0017_memory_tool_entries`.
**Python:** none new.
**Code:** tool schema + executor.

### 9.5 Phase B4 (week 6) — Skills hydration

**Python:** optional `python-frontmatter`.
**Disk:** create `/opt/kyc/skills/` with 5 initial .md files.
**Code:** 1 import + 10-line wiring in handlers.

### 9.6 Phase C (week 7-10) — Sub-agents + data analyst

**Python (add):**
```
pandas>=2.2
matplotlib>=3.9
scipy>=1.14
Pillow>=10.4
```
~100MB total.

**Code sandbox:** reuses B1.

**Sub-agent framework:** pure Python, `asyncio`. No new deps.

### 9.7 Phase D (month 3-4) — Multimodal

**New compose services:** `vllm-vision`, `whisper`.

**Model weights downloads:**
```
huggingface-cli download Qwen/Qwen2.5-VL-7B-Instruct
huggingface-cli download Systran/faster-whisper-large-v3
```

**System (for whisper host — Alex2):**
```
apt-get install -y ffmpeg
```

**Python:**
- `Pillow` (already in Phase C)
- Optional: `soundfile`, `ffmpeg-python`

### 9.8 Phase E (month 5-6) — Web UI + Artifacts

**Services:** activate `open-webui` (already in compose).

**Dep additions minimal** — openwebui is a full-fat image.

---

## 10. Brainstorm — interesting additions not in the core roadmap

### 10.1 Model Context Protocol (MCP)

Claude pioneered MCP — a standard for exposing tools + resources via
a server that any MCP client can connect to. Hundreds of MCP servers
exist (github, slack, postgres, google-drive, filesystem, etc.).

**Why interesting for KYCai:**
- Run MCP servers that expose: vault, email, calendar, etc.
- KYCai agents connect to MCP servers same way Claude does.
- Opens up huge ecosystem of pre-built integrations.

**Deps to add:**
- `mcp` Python SDK (~5MB, official Anthropic client/server lib)
- Optional: `fastmcp` community wrapper

**Cost:** ~1 week to prototype one MCP bridge (e.g., vault over MCP).
**Impact:** enables future Claude-Desktop-style integrations.

### 10.2 LangChain / LlamaIndex community tools

Not recommended as frameworks, but individual utilities:

- `langchain-community` has 100+ tool integrations ready
- `llama-index` has great document parsers
- Can cherry-pick (e.g., `unstructured` for document parsing)

**Risk:** version churn, heavy deps if you pull the whole thing.
**Verdict:** skip framework, use specific small packages like
`unstructured-client` if needed.

### 10.3 Document parsing: `unstructured`

- `unstructured` (by Unstructured Technologies) — one-call PDF/DOCX/
  HTML parser with structure preservation
- Heavy dep (~200MB + many system packages)
- Better at preserving tables and headers than pypdf
- Alternative: `docling` (IBM) — newer, Apache-licensed

**Verdict:** evaluate after Phase B2 if pypdf falls short.

### 10.4 Structured output / constrained generation

- `outlines>=0.1` — JSON/regex-constrained LLM output
- `instructor>=1.6` — Pydantic-typed LLM responses
- `marvin` — similar

**Why useful:** agents that must return JSON (planner, critic, fact-
checker) benefit from guaranteed schema compliance.

**Dep cost:** ~5-20MB each.

**Verdict:** `outlines` is 80% of the value. Add in Phase C.

### 10.5 Evaluation / observability

- `langfuse` — LLM observability (traces, datasets, evals). Self-
  hostable. Very useful during rollout.
- `ragas` — RAG evaluation metrics.
- `promptfoo` — CI for prompts.
- `deepeval` — LLM unit testing.

**Verdict:** optional Phase C when we have many agents to debug.

### 10.6 Voice / audio

- `pydub` — audio cutting/mixing (simpler than ffmpeg-python)
- `silero-vad` — voice activity detection (for realtime voice later)
- `piper-tts` — super-fast CPU TTS (ONNX)

### 10.7 Knowledge graph (if vault scales)

- `networkx` — pure-Python graph algos (~10MB)
- `pyvis` — interactive graph viz (~5MB)
- `graphrag` (Microsoft) — LLM-augmented knowledge graph construction

**Why useful:** "draw me a graph of how my notes on X connect to Y"
is a distinctive feature Claude/GPT don't have.

### 10.8 Fine-tuning / training infrastructure

Only if Phase F:
- `peft` — LoRA training
- `trl` — PPO / DPO
- `accelerate` — multi-GPU training
- `bitsandbytes` — 4/8-bit quant

Needs cluster access (H100s) — rent on-demand.

### 10.9 UI libraries (if Web UI phase)

- `open-webui` (already in compose) — full chat UI
- `streamlit` — quick prototypes
- `gradio` — HF-style demos
- `litestar` / `starlette` — lightweight backends

### 10.10 Specialty agents — interesting extras

- **`youtube-transcript-api`** — pull YouTube captions (~500KB)
- **`feedparser`** — RSS/Atom for content agents
- **`icalendar`** — calendar file generation
- **`slack-sdk` / `discord.py` / `python-telegram-bot`** — additional channels
- **`crewai`** / **`autogen`** — multi-agent frameworks (NOT RECOMMENDED but good reference reading)
- **`llamabot`** — thin LLM-as-bot abstraction
- **`sqlmodel`** — Pydantic + SQLAlchemy (we already have SQLAlchemy, skip)

### 10.11 Self-hosted alternative inference engines

Not needed now but good to know:

- **sglang** — alternative to vLLM, sometimes faster
- **TensorRT-LLM** — NVIDIA official, hardest to set up
- **Triton Inference Server** — NVIDIA multi-framework
- **lmdeploy** — from OpenMMLab, competitive perf

We stay on vLLM; this is fine.

### 10.12 Crazy ideas

Things worth mentioning even if unlikely:

- **Local DB agent**: `sqlite` sandboxed — user can "ask my local DB."
- **Browser agent**: Playwright + LLM steering (like Claude in Chrome)
- **Voice-first companion**: always-on, wake-word activated
- **Scheduled agent** ("wake me up every Sunday with my week summary")
- **Multi-device sync agent** (one vault synced across 3 devices)
- **Spoken-name phonetic handling** (for voice output of Russian names)
- **Video understanding** — Qwen2.5-VL supports short video clips

Brain-dumped; evaluate later.

---

## 11. Security / hardening considerations

Every new dep is a supply-chain risk. Best practices:

1. **Pin exact versions** in pyproject.toml, not `>=`.
2. **Keep a `pip-audit` job** in CI (~10s, warns on CVEs).
3. **Sandbox code exec** — even trusted libs can have RCE bugs.
4. **Review each dep's maintainer** — avoid single-maintainer libs
   unless necessary.
5. **Monitor for new CVEs** via Dependabot / Renovate.
6. **Minimum permissions** — don't give bot container root.
7. **Network egress policy** — deny by default from sandbox.
8. **Secret rotation** — every new managed-service API key.

---

## 12. Dependency summary — the shopping list

### 12.1 Must-install for Phase B (MVI)

```
# pyproject.toml
python-docx>=1.1
python-pptx>=0.6
python-magic>=0.4
chardet>=5.2
markdown>=3.7
beautifulsoup4>=4.12
python-frontmatter>=1.1
```

```
# apt-get (Dockerfile)
poppler-utils
libmagic1
fonts-noto-cjk
fonts-liberation
```

**Infra:**
- e2b.dev account + API key

### 12.2 Add for Phase C

```
# pyproject.toml
pandas>=2.2
matplotlib>=3.9
scipy>=1.14
Pillow>=10.4
outlines>=0.1
```

### 12.3 Add for Phase D

```
# pyproject.toml (voice only — vision is a separate vLLM container)
soundfile>=0.12
faster-whisper>=1.0   # may need source build on py3.14
silero>=0.4
```

```
# apt-get (Dockerfile for voice service)
ffmpeg
```

**Models to download:** Qwen2.5-VL-7B, whisper-large-v3, Silero TTS ru_v4.

**New services:** vllm-vision, whisper.

### 12.4 Later (Phase F / exploration)

```
mcp                 # Model Context Protocol client/server
langfuse            # observability
ragas               # RAG evaluation
tree-sitter-languages  # code parsing
playwright          # JS-rendered browsing
unstructured        # advanced doc parse
networkx + pyvis    # vault graph viz
peft + trl          # LoRA training infrastructure
```

### 12.5 Probably skip

```
crewai / autogen       — multi-agent frameworks (raw asyncio wins)
chromadb / qdrant       — pgvector is fine
ollama                  — vLLM is better for our stack
langchain / llama-index — framework-lock concerns
opencv-python            — heavy; Pillow suffices
```

---

## 13. Final shopping list (consolidated)

**New Python packages to add (pyproject.toml):**

Phase B (6 essentials):
- python-docx, python-pptx, python-magic, chardet, markdown,
  beautifulsoup4

Phase C (5 data-analyst / pre-vision):
- pandas, matplotlib, scipy, Pillow, outlines

Phase D (3 voice-specific):
- soundfile, faster-whisper, silero

Optional (across phases):
- python-frontmatter (easier skills parsing)
- mcp (Model Context Protocol — future-proofing)
- ragas (when we evaluate RAG)
- langfuse (observability during rollout)

**Total new Python deps: ~15 packages.**

**Apt-get additions (Dockerfile):**
- poppler-utils, libmagic1, fonts-noto-cjk, fonts-liberation, ffmpeg

**Total: 5 system packages.**

**New docker-compose services: 2**
- vllm-vision (Phase D)
- whisper (Phase D)

**Postgres migrations: 7 over 3 phases**
- 0015 uploaded_files, 0016 agent_runs, 0017 memory_tool,
  0018 skill_invocations, 0019 subagent_runs, 0020 voice_transcriptions,
  0021 image_attachments

**External managed services: 1-3**
- e2b.dev (code execution) — REQUIRED for MVI
- fal.ai (image gen) — OPTIONAL Phase D
- Deepgram / ElevenLabs (voice managed) — OPTIONAL fallback

**Model weight downloads:**
- Qwen2.5-VL-7B (~15GB)
- whisper-large-v3 (~3GB)
- Silero TTS ru_v4 (~100MB)

**Total: ~20GB of new model weights** — negligible against 11TB free.

---

## 14. Estimated timeline to get ALL deps in place

Not code — just dependency groundwork:

| Phase | Dep work time | Hands-on |
|---|---|---|
| Phase B deps | ~2 hours | edit pyproject, Dockerfile, rebuild |
| Phase C deps | ~1 hour | add to pyproject, rebuild |
| Phase D deps + models | ~4 hours | download models, configure new services |

**Dependency work total: ~1 day** (one sitting with a coffee).
**Code work: separate 9-11 weeks** from Track 5 roadmap.

---

## 15. Summary

**Good news:** 80% of what we need is either already installed
(pypdf, openpyxl, numpy, tiktoken, pgvector, trafilatura) or is 1-2
small pip installs away (python-docx, pandas, Pillow). **The
dependency surface is smaller than I feared.**

**Medium news:** Phase D (multimodal) is the biggest dependency
cliff — requires Qwen2.5-VL weights, Whisper + ffmpeg, and
potentially Silero TTS. Still fits on 20GB disk and Alex1's 19GB
spare VRAM.

**Bad news:** Python 3.14 is bleeding-edge; 1-2 of the ML libraries
(particularly faster-whisper) may require source builds or docker
microservice isolation rather than in-bot imports.

**Opportunities in the brainstorm:** MCP is the sleeper pick —
~1 week to connect to the entire MCP ecosystem. `outlines` for
constrained generation would de-flake the planner/critic agents.

**Operator action:** nothing until post-trip. When back:
1. Decide e2b vs alternative code sandbox.
2. Decide managed voice/image gen vs self-host.
3. Approve dep additions in batches per phase.
4. Rebuild images per phase (no production risk; compose up -d).

---

## 16. References

- Current pyproject.toml: [/opt/kyc/pyproject.toml](../../pyproject.toml)
- Current Dockerfiles: [/opt/kyc/Dockerfile*](../..)
- Track 5 phase plan: [05-indistinguishability-roadmap.md](05-indistinguishability-roadmap.md)
- Track 6 agent catalog: [06-agent-catalog-full-audit.md](06-agent-catalog-full-audit.md)
- e2b.dev docs: https://e2b.dev/docs
- MCP spec: https://modelcontextprotocol.io
- fal.ai docs: https://fal.ai/docs
- Silero TTS: https://github.com/snakers4/silero-models
- Qwen2.5-VL: https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct
