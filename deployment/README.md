# KycAI · 3-Model LLM Deployment

**Reasoning + Coder + Chat на 2 серверах (NVIDIA Blackwell + AMD ROCm)**  
All uncensored · Apache 2.0 · Через LiteLLM complexity router.

## 🎯 Старт для Claude Code

```
# На Alex1:
cd /data/projects/kyc/
# Распакуй bundle сюда (получишь /data/projects/kyc/deployment/)

# Открой Claude Code. Он автоматически прочитает:
#   - deployment/CLAUDE.md (инструкция для агента)
#   - deployment/.claude/commands/*.md (slash-команды)
#   - deployment/.claude/agents/*.md (subagents)

# Затем в Claude Code отправь промпт:
"Прочитай docs/DEPLOY_GUIDE.md и начни с Phase 0 — первичный осмотр Alex1."
```

## 📋 Фазы deployment (в Claude Code)

Весь процесс описан в `docs/DEPLOY_GUIDE.md` с готовыми промптами:

| Фаза | Что | Время |
|------|-----|-------|
| Phase 0 | Подготовка Alex1 (mount 20TB, disk cleanup) | 30-60 min |
| Phase 1 | Bundle + .env + network | 10 min |
| Phase 2 | Download моделей ~102 GB | 1-3 hours |
| Phase 3 | Квантизация Coder BF16→FP8 | 1-2 hours |
| Phase 4 | Deploy Alex1 (Reasoning + Coder + LiteLLM) | 30 min |
| Phase 5 | Deploy Alex2 (llama.cpp ROCm) | 1 hour |
| Phase 6 | Integration test + routing | 15 min |

**Итого:** ~5-8 часов reality time (если всё хорошо).

## 🏗️ Архитектура

```
User → Telegram / API
  ↓
LiteLLM Router (Alex1:4000) — complexity-based routing
  ├─ SIMPLE/MEDIUM  → Alex2 llama.cpp ROCm (Qwen3.6 Q4_K_M) @10.200.0.2:8003
  ├─ COMPLEX/REASON → Alex1 vLLM NVFP4 (Qwen3.6+MTP)        @localhost:8001
  └─ CODE detected  → Alex1 vLLM FP8 (Qwen3-Coder abl)       @localhost:8002
```

## 📊 Модели

| Роль | Модель | Формат | Размер | Сервер |
|------|--------|--------|--------|--------|
| Reasoning | sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4 | NVFP4 | 22 GB | Alex1 |
| Coder | huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated → FP8 | FP8 (квант.) | 32 GB | Alex1 |
| Chat | Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF (Q4_K_M) | GGUF | 20 GB | Alex2 |

## 📁 Структура bundle

```
deployment/
├── CLAUDE.md                          ← Claude Code читает автоматически
├── README.md                          ← ты здесь
├── .env.example                       → cp .env
├── .claude/
│   ├── commands/                      # slash-команды
│   │   ├── deploy-alex1.md
│   │   ├── deploy-alex2.md
│   │   ├── prefetch-models.md
│   │   ├── quantize-coder.md
│   │   ├── healthcheck.md
│   │   └── warmup.md
│   └── agents/                        # subagents
│       ├── alex1-operator.md
│       └── alex2-operator.md
├── alex2/
│   ├── docker-compose.alex2.yml       # Chat llama.cpp
│   └── Dockerfile.llamacpp            # ROCm build
├── litellm/
│   ├── litellm-config.yaml
│   ├── complexity_router.py
│   └── pre_call_hook.py
├── scripts/
│   ├── alex1_mount_20tb.sh            # ← PHASE 0
│   ├── alex1_disk_cleanup.sh
│   ├── alex1_move_docker_root.sh
│   ├── prefetch_models.py             # ← PHASE 2
│   ├── quantize_coder_fp8.py          # ← PHASE 3
│   └── warm_up_models.py              # ← PHASE 6
├── config/
│   └── sampling_settings.py           # → в your-project/config/
└── docs/
    └── DEPLOY_GUIDE.md                # ⭐ главный документ с промптами
```

## 🎮 Slash commands для Claude Code

В Claude Code доступны через `/`:

- `/deploy-alex1` — запустить все сервисы на Alex1
- `/deploy-alex2` — bootstrap + запуск Chat на Alex2
- `/prefetch-models` — скачать 3 модели
- `/quantize-coder` — FP8 квантизация Coder
- `/healthcheck` — проверка всех компонентов
- `/warmup` — прогрев моделей

## 🔑 Первые шаги в Claude Code

**Промпт 1: Первичный осмотр**
```
Прочитай deployment/CLAUDE.md и deployment/docs/DEPLOY_GUIDE.md.
Запусти Phase 0 — Промпт 0.1 (первичный осмотр Alex1).
Покажи мне что видишь.
```

**Промпт 2: После осмотра**
```
Теперь выполни Phase 0 — Промпт 0.2 (монтирование 20TB диска).
Будь внимателен с DEVICE — не форматируй не тот диск.
```

Остальные промпты — по DEPLOY_GUIDE.md.

## ⚠️ Important

1. **Abliterated = no safety filter.** Фильтры контента пользователь добавляет сам.
2. **Модели большие.** 20TB диск обязателен — `/` на Alex1 99% full без него.
3. **Blackwell требует cu130.** Не используй обычный `vllm/vllm-openai:latest`.
4. **MTP vs prefix cache.** MTP на Reasoning снижает prefix cache с 92% до 71%. Если диалоговый трафик с повторами — отключи MTP в compose.

## 📚 Источники

- Qwen3.6 model card: https://huggingface.co/Qwen/Qwen3.6-35B-A3B-FP8
- huihui-ai коллекция: https://huggingface.co/huihui-ai
- NVFP4 версия: https://huggingface.co/sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4
- GGUF для Alex2: https://huggingface.co/Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF
- vLLM Qwen recipe: https://docs.vllm.ai/projects/recipes/en/latest/Qwen/Qwen3.5.html
- llama.cpp ROCm: https://rocmdocs.amd.com/projects/install-on-linux/en/docs-6.4.3/install/3rd-party/llama-cpp-install.html
