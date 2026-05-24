# Phase 7 — Full Production Stack Migration Brief

**3 phases, 24 atomic commits, ~40-60 hours Claude Code autonomous work**

**Phases должны идти в порядке:**
- **Phase 7A** — Replace Jina.ai with self-hosted stack (экономит $$$ сразу)
- **Phase 7B** — Migrate to HauhauCS Qwen3.6 + huihui Coder stack (uncensored upgrade)
- **Phase 7C** — Auto-routing с bge-m3-zeroshot + tier enforcement (unified UX)

**Rule: одна phase закрывается 100% прежде чем следующая.** Если context budget not enough — остановиться на границе phase с honest partial report.

---

## Deep research summary — Jina replacement options

### 🥇 **jinaai/ReaderLM-v2** — сама модель которую Jina использует
- URL: `https://huggingface.co/jinaai/ReaderLM-v2`
- **1.5B params**, based on Qwen2.5-1.5B-Instruct
- **512K tokens** combined input/output context
- **29 languages** including Russian (native)
- **Open weights** (Apache-2.0)
- **Outperforms** Qwen2.5-32B и Gemini2-flash на HTML-to-markdown tasks
- VRAM: ~3GB FP16, ~1.5GB FP8, ~750MB Q4_K_M
- **Это ТА ЖЕ модель что за API Jina** — self-host и платить не нужно

### 🥈 **unclecode/crawl4ai** — полноценный web crawler с Playwright
- URL: `https://github.com/unclecode/crawl4ai`
- **Apache-2.0**, 58k+ GitHub stars
- Docker deployment + playground на `:11235/playground`
- **Handles JS-heavy sites** (Next.js, React SPA) через headless Chromium
- Anti-bot detection, shadow DOM, proxy support
- Integrates с любым LLM via LiteLLM (pluggable LLM-based extraction)
- **Self-hosted = $0 per-page costs**

### 🥉 **Firecrawl** — similar to Crawl4AI но **AGPL-3.0**
- URL: `https://github.com/firecrawl/firecrawl`
- 90k+ stars, но **AGPL copyleft** = может быть проблемой для коммерческого SaaS (обязан open-source твой код)
- **НЕ рекомендую из-за лицензии**

### Trafilatura (уже в stack) — остаётся как fast first-try
- Быстро (10ms), работает на 60% static HTML sites
- Не работает с JS-heavy sites → кacкад: trafilatura → crawl4ai → readerlm-v2

### Рекомендуемый каскад вместо Jina

```
User query → SearXNG (уже есть) → top 5 URLs
  ↓
  Try 1: Trafilatura (10ms, works 60% cases)
  ↓ (if failed)
  Try 2: Crawl4AI + Playwright (2-5s, works 95% cases, JS rendering)
  ↓ (if markdown "dirty")
  Try 3: ReaderLM-v2 cleanup (1-2s, LLM-powered final polish)
  ↓
  Clean markdown → LLM context
```

**Cost:** 0 API calls, только электричество.

---

## Phase 7A — Replace Jina.ai (8 commits)

**Goal:** Убрать зависимость от JINA_API_KEY. Self-hosted stack работает на Alex2.

### Current state
```python
# Existing jina_fetch.py uses r.jina.ai API with JINA_API_KEY
# Fallback chain: searxng → jina → trafilatura
```

### Target state
```python
# New fetch chain: searxng → trafilatura → crawl4ai → readerlm-v2
# JINA_API_KEY можно убрать из env (но оставить config для emergency fallback)
```

### Commits

**Commit 1: `feat(fetch): add crawl4ai Docker service on Alex2:11235`**
- Docker-compose entry `crawl4ai` image pinned на `unclecode/crawl4ai:0.8.5` (stable, Apache-2.0, не 0.8.0 которая была security compromise)
- Health check на `/health`
- Port 11235 exposed локально
- Environment: `PLAYWRIGHT_HEADLESS=true`, `CACHE_ENABLED=true`
- Volume для playwright browser cache (persistent)
- Resource limits: 4GB RAM, 2 cores (Playwright прожорлив)
- **Acceptance:** `curl http://alex2.local:11235/health` → 200 OK; playground работает на `:11235/playground`

**Commit 2: `feat(fetch): deploy ReaderLM-v2 on Alex2:8083 via llama.cpp`**
- Download `jinaai/ReaderLM-v2-GGUF` (Q5_K_M, ~1.2GB)
- Новый llama-server container для ReaderLM-v2, порт 8083
- `--embedding false` (это NOT embedding model)
- `-c 524288` (512K context для длинных HTML)
- `-ngl 99` (all layers на GPU)
- **Acceptance:** `curl http://alex2.local:8083/v1/chat/completions` принимает raw HTML в user message, возвращает clean markdown. Benchmark: Hacker News frontpage → Markdown за <3 секунды.

**Commit 3: `feat(fetch): Crawl4AI client wrapper в src/kycai/tools/crawl4ai_client.py`**
- Функция `fetch_markdown(url: str, timeout=30) -> str`
- Async httpx call → `http://alex2.local:11235/crawl`
- Парсит response, возвращает `markdown` field
- Retry logic: 2 attempts с exponential backoff
- Metrics: `kycai_crawl4ai_fetch_seconds`, `kycai_crawl4ai_failures_total`
- **Acceptance:** unit test с mock HTTP response + integration test на реальный URL (httpbin.org)

**Commit 4: `feat(fetch): ReaderLM-v2 client wrapper в src/kycai/tools/readerlm_client.py`**
- Функция `html_to_markdown(html: str, max_tokens=32768) -> str`
- System prompt согласно ReaderLM-v2 docs (no prefix needed, plain HTML input)
- LiteLLM call через `readerlm` alias (добавить в litellm_config.yaml)
- Metrics: `kycai_readerlm_latency_seconds`
- **Acceptance:** unit test + integration: дать messy HTML (типа HackerNews) → получить clean markdown с нормальной структурой

**Commit 5: `refactor(fetch): replace jina in fetch_chain с trafilatura→crawl4ai→readerlm каскадом`**
- Новый `src/kycai/tools/web_fetch.py` с функцией `fetch_clean_content(url)`:
  ```python
  # 1. Try trafilatura (fast)
  content = trafilatura.extract(requests.get(url).text)
  if content and len(content) > 200:
      return content
  
  # 2. Try Crawl4AI (JS rendering)
  markdown = crawl4ai_client.fetch_markdown(url)
  if markdown and len(markdown) > 200:
      return markdown
  
  # 3. Last resort: raw HTML → ReaderLM-v2
  raw_html = requests.get(url).text
  markdown = readerlm_client.html_to_markdown(raw_html)
  return markdown
  ```
- Удалить `src/kycai/tools/jina_fetch.py` (backup в git history)
- Update imports во всех местах (web_search pipeline, memory, etc)
- **Acceptance:** grep -r "jina" показывает только env var references (removed usage)

**Commit 6: `feat(ops): make JINA_API_KEY optional, add CRAWL4AI_URL env`**
- `config.py`: `JINA_API_KEY: str | None = None` (было required)
- New env: `CRAWL4AI_URL`, `READERLM_URL`
- Docker-compose добавляет новые сервисы dependencies
- `.env.example` обновлён
- **Acceptance:** bot стартует без JINA_API_KEY, web search работает

**Commit 7: `test(fetch): integration tests для replacement stack`**
- Test case 1: простая статья на хабре → trafilatura handles it
- Test case 2: React SPA сайт → trafilatura fails → crawl4ai handles
- Test case 3: HTML с inline JavaScript → crawl4ai output dirty → readerlm cleans
- Test case 4: 404 / timeouts → graceful fallback до emergency jina (если still configured) или empty response
- **Acceptance:** все тесты green, P95 end-to-end latency < 5s

**Commit 8: `docs(fetch): README + migration notes + operational playbook`**
- README.md: архитектурная диаграмма нового stack
- Migration notes: что делать если Crawl4AI сломался (rollback via env flag)
- Playbook: как restart ReaderLM-v2 если OOM, как дебажить Playwright failures
- Cost comparison: Jina (было $$/month) vs self-hosted (только electricity)
- **Acceptance:** README прочитан вручную, инструкции ясные

### Phase 7A acceptance criteria
- ✅ JINA_API_KEY **НЕ нужен** для нормальной работы
- ✅ Web search/fetch работает без изменений для user
- ✅ All 141+ tests + 36 eval tests green
- ✅ P95 fetch latency <= current (или better с caching)
- ✅ Grafana dashboard показывает crawl4ai + readerlm metrics
- ✅ Phase 7A complete report написан

---

## Phase 7B — Model stack migration (8 commits)

**Goal:** Заменить текущий censored Qwen3-Coder + дубликаты Qwen3.6-35B на uncensored HauhauCS Qwen3.6 + huihui Coder abliterated + 9B light + embedding.

### Current state (censored/mixed)
```
Alex1:
  sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4  (29GB)
  Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8                    (38GB) ← censored
Alex2:
  Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF Q4   (21.4GB)
```

### Target state (fully uncensored + embedding)
```
Alex1:
  HauhauCS/Qwen3.6-35B-A3B-Uncensored-HauhauCS-Aggressive  (~35GB FP8)
  huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated (~30GB FP8)
Alex2:
  huihui-ai/Huihui-Qwen3.5-9B-abliterated                   (~7GB Q5)
  Qwen/Qwen3-Embedding-0.6B                                 (~1GB Q8)
```

### Commits

**Commit 1: `feat(models): download new models to cache (background, no traffic change)`**
- Скрипт `scripts/download_new_models.sh`:
  - `huggingface-cli download HauhauCS/Qwen3.6-35B-A3B-Uncensored-HauhauCS-Aggressive` в `/models/`
  - `huggingface-cli download huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated`
  - `huggingface-cli download huihui-ai/Huihui-Qwen3.5-9B-abliterated-GGUF` (Q5_K_M)
  - `huggingface-cli download Qwen/Qwen3-Embedding-0.6B-GGUF` (Q8_0)
- Run в `tmux` или `screen` background session
- Total download: ~40GB на Alex1, ~9GB на Alex2 (bandwidth-зависит, ~1-3 hours)
- **Acceptance:** `ls /models/` показывает все 4 новые модели, старые нетронуты

**Commit 2: `feat(models): deploy HauhauCS heavy на Alex1 port 8002 (new)`**
- Docker-compose новый сервис `vllm-heavy-new` на порту 8002 (current heavy на 8000 остаётся)
- Config:
  ```yaml
  vllm-heavy-new:
    image: vllm/vllm-openai:cu130-nightly
    environment: CUDA_VISIBLE_DEVICES=0
    command: >
      --model HauhauCS/Qwen3.6-35B-A3B-Uncensored-HauhauCS-Aggressive
      --port 8002 --max-model-len 65536 --gpu-memory-utilization 0.40
      --reasoning-parser qwen3 --enable-prefix-caching
      --served-model-name heavy-new
      --quantization fp8
  ```
- `gpu-memory-utilization=0.40` tight но new model не мешает старой `heavy` на 0.48 (total 88%, headroom ok)
- **Acceptance:** `curl http://alex1.local:8002/v1/chat/completions -d '{"model":"heavy-new","messages":[{"role":"user","content":"привет"}]}'` возвращает uncensored response

**Commit 3: `feat(models): deploy huihui Coder abliterated на Alex1 port 8003 (new)`**
- Аналогично: `vllm-coder-new` на 8003
- `--enable-auto-tool-choice --tool-call-parser qwen3_coder`
- `gpu-memory-utilization=0.08` (tight fit с heavy-new + старыми)
- **WARNING:** этот commit может быть нестабильным потому что 4 vLLM процесса на одной GPU = VRAM pressure. Если OOM → skip commit, перейти сразу к commit 5 (decom old first).
- Alternative path (если OOM): сначала сделать commit 5 (kill old heavy+coder), потом commit 2+3 (deploy new).
- **Acceptance:** new coder отвечает, tool calling работает через curl с `tools=[{...}]` payload

**Commit 4: `feat(models): deploy 9B + embedding на Alex2 ports 8082, 8083`**
- llama-server 9B abliterated на 8082 (reuse port if old chat model будет убита)
- llama-server Qwen3-Embedding-0.6B на 8083 (wait — **CONFLICT с Phase 7A commit 2** который использует 8083 для ReaderLM-v2!)
- **FIX:** использовать port 8084 для embedding, 8083 остаётся ReaderLM-v2
- Update plan: ports на Alex2 → 8080 light, 8081 embedding (old), 8083 readerlm (phase 7A), 8084 embedding (new) 
- Upon commit 5, переместить light на новый 8082, убить старый 8080
- **Acceptance:** оба сервиса отвечают, embeddings возвращают 1024-dim vectors

**Commit 5: `refactor(litellm): switch routing в config с old portов на new ports`**
- litellm_config.yaml: обновить `api_base` для heavy, coder, light, embedding
- Старые модели ещё работают (graceful transition)
- Apply config: `litellm --config update`
- **Acceptance:** все 4 модели отвечают через LiteLLM на virtual keys. End-to-end test: Telegram bot sends `/think почему солнце жёлтое` → ответ от нового heavy → visible в LiteLLM logs с model="heavy", routed на :8002

**Commit 6: `chore(models): decommission old models (kill old vLLM/llama.cpp processes)`**
- `docker compose stop vllm-heavy-old vllm-coder-old llama-cpp-old-chat`
- Wait 30s, verify no traffic on old ports
- `docker compose rm -f`
- Free up VRAM: старые вытягивались 29+38+21=88GB Alex1 + 21GB Alex2. После decom Alex1 free ~10GB, Alex2 free ~20GB → headroom восстановлен.
- **Acceptance:** `nvidia-smi` на Alex1 показывает ~70GB used (не 88GB), Alex2 аналогично. All 141+ tests still green.

**Commit 7: `refactor(models): rename ports to canonical (8000, 8001, 8080, 8084)`**
- Move new services от temp ports (8002, 8003, 8082) на canonical (8000, 8001, 8080)
- Update litellm_config.yaml соответственно
- Final port layout:
  ```
  Alex1:
    8000: heavy (HauhauCS)
    8001: coder (huihui)
  Alex2:
    8080: light (huihui 9B)
    8083: readerlm (phase 7A)
    8084: embedding (Qwen3-Embed)
  ```
- **Acceptance:** все endpoints respond на canonical ports

**Commit 8: `docs(models): update README + benchmark re-run`**
- README обновлённая model matrix
- Run Phase 6A eval pipeline → honest accuracy baseline на новом stack
- Compare: old 70% → new X%. If drop > 5pp → investigation, perhaps roll back with rationale.
- **Acceptance:** eval report сохранён, README актуален, 141+ tests green

### Phase 7B acceptance criteria
- ✅ All old models decommissioned (old vLLM/llama.cpp processes stopped)
- ✅ New 4-model stack работает (heavy, coder, light, embedding)
- ✅ Phase 6A eval accuracy >= baseline-5pp (if worse → rollback)
- ✅ 141+ tests + 36 eval tests green
- ✅ README и docs отражают новый state
- ✅ Phase 7B complete report

---

## Phase 7C — Auto-routing с bge-m3 (8 commits)

**Goal:** пользователь никогда не выбирает модель. System auto-routes по content + tier.

### Dependencies
- Phase 7B должна быть COMPLETE (модели в новых именах)
- Virtual keys in LiteLLM должны иметь `tier` metadata field

### Commits

**Commit 1: `feat(router): deploy bge-m3-zeroshot-v2.0 service on Alex2:8085`**
- Standalone FastAPI service
- Dockerfile:
  ```
  FROM python:3.11-slim
  RUN pip install fastapi uvicorn transformers torch
  COPY router_service.py /app/
  CMD uvicorn router_service:app --host 0.0.0.0 --port 8085 --workers 2
  ```
- Model: `MoritzLaurer/bge-m3-zeroshot-v2.0` (1.14GB download)
- Endpoints:
  - `POST /route` → `{category, confidence, all_scores}`
  - `GET /health`
  - `GET /metrics` (Prometheus)
- VRAM ~2GB на Alex2 (comfortable с 9B light + embedding + readerlm)
- **Acceptance:** `curl localhost:8085/route -d '{"query":"напиши функцию"}'` возвращает `{"category":"code","confidence":0.94,...}`

**Commit 2: `feat(router): AutoRouterHook в src/kycai/routing/auto_router_hook.py`**
- LiteLLM `CustomLogger` subclass с `async_pre_call_hook`
- Logic (Level 1→2→3):
  - Level 1: check `/code`, `/think` prefix (explicit)
  - Level 2: call router service :8085
  - Level 3: apply tier enforcement (downgrade chain)
- Tier matrix hardcoded (constants)
- Graceful fallback при router down → tier default
- Thinking mode auto-enable если heavy + classified=reasoning
- Support `X-Auto-Route: false` header для API users
- **Acceptance:** unit tests с mock router → 20+ test cases (RU + EN, all tiers, all categories, edge cases)

**Commit 3: `feat(router): route categories utterances за zero-shot labels на RU+EN`**
- `src/kycai/routing/categories.py`:
  ```python
  CATEGORY_LABELS = {
      "chat": "casual conversation, greeting, or simple everyday question / простой разговор, приветствие, или обычный вопрос",
      "reasoning": "deep analysis, reasoning, or complex multi-step explanation / глубокий анализ, рассуждение, или многошаговое объяснение",
      "code": "programming, code writing, debugging, or software development / программирование, написание кода, отладка, или разработка"
  }
  ```
- **Acceptance:** bilingual labels tested на real queries из Telegram logs

**Commit 4: `feat(litellm): register AutoRouterHook в litellm_config.yaml`**
- `callbacks: ["src.kycai.routing.auto_router_hook.AutoRouterHook"]`
- Environment vars: `ROUTER_URL=http://alex2.local:8085`, `ROUTER_CONFIDENCE_THRESHOLD=0.5`
- Restart LiteLLM container → hook активен
- **Acceptance:** Telegram test: "напиши функцию sort" от test user на tier=chat_30 → LiteLLM logs показывают `classified=code → downgraded=heavy`; actual response from heavy model

**Commit 5: `refactor(telegram): remove legacy /think /code hardcoded routing, keep as hints`**
- Было: в `bot_handlers.py` hardcoded `if "/think" in text: model = "heavy"`
- Стало: команды передаются as-is в query, AutoRouterHook их распознаёт и применяет
- UI changes: убрать "Выберите модель" keyboards (больше не нужно)
- Update `/profile` command: показывать tier, allowed models, rate limits (без выбора модели)
- **Acceptance:** старый user flow работает (/think и /code всё ещё трюкают роутинг), плюс новый auto flow (без команд) тоже работает

**Commit 6: `feat(observability): Prometheus metrics + Grafana dashboard для routing`**
- Metrics (4 штуки):
  - `kycai_routing_decisions_total{tier, classified, final, downgraded}` (Counter)
  - `kycai_routing_confidence` (Histogram, buckets=[0, 0.3, 0.5, 0.7, 0.9, 1.0])
  - `kycai_routing_latency_seconds` (Histogram)
  - `kycai_router_failures_total` (Counter, для alerting)
- Grafana dashboard `routing.json`:
  - Panel 1: Routing distribution per tier (stacked bar, last 24h)
  - Panel 2: Confidence histogram (если много <0.5 → signal для добавления utterances)
  - Panel 3: Downgrade rate per tier (upsell opportunity signal)
  - Panel 4: P95 routing latency (должна быть < 50ms)
- **Acceptance:** метрики visible в Grafana после 50+ real requests

**Commit 7: `test(router): comprehensive integration tests 100+ queries RU+EN`**
- Тест-кейсы:
  - 30 chat queries RU + 30 EN (должны идти в light)
  - 30 reasoning queries RU + 30 EN (heavy с thinking)
  - 30 code queries RU + 30 EN (coder)
  - 20 ambiguous queries (confidence < 0.5 → tier default)
  - 20 tier enforcement cases (downgrade правильно на все 4 tiers)
  - 5 explicit /code /think tests
  - 5 API X-Auto-Route: false tests
  - 5 edge cases: empty query, very long query (>10K chars), injection attempts
- **Acceptance:** 95%+ accuracy на test set, tier enforcement 100% correct

**Commit 8: `docs(router): complete routing documentation + admin playbook`**
- README.md: архитектурная диаграмма, how it works
- ADMIN.md: как добавлять новые routes, как менять tier allowlists
- TROUBLESHOOTING.md: diagnose low confidence, router down scenarios
- Migration notes: для users которые привыкли к /think /code
- **Acceptance:** all docs читабельны, инструкции actionable

### Phase 7C acceptance criteria
- ✅ User никогда не видит выбор модели в UI
- ✅ 95%+ routing accuracy на test set
- ✅ Tier enforcement корректный для всех 4 tiers
- ✅ P95 routing latency < 50ms
- ✅ Backward compat: /think /code работают как hints
- ✅ All 141+ tests + new routing tests green
- ✅ Phase 7C complete report

---

## Общие rules для всех phases

### Safe rollout pattern
Для каждого major change:
1. Deploy **новое** на **другом порту** (не ломает старое)
2. Smoke test через curl + unit tests
3. Switch LiteLLM routing config → traffic перенаправляется постепенно
4. Monitor 10 минут (Grafana errors rate, latency)
5. Если OK → decommission старое
6. Если NOT OK → rollback LiteLLM config, keep новое deployed для debugging

### Commit hygiene (уже знакомые rules)
- Conventional commits: `feat:`, `refactor:`, `docs:`, `test:`, `chore:`
- One concern per commit (atomic)
- Message scope: `feat(fetch):`, `feat(models):`, `feat(router):`
- **All tests must be green после каждого commit** (make test-all)
- Forbidden-zones checks: не трогать `events/`, `mcp/`, `multimodal/`, `temporal/` (они отмечены TODO(phase-7) но для future work)
- Dormant modules не трогать (tools/sandbox.py, tools/voice.py)

### Honest partial > fake complete
Если phase не может быть completed за available context:
- Stop **на границе phase** (не в середине)
- Write complete report: что сделано, что осталось, какие risks
- Leave clear handoff notes для следующей сессии
- Example: "Phase 7A complete (8/8 commits), Phase 7B 3/8 complete (download + deploy новых models done, switch traffic not yet). Next session: start from Phase 7B commit 4."

### Prometheus for every phase
Каждая phase добавляет measurable metrics:
- Phase 7A: crawl4ai, readerlm latency/failures
- Phase 7B: per-model throughput, per-model accuracy (Phase 6A eval)
- Phase 7C: routing decisions, confidence, latency

---

## Expected outcomes

### После Phase 7A (Jina replacement)
- **Cost savings:** **$Jina_month** → $0 (только electricity ~$5/month Alex2 extra load)
- **Privacy:** web content не уходит в third-party (Jina) servers
- **Latency:** может быть выше для JS-heavy sites (+1-2s), но для большинства одинаково или быстрее (trafilatura быстрее Jina API)

### После Phase 7B (model migration)
- **Uncensored:** 0/465 refusals на HauhauCS Qwen3.6 (vs unknown % на текущем Youssofal Heretic)
- **Coder:** теперь abliterated (было censored)
- **Embedding:** available для semantic memory (было не deployed)
- **Concurrent throughput:** unchanged или чуть better (MoE 3B active vs dense 35B)

### После Phase 7C (auto-routing)
- **UX:** user pos ставит вопрос, получает ответ. Не выбирает модель.
- **Monetization signal:** downgrade rate per tier показывает upsell opportunities
- **Tier differentiation:** $30 vs $50 vs $100 теперь визуально justified (разные модели доступны)

---

## Risk assessment

### High risk
- **Phase 7B commit 3 (coder new deployment):** VRAM pressure на Alex1. Mitigation: conditional path — если OOM, decom old first, deploy new после.
- **Phase 7B Phase 6A eval:** может упасть >5pp после abliteration. Mitigation: если drop серьёзный → rollback с указанием в report, flag для human decision на дальнейшие steps.

### Medium risk
- **Phase 7A commit 2 (ReaderLM-v2 OOM на 512K context):** VRAM может не хватить для max context. Mitigation: start с -c 131072 (131K) вместо 524288, upscale только если нужно.
- **Phase 7C commit 4 (LiteLLM hook + 3 model types simultaneously):** edge case where routing breaks старые explicit `/think`/`/code` flows. Mitigation: commit 5 specifically тестирует backward compat.

### Low risk
- **Phase 7A commit 5 (refactor fetch chain):** может сломаться web search temporarily. Mitigation: каждый fallback independently tested commits 3,4 — cascade сам должен работать.
- **Phase 7C commit 8 (docs):** pure documentation, не влияет на runtime.

---

## Environment variables summary (final state after Phase 7)

```bash
# Удалены после Phase 7A
# JINA_API_KEY=jina_xxx   ← больше не нужен

# Добавлены в Phase 7A
CRAWL4AI_URL=http://alex2.local:11235
READERLM_URL=http://alex2.local:8083
# LITELLM_MASTER_KEY, LITELLM_SALT_KEY, LITELLM_DB_PASSWORD — для LiteLLM

# Добавлены в Phase 7C
ROUTER_URL=http://alex2.local:8085
ROUTER_CONFIDENCE_THRESHOLD=0.5

# Остаются (уже есть)
SEARXNG_BASE_URL=http://kyc-searxng:8080
REDIS_URL=redis://kyc-redis:6379/0
TELEGRAM_PROXY_URL=http://host.docker.internal:7890
SEARCH_PROVIDER_ORDER=searxng,brave,ddg,tavily
TOOLS_QUOTA_SEARCH_DAILY=20
TOOLS_QUOTA_FETCH_DAILY=30
TOOLS_QUOTA_ADMIN_DAILY=200
OPENAI_API_BASE=http://litellm:4000
OPENAI_API_KEY=<LiteLLM internal key>
```

---

## Port map (final state)

```
ALEX1 (96GB Blackwell)
  8000 → vLLM heavy (HauhauCS Qwen3.6-35B-A3B)
  8001 → vLLM coder (huihui Qwen3-Coder-30B abliterated)

ALEX2 (24GB RX 7900 XTX)
  8080 → llama.cpp light (huihui Qwen3.5-9B abliterated)
  8083 → llama.cpp ReaderLM-v2 (for web extraction)
  8084 → llama.cpp Qwen3-Embedding-0.6B (for memory/RAG)
  8085 → FastAPI bge-m3-zeroshot (for routing decisions)
  11235 → Crawl4AI Docker (for web scraping)

INFRASTRUCTURE
  4000 → LiteLLM gateway
  6379 → Redis
  ... (existing)
```

---

## 🤖 AUTONOMOUS EXECUTION PROTOCOL (критично для работы без надзора)

Этот раздел — **обязательный протокол** для Claude Code когда работает без human в loop. Каждое правило защищает от поломки проекта.

### 0. Pre-flight checklist (ВЫПОЛНИТЬ ПЕРЕД ПЕРВЫМ COMMIT)

Claude Code **ОБЯЗАН** выполнить ДО любых изменений:

```bash
# 1. Verify на правильной ветке и clean state
cd /path/to/kycai && git status
# Если dirty → STOP, написать report, не начинать

# 2. Create recovery branch от current HEAD
git checkout -b phase-7-work
git branch recovery-point-before-phase-7  # immutable anchor для rollback

# 3. Verify baseline: все tests green прямо сейчас
make test-all
# Если НЕ green → STOP, не начинать Phase 7 на сломанной кодовой базе

# 4. Capture current production state
docker compose ps > logs/pre-phase-7-services.txt
docker compose config > logs/pre-phase-7-compose.yaml
nvidia-smi > logs/pre-phase-7-gpu-alex1.txt  # на Alex1
ssh alex2 nvidia-smi > logs/pre-phase-7-gpu-alex2.txt  # на Alex2

# 5. Verify LiteLLM is healthy + current model list captured
curl -s http://localhost:4000/health > logs/pre-phase-7-litellm-health.json
curl -s http://localhost:4000/v1/models -H "Authorization: Bearer $LITELLM_MASTER_KEY" > logs/pre-phase-7-models.json

# 6. Telegram bot smoke test
# Отправить "ping" в бот → должен ответить
# Если НЕ отвечает → STOP, fix production first

# 7. Create progress log file
touch logs/phase-7-progress.log
echo "$(date -Iseconds) | Phase 7 started. Baseline captured." > logs/phase-7-progress.log
```

**Если ЛЮБОЙ checkpoint failed** → STOP execution, написать report, **НЕ продолжать**.

### 1. Per-commit discipline (применяется к каждому commit)

Для **каждого** из 24 commits Claude Code выполняет этот цикл:

```
(1) Plan: читает commit spec из brief, подтверждает что понимает scope
(2) Safe state check: git status clean, последний commit's tests green
(3) Implement: делает изменения, ОДИН concern per commit
(4) Test: make test-all
    ├─ GREEN → продолжать к (5)
    └─ RED → debug up to 3 iterations max
         ├─ fixed in iterations → commit
         └─ not fixed → STOP, rollback изменения (git checkout .), написать report
(5) Commit: conventional format, descriptive message
(6) Smoke test: для infra-touching commits (vLLM, llama.cpp, docker) run targeted test
(7) Log progress: echo to logs/phase-7-progress.log
(8) Heartbeat: каждые 5 commits write status (для user visibility если он check логи)
```

### 2. Automatic rollback triggers (ОБЯЗАТЕЛЬНО)

Claude Code **ОБЯЗАН автоматически откатить** commit если:

| Trigger | Action |
|---|---|
| `make test-all` RED после 3 fix attempts | `git reset --hard HEAD~1`, STOP, report |
| OOM на vLLM/llama.cpp deployment | `docker compose down <new-service>`, mark commit as blocker, STOP |
| Telegram bot не отвечает >5 минут после deploy | `git revert HEAD`, `docker compose up -d`, STOP, report |
| LiteLLM health check 500 >3 попытки | revert config, reload LiteLLM, STOP, report |
| Phase 6A eval accuracy drop >5pp | не rollback автоматически **(может быть expected после abliteration)**, НО pause execution, written flag for human review, wait |
| Диск full (>95% usage) | STOP, не пытаться clean up автоматически, report |
| Git push rejected (upstream изменился) | STOP, never force push, report |

**Правило:** если есть сомнение — **остановиться и попросить user** через report, а не угадывать.

### 3. Escalation conditions (когда STOP даже если tests green)

Claude Code **останавливается и пишет report** (не продолжает автоматом) если:

- Phase boundary достигнута (7A → 7B → 7C transitions)
- Commit 5 of Phase 7B (traffic switch) **всегда требует pause** — наиболее рискованный момент, human should see smoke test results before Claude Code продолжает
- Observed metric regression в Grafana (если accessible): error rate >2× baseline, latency P95 >2× baseline
- Any interaction с real user data/privacy (не должно быть в этом brief, но catch-all)
- Unexpected file types в diff (binary files, large blobs)
- More than 50 files changed в одном commit (indicates mistake)

### 4. Progress logging format

Claude Code поддерживает `logs/phase-7-progress.log` с формат:

```
2026-04-21T15:00:00Z | PHASE 7A | COMMIT 1/8 | START | feat(fetch): add crawl4ai Docker
2026-04-21T15:12:34Z | PHASE 7A | COMMIT 1/8 | TESTS_GREEN | 141+36 passed
2026-04-21T15:12:45Z | PHASE 7A | COMMIT 1/8 | COMMITTED | sha=abc123
2026-04-21T15:13:00Z | PHASE 7A | COMMIT 2/8 | START | feat(fetch): deploy ReaderLM-v2
...
2026-04-21T17:45:00Z | PHASE 7A | DONE | 8/8 commits, all tests green, report at logs/phase-7A-complete.md
```

User может `tail -f logs/phase-7-progress.log` чтобы видеть progress в любой момент.

### 5. Phase boundary protocol

После completion каждой phase Claude Code:

1. Запускает **full test suite** — не только `make test-all`, но и Phase 6A eval (если phase изменила models)
2. Пишет **complete report** в `logs/phase-7{A|B|C}-complete.md` с:
   - Commits list + SHAs
   - Metrics before/after
   - Known issues или caveats
   - Recommendations для следующей phase
3. **Ждёт 5 минут monitoring** — проверяет Grafana/logs на regressions
4. Если всё green → переходит к следующей phase автоматически
5. Если есть concerns → **STOP, write flag file** `logs/PAUSE-HUMAN-REVIEW.txt`, не продолжать

### 6. Final completion criteria (Phase 7 DONE)

Все 3 phases считаются complete **только если**:

- ✅ Все 24 commits landed (green tests, conventional commit messages)
- ✅ JINA_API_KEY убран из required env (Phase 7A)
- ✅ 4 new models deployed, 3 old decommissioned (Phase 7B)
- ✅ Auto-routing работает через LiteLLM hook (Phase 7C)
- ✅ Phase 6A eval rerun → accuracy drop < 5pp (или explicit human ack если больше)
- ✅ Telegram bot smoke test: 3 different query types → разные модели → sensible responses
- ✅ Grafana dashboards: router + crawl4ai + readerlm metrics flowing
- ✅ `phase-7-complete-final-report.md` написан с lessons learned

### 7. Если Claude Code **не может** завершить

Это нормально и ожидаемо. Правильное поведение:

- Stop **на границе phase** (не в середине phase)
- Write `logs/phase-7-HANDOFF.md` с:
  - Exact commit где остановился
  - Что осталось в следующей phase
  - Environment state (которые процессы running, что в .env)
  - Start command для следующей сессии
- Push current branch (не в main!)
- Exit cleanly

**Следующая сессия Claude Code:** reads HANDOFF.md, continues from там.

---

## 🚀 Инструкция для USER — как запустить Claude Code автономно

Я (Claude Opus в chat) **не могу прямо отсюда запустить Claude Code** — это отдельный CLI инструмент который работает на твоей системе. Тебе нужно запустить его самостоятельно.

### Шаг 1: Подготовка

```bash
# Перейди в корень проекта
cd /path/to/kycai

# Убедись что всё чисто
git status  # должно быть "nothing to commit, working tree clean"

# Убедись что тесты green СЕЙЧАС (baseline)
make test-all  # должно быть 141+ passed / 3 skipped / 0 failed

# Убедись что бот работает
# Отправь "ping" в Telegram → он должен ответить
```

Если что-то **не green** — сначала почини, потом запускай Phase 7.

### Шаг 2: Запусти Claude Code

```bash
# В terminal:
cd /path/to/kycai

# Copy-paste этот промпт как первое сообщение в Claude Code:
```

Вот **точный промпт** который ты копируешь в Claude Code при старте:

```
Read the Phase 7 autonomous brief located at: /mnt/user-data/outputs/phase-7-full-production-brief.md

Execute it autonomously following the AUTONOMOUS EXECUTION PROTOCOL section exactly:

1. Start with the Pre-flight checklist. If ANY check fails, STOP immediately and write report.
2. Begin Phase 7A (Jina replacement). Execute all 8 commits sequentially.
3. After each commit: run make test-all, commit only if green, log progress.
4. On rollback trigger: revert immediately, write report, stop.
5. After Phase 7A completes: wait 5 min monitoring window, then auto-proceed to Phase 7B if no issues.
6. After Phase 7B: same protocol, auto-proceed to Phase 7C.
7. Upon completion of all 24 commits: write phase-7-complete-final-report.md.
8. If context budget runs out: STOP at phase boundary (NEVER mid-phase), write HANDOFF.md.

Rules that override anything else:
- Do NOT break the production system. Always deploy new on new ports first, verify, then switch traffic.
- Do NOT touch forbidden zones: events/, mcp/, multimodal/, temporal/, tools/sandbox.py, tools/voice.py
- Do NOT force-push. Ever.
- Do NOT proceed if tests are red after 3 fix attempts — rollback and stop.
- Honest partial progress > fake completion.

Maintain logs/phase-7-progress.log throughout with timestamped entries.

Begin.
```

### Шаг 3: Что делать пока Claude Code работает

Ничего. **Не трогай** проект пока он работает. Можешь:
- `tail -f logs/phase-7-progress.log` — следить за progress
- Следить за Grafana (если есть dashboards)
- Получать notifications когда phase boundary достигнута (Claude Code паузится и ждёт 5 минут)

### Шаг 4: Что смотреть когда закончит

Итоговые файлы которые создаст Claude Code:
- `logs/phase-7A-complete.md` — отчёт Phase 7A
- `logs/phase-7B-complete.md` — отчёт Phase 7B
- `logs/phase-7C-complete.md` — отчёт Phase 7C
- `logs/phase-7-complete-final-report.md` — финальный отчёт всего Phase 7
- ИЛИ `logs/phase-7-HANDOFF.md` — если не хватило context, что продолжить следующей сессии

### Шаг 5: Если что-то пойдёт не так

Claude Code имеет правило **never break production** и automatic rollback. Если ты видишь проблему:

1. **Пауза Claude Code:** Ctrl+C в его terminal
2. Проверь state: `git log --oneline -10`, `docker compose ps`, Telegram bot responds?
3. Rollback если нужно: `git checkout recovery-point-before-phase-7` (ветка которую он создал в pre-flight)
4. Restart original services: `docker compose up -d` с оригинальной конфигурацией

### Что сохранено для отката

Recovery point - **immutable branch** `recovery-point-before-phase-7` на SHA до первого commit Phase 7. В любой момент можно:

```bash
git checkout recovery-point-before-phase-7
docker compose down
docker compose up -d  # старая конфигурация вернётся
```

---

## Final checklist перед запуском

Подтверди сам себе **до того как скопировать промпт в Claude Code**:

- [ ] Git working tree clean (`git status`)
- [ ] Tests green (`make test-all`)
- [ ] Telegram bot работает (ping test)
- [ ] Ты знаешь как остановить Claude Code (Ctrl+C)
- [ ] Ты знаешь как откатиться (`git checkout recovery-point-before-phase-7`)
- [ ] У тебя есть backup важных env vars (JINA_API_KEY etc — на случай отката)
- [ ] Alex1 + Alex2 healthy (`nvidia-smi` работает)
- [ ] Достаточно disk space (>50GB free для новых моделей)

Если все 8 чекбоксов ✅ — **запускай Claude Code** с промптом выше.

Если нет — сначала fix missing items, потом запускай.

---

## TL;DR

- **24 atomic commits**, 3 phases, ~40-60 hours работы Claude Code
- **Autonomous execution protocol** защищает проект от поломок
- **Pre-flight checklist** + **recovery branch** = safe rollback в любой момент
- **Automatic rollback triggers** — Claude Code откатывает сам при проблемах
- **Honest partial > fake complete** — остановка на phase boundary, не ломание
- **Твоя задача:** запустить Claude Code с промптом выше, follow progress log, не трогать проект
- **Recovery**: `git checkout recovery-point-before-phase-7` в любой момент возвращает старую конфигурацию
