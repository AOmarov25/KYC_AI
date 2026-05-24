# Техническое задание: KuS AI Platform

## Содержание

1. [Общее описание продукта](#1-общее-описание-продукта)
2. [Бизнес-модель и монетизация](#2-бизнес-модель-и-монетизация)
3. [Целевая аудитория и этапы роста](#3-целевая-аудитория-и-этапы-роста)
4. [Серверная инфраструктура](#4-серверная-инфраструктура)
5. [Архитектура системы](#5-архитектура-системы)
6. [Технологический стек](#6-технологический-стек)
7. [Модуль 1: KuS AI Chatbot (общий бот)](#7-модуль-1-kus-ai-chatbot-общий-бот)
8. [Модуль 2: ZeroClaw (персональный бот)](#8-модуль-2-zeroclaw-персональный-бот)
9. [База данных](#9-база-данных)
10. [REST API](#10-rest-api)
11. [Telegram-команды](#11-telegram-команды)
12. [LLM-инфраструктура](#12-llm-инфраструктура)
13. [Безопасность](#13-безопасность)
14. [Docker / DevOps](#14-docker--devops)
15. [Тестирование](#15-тестирование)
16. [Текущий статус реализации](#16-текущий-статус-реализации)
17. [Оставшиеся задачи (TODO)](#17-оставшиеся-задачи-todo)
18. [Контрольный чек-лист запуска](#18-контрольный-чек-лист-запуска)
19. [Риски и ограничения](#19-риски-и-ограничения)
20. [Глоссарий](#20-глоссарий)

---

## 1. Общее описание продукта

**KuS AI Platform** — коммерческая AI-платформа на базе Telegram, работающая на собственном сервере с локальными LLM-моделями. Платформа предоставляет два режима работы:

### Режим 1: KuS AI Chatbot (`@KuSAIBot`)

Общий Telegram-бот, доступный всем пользователям. Встроенный AI-роутер автоматически выбирает оптимальную модель (8B / 24B / 70B параметров) в зависимости от сложности запроса. Поддерживает тарифные планы Free и Pro с ограничением по количеству запросов и токенов.

### Режим 2: ZeroClaw KuS AI (персональный)

Пользователь создает собственного Telegram-бота через @BotFather, передает токен платформе. Платформа разворачивает изолированный Docker-контейнер ZeroClaw с персональным ботом, подключенным к общему LLM-бэкенду. Полный AI-агент с инструментами, памятью и автономной работой.

### Ключевые преимущества

- **Полная приватность**: все данные остаются на собственном сервере, никакие запросы не уходят в облачные API
- **Низкие операционные затраты**: после покупки сервера расходы минимальны (электричество + интернет)
- **Масштабируемость**: от 5 друзей до 100+ подписчиков без изменения архитектуры
- **Два продукта в одном**: простой чатбот для масс-маркета + премиум-агент для продвинутых пользователей

---

## 2. Бизнес-модель и монетизация

### 2.1 Тарифные планы

| Параметр | Free | Pro | ZeroClaw |
|----------|------|-----|----------|
| **Цена** | 0 руб/мес | 499-990 руб/мес | 1990-2990 руб/мес |
| **Запросов/день (RPD)** | 5 | Без ограничений | Без ограничений |
| **Запросов/мин (RPM)** | 10 | 60 | Без ограничений |
| **Токенов/день (TPD)** | 50 000 | 500 000 | Без ограничений |
| **Модели** | Только 8B | 8B + 24B + 70B | 8B + 24B + 70B |
| **RAG (база знаний)** | Нет | Да | Да |
| **История** | 20 сообщений | 50 сообщений | 100 сообщений |
| **Голос (TTS/STT)** | Нет | Да | Да |
| **Песочница (код)** | Нет | Да | Да |
| **Свой бот** | Нет | Нет | Да |

### 2.2 Экономика проекта

**Начальные инвестиции:**

| Статья | Стоимость |
|--------|-----------|
| Сервер (RTX PRO 6000 96GB, EPYC 9334, 512GB RAM) | ~900 000 - 1 200 000 руб |
| Настройка и развертывание | 0 руб (своими руками) |
| Домен + SSL | ~2 000 руб/год |
| **Итого** | **~900 000 - 1 200 000 руб** |

**Ежемесячные расходы:**

| Статья | Стоимость |
|--------|-----------|
| Электричество (~500-800 Вт 24/7) | ~3 000 - 5 000 руб/мес |
| Интернет (статический IP) | ~1 000 - 2 000 руб/мес |
| **Итого** | **~4 000 - 7 000 руб/мес** |

**Прогноз дохода (этап 2 — 50 пользователей):**

| Источник | Кол-во | Цена | Доход/мес |
|----------|--------|------|-----------|
| Free users | 30 | 0 | 0 |
| Pro подписка | 15 | 990 руб | 14 850 руб |
| ZeroClaw подписка | 5 | 2 990 руб | 14 950 руб |
| **Итого** | | | **~29 800 руб/мес** |

**Точка безубыточности (ежемесячно):** 5-7 платных подписчиков покрывают операционные расходы.

**Окупаемость сервера:** 30-40 месяцев при 50 пользователях, 12-18 месяцев при 100+ пользователях.

### 2.3 Способы оплаты (TODO — не реализовано)

- Telegram Stars (нативная оплата в Telegram)
- ЮKassa / Tinkoff Pay (банковские карты РФ)
- Криптовалюта (USDT/TON — опционально)
- Ручной перевод + активация через admin-команду

---

## 3. Целевая аудитория и этапы роста

### Этап 1: Альфа (5-10 человек)

- **Аудитория:** друзья, знакомые
- **Цель:** обкатка стабильности, сбор обратной связи
- **Монетизация:** нет (бесплатный доступ)
- **Критерий перехода:** 2 недели без критических багов

### Этап 2: Бета (10-50 человек)

- **Аудитория:** знакомые знакомых, первые подписчики из Telegram-каналов
- **Цель:** валидация бизнес-модели, первая монетизация
- **Монетизация:** Free + Pro планы
- **Критерий перехода:** 10+ платных подписчиков

### Этап 3: Запуск (50-100+ человек)

- **Аудитория:** органический рост, реклама в Telegram
- **Цель:** стабильный доход, запуск ZeroClaw
- **Монетизация:** Free + Pro + ZeroClaw
- **Маркетинг:** Telegram-канал `@KuSAI`, посты в тематических группах

### Этап 4: Масштабирование (100+ человек)

- **Доп. возможности:** второй сервер для резервирования, веб-панель управления
- **Партнёрская программа:** реферальные ссылки с бонусом

---

## 4. Серверная инфраструктура

### Железо

| Компонент | Характеристики |
|-----------|----------------|
| GPU | NVIDIA RTX PRO 6000 — **96 GB VRAM** |
| CPU | AMD EPYC 9334 — 32 ядра / 64 потока |
| RAM | 512 GB DDR5 |
| Диск | NVMe SSD (рекомендуется 1 TB+) |
| Сеть | 1 Gbps, статический IP |
| ОС | Ubuntu 22.04 LTS Server (рекомендация) |

### Распределение VRAM (96 GB)

| Модель | Параметры | Формат | VRAM |
|--------|-----------|--------|------|
| Dolphin3.0-Llama3.1-8B | 8B | FP16 | ~16 GB |
| Dolphin-Mistral-24B-Venice | 24B | FP16 | ~48 GB |
| Qwen3-Coder-Next (GGUF Q4) | 70B | Q4_K_M | ~32 GB |
| **Итого** | | | **~96 GB** |

### Распределение RAM (512 GB)

| Компонент | Потребление |
|-----------|------------|
| 3 экземпляра vLLM | ~60-80 GB |
| PostgreSQL | ~2-4 GB |
| Redis | ~1-2 GB |
| Platform (FastAPI + aiogram) | ~500 MB |
| 50 контейнеров ZeroClaw (по ~5 MB) | ~250 MB |
| ОС + буферы | ~10 GB |
| **Свободно** | **~400 GB** |

---

## 5. Архитектура системы

```
                      Telegram Users
                           │
            ┌──────────────┼──────────────┐
            ▼                              ▼
   @KuSAIBot (main)              @UserBot1, @UserBot2...
   (aiogram, long-polling)        (ZeroClaw containers)
            │                              │
            ▼                              │
┌─────────────────────────────┐            │
│  KuS AI Platform (FastAPI)  │            │
│                             │            │
│  ┌── Chat Module ─────────┐ │            │
│  │ Intent Router (chat/    │ │            │
│  │   coder classification) │ │            │
│  │ Complexity Router (8B/  │ │            │
│  │   24B/70B selection)    │ │            │
│  │ Rate Limiter (RPM/RPD/  │ │            │
│  │   TPD per plan)         │ │            │
│  │ Chat History (Redis)    │ │            │
│  │ Skills Loader (keyword) │ │            │
│  │ Profile Context         │ │            │
│  │ Streaming Support       │ │            │
│  └─────────────────────────┘ │            │
│                             │            │
│  ┌── ZeroClaw Module ─────┐ │            │
│  │ Token Validator         │ │            │
│  │ Container Orchestrator  │◄────────────┘
│  │ Service Layer (encrypt  │ │  (manages lifecycle)
│  │   + Docker + DB)        │ │
│  └─────────────────────────┘ │
│                             │
│  ┌── API ─────────────────┐ │
│  │ /health, /health/ready  │ │
│  │ /metrics (Prometheus)   │ │
│  │ /api/zeroclaw/* (CRUD)  │ │
│  │ /docs (Swagger, dev)    │ │
│  └─────────────────────────┘ │
└─────────────────────────────┘
            │
   ┌────────┼────────┐
   ▼                  ▼
LiteLLM Proxy    PostgreSQL + Redis
 (port 4000)
   │
   ├─── vLLM 8B  (port 8001)
   ├─── vLLM 24B (port 8002)
   └─── vLLM 70B (port 8003)
```

### Ключевые решения

- **Монолит**: FastAPI-приложение управляет и чатботом, и ZeroClaw-оркестрацией. Микросервисная архитектура на данном этапе избыточна.
- **LiteLLM Proxy**: единая точка доступа ко всем LLM-моделям. Используется и платформой, и ZeroClaw-контейнерами.
- **Docker SDK**: платформа управляет ZeroClaw-контейнерами программно через Docker socket.
- **Единая сеть**: все сервисы в Docker-сети `kus-internal` — прямая адресация по имени сервиса.

---

## 6. Технологический стек

### Backend

| Технология | Версия | Назначение |
|------------|--------|------------|
| Python | >= 3.12 | Основной язык |
| FastAPI | >= 0.115 | REST API, health checks |
| aiogram | >= 3.10 | Telegram Bot API (async, FSM) |
| SQLAlchemy | >= 2.0 (async) | ORM для PostgreSQL |
| asyncpg | >= 0.29 | Async PostgreSQL драйвер |
| redis[hiredis] | >= 5.0 | Кэш, rate limiting, история чата |
| LiteLLM | >= 1.0 | Унифицированный LLM-клиент |
| Docker SDK | >= 7.0 | Управление контейнерами ZeroClaw |
| cryptography | >= 42.0 | Fernet-шифрование токенов |
| httpx | >= 0.27 | HTTP-клиент (валидация токенов) |
| structlog | >= 24.1 | Структурированное логирование |
| pydantic | >= 2.7 | Валидация и настройки |
| pydantic-settings | >= 2.3 | Конфигурация из .env |
| pgvector | >= 0.3 | Векторные embeddings для RAG |

### Инфраструктура

| Технология | Версия | Назначение |
|------------|--------|------------|
| PostgreSQL | 16 + pgvector | Основная БД |
| Redis | 7 (Alpine) | Кэш, сессии, лимиты |
| LiteLLM Proxy | latest | LLM-шлюз |
| vLLM | latest | Inference-сервер для LLM |
| Docker Compose | v2 | Оркестрация сервисов |
| ZeroClaw | latest | Персональный AI-агент |

### Тестирование и качество

| Инструмент | Назначение |
|------------|------------|
| pytest | Юнит-тесты |
| pytest-asyncio | Async тесты |
| ruff | Линтер + форматтер |
| coverage | Покрытие кода |
| FakeRedis (custom) | In-memory мок Redis |

---

## 7. Модуль 1: KuS AI Chatbot (общий бот)

### 7.1 Потоковая обработка сообщения

```
Пользователь отправляет текст в @KuSAIBot
                │
                ▼
1. AccessMiddleware — проверка доступа (allowlist / pairing)
                │
                ▼
2. Определение плана пользователя (Redis cache → DB fallback)
                │
                ▼
3. Rate Limiting — проверка RPM и RPD лимитов
   │ Если превышен → ответ "Превышен лимит запросов..."
                │
                ▼
4. Classify Complexity → выбор модели (8B / 24B / 70B)
   │ Free план → всегда 8B
   │ Простой запрос → 8B
   │ Средний → 24B
   │ Сложный (код, математика) → 70B
                │
                ▼
5. Classify Intent → определение роли (chat / coder)
                │
                ▼
6. Загрузка профиля пользователя (имя, язык, цели)
                │
                ▼
7. Загрузка истории чата (последние N сообщений из Redis)
                │
                ▼
8. Вызов LLM-агента (stream или batch)
   │ При ошибке → "Произошла ошибка при обращении к модели"
                │
                ▼
9. Сохранение в историю (user + assistant messages)
                │
                ▼
10. Token accounting (подсчёт использованных токенов)
```

### 7.2 Маршрутизация моделей (3-tier)

Классификация сложности выполняется по ключевым словам:

**70B (сложные задачи):**
- Код: `код`, `code`, `python`, `javascript`, `function`, `debug`, `sql`, `api`, `class`, `test`, `docker`, `deploy`, `refactor`
- Математика: `доказательство`, `proof`, `теорема`, `уравнение`, `интеграл`, `матрица`, `оптимизация`

**24B (средние задачи):**
- Анализ: `объясни`, `explain`, `анализ`, `analysis`, `сравни`, `compare`, `почему`, `why`
- Планирование: `план`, `plan`, `стратегия`, `strategy`, `рекомендация`, `recommend`
- Обзор: `суммируй`, `summarize`, `резюме`, `обзор`, `review`

**8B (простые задачи):**
- Все остальные запросы (приветствия, переводы, короткие вопросы)

### 7.3 Классификация намерений (chat vs coder)

Отдельный классификатор определяет роль (chat или coder) по ключевым словам для выбора системного промпта. Ключевые слова coder: `код`, `code`, `python`, `function`, `debug`, `bug`, `script`, `sql`, `git`, `algorithm`, `regex`, `json`, `yaml`, `bash`, `npm`, `pip` и др.

### 7.4 Управление доступом

Три режима контроля доступа (настраивается через `DM_POLICY`):

- **`open`** — доступен всем
- **`allowlist`** — только по белому списку (admin добавляет через `/approve`)
- **`pairing`** — пользователь запрашивает код, admin подтверждает (6-значный код, TTL 1 час)

### 7.5 Система рейт-лимитирования

Redis-based с TTL:

| Ключ | TTL | Описание |
|------|-----|----------|
| `rate:rpm:{tid}` | 60 сек | Запросы в минуту |
| `rate:rpd:{tid}` | 86400 сек | Запросы в день |
| `rate:tpd:{tid}` | 86400 сек | Токены в день |

Сообщения об ошибках на **русском языке**: `"Превышен лимит запросов: 10/10 rpm. Сброс через 45 с."`

### 7.6 Чат-история

Redis-backed JSON list по ключу `chat:history:{tid}`:
- Загрузка: `load_history(redis, tid)` → `list[{role, content}]`
- Добавление: `append_message(redis, tid, role, content)`
- Обрезка: `trim_history(redis, tid, max_messages)` — оставляет последние N
- Очистка: `clear_history(redis, tid)` — полное удаление

### 7.7 Профиль пользователя

Онбординг-визард (`/start` → `/profile`) собирает:
- Имя пользователя
- Дата рождения
- Часовой пояс
- Язык (ru / en)
- Цели
- Заметки

Профиль инжектируется в системный промпт (`build_profile_context`).

### 7.8 RAG (Retrieval-Augmented Generation)

- Embeddings: SHA-256 based stub (будет заменён на BAAI/bge-m3)
- Хранилище: PostgreSQL + pgvector (IVFFlat cosine index)
- Tenant isolation: каждый пользователь видит только свои документы
- Параметры: `top_k=5`, `score_threshold=0.7`

### 7.9 Инструменты (Tools)

| Инструмент | Статус | Описание |
|------------|--------|----------|
| **Search** | Реализован | Tavily (платный) + DuckDuckGo (fallback) |
| **Voice** | Stub | Whisper STT + TTS (заглушки) |
| **Sandbox** | Реализован | Выполнение Python-кода в Docker-контейнере |

Инструменты гейтятся по плану: `check_feature(plan, feature)` → `FeatureNotAvailableError`.

---

## 8. Модуль 2: ZeroClaw (персональный бот)

### 8.1 Что такое ZeroClaw

ZeroClaw — security-first Rust-based AI-ассистент. Выбран вместо OpenClaw из-за критических уязвимостей последнего (CVE-2026-25253 RCE, 341 вредоносный скилл в ClawHub, 42k открытых инстансов).

**Преимущества ZeroClaw:**
- ~5 MB RAM в простое (vs ~200-400 MB у OpenClaw)
- Нет skill marketplace (нет supply chain атак)
- Localhost-only gateway по умолчанию
- Non-root контейнер (UID 65534)
- Нативная поддержка vLLM/LiteLLM через `custom:` провайдер

### 8.2 Пользовательский сценарий подключения

```
Пользователь → /zeroclaw
    │
    ▼
Бот показывает описание + кнопки:
    [Подключить ZeroClaw]  [Отмена]
    │
    ▼ (нажал "Подключить")
Бот: "Отправьте токен BotFather"
    │
    ▼
Пользователь отправляет: 123456789:AABBccDDeeFF...
    │
    ▼
1. Проверка формата (regex: ^\d{5,15}:[A-Za-z0-9_-]{20,}$)
2. Онлайн-валидация через Telegram API (getMe)
3. Шифрование токена (Fernet AES)
4. Сохранение в БД (zeroclaw_instances)
5. Запуск Docker-контейнера
    │
    ▼
Бот: "ZeroClaw запущен! Ваш бот: @username_bot"
```

### 8.3 Контейнерная конфигурация

Каждый ZeroClaw-контейнер:

```yaml
# Docker container spec
Name: zeroclaw-{telegram_id}
Image: ghcr.io/zeroclaw-labs/zeroclaw:latest
User: "65534" (nobody — non-root)
Memory limit: 256 MB
CPU limit: 0.25 cores
Network: kus-internal
Restart: unless-stopped

Environment:
  TELEGRAM_BOT_TOKEN: {encrypted_user_token}
  API_KEY: {litellm_master_key}
  PROVIDER: "custom:http://litellm-proxy:4000/v1"
  ZEROCLAW_MODEL: "kus-ai-24b"
```

### 8.4 Жизненный цикл контейнера

| Операция | Метод | Описание |
|----------|-------|----------|
| **Создание** | `orchestrator.create()` | `docker.containers.run()` — запуск нового контейнера |
| **Остановка** | `orchestrator.stop()` | `container.stop(timeout=10)` — graceful shutdown |
| **Запуск** | `orchestrator.start()` | `container.start()` — возобновление остановленного |
| **Удаление** | `orchestrator.remove()` | `container.remove(force=True, v=True)` — с удалением volumes |
| **Статус** | `orchestrator.get_status()` | `container.status` или `"not_found"` |

### 8.5 Ресурсный бюджет

- 1 контейнер ZeroClaw idle: ~5 MB RAM
- 50 контейнеров: ~250 MB RAM
- 100 контейнеров: ~500 MB RAM
- Лимит на сервере: ~400 GB свободной RAM → теоретически до 80 000 контейнеров

### 8.6 Сервисный слой

`ZeroClawService` координирует:
1. **Шифрование** токена (Fernet) через `crypto.tokens.encrypt_token()`
2. **Docker-операции** через `ContainerOrchestrator`
3. Возвращает результат: `{container_id, token_enc, bot_username, status}`

---

## 9. База данных

### 9.1 PostgreSQL + pgvector

Три SQL-миграции запускаются автоматически через `docker-entrypoint-initdb.d`:

**001_init.sql** — основная схема:
- `users` — пользователи (UUID PK, telegram_id, role, plan)
- `user_profiles` — профили (display_name, birth_date, timezone, language, goals)
- `user_settings` — настройки (model_preference, rag_enabled, voice_enabled)
- `embeddings` — векторные embeddings для RAG (vector(1536), IVFFlat index)
- Триггеры `set_updated_at()` на profiles и settings

**002_user_access.sql** — контроль доступа:
- `user_access` — заявки (telegram_id, status: pending/approved/denied, pairing code)

**003_zeroclaw.sql** — ZeroClaw:
- `zeroclaw_instances` — инстансы (user_id, telegram_token_enc BYTEA, bot_username, container_id, status)
- `subscriptions` — подписки (user_id, plan, started_at, expires_at, active)

### 9.2 Redis

Используется для:
- **Rate limiting**: `rate:rpm:{tid}`, `rate:rpd:{tid}`, `rate:tpd:{tid}`
- **Чат-история**: `chat:history:{tid}` (JSON list)
- **Кэш планов**: `plan:{tid}` (TTL 5 мин)
- **Pairing codes**: `pair:{telegram_id}` (TTL 1 час)
- **Сессии**: FSM-состояния aiogram

### 9.3 Схема таблиц

```sql
-- users
users (id UUID PK, telegram_id BIGINT, role user_role, plan user_plan,
       is_active BOOLEAN, created_at, last_seen_at)

-- user_profiles
user_profiles (id UUID PK, user_id FK→users, display_name, birth_date,
               timezone, language, goals, preferences JSONB, notes,
               onboarding_complete, updated_at)

-- user_settings
user_settings (id UUID PK, user_id FK→users, model_preference,
               rag_enabled, voice_enabled, updated_at)

-- embeddings
embeddings (id UUID PK, user_id FK→users, content TEXT, content_hash,
            embedding vector(1536), source, metadata JSONB, created_at)
            UNIQUE(user_id, content_hash)

-- user_access
user_access (id UUID PK, telegram_id BIGINT UNIQUE, status, created_at,
             approved_at, approved_by, last_pairing_code)

-- zeroclaw_instances
zeroclaw_instances (id UUID PK, user_id FK→users, telegram_token_enc BYTEA,
                    bot_username, container_id, status, created_at, last_active_at)
                    CHECK (status IN ('creating','running','stopped','error'))

-- subscriptions
subscriptions (id UUID PK, user_id FK→users, plan, started_at, expires_at, active)
              CHECK (plan IN ('free','pro','zeroclaw'))
```

---

## 10. REST API

### 10.1 Health & Operations

| Метод | Путь | Описание |
|-------|------|----------|
| GET | `/health` | Статус "ok" + uptime |
| GET | `/health/ready` | Readiness probe: postgres + redis + vLLM (degraded-aware) |
| GET | `/metrics` | Prometheus-метрики (опционально) |
| GET | `/docs` | Swagger UI (только dev) |

### 10.2 ZeroClaw Management

| Метод | Путь | Описание | Статус |
|-------|------|----------|--------|
| GET | `/api/zeroclaw/my?tid={id}` | Список инстансов пользователя | Stub (TODO) |
| POST | `/api/zeroclaw/{id}/stop` | Остановить контейнер | Stub (TODO) |
| POST | `/api/zeroclaw/{id}/start` | Запустить контейнер | Stub (TODO) |
| DELETE | `/api/zeroclaw/{id}` | Удалить контейнер | Stub (TODO) |

**Примечание:** REST API эндпоинты ZeroClaw сейчас возвращают заглушки. Требуется подключение к реальному `ZeroClawService` и аутентификация запросов.

---

## 11. Telegram-команды

### 11.1 Основные команды

| Команда | Router | Описание |
|---------|--------|----------|
| `/start` | onboarding | Приветствие, начало онбординга |
| `/skip` | onboarding | Пропустить шаг онбординга |
| `/cancel` | onboarding | Отменить онбординг |
| `/profile` | onboarding | Показать/редактировать профиль |

### 11.2 Сессионные команды

| Команда | Router | Описание |
|---------|--------|----------|
| `/new` | session_commands | Начать новый чат (очистка истории) |
| `/reset` | session_commands | Полный сброс (история + кэш) |
| `/status` | session_commands | Текущий план, лимиты, использование |
| `/usage` | session_commands | Детальная статистика использования |

### 11.3 Admin-команды

| Команда | Router | Описание |
|---------|--------|----------|
| `/approve {tid}` | admin_commands | Одобрить доступ пользователю |
| `/deny {tid}` | admin_commands | Отклонить доступ |
| `/broadcast {msg}` | admin_commands | Рассылка всем пользователям |

### 11.4 ZeroClaw-команды

| Команда | Router | Описание |
|---------|--------|----------|
| `/zeroclaw` | zeroclaw_commands | Начать подключение ZeroClaw (FSM) |

### 11.5 Порядок регистрации роутеров (приоритет)

```python
1. AccessMiddleware          # Проверка доступа (все сообщения)
2. admin_commands            # /approve, /deny, /broadcast
3. session_commands          # /new, /reset, /status, /usage
4. onboarding               # /start, /skip, /cancel, /profile
5. zeroclaw_commands         # /zeroclaw (FSM)
6. main_router (handlers.py) # Текстовый fallback → LLM
```

---

## 12. LLM-инфраструктура

### 12.1 vLLM — inference-серверы

Три экземпляра vLLM, каждый обслуживает одну модель:

| Сервис | Модель | Порт | Назначение |
|--------|--------|------|------------|
| vllm-8b | `dphn/Dolphin3.0-Llama3.1-8B` | 8001 | Простые запросы |
| vllm-24b | `dphn/Dolphin-Mistral-24B-Venice-Edition` | 8002 | Средние задачи |
| vllm-70b | `unsloth/Qwen3-Coder-Next-GGUF` | 8003 | Сложные (код, математика) |

Параметры запуска: `--enable-auto-tool-choice --tool-call-parser hermes`

### 12.2 LiteLLM Proxy — единый шлюз

Конфигурация `litellm-config.yaml`:

```yaml
model_list:
  - model_name: kus-ai-8b    # → vllm-8b:8001
  - model_name: kus-ai-24b   # → vllm-24b:8002
  - model_name: kus-ai-70b   # → vllm-70b:8003
  - model_name: kus-embed     # → BAAI/bge-m3 на vllm-8b:8001

litellm_settings:
  drop_params: true
  set_verbose: false

general_settings:
  master_key: sk-kus-master-key
```

RPM/TPM лимиты на уровне LiteLLM:
- 8B: 120 RPM, 200K TPM
- 24B: 60 RPM, 100K TPM
- 70B: 30 RPM, 50K TPM

### 12.3 Embedding-модель

- Модель: `BAAI/bge-m3` (multilingual)
- Запускается на том же vLLM-инстансе (8B)
- Размерность: 1536
- Используется для RAG

---

## 13. Безопасность

### 13.1 Шифрование токенов

- Алгоритм: **Fernet (AES-128-CBC + HMAC-SHA256)**
- Ключ: генерируется `cryptography.fernet.Fernet.generate_key()` (44 байта, base64)
- Хранение ключа: переменная окружения `TOKEN_ENCRYPTION_KEY`
- Токены шифруются перед сохранением в БД (`telegram_token_enc BYTEA`)

### 13.2 Изоляция ZeroClaw-контейнеров

- Каждый контейнер запускается под **non-root** (UID 65534 — `nobody`)
- Ограничение ресурсов: 256 MB RAM, 0.25 CPU
- Нет доступа к хост-файловой системе
- Нет Docker socket внутри контейнера
- Изолированная Docker-сеть `kus-internal`
- `restart: unless-stopped` — автоматический перезапуск

### 13.3 Контроль доступа к боту

- AccessMiddleware проверяет каждое входящее сообщение
- Три режима: open / allowlist / pairing
- Admin-команды доступны только из `ADMIN_TELEGRAM_IDS`

### 13.4 Безопасность API

- `/docs` (Swagger) отключен в production
- Health-эндпоинты не требуют авторизации (для Docker healthcheck)
- ZeroClaw API endpoints — **TODO: требуется аутентификация** (JWT или API key)

### 13.5 Безопасность данных

- Все пароли и ключи — в `.env` файле (не в коде)
- Docker-сеть `kus-internal` не проброшена наружу (кроме API:8000 и LiteLLM:4000)
- PostgreSQL без внешнего доступа (только через Docker-сеть)

---

## 14. Docker / DevOps

### 14.1 docker-compose.yml

Текущие сервисы:

| Сервис | Образ | Порт | Описание |
|--------|-------|------|----------|
| `api` | `kycai-api:latest` (build) | 8000 | FastAPI + Telegram bot |
| `litellm-proxy` | `ghcr.io/berriai/litellm:main-latest` | 4000 | LLM-шлюз |
| `postgres` | `pgvector/pgvector:pg16` | 5432 | БД |
| `redis` | `redis:7-alpine` | 6379 | Кэш |

**НЕ включены в docker-compose (запускаются отдельно):**

| Сервис | Образ | Порт | Описание |
|--------|-------|------|----------|
| `vllm-8b` | `vllm/vllm-openai:latest` | 8001 | Inference 8B |
| `vllm-24b` | `vllm/vllm-openai:latest` | 8002 | Inference 24B |
| `vllm-70b` | `vllm/vllm-openai:latest` | 8003 | Inference 70B |

vLLM-сервисы требуют GPU passthrough и запускаются отдельным `docker-compose.vllm.yml` (TODO).

### 14.2 Dockerfile (backend)

```dockerfile
FROM python:3.12-slim
# Multi-stage build: deps layer → final image
# Editable install, uvicorn CMD
EXPOSE 8000
```

### 14.3 Health Checks

| Сервис | Команда | Интервал |
|--------|---------|----------|
| api | `urllib.request.urlopen('/health/ready')` | 10s |
| postgres | `pg_isready -U kycai -d kycai` | 5s |
| redis | `redis-cli ping` | 5s |

### 14.4 Переменные окружения (.env)

```env
# Обязательные
TELEGRAM_BOT_TOKEN=       # Токен основного бота @KuSAIBot
DATABASE_URL=             # PostgreSQL connection string
REDIS_URL=                # Redis connection string
TOKEN_ENCRYPTION_KEY=     # Fernet key для шифрования токенов ZeroClaw
LITELLM_PROXY_URL=        # http://litellm-proxy:4000/v1
LITELLM_MASTER_KEY=       # Master key для LiteLLM Proxy

# Опциональные
APP_ENV=development       # development | staging | production
LOG_LEVEL=INFO
ADMIN_TELEGRAM_IDS=       # Через запятую: 123456,789012
ALLOW_FROM_IDS=           # Whitelist (если dm_policy=allowlist)
DM_POLICY=pairing         # open | allowlist | pairing
STREAM_MODE=false         # true для streaming ответов
TAVILY_API_KEY=           # Для инструмента поиска
```

---

## 15. Тестирование

### 15.1 Текущий результат

```
219 passed, 4 skipped, 0 failed
```

4 пропущенных теста — symlink-тесты для workspace security (не работают на Windows).

### 15.2 Структура тестов (33 файла)

| Файл | Модуль | Тестов |
|------|--------|--------|
| test_access_cache.py | access | Кэширование доступа |
| test_access_pairing_core.py | access | Pairing-коды |
| test_api_zeroclaw.py | api | REST API ZeroClaw |
| test_bot_agent.py | agents | LLM-агент |
| test_chat_history.py | chat | Redis-история |
| test_crypto_tokens.py | crypto | Fernet-шифрование |
| test_health.py | main | /health endpoint |
| test_intent_router.py | agents | Intent classification |
| test_litellm_provider.py | llm | Model provider |
| test_llm_router.py | llm | LLM routing |
| test_metrics_endpoint.py | observability | /metrics |
| test_model_routing.py | agents | 3-tier routing |
| test_orchestrator_prompt.py | agents | Orchestrator |
| test_plan_resolution.py | db | Plan caching |
| test_rag_isolation.py | rag | Tenant isolation |
| test_rate_limiter.py | rate_limit | RPM/TPD limits |
| test_ready_checks.py | main | /health/ready |
| test_ready_checks_vllm.py | main | vLLM health |
| test_skills_loader.py | skills | Skills loading |
| test_status_usage_format.py | telegram | /status format |
| test_streaming_chunking.py | telegram | Stream reply |
| test_telegram_access_middleware.py | telegram | Access middleware |
| test_token_validator.py | zeroclaw | Token validation |
| test_tools_gating.py | tools | Feature gating |
| test_typing_best_effort.py | telegram | Typing indicator |
| test_workspace_security.py | workspace | Path traversal |
| test_zeroclaw_commands.py | telegram | /zeroclaw FSM |
| test_zeroclaw_models.py | db | ORM models |
| test_zeroclaw_orchestrator.py | zeroclaw | Docker lifecycle |
| test_zeroclaw_service.py | zeroclaw | Service layer |

### 15.3 Паттерны тестирования

- **FakeRedis** (`tests/fake_redis.py`): in-memory мок Redis, без реального сервера
- **Mock Docker**: `patch("docker.from_env")` + `MagicMock()` для Docker SDK
- **Mock LLM**: `patch("litellm.acompletion")` для LLM-вызовов
- **HTTPX AsyncClient**: `ASGITransport(app=app)` для FastAPI-тестов
- **conftest.py**: `_PATCH_PG`, `_PATCH_REDIS`, `_PATCH_LLM` для health endpoints
- **asyncio_mode = "auto"**: все async-тесты автоматически запускаются

---

## 16. Текущий статус реализации

### Полностью реализовано (код написан, тесты проходят)

| # | Модуль | Описание | Коммит |
|---|--------|----------|--------|
| 1 | Инфраструктура | Skeleton: FastAPI, docker-compose, /health | PR#1-2 |
| 2 | Доступ | AccessMiddleware, pairing, allowlist | PR#3 |
| 3 | Workspace | Path traversal + symlink protection | PR#6 |
| 4 | LLM | LLMClient, intent router, orchestrator | PR#7 |
| 5 | Планы | Plans (free/pro), rate limiter, session commands | PR#8 |
| 6 | Streaming | Streaming replies, text handler, bot.py | PR#9 |
| 7 | RAG | Embedder (stub), RagStore (pgvector) | PR#10 |
| 8 | Tools | Search (Tavily+DDG), voice (stub), sandbox | PR#11 |
| 9 | Observability | Prometheus metrics, vLLM health probes | PR#12 |
| 10 | Crypto | Fernet token encryption | `2d699b9` |
| 11 | DB | ZeroClaw instances + subscriptions migration | `b9856cb` |
| 12 | Settings | ZeroClaw settings, zeroclaw plan tier | `afd8f5b` |
| 13 | Validation | Telegram token format + online validation | `1e2bb68` |
| 14 | Orchestrator | Docker container lifecycle (create/start/stop/remove) | `ef85bb0` |
| 15 | Service | ZeroClaw service layer (encrypt + Docker) | `650efc5` |
| 16 | Routing | 3-tier complexity routing (8B/24B/70B) | `c74399c` |
| 17 | Telegram | /zeroclaw FSM command | `5792fbe` |
| 18 | REST API | ZeroClaw endpoints (stubs) | `d1b50c2` |
| 19 | Integration | Bot + docker-compose wiring | `66485d0` |
| 20 | Handlers | Main text handler с 3-tier routing | `87acbaa` |

### Структура исходного кода (62 Python-файла)

```
src/kycai/
├── __init__.py
├── main.py                    # FastAPI app + health endpoints
├── access/                    # Доступ (pairing, allowlist, gate)
├── agents/                    # LLM-агенты (bot_agent, intent_router, orchestrator)
├── api/                       # REST API (zeroclaw endpoints)
├── chat/                      # Чат-история (Redis)
├── config/                    # Settings, plans
├── crypto/                    # Fernet-шифрование
├── db/                        # Models, migrations, session, redis
├── llm/                       # LLM client, provider, router
├── observability/             # Logging, metrics
├── profile/                   # User profiles, context builder
├── rag/                       # Embedder, vector store
├── rate_limit/                # Redis-based rate limiting
├── skills/                    # Skills loader (keyword matching)
├── telegram/                  # Bot, handlers, middleware, FSM commands
├── tools/                     # Search, voice, sandbox
├── workspace/                 # File workspace security
└── zeroclaw/                  # Token validator, orchestrator, service
```

---

## 17. Оставшиеся задачи (TODO)

### Критический приоритет (перед запуском)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| 1 | **vLLM docker-compose** | Средняя | Создать `docker-compose.vllm.yml` с GPU passthrough для 3 моделей |
| 2 | **Скачивание моделей** | Простая | Первый запуск vLLM скачает модели с HuggingFace (~100+ GB) |
| 3 | **Генерация TOKEN_ENCRYPTION_KEY** | Простая | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| 4 | **Заполнение .env** | Простая | Создать .env с реальными значениями (бот-токен, ключи) |
| 5 | **Тест на реальном сервере** | Высокая | E2E тест: бот → LiteLLM → vLLM → ответ |

### Высокий приоритет (первая неделя после запуска)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| 6 | **REST API → real service** | Средняя | Подключить `/api/zeroclaw/*` к реальному ZeroClawService и DB |
| 7 | **Model wiring** | Средняя | Передавать `get_model_for_tier(tier)` в `run_agent()/stream_agent()` |
| 8 | **ZeroClaw instance DB** | Средняя | Сохранять ZeroClaw instances в PostgreSQL (сейчас только Docker) |
| 9 | **Автоматическая остановка** | Средняя | Suspend ZeroClaw после 30 мин неактивности (zeroclaw_idle_timeout) |
| 10 | **Error recovery** | Средняя | Обработка ситуаций когда контейнер крашится (health monitor) |

### Средний приоритет (первый месяц)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| 11 | **Платёжная интеграция** | Высокая | Telegram Stars / ЮKassa для автоматической оплаты подписок |
| 12 | **Веб-панель** | Высокая | Dashboard для управления ZeroClaw (старт/стоп/логи) |
| 13 | **Real embeddings** | Средняя | Заменить SHA-256 stub на реальный BAAI/bge-m3 через LiteLLM |
| 14 | **Voice** | Средняя | Подключить реальный Whisper STT + TTS |
| 15 | **Backup** | Средняя | Автоматический backup PostgreSQL + Redis |
| 16 | **Monitoring** | Средняя | Grafana dashboard для метрик (VRAM usage, RPM, latency) |
| 17 | **SSL/HTTPS** | Простая | Nginx reverse proxy + Let's Encrypt для API |
| 18 | **Webhook mode** | Средняя | Переключить Telegram с long-polling на webhooks (production) |

### Низкий приоритет (масштабирование)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| 19 | **Реферальная программа** | Средняя | Invite links + бонус к плану |
| 20 | **Multi-language** | Средняя | Полная локализация en/ru (сейчас только ru) |
| 21 | **Admin web panel** | Высокая | Веб-интерфейс для администрирования |
| 22 | **Rate limit per ZeroClaw** | Средняя | Per-user API key в LiteLLM для ZeroClaw-контейнеров |
| 23 | **Model fine-tuning** | Высокая | Дообучение моделей на данных пользователей |

---

## 18. Контрольный чек-лист запуска

### Подготовка сервера

- [ ] Ubuntu 22.04 LTS установлена
- [ ] NVIDIA драйверы установлены (>= 535)
- [ ] Docker + Docker Compose v2 установлены
- [ ] NVIDIA Container Toolkit установлен
- [ ] Статический IP настроен
- [ ] Firewall: открыты порты 8000, 443 (для будущего HTTPS)

### Подготовка кода

- [ ] Репозиторий склонирован на сервер
- [ ] `.env` файл создан с реальными значениями
- [ ] `TOKEN_ENCRYPTION_KEY` сгенерирован
- [ ] Telegram бот создан через @BotFather
- [ ] Токен бота записан в `.env`

### Запуск LLM-моделей

- [ ] `docker-compose.vllm.yml` создан
- [ ] Модели скачаны (~100+ GB, первый запуск ~2-4 часа)
- [ ] vLLM-8b запущен и отвечает на `curl http://localhost:8001/health`
- [ ] vLLM-24b запущен и отвечает
- [ ] vLLM-70b запущен и отвечает
- [ ] LiteLLM Proxy запущен и маршрутизирует запросы

### Запуск платформы

- [ ] `docker compose up -d` выполнен
- [ ] PostgreSQL: `pg_isready` проходит
- [ ] Redis: `redis-cli ping` → `PONG`
- [ ] API: `curl http://localhost:8000/health` → `{"status":"ok"}`
- [ ] API: `curl http://localhost:8000/health/ready` → `{"status":"ready"}`

### Проверка бота

- [ ] Отправить `/start` боту → получить приветствие
- [ ] Отправить текстовое сообщение → получить AI-ответ
- [ ] Отправить `/status` → увидеть план и использование
- [ ] Проверить rate limiting → после 5 сообщений free-план блокирует

### Проверка ZeroClaw (если готов)

- [ ] Отправить `/zeroclaw` → получить описание
- [ ] Нажать "Подключить ZeroClaw" → получить запрос токена
- [ ] Отправить токен тестового бота → получить "ZeroClaw запущен!"
- [ ] Написать тестовому боту → получить AI-ответ

---

## 19. Риски и ограничения

### Технические риски

| Риск | Вероятность | Влияние | Mitigation |
|------|-------------|---------|------------|
| 96 GB VRAM не хватит для 3 моделей | Средняя | Высокое | Использовать 70B в Q4 формате; при нехватке убрать 70B и оставить 8B+24B |
| vLLM нестабильность с новыми моделями | Низкая | Среднее | Зафиксировать версии; тестировать перед обновлением |
| Docker socket exposure | Низкая | Высокое | Ограничить доступ к API; рассмотреть rootless Docker |
| ZeroClaw OOM Kill | Средняя | Низкое | mem_limit=256m + мониторинг; увеличить лимит если нужно |
| Redis потеря данных | Низкая | Среднее | `save 60 1` в конфиге; periodic backup volume |

### Бизнес-риски

| Риск | Вероятность | Влияние | Mitigation |
|------|-------------|---------|------------|
| Низкий спрос | Средняя | Высокое | Начать с бесплатного; монетизация после набора базы |
| Конкуренция (ChatGPT/Claude) | Высокая | Среднее | Акцент на приватность + бесплатность для базового уровня |
| Блокировка Telegram API | Низкая | Высокое | Webhook fallback; VPN на сервере |
| Правовые вопросы (персональные данные) | Средняя | Среднее | Хранение только на своём сервере; политика конфиденциальности |

---

## 20. Глоссарий

| Термин | Определение |
|--------|------------|
| **KuS AI** | Название AI-платформы (KuS = бренд) |
| **ZeroClaw** | Security-first Rust-based AI-ассистент, альтернатива OpenClaw |
| **LiteLLM** | Открытый прокси для унификации доступа к разным LLM |
| **vLLM** | Высокопроизводительный inference-сервер для LLM |
| **Fernet** | Схема симметричного шифрования (AES-128-CBC + HMAC-SHA256) |
| **RPM** | Requests per minute — запросов в минуту |
| **RPD** | Requests per day — запросов в день |
| **TPD** | Tokens per day — токенов в день |
| **FSM** | Finite State Machine — конечный автомат (aiogram) |
| **RAG** | Retrieval-Augmented Generation — генерация с извлечением контекста |
| **pgvector** | PostgreSQL расширение для векторного поиска |
| **IVFFlat** | Алгоритм приближённого поиска ближайших соседей |
| **aiogram** | Async Python фреймворк для Telegram Bot API |
| **structlog** | Библиотека структурированного логирования |
| **BotFather** | Официальный Telegram-бот для создания ботов |
| **Hermes** | Формат tool calling для Dolphin/Mistral моделей |

---

*Документ подготовлен: 23 февраля 2026 г.*
*Репозиторий: https://github.com/demidovsemen98-dev/kycai*
*Ветка: master*
*Тесты: 219 passed, 4 skipped, 0 failed*
