# 🚀 KycAI Deployment Guide — Промпты для Claude Code

> ## ⚠️ STATUS: integrated deployment (updated 2026-04-19)
>
> Этот документ — **исторический bootstrap narrative** для первого развёртывания из bundle
> `kycai-deployment-v2.zip`. На текущий момент платформа **интегрирована** в основной compose-проект `kyc` — standalone bundle `deployment/alex1/docker-compose.alex1.yml` удалён (git tag `pre-refactor-20260419`).
>
> **Если вы deploy-ите на новую machine — продолжайте читать ниже.** Фазы 0–3 (подготовка диска, prefetch, квантизация) остаются актуальны для cold-start.
>
> **Если вы работаете с уже поднятой системой — используйте команды ниже:**
>
> ```bash
> # === Integration-mode shortcuts ===
> # .env has COMPOSE_FILE + COMPOSE_PROJECT_NAME, so bare `docker compose`
> # works — no -f/-p flags needed.
> cd /data/projects/kyc
>
> # Start/restart конкретного сервиса:
> docker compose up -d --no-deps vllm-reasoning
> docker compose restart litellm-proxy
>
> # Полный стек:
> docker compose up -d
>
> # Logs:
> docker compose logs -f vllm-reasoning
> ```
>
> **Канонические пути (после интеграции):**
> - `/data/projects/kyc/.env` — единственный `.env` (shadow `deployment/.env` удалён)
> - `/data/projects/kyc/litellm-config.yaml` — live LiteLLM config (mounted как `/app/config.yaml`)
> - `/data/projects/kyc/src/kycai/llm/sampling.py` — sampling профили (импортируется из `lite_client.py`)
> - `/data/projects/kyc/deployment/litellm/{complexity_router,pre_call_hook}.py` — mounted live в litellm-proxy
> - На Alex2: `/data/kyc/deployment/alex2/docker-compose.alex2.yml`
>
> **Rollback**: `/data/models/backups/pre-refactor-20260419/ROLLBACK.md`

**Ты подключён Claude Code к Alex1. Alex2 доступен через `ssh alex2`.**

Этот документ — последовательность промптов для копи-паста в Claude Code. Каждый промпт содержит **конкретную задачу** с критериями приёмки.

**Порядок выполнения:** строго сверху вниз. Не переходи к следующей фазе пока текущая не прошла приёмку.

---

## 📋 Checklist всего процесса

- [ ] **Phase 0** — Подготовка Alex1 (mount 20TB, очистка диска)
- [ ] **Phase 1** — Bundle setup (файлы, .env, секреты)
- [ ] **Phase 2** — Download моделей (~102 GB, 1-3 часа)
- [ ] **Phase 3** — Квантизация Coder в FP8 (~1-2 часа)
- [ ] **Phase 4** — Deploy Alex1 (Reasoning + Coder + LiteLLM)
- [ ] **Phase 5** — Deploy Alex2 (llama.cpp + Chat GGUF)
- [ ] **Phase 6** — Integration test (LiteLLM router + все endpoints)

---

## Phase 0 · Подготовка Alex1

### 🎯 Цель
Решить критические проблемы Alex1: смонтировать 20TB диск, освободить `/` (99% full), проверить GPU.

### 📝 Промпт 0.1 — Первичный осмотр

```
Сделай первичный осмотр Alex1 перед deployment:

1. Покажи `df -h` для всех дисков — нужно найти 20TB
2. Покажи `lsblk` — какие диски подключены, что смонтировано
3. Покажи `nvidia-smi` — состояние RTX PRO 6000 Blackwell
4. Покажи `docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"` — текущие контейнеры
5. Покажи `free -h` — RAM
6. Покажи `docker version` и `docker compose version`
7. Покажи размер `/var/lib/docker` — `sudo du -sh /var/lib/docker`

После этого оцени:
- Есть ли неподключённый 20TB диск?
- Какой unhealthy контейнер съедает диск?
- Можно ли безопасно перезапускать существующие контейнеры?

В конце — краткое резюме ситуации и рекомендация первого действия.
```

**Критерий приёмки:** Ты видишь в выводе 20TB диск (как `/dev/sdX` без точки монтирования) и текущее заполнение `/` ~99%.

---

### 📝 Промпт 0.2 — Монтирование 20TB диска

```
Сейчас будем монтировать 20TB диск. Порядок:

1. Убедись что скрипт `scripts/alex1_mount_20tb.sh` выполняемый: 
   chmod +x scripts/alex1_mount_20tb.sh
   
2. Запусти lsblk ещё раз и ТОЧНО определи имя устройства (должно быть 20TB).
   Если их несколько — запусти скрипт с явным DEVICE=:
     sudo DEVICE=/dev/sdX bash scripts/alex1_mount_20tb.sh
   Если один — просто:
     sudo bash scripts/alex1_mount_20tb.sh

3. Скрипт попросит подтверждение форматирования — ответь 'yes'.
   Если диск уже имеет файловую систему — будет повторный вопрос.

4. После завершения проверь:
   - mount | grep /data/models
   - df -h /data/models  (должно быть ~19.5 TB свободно)
   - ls -la /data/models  (должны быть hf-cache/ vllm-cache/ gguf/ logs/)
   - cat /etc/fstab | tail -3  (UUID запись должна быть)

ВАЖНО: Если какой-то шаг падает — НЕ продолжай, покажи мне ошибку.
```

**Критерий приёмки:** `df -h /data/models` показывает ~19.5 TB free, `/etc/fstab` содержит UUID запись.

---

### 📝 Промпт 0.3 — Решение проблемы диска `/` 99% full

```
Сейчас нужно освободить `/` от 99% — два варианта:

ВАРИАНТ A (безопасный, ~5 мин): очистить Docker cache и logs
  - docker system prune -af --volumes  (ВНИМАНИЕ: удалит остановленные volumes!)
  - sudo journalctl --vacuum-time=7d
  - sudo apt-get clean && sudo apt-get autoremove -y

ВАРИАНТ B (радикальный, ~20 мин): перенести /var/lib/docker на 20TB диск
  - Останавливает ВСЕ контейнеры
  - Копирует ~80 GB с / на /data/models
  - Обновляет /etc/docker/daemon.json
  - Перезапускает docker
  - После этого освобождается 80+ GB на /

Сначала сделай ВАРИАНТ A. Покажи df -h / до и после.

Если после ВАРИАНТ A на / всё ещё >85% — делай ВАРИАНТ B:
  1. Проверь что все критичные контейнеры могут быть остановлены.
     Список: docker ps --format '{{.Names}}'
  2. Запусти: sudo bash scripts/alex1_move_docker_root.sh
  3. Ответь 'yes' на подтверждение
  4. Скрипт сам остановит docker, скопирует, обновит daemon.json, запустит
  5. После — проверь: docker info | grep "Docker Root Dir" (должно быть /data/models/docker-data)
  6. Проверь что все контейнеры вернулись: docker ps

ПОКАЖИ МНЕ перед каждым `docker system prune` — какие контейнеры запущены, чтобы я подтвердил.
```

**Критерий приёмки:** `df -h /` показывает свободно >20% (т.е. использовано <80%).

---

### 📝 Промпт 0.4 — Диагностика unhealthy контейнеров

```
В предыдущих сессиях мы видели unhealthy контейнеры (vllm-8b, vllm-24b, vllm-70b, alertmanager). Разберёмся:

1. Найди все unhealthy:
   docker ps --filter health=unhealthy

2. Для каждого unhealthy:
   - docker logs --tail 100 <name>
   - Определи причину (OOM? файл не найден? плохая конфигурация?)

3. Сделай таблицу в ответе:
   | Контейнер | Причина | Действие |
   |-----------|---------|----------|
   
4. Для старых vllm-* контейнеров — они нам больше не нужны (мы ставим новые).
   Удали их:
     docker stop kyc-vllm-8b kyc-vllm-24b kyc-vllm-70b
     docker rm kyc-vllm-8b kyc-vllm-24b kyc-vllm-70b
   
5. Для alertmanager — проверь что в .env стека заполнены:
   ALERTMANAGER_TELEGRAM_BOT_TOKEN=
   ALERTMANAGER_TELEGRAM_CHAT_ID=
   Если пустые — это ожидаемо (основной стек). Не трогай.

В конце — состояние docker ps --filter health=unhealthy должно быть пустым (или только alertmanager если env не настроен).
```

**Критерий приёмки:** Старые vLLM контейнеры удалены, места на GPU больше.

---

## Phase 1 · Bundle Setup

### 🎯 Цель
Разместить deployment bundle в проекте + настроить секреты.

### 📝 Промпт 1.1 — Bundle location

```
Размести deployment bundle в проекте. Текущая структура:

/data/projects/kyc/                    ← основной проект KycAI
├── docker-compose.yml                  ← существующий
├── .env                                ← существующий
└── ... (api, migrations, ...)

Нужно добавить:

/data/projects/kyc/deployment/          ← НОВАЯ директория
├── CLAUDE.md
├── README.md
├── .env.example
├── alex1/docker-compose.alex1.yml
├── alex2/docker-compose.alex2.yml
├── alex2/Dockerfile.llamacpp
├── litellm/litellm-config.yaml
├── litellm/complexity_router.py
├── litellm/pre_call_hook.py
├── scripts/*.sh + *.py
└── docs/

Если я уже распаковал zip куда-то — покажи пути и переместим сюда.
Если нет — я пришлю файлы.

Сделай:
1. ls -la /data/projects/kyc/deployment/ если есть
2. ls -la /data/projects/kyc/ (уточни структуру)
3. Предложи план где размещать bundle
```

---

### 📝 Промпт 1.2 — Секреты в .env

```
Скопируй .env.example → .env и заполни:

1. cp /data/projects/kyc/.env.example /data/projects/kyc/.env
2. chmod 600 /data/projects/kyc/.env  (только владелец может читать)

Нужно заполнить:

- HF_TOKEN=hf_xxxxx         ← получи на https://huggingface.co/settings/tokens
                              scope: read (достаточно для public models)
                              ВАЖНО: huihui-ai некоторые модели gated, нужен accept license
- LITELLM_MASTER_KEY=sk-...  ← сгенерируй: openssl rand -hex 32 (начать с "sk-")
- LITELLM_SALT_KEY=...       ← сгенерируй: openssl rand -hex 16
- POSTGRES_PASSWORD=...      ← если существующий postgres в стеке — возьми оттуда
                              проверь: grep POSTGRES_PASSWORD /data/projects/kyc/.env
- HF_HOME=/data/models/hf-cache  ← на 20TB диск

Команды:

# Сгенерируй ключи
echo "LITELLM_MASTER_KEY=sk-$(openssl rand -hex 32)"
echo "LITELLM_SALT_KEY=$(openssl rand -hex 16)"

# Скопируй существующий POSTGRES_PASSWORD (если есть)
grep ^POSTGRES_PASSWORD /data/projects/kyc/.env 2>/dev/null

Покажи мне содержимое .env (маскируй секреты через ****) перед следующим шагом.

ВАЖНО: .env должен быть в .gitignore! Проверь:
  grep "^\.env$" /data/projects/kyc/.gitignore
Если нет — добавь.
```

---

### 📝 Промпт 1.3 — Network дискавери

```
LiteLLM будет использовать postgres и redis из основного стека. Найдём имя их сети:

1. docker network ls
2. Для каждой сети содержащей 'kus' или 'kyc':
   docker network inspect <network-name> --format '{{.Name}}: {{range .Containers}}{{.Name}} {{end}}'

Нужно найти сеть где есть postgres и redis контейнеры.

После — добавь в /data/projects/kyc/.env:
  EXTERNAL_NETWORK=<имя-сети>

> ⚠️ **Integration note (2026-04-19):** standalone bundle `deployment/alex1/docker-compose.alex1.yml`
> удалён. В integration mode сервисы vllm-reasoning/coder/litellm-proxy живут в
> `docker-compose.models.v2.yml` в корне проекта. `EXTERNAL_NETWORK` больше не нужен —
> integration compose использует одну сеть `kyc_kus-internal`, которая создаётся первым же
> `docker compose up`. Секция оставлена как историческая.

Потом проверь что integration compose merged без ошибок:
  cd /data/projects/kyc
  docker compose $_COMPOSE_ARGS config > /dev/null && echo "Config OK"
```

**Критерий приёмки:** `docker compose config` проходит без ошибок, сеть определена.

---

## Phase 2 · Download моделей

### 🎯 Цель
Скачать 3 модели (~102 GB) на 20TB диск.

### 📝 Промпт 2.1 — Prefetch preparation

```
Подготовка к prefetch. Это скачает:
  - Reasoning NVFP4 ~22 GB
  - Coder BF16 ~60 GB (потом квантуем в FP8)
  - Chat GGUF ~20 GB
Всего: ~102 GB, 1-3 часа.

1. Проверь доступность Python 3.12+:
   python3 --version
   
2. Создай venv и установи зависимости:
   cd /data/projects/kyc/deployment
   python3 -m venv .venv
   source .venv/bin/activate
   pip install "huggingface_hub[hf_transfer]==0.28.1" hf_transfer==0.1.9

3. Загрузи env:
   export $(grep -v '^#' .env | xargs)
   export HF_HUB_ENABLE_HF_TRANSFER=1
   export HF_HOME=/data/models/hf-cache

4. Проверь доступ к HF:
   huggingface-cli whoami
   (должен показать твой username)

5. Проверь что 20TB диск готов принять 102+ GB:
   df -h /data/models
   (free должно быть >= 150 GB)

6. Тестовое скачивание (1 GB, проверяем что всё работает):
   python scripts/prefetch_models.py --only chat --skip-space-check 2>&1 | tee /tmp/prefetch-test.log &
   PREFETCH_PID=$!
   sleep 30
   du -sh /data/models/hf-cache
   # если размер растёт — всё ок, останови: kill $PREFETCH_PID
   # если нет — смотри /tmp/prefetch-test.log

После успешного теста — переходим к полному скачиванию.
```

---

### 📝 Промпт 2.2 — Full prefetch (запуск в tmux)

```
Запускаем ПОЛНОЕ скачивание в tmux (переживёт разрыв SSH):

1. Создай tmux сессию 'prefetch':
   tmux new -d -s prefetch

2. Внутри сессии:
   tmux send -t prefetch "cd /data/projects/kyc/deployment" Enter
   tmux send -t prefetch "source .venv/bin/activate" Enter
   tmux send -t prefetch "export \$(grep -v '^#' .env | xargs)" Enter
   tmux send -t prefetch "export HF_HUB_ENABLE_HF_TRANSFER=1" Enter
   tmux send -t prefetch "export HF_HOME=/data/models/hf-cache" Enter
   tmux send -t prefetch "python scripts/prefetch_models.py 2>&1 | tee /data/models/logs/prefetch-\$(date +%Y%m%d-%H%M%S).log" Enter

3. Мониторинг (в отдельном окне):
   tmux attach -t prefetch          # увидеть прогресс
   # Ctrl+B, D — отключиться (сессия продолжит работать)

4. Контроль каждые 10-15 минут:
   du -sh /data/models/hf-cache
   df -h /data/models
   ps aux | grep prefetch_models

5. Когда завершится — в логе будет:
   ✨ Всё скачано за XX min
   Размер: ~XXX GB

Ожидаемое время: 
  - хороший интернет (1 Gbps): ~30-60 min
  - средний (100 Mbps): ~3-4 hours
  - плохой (<50 Mbps): >6 hours

Покажи мне начальный прогресс (первые 5 минут), потом можем переключиться на другие задачи пока скачивается.
```

**Критерий приёмки:** `/data/models/hf-cache/` содержит все 3 модели (~102 GB), `tmux attach -t prefetch` показывает "✨ Всё скачано".

---

### 📝 Промпт 2.3 — Copy GGUF на Alex2

```
Chat модель (GGUF) нужна на Alex2. Копируем:

1. Найди точный путь GGUF файла:
   find /data/models/hf-cache -name "*Heretic*Q4_K_M*.gguf" 2>/dev/null
   
2. Создай директорию на Alex2:
   ssh alex2 "sudo mkdir -p /data/kyc/models/gguf && sudo chown -R \$(whoami): /data/kyc/models"
   
3. Скопируй через приватный link (10.200.0.0/30 — быстрее чем Tailscale):
   GGUF_FILE=$(find /data/models/hf-cache -name "*Heretic*Q4_K_M*.gguf" | head -1)
   rsync -avP --bwlimit=0 "$GGUF_FILE" alex2:/data/kyc/models/gguf/Qwen3.6-35B-A3B-Abliterated-Heretic-Q4_K_M.gguf

4. Проверь на Alex2:
   ssh alex2 "ls -lah /data/kyc/models/gguf/"
   ssh alex2 "md5sum /data/kyc/models/gguf/Qwen3.6-35B-A3B-Abliterated-Heretic-Q4_K_M.gguf"
   md5sum "$GGUF_FILE"
   # md5 должны совпасть

Ожидаемое время rsync (20GB через 1Gb link): ~3 мин.
```

---

## Phase 3 · Квантизация Coder в FP8

### 🎯 Цель
Квантовать huihui-ai Coder из BF16 в FP8 через llm-compressor.

### 📝 Промпт 3.1 — Подготовка llm-compressor

```
Квантизация требует:
  - llm-compressor + compressed-tensors
  - torch 2.9+ cu128 (для Blackwell)
  - ~60 GB свободной RAM (модель BF16 в памяти)
  - ~2 часа GPU времени

НЕ ЗАПУСКАЙ параллельно с prefetch — будет конфликт за диск.

1. Проверь что prefetch завершился:
   tmux ls  # prefetch должен отсутствовать или быть в 'dead'
   ls /data/models/hf-cache/models--huihui-ai--Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated/snapshots/*/

2. Создай отдельный venv (изолирован от prefetch):
   python3 -m venv /data/models/envs/quantize
   source /data/models/envs/quantize/bin/activate
   
3. Установи зависимости (тяжёлая установка ~20 минут):
   pip install torch==2.9.0 --index-url https://download.pytorch.org/whl/cu128
   pip install llmcompressor compressed-tensors transformers==4.57.0 datasets accelerate

4. Проверь что torch видит GPU:
   python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
   # True NVIDIA RTX PRO 6000 Blackwell Workstation Edition

5. Dry-run (проверяет зависимости без реальной работы):
   python scripts/quantize_coder_fp8.py --dry-run
   # Должно быть: ✅ Dry-run: зависимости OK, GPU OK

Если всё ок — готовы к квантизации.
```

---

### 📝 Промпт 3.2 — Запуск квантизации в tmux

```
Запуск квантизации Coder:

1. tmux new -d -s quantize

2. В сессии:
   tmux send -t quantize "cd /data/projects/kyc/deployment" Enter
   tmux send -t quantize "source /data/models/envs/quantize/bin/activate" Enter
   tmux send -t quantize "export HF_HOME=/data/models/hf-cache" Enter
   tmux send -t quantize "export HUGGING_FACE_HUB_TOKEN=\$(grep HF_TOKEN .env | cut -d= -f2)" Enter
   tmux send -t quantize "python scripts/quantize_coder_fp8.py 2>&1 | tee /data/models/logs/quantize-\$(date +%Y%m%d-%H%M%S).log" Enter

3. Подтверди перезапись если спросит (yes)

4. Мониторинг прогресса:
   tmux attach -t quantize
   # 5 минут — загрузка модели в память
   # 10-15 минут — калибровка
   # 30-90 минут — квантизация
   # 5 минут — сохранение

5. Параллельно следи за GPU:
   watch -n 5 nvidia-smi
   # VRAM должно быть 60-80 GB используется
   # GPU util должно быть 80-100% во время квантизации

6. Когда завершится:
   ls -lah /data/models/hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8/
   # Должно быть ~32 GB
   
   # Проверка структуры:
   tree -L 2 /data/models/hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8/

Ожидаемое время: 45-90 минут в зависимости от загрузки GPU.
```

**Критерий приёмки:** `/data/models/hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8/` содержит `*.safetensors` общим объёмом ~32 GB.

---

## Phase 4 · Deploy Alex1 (Reasoning + Coder + LiteLLM)

### 🎯 Цель
Запустить vLLM для Reasoning, Coder, LiteLLM router на Alex1.

### 📝 Промпт 4.1 — Pull Docker образов

```
Перед запуском compose — скачаем Docker образы (чтобы потом старт был быстрее):

1. Образ vLLM с поддержкой Blackwell (ВАЖНО — cu130!):
   docker pull vllm/vllm-openai:cu130-nightly
   # Или стабильная версия (если nightly проблемный):
   docker pull vllm/vllm-openai:v0.19.0-cu130

2. Образ LiteLLM:
   docker pull ghcr.io/berriai/litellm:main-stable

3. Проверь:
   docker images | grep -E "vllm|litellm"

Оба должны появиться. Размер:
  - vLLM: ~15 GB (содержит CUDA 13, PyTorch 2.11, compressed-tensors)
  - LiteLLM: ~500 MB

Если pull падает на rate limit — попробуй через 10 минут или залогинься:
  docker login
```

---

### 📝 Промпт 4.2 — Валидация compose + dry-run

```
Перед запуском — валидация:

1. cd /data/projects/kyc
   _COMPOSE_ARGS="-f docker-compose.yml -f docker-compose.models.v2.yml --env-file .env -p kyc"

2. Проверь что compose валидный (merge всех 4 файлов):
   docker compose $_COMPOSE_ARGS config > /tmp/compose-rendered.yml
   # Если ошибок нет — файл создан
   less /tmp/compose-rendered.yml  # посмотри что получилось

3. Проверь что network существует (создаётся автоматически compose'ом при up):
   docker network ls | grep kyc_kus-internal
   # При первом up компоуз сам создаст sha256 volumes/networks

4. Проверь что volumes/модели доступны:
   docker volume inspect kyc_hf_cache >/dev/null && echo "hf_cache volume exists"
   # NVFP4 и FP8 модели должны лежать в volume kyc_hf_cache/hub/ —
   # скачиваются автоматически при старте vLLM ИЛИ через prefetch.

5. Проверь что ports свободны (в integration mode 8001/8002 НЕ bind на host —
   vLLM доступен только на internal network; 4000 — LiteLLM):
   ss -tlnp | grep -E ':4000'
   # Если 4000 занят — это может быть live kyc-litellm-proxy-1 (норма)

6. Проверь что образы доступны:
   docker compose $_COMPOSE_ARGS pull vllm-reasoning vllm-coder litellm-proxy
   # Должно завершиться без ошибок (cu130-nightly для vLLM ~16GB pull)

Покажи мне результаты. Если всё ок — готовы к старту.
```

---

### 📝 Промпт 4.3 — Запуск Reasoning (первый)

```
Стартуем по одному сервису чтобы видеть ошибки. Начнём с Reasoning:

1. cd /data/projects/kyc
   _COMPOSE_ARGS="-f docker-compose.yml -f docker-compose.models.v2.yml --env-file .env -p kyc"

2. Запуск ТОЛЬКО vllm-reasoning (--no-deps чтобы не тянуть весь стек):
   docker compose $_COMPOSE_ARGS up -d --no-deps vllm-reasoning

3. Следи за логами:
   docker logs -f kyc-vllm-reasoning 2>&1 | tee /tmp/vllm-reasoning-startup.log
   
   Что ожидать в логах (в порядке):
   a) "Loading model config"
   b) "Starting to load model sakamakismile/..."  (займёт 2-5 минут — mmap с диска)
   c) "Model loaded in X seconds"
   d) "CUDA graphs compilation"
   e) "Speculative decoding" (если MTP включён)
   f) "Application startup complete"
   g) "Uvicorn running on http://0.0.0.0:8000"
   
   Ctrl+C когда увидишь 'Uvicorn running' (не останавливает контейнер, только логи).

4. Подожди ещё 2-3 минуты (warmup) и проверь health:
   curl -fsS http://localhost:8001/health && echo OK
   
5. Проверь GPU usage:
   nvidia-smi
   # Должно быть: ~22 GB VRAM used, GPU util 0-5% в idle

6. Тестовый запрос:
   curl -X POST http://localhost:8001/v1/chat/completions \
     -H "Content-Type: application/json" \
     -d '{
       "model": "kus-reasoning",
       "messages": [{"role": "user", "content": "Say hello in 1 word"}],
       "max_tokens": 16,
       "temperature": 1.0,
       "extra_body": {"chat_template_kwargs": {"enable_thinking": true}}
     }'
   # Ответ должен содержать reasoning_content + content

ЕСЛИ ОШИБКА:
  - "CUDA error: no kernel" → образ без sm_120 → пробуй другой: v0.19.0-cu130
  - "out of memory" → уменьши --gpu-memory-utilization в compose (0.25 → 0.20)
  - "model not found" → проверь что модель скачана в /data/models/hf-cache
  - "MTP not supported" → закомментируй --speculative-config в compose
```

**Критерий приёмки:** `curl http://localhost:8001/health` возвращает 200, тестовый запрос возвращает осмысленный ответ.

---

### 📝 Промпт 4.4 — Запуск Coder

```
После успешного Reasoning — запускаем Coder:

1. docker compose $_COMPOSE_ARGS up -d --no-deps vllm-coder
   # depends_on: vllm-reasoning → он уже healthy, стартует сразу
   # (переменная $_COMPOSE_ARGS — см. Промпт 4.2)

2. Логи:
   docker logs -f kyc-vllm-coder 2>&1 | tee /tmp/vllm-coder-startup.log

3. Health:
   curl -fsS http://localhost:8002/health && echo OK

4. GPU (проверь что обе модели в памяти):
   nvidia-smi
   # VRAM used должно быть ~54 GB (22 Reasoning + 32 Coder)

5. Тест tool calling (Hermes формат):
   curl -X POST http://localhost:8002/v1/chat/completions \
     -H "Content-Type: application/json" \
     -d '{
       "model": "kus-coder",
       "messages": [{"role": "user", "content": "Напиши python функцию которая возвращает текущий год"}],
       "max_tokens": 200,
       "temperature": 0.7,
       "top_p": 0.8
     }'

ЕСЛИ ОШИБКА:
  - "path not found: /hf-cache/Huihui-Qwen3-Coder..." → проверь что квантизация завершилась успешно и путь правильный
  - "prefix caching conflict with MTP" → в этом случае у Coder prefix caching ON без MTP — конфликта не должно быть
```

**Критерий приёмки:** обе модели работают одновременно, GPU использует ~54 GB, каждый endpoint отвечает на тестовые запросы.

---

### 📝 Промпт 4.5 — Запуск LiteLLM

```
Старт router:

1. docker compose $_COMPOSE_ARGS up -d --no-deps litellm-proxy
   # В integration mode сервис называется litellm-proxy (не litellm).
   # Существующий kyc-litellm-proxy-1 уже может быть запущен — up -d сделает
   # recreate при изменениях конфига.

2. Логи:
   docker logs -f kyc-litellm-proxy-1 2>&1 | head -100
   
   Ожидать:
   - "Successfully loaded config"
   - "Connecting to DB"  (postgres)
   - "Connecting to Redis"
   - "Application startup complete"
   - "Uvicorn running on http://0.0.0.0:4000"

3. Health:
   curl -fsS http://localhost:4000/health/liveliness && echo OK
   curl -fsS http://localhost:4000/health/readiness && echo OK

4. Список моделей (через master key):
   MASTER_KEY=$(grep ^LITELLM_MASTER_KEY ../.env | cut -d= -f2)
   curl -fsS http://localhost:4000/v1/models \
     -H "Authorization: Bearer $MASTER_KEY" | jq '.data[].id'
   # Должно вернуть: kycai, kus-chat, kus-reasoning, kus-coder

ЕСЛИ ОШИБКА:
  - "DB connection failed" → проверь POSTGRES_PASSWORD в .env; проверь что postgres из основного стека в той же сети
  - "redis connection" → аналогично для redis
  - "cannot import pre_call_hook" → проверь volume mount: ls -la volumes pre_call_hook.py
```

---

### 📝 Промпт 4.6 — Test routing

```
Проверяем complexity routing:

MASTER_KEY=$(grep ^LITELLM_MASTER_KEY /data/projects/kyc/.env | cut -d= -f2)
BASE=http://localhost:4000/v1

# Test 1: SIMPLE → должен пойти на kus-chat
curl -sS -X POST $BASE/chat/completions \
  -H "Authorization: Bearer $MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"kycai","messages":[{"role":"user","content":"Привет!"}]}' | \
  jq '{model: .model, content: .choices[0].message.content, route: (.model // "unknown")}'

# Test 2: COMPLEX → kus-reasoning
curl -sS -X POST $BASE/chat/completions \
  -H "Authorization: Bearer $MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"kycai","messages":[{"role":"user","content":"Объясни почему Python имеет GIL и как он влияет на многопоточность"}]}' | \
  jq '{model: .model, content: (.choices[0].message.content | .[:200])}'

# Test 3: CODE detected → kus-coder
curl -sS -X POST $BASE/chat/completions \
  -H "Authorization: Bearer $MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"kycai","messages":[{"role":"user","content":"Fix this code:\n```python\ndef divide(a,b):\n    return a/b\n```\nShould handle division by zero."}]}' | \
  jq '{model: .model}'

# Смотрим логи router:
docker logs kyc-litellm --tail 30 | grep '"event": "route"'
# Ожидать 3 записи с разными `to`:
#   to: "kus-chat", tier: "SIMPLE"
#   to: "kus-reasoning", tier: "COMPLEX"
#   to: "kus-coder", tier: "CODE"

# Если CODE не детектится — дропни verbose routing:
docker exec kyc-litellm python /app/complexity_router.py "Fix this code: \`\`\`python\nX\n\`\`\`"
```

**Критерий приёмки:** все 3 типа запросов маршрутизируются корректно, видно в логах LiteLLM.

---

## Phase 5 · Deploy Alex2 (llama.cpp ROCm)

### 🎯 Цель
Собрать и запустить llama.cpp ROCm для Chat на Alex2.

### 📝 Промпт 5.1 — Alex2 SSH discovery

```
Проверь SSH доступ и состояние Alex2:

1. ssh -o ConnectTimeout=5 alex2 "uname -a && whoami"
   # Если SSH не работает — настрой ~/.ssh/config с host alex2, IdentityFile, Port и т.д.

2. Проверь ROCm:
   ssh alex2 "rocminfo 2>&1 | head -30"
   ssh alex2 "rocm-smi"
   # Должны видеть gfx1100 и 24GB VRAM

3. Проверь Docker:
   ssh alex2 "docker version | grep 'Server Version'"
   ssh alex2 "docker info | grep -E 'Runtime|rocm'"

4. Проверь свободное место на /data/kyc/models:
   ssh alex2 "df -h /data/kyc/models"
   # Должно быть >= 30 GB свободно

5. Проверь что GGUF файл скопирован (из Phase 2.3):
   ssh alex2 "ls -lah /data/kyc/models/gguf/"
   # Должен быть Qwen3.6-35B-A3B-Abliterated-Heretic-Q4_K_M.gguf (~20 GB)

6. Проверь доступ к /dev/kfd /dev/dri:
   ssh alex2 "ls -la /dev/kfd /dev/dri/"
   # kfd должен существовать, в /dev/dri должен быть renderD128

7. Проверь что user в нужных группах:
   ssh alex2 "groups \$(whoami)"
   # должны быть video, render

Если group нет — добавим:
  ssh alex2 "sudo usermod -aG video,render \$(whoami) && echo 'Нужен relogin'"
```

---

### 📝 Промпт 5.2 — Копируем bundle на Alex2

```
Копируем deployment bundle (нужны alex2/ + часть scripts):

1. Создай директорию на Alex2 (integration mode: всё кладём в /data/kyc/deployment):
   ssh alex2 "sudo mkdir -p /data/kyc/deployment && sudo chown -R \$(whoami): /data/kyc"

2. Копируем нужные файлы с Alex1:
   rsync -avP \
     /data/projects/kyc/deployment/alex2/ \
     alex2:/data/kyc/deployment/alex2/

   rsync -avP \
     /data/projects/kyc/.env \
     alex2:/data/kyc/deployment/.env

3. Проверь на Alex2:
   ssh alex2 "ls -la /data/kyc/deployment/alex2/"
   # Должны быть docker-compose.alex2.yml, Dockerfile.llamacpp

4. Права:
   ssh alex2 "chmod 600 /data/kyc/deployment/.env"
```

---

### 📝 Промпт 5.3 — Build llama.cpp ROCm

```
Сборка llama.cpp с ROCm поддержкой для gfx1100 — самый долгий шаг Phase 5 (~20-40 мин).

1. На Alex2 создай tmux:
   ssh alex2 "tmux new -d -s llamacpp-build"

2. Внутри tmux запусти build:
   ssh alex2 "tmux send -t llamacpp-build 'cd /data/kyc/deployment/alex2 && docker compose -f docker-compose.alex2.yml build 2>&1 | tee ~/llamacpp-build.log' Enter"

3. Мониторинг (из Alex1):
   ssh alex2 "tail -f ~/llamacpp-build.log" | head -100
   # Ctrl+C когда устал смотреть, build продолжится

4. Ждём завершения (проверять каждые 10 минут):
   ssh alex2 "docker images | grep kycai/llamacpp-rocm"
   # Когда image появится — build завершён

5. Smoke-test что бинарь собрался:
   ssh alex2 "docker run --rm kycai/llamacpp-rocm:latest /workspace/llama.cpp/build/bin/llama-cli --version"
   # Должно показать version + ROCm info

ВОЗМОЖНЫЕ ОШИБКИ:
  - "No space left on device" → ssh alex2 "docker system prune -af"
  - "amdgpu_targets not found" → проверь что base image rocm/dev-ubuntu-24.04:6.4-complete существует, возможно нужна 7.0
  - "hipcc not found" → образ кривой, попробуй rocm/pytorch:rocm7.2.0_ubuntu24.04_py3.12_pytorch_release_2.9.1
```

**Критерий приёмки:** `docker images` на Alex2 содержит `kycai/llamacpp-rocm:latest`.

---

### 📝 Промпт 5.4 — Запуск Chat на Alex2

```
Запуск Chat через llama.cpp:

1. На Alex2:
   ssh alex2 "cd /data/kyc/deployment/alex2 && docker compose -f docker-compose.alex2.yml up -d"

2. Логи:
   ssh alex2 "docker logs -f kyc-llamacpp-chat 2>&1" | head -100
   
   Ожидать:
   a) "llama_model_loader: loaded meta data"
   b) "llm_load_tensors: offloading ... layers to GPU"   (всё на GPU)
   c) "llm_load_tensors: ... GPU0 KV buffer size"
   d) "llama_server: HTTP server listening at http://0.0.0.0:8003"
   
3. Health check:
   ssh alex2 "curl -fsS http://localhost:8003/health"

4. Проверь VRAM:
   ssh alex2 "rocm-smi --showmeminfo vram"
   # Должно быть ~20 GB used

5. Тест inference:
   ssh alex2 "curl -sS -X POST http://localhost:8003/v1/chat/completions \
     -H 'Content-Type: application/json' \
     -d '{
       \"model\": \"kus-chat\",
       \"messages\": [{\"role\": \"user\", \"content\": \"Say hi\"}],
       \"max_tokens\": 32,
       \"temperature\": 0.7
     }' | jq '.choices[0].message.content'"

6. Проверь из Alex1 через приватный линк:
   curl -sS http://10.200.0.2:8003/health && echo OK
   # Если не работает:
   #   ssh alex2 "sudo ufw allow from 10.200.0.1 to any port 8003"
   # или проверь что docker-compose привязал к 10.200.0.2:8003:8003

ВОЗМОЖНЫЕ ОШИБКИ:
  - "failed to initialize HIP" → проверь HSA_OVERRIDE_GFX_VERSION=11.0.0 в compose
  - "no kernel image available" → ROCm архитектура не совпадает, пересобери с AMDGPU_TARGETS=gfx1100
  - "GGUF model file not found" → проверь путь в compose и что файл на хосте
```

**Критерий приёмки:** `curl http://10.200.0.2:8003/health` с Alex1 работает, inference возвращает ответ.

---

## Phase 6 · Integration test

### 🎯 Цель
Проверить что LiteLLM видит все 3 endpoint'а и маршрутизация работает.

### 📝 Промпт 6.1 — Full integration test

```
Комплексный тест всей системы:

1. Проверь healthchecks всех эндпоинтов:

   # Alex1 (локально)
   for svc in "reasoning:8001" "coder:8002" "litellm:4000"; do
     NAME="${svc%:*}"
     PORT="${svc#*:}"
     STATUS=$(curl -fsS -o /dev/null -w "%{http_code}" --max-time 5 "http://localhost:$PORT/health" 2>&1 || echo FAIL)
     echo "Alex1 $NAME: $STATUS"
   done
   
   # Alex2 через private link
   curl -fsS --max-time 5 http://10.200.0.2:8003/health && echo "Alex2 chat: OK"

2. Проверь что LiteLLM router видит Alex2 Chat:
   MASTER_KEY=$(grep ^LITELLM_MASTER_KEY /data/projects/kyc/.env | cut -d= -f2)
   curl -sS http://localhost:4000/health \
     -H "Authorization: Bearer $MASTER_KEY" | jq '.healthy_endpoints, .unhealthy_endpoints'

3. End-to-end routing test:

   # SIMPLE — должен уйти на Alex2 (kus-chat)
   RESP=$(curl -sS -X POST http://localhost:4000/v1/chat/completions \
     -H "Authorization: Bearer $MASTER_KEY" \
     -H "Content-Type: application/json" \
     -d '{"model":"kycai","messages":[{"role":"user","content":"Привет"}]}')
   echo "$RESP" | jq '{model: .model, content: .choices[0].message.content}'
   
   # Проверь лог:
   docker logs kyc-litellm --tail 10 | grep route
   # Должно показать: "to": "kus-chat", "tier": "SIMPLE"

   # COMPLEX — должен уйти на Alex1 Reasoning
   curl -sS -X POST http://localhost:4000/v1/chat/completions \
     -H "Authorization: Bearer $MASTER_KEY" \
     -H "Content-Type: application/json" \
     -d '{"model":"kycai","messages":[{"role":"user","content":"Докажи что простых чисел бесконечно много"}]}' | \
     jq '{model, content: (.choices[0].message.content | .[:300])}'

   # CODE detected — должен уйти на Alex1 Coder
   curl -sS -X POST http://localhost:4000/v1/chat/completions \
     -H "Authorization: Bearer $MASTER_KEY" \
     -H "Content-Type: application/json" \
     -d '{"model":"kycai","messages":[{"role":"user","content":"Напиши python класс Stack с методами push/pop/peek"}]}' | \
     jq '{model}'

4. Test fallback (выключим Alex2 chat и убедимся что router переключится):

   # Stop Alex2 chat
   ssh alex2 "docker stop kyc-llamacpp-chat"
   
   # Тест SIMPLE запроса — должен автоматически fallback на kus-reasoning
   curl -sS -X POST http://localhost:4000/v1/chat/completions \
     -H "Authorization: Bearer $MASTER_KEY" \
     -d '{"model":"kycai","messages":[{"role":"user","content":"Привет"}]}' | \
     jq .model
   # Должно быть: kus-reasoning (fallback сработал)
   
   # Вернуть обратно
   ssh alex2 "docker start kyc-llamacpp-chat"

5. Проверь что из KycAI api (если запущен) всё работает:
   curl -X POST http://localhost:<kycai-port>/api/chat \
     -H "Content-Type: application/json" \
     -d '{"message":"test"}'
```

**Критерий приёмки:** все 3 типа запросов маршрутизируются верно, fallback работает, KycAI API отвечает.

---

### 📝 Промпт 6.2 — Warmup и мониторинг

```
Финальный warmup и установка мониторинга:

1. Предварительно прогрей все модели:
   source /data/projects/kyc/deployment/.venv/bin/activate
   python /data/projects/kyc/deployment/scripts/warm_up_models.py

2. Проверь Prometheus метрики:
   # vLLM exposes /metrics:
   curl -sS http://localhost:8001/metrics | head -20
   curl -sS http://localhost:8002/metrics | head -20
   curl -sS http://localhost:4000/metrics | head -20
   # llama.cpp на Alex2:
   curl -sS http://10.200.0.2:8003/metrics | head -20 || echo "llama.cpp metrics не настроены — это ок"

3. Добавь targets в Prometheus (если есть). Найди конфиг:
   find /data/projects/kyc -name "prometheus*.yml" -type f 2>/dev/null

   Добавь в scrape_configs:
   
   - job_name: 'vllm'
     static_configs:
       - targets: ['vllm-reasoning:8000', 'vllm-coder:8000']
         labels:
           server: alex1
   - job_name: 'litellm'
     static_configs:
       - targets: ['litellm:4000']
         labels:
           server: alex1
   - job_name: 'llamacpp'
     static_configs:
       - targets: ['10.200.0.2:8003']
         labels:
           server: alex2
   
   # Reload prometheus:
   docker kill -s SIGHUP <prometheus-container>

4. Алерты (если Alertmanager настроен):
   
   # High GPU usage:
   - alert: HighGPUMemory
     expr: vllm:gpu_cache_usage_perc > 0.90
     for: 5m
   
   # Slow TTFT:
   - alert: SlowTTFT  
     expr: histogram_quantile(0.95, vllm:time_to_first_token_seconds_bucket) > 10
     for: 5m

Это опционально — базовый deployment уже готов!
```

---

## 🎉 Вся система поднята!

**Что у тебя сейчас есть:**

```
User → Telegram / API
  ↓
LiteLLM Router (localhost:4000) — complexity-based routing
  ├─ SIMPLE/MEDIUM  → Alex2 llama.cpp ROCm (Qwen3.6 GGUF)  @ 10.200.0.2:8003
  ├─ COMPLEX/REASONING → Alex1 vLLM NVFP4 (Qwen3.6 + MTP)   @ localhost:8001
  └─ CODE detected → Alex1 vLLM FP8 (Qwen3-Coder abl)       @ localhost:8002
```

**Полезные команды (integration mode):**

```bash
# Alex1: единые compose args
cd /data/projects/kyc
_COMPOSE_ARGS="-f docker-compose.yml -f docker-compose.models.v2.yml \
  --env-file .env -p kyc"

# Быстрая проверка (шаблон из deployment/.claude/commands/healthcheck.md)
docker compose $_COMPOSE_ARGS ps
ssh alex2 'docker ps --filter name=llamacpp'

# Логи всех LLM сервисов
docker compose $_COMPOSE_ARGS logs -f vllm-reasoning &
docker compose $_COMPOSE_ARGS logs -f vllm-coder &
docker compose $_COMPOSE_ARGS logs -f litellm-proxy &
ssh alex2 'docker logs -f kyc-llamacpp-chat'

# Рестарт одного LLM сервиса
docker compose $_COMPOSE_ARGS restart vllm-reasoning
ssh alex2 'cd /data/kyc/deployment/alex2 && docker compose -f docker-compose.alex2.yml restart'

# Остановить весь kyc стек (⚠️ ломает бота, DB, monitoring — не делать без причины)
docker compose $_COMPOSE_ARGS stop vllm-reasoning vllm-coder litellm-proxy  # только LLM
ssh alex2 'cd /data/kyc/deployment/alex2 && docker compose -f docker-compose.alex2.yml down'
```

## 🔥 Troubleshooting

См. `docs/TROUBLESHOOTING.md` для подробной диагностики.

Быстрые фиксы:

| Симптом | Решение |
|---------|---------|
| vllm-reasoning "no kernel image" | `vllm/vllm-openai:cu130-nightly` нужен, не `v0.11.1` |
| MTP падает | Закомментируй `--speculative-config` в compose |
| 99% диск снова | `scripts/alex1_move_docker_root.sh` + `docker system prune -af` |
| Alex2 offline | Fallback автоматический через LiteLLM → kus-reasoning |
| OOM на Alex1 | Убедись что `--gpu-memory-utilization 0.25 + 0.40 ≤ 0.95` |
| llama.cpp build fail | Проверь ROCm base image совместим с 7.2 |
| Coder не видит FP8 | Проверь что путь в compose `--model /hf-cache/...-FP8` абсолютный |
