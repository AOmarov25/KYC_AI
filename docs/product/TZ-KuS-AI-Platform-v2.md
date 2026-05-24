# Техническое задание: KuS AI Platform v2

> **Версия**: 2.0
> **Дата**: 2026-02-24
> **Статус**: Утверждено к реализации
> **Предыдущая версия**: TZ-KuS-AI-Platform.md (v1, 2026-02-23)

## Changelog v1 → v2

- Объединены все дополнения из ревью в основной текст
- Добавлены секции: Юридические аспекты, CI/CD, Мониторинг, Маркетинг, Веб-панель
- Переработана секция TODO с MoSCoW-приоритизацией
- Исправлена архитектура ZeroClaw (daemon mode как альтернатива)
- Добавлена проблема vLLM + GGUF и fallback-стратегия
- Интегрированы данные из официальной документации vLLM, LiteLLM, aiogram, ZeroClaw, Docker SDK
- Обновлён статус проекта до актуального (219 тестов, 62 файла)
- Добавлена веб-панель (Next.js + Tailwind) в стек

---

## Содержание

1. [Общее описание продукта](#1-общее-описание-продукта)
2. [Бизнес-модель и монетизация](#2-бизнес-модель-и-монетизация)
3. [Целевая аудитория и этапы роста](#3-целевая-аудитория-и-этапы-роста)
4. [Серверная инфраструктура](#4-серверная-инфраструктура)
5. [Архитектура системы](#5-архитектура-системы)
6. [Технологический стек](#6-технологический-стек)
7. [Модуль 1: KuS AI Chatbot](#7-модуль-1-kus-ai-chatbot-общий-бот)
8. [Модуль 2: ZeroClaw](#8-модуль-2-zeroclaw-персональный-бот)
9. [База данных](#9-база-данных)
10. [REST API](#10-rest-api)
11. [Telegram-команды](#11-telegram-команды)
12. [LLM-инфраструктура](#12-llm-инфраструктура)
13. [Безопасность](#13-безопасность)
14. [Docker / DevOps](#14-docker--devops)
15. [Тестирование](#15-тестирование)
16. [Текущий статус реализации](#16-текущий-статус-реализации)
17. [Оставшиеся задачи (TODO — MoSCoW)](#17-оставшиеся-задачи-todo--moscow)
18. [Контрольный чек-лист запуска](#18-контрольный-чек-лист-запуска)
19. [Риски и ограничения](#19-риски-и-ограничения)
20. [Глоссарий](#20-глоссарий)
21. [Юридические аспекты](#21-юридические-аспекты)
22. [CI/CD Pipeline](#22-cicd-pipeline)
23. [Мониторинг и Alerting](#23-мониторинг-и-alerting)
24. [Маркетинг и Growth](#24-маркетинг-и-growth)
25. [Веб-панель (Dashboard)](#25-веб-панель-dashboard)

---

## 1. Общее описание продукта

**KuS AI Platform** — коммерческая AI-платформа на базе Telegram, работающая на собственном сервере с локальными LLM-моделями. Платформа предоставляет два режима работы:

### Режим 1: KuS AI Chatbot (@KuSAIBot)

Общий Telegram-бот, доступный всем пользователям. Встроенный AI-роутер автоматически выбирает оптимальную модель (8B / 24B / 70B параметров) в зависимости от сложности запроса. Поддерживает тарифные планы Free и Pro с ограничением по количеству запросов и токенов.

### Режим 2: ZeroClaw KuS AI (персональный)

Пользователь создаёт собственного Telegram-бота через @BotFather, передаёт токен платформе. Платформа разворачивает изолированный ZeroClaw-инстанс с персональным ботом, подключённым к общему LLM-бэкенду. Полный AI-агент с инструментами, памятью и автономной работой.

### Ключевые преимущества

- **Полная приватность**: все данные остаются на собственном сервере, никакие запросы не уходят в облачные API
- **Низкие операционные затраты**: после покупки сервера расходы минимальны (электричество + интернет)
- **Масштабируемость**: от 5 друзей до 100+ подписчиков без изменения архитектуры
- **Два продукта в одном**: простой чатбот для масс-маркета + премиум-агент для продвинутых пользователей
- **Telegram-нативность**: работает на iOS/Android/Desktop без установки приложений, поддержка inline-запросов, интеграция с каналами и группами (модерация, генерация контента)
- **Вирусный потенциал**: shareable промокоды, реферальная программа, inline-режим для использования бота в любом чате

### Уникальное торговое предложение (UVP)

В отличие от ChatGPT/Claude/Gemini:
- Нет ежемесячной подписки за $20/мес на API — всё работает локально
- Нет ограничений на контент (uncensored Dolphin-модели)
- Данные не покидают сервер (compliance для бизнеса)
- Персональный AI-агент (ZeroClaw) — нет аналогов в Telegram-экосистеме

---

## 2. Бизнес-модель и монетизация

### 2.1 Тарифные планы

| Параметр | Free | Pro | ZeroClaw | Enterprise |
|----------|------|-----|----------|------------|
| Цена | 0 руб/мес | 499–990 руб/мес | 1 990–2 990 руб/мес | от 5 000 руб/мес |
| Запросов/день (RPD) | 5 | Без ограничений | Без ограничений | Без ограничений |
| Запросов/мин (RPM) | 10 | 60 | Без ограничений | Без ограничений |
| Токенов/день (TPD) | 50 000 | 500 000 | Без ограничений | Без ограничений |
| Модели | Только 8B | 8B + 24B + 70B | 8B + 24B + 70B | Кастомные + все |
| RAG (база знаний) | Нет | Да | Да | Да + приоритет GPU |
| История | 20 сообщений | 50 сообщений | 100 сообщений | Без ограничений |
| Голос (TTS/STT) | Нет | Да | Да | Да |
| Песочница (код) | Нет | Да | Да | Да |
| Свой бот | Нет | Нет | Да | Да + API-доступ |

**Стратегия ценообразования**: начать с 499 руб для Pro (нижняя граница), мониторить churn rate через 2 месяца. A/B-тестирование цен на этапе Beta. Рассмотреть one-time payment для ZeroClaw (10 000 руб за пожизненный доступ) для привлечения early adopters.

### 2.2 Экономика проекта

**Начальные инвестиции:**

| Статья | Стоимость |
|--------|-----------|
| Сервер (RTX PRO 6000 96GB, EPYC 9334, 512GB RAM) | ~900 000 – 1 200 000 руб |
| Настройка и развертывание | 0 руб (своими руками) |
| Домен + SSL | ~2 000 руб/год |
| **Итого** | **~900 000 – 1 200 000 руб** |

**Ежемесячные расходы:**

| Статья | Стоимость |
|--------|-----------|
| Электричество (~500–800 Вт 24/7) | ~3 000 – 5 000 руб/мес |
| Интернет (статический IP) | ~1 000 – 2 000 руб/мес |
| Cloud backup (Yandex Cloud VM) | ~2 000 руб/мес |
| **Итого** | **~6 000 – 9 000 руб/мес** |

> Учёт инфляции: рост цен на электричество +10–20% ежегодно. Резерв на апгрейд сервера (+GPU через 2 года, ~500 000 руб).

**Прогноз дохода (этап 2 — 50 пользователей):**

| Источник | Кол-во | Цена | Доход/мес |
|----------|--------|------|-----------|
| Free users | 30 | 0 | 0 |
| Pro подписка | 15 | 990 руб | 14 850 руб |
| ZeroClaw подписка | 5 | 2 990 руб | 14 950 руб |
| **Итого** | | | **~29 800 руб/мес** |

**Метрики:**
- Точка безубыточности (ежемесячно): 7–10 платных подписчиков
- Окупаемость сервера: 30–40 месяцев при 50 пользователях, 12–18 при 100+
- LTV Pro-пользователя: ~5 000 руб (средний retention 6 мес)
- LTV ZeroClaw-пользователя: ~15 000 руб (средний retention 12 мес)
- Целевой CAC: <500 руб/пользователь через органику

### 2.3 Способы оплаты

**Приоритет реализации:**

1. **Telegram Stars** (primary) — нативная оплата в Telegram. aiogram поддерживает из коробки: `currency="XTR"`, `provider_token=""`, `SendInvoice`. Без внешних интеграций.
2. **ЮKassa / Tinkoff Pay** — банковские карты РФ. Recurring billing с напоминаниями в Telegram.
3. **Криптовалюта** (USDT/TON) — опционально, через Telegram CryptoBot API.
4. **Ручной перевод** — admin-команда `/activate {tid} {plan} {days}` для ручной активации.

> **Compliance**: PCI DSS для карточных платежей (не храним данные карт — делегируем ЮKassa). Webhook для автоподтверждения платежей.

---

## 3. Целевая аудитория и этапы роста

### Этап 0: Pre-Alpha (1–2 недели)

- **Аудитория**: только разработчик
- **Цель**: нагрузочное тестирование, E2E проверка всего pipeline
- **Фокус**: vLLM стабильность, VRAM monitoring, latency benchmarks
- **Критерий перехода**: все health checks проходят, средний latency <5с

### Этап 1: Альфа (5–10 человек)

- **Аудитория**: друзья, знакомые
- **Цель**: обкатка стабильности, сбор обратной связи через /feedback
- **Монетизация**: нет (бесплатный доступ)
- **Критерий перехода**: 2 недели без критических багов

### Этап 2: Бета (10–50 человек)

- **Аудитория**: знакомые знакомых, первые подписчики из Telegram-каналов
- **Цель**: валидация бизнес-модели, первая монетизация
- **Монетизация**: Free + Pro планы (Telegram Stars)
- **Критерий перехода**: 10+ платных подписчиков, churn <15%

### Этап 3: Запуск (50–100+ человек)

- **Аудитория**: органический рост, реклама в Telegram
- **Цель**: стабильный доход, запуск ZeroClaw
- **Монетизация**: Free + Pro + ZeroClaw
- **Маркетинг**: Telegram-канал @KuSAI, посты в тематических AI-группах

### Этап 4: Масштабирование (100+ человек)

- **Доп. возможности**: второй сервер для резервирования, веб-панель управления
- **Партнёрская программа**: реферальные ссылки с бонусом (+7 дней Pro)
- **Enterprise**: кастомные модели, приоритетный GPU, API-интеграция

### Целевая аудитория

- **SMM-специалисты**: генерация контента, рерайт, SEO-тексты
- **Разработчики**: code review, debugging, генерация кода (70B модель)
- **Бизнес-владельцы**: приватный AI для анализа данных и документов
- **Студенты**: бесплатный AI для учёбы (Free план)

### Метрики роста

| Метрика | Цель (этап 2) | Цель (этап 3) |
|---------|---------------|---------------|
| DAU / MAU | 30% | 40% |
| Conversion free→pro | 15–20% | 20–25% |
| Churn rate | <15% | <10% |
| Avg. response time | <5с | <3с |

---

## 4. Серверная инфраструктура

### Железо

| Компонент | Характеристики |
|-----------|----------------|
| GPU | NVIDIA RTX PRO 6000 — 96 GB VRAM |
| CPU | AMD EPYC 9334 — 32 ядра / 64 потока |
| RAM | 512 GB DDR5 |
| Диск | NVMe SSD 1 TB+ (рекомендуется RAID1 для redundancy) |
| Сеть | 1 Gbps, статический IP |
| ОС | Ubuntu 22.04 LTS Server |

### Распределение VRAM (96 GB)

| Модель | Параметры | Формат | VRAM |
|--------|-----------|--------|------|
| Dolphin3.0-Llama3.1-8B | 8B | FP16 | ~16 GB |
| Dolphin-Mistral-24B-Venice | 24B | FP16 | ~48 GB |
| Qwen3-Coder-Next | 70B | Q4_K_M (GGUF) | ~32 GB |
| **Итого** | | | **~96 GB** |

> **Риск VRAM**: 96 GB впритык. При нехватке — приоритет: убрать 70B, оставить 8B+24B. Динамическое переключение на меньшие модели при VRAM >90%.

> **Проблема GGUF**: vLLM не поддерживает GGUF-формат нативно. Альтернативы: (a) конвертировать 70B в AWQ/GPTQ для vLLM, (b) использовать llama.cpp сервер для 70B вместо vLLM, (c) найти FP16/AWQ версию Qwen3-Coder. См. секцию 12 для деталей.

### Распределение RAM (512 GB)

| Компонент | Потребление |
|-----------|-------------|
| 3 экземпляра vLLM | ~60–80 GB |
| PostgreSQL | ~2–4 GB |
| Redis | ~1–2 GB |
| Platform (FastAPI + aiogram) | ~500 MB |
| 50 контейнеров ZeroClaw (по ~5 MB) | ~250 MB |
| ОС + буферы | ~10 GB |
| **Свободно** | **~400 GB** |

### Disaster Recovery

- **Cloud-hybrid backup**: Yandex Cloud VM для disaster recovery (~2 000 руб/мес)
- **Стратегия**: ежедневный pg_dump + rsync Redis dump → cloud storage
- **RPO** (Recovery Point Objective): 24 часа
- **RTO** (Recovery Time Objective): 4 часа (manual failover)

---

## 5. Архитектура системы

```
Telegram Users
                           │
            ┌──────────────┼──────────────┐
            ▼                              ▼
   @KuSAIBot (main)              @UserBot1, @UserBot2...
   (aiogram, long-polling→       (ZeroClaw daemon +
    webhook в production)          channel binding)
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
│  ┌── Payment Module ──────┐ │
│  │ Telegram Stars handler  │ │
│  │ Subscription manager    │ │
│  │ Webhook processor       │ │
│  └─────────────────────────┘ │
│                             │
│  ┌── API ─────────────────┐ │
│  │ /health, /health/ready  │ │
│  │ /metrics (Prometheus)   │ │
│  │ /api/zeroclaw/* (CRUD)  │ │
│  │ /api/subscriptions/*    │ │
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
   └─── vLLM 70B (port 8003) *или llama.cpp*
```

### Ключевые архитектурные решения

1. **Монолит**: FastAPI-приложение управляет и чатботом, и ZeroClaw-оркестрацией. Микросервисная архитектура избыточна до 500+ пользователей.
2. **LiteLLM Proxy**: единая точка доступа ко всем LLM-моделям с rate limiting на уровне шлюза (`enforce_model_rate_limits`). Используется и платформой, и ZeroClaw-инстансами.
3. **Docker SDK / ZeroClaw daemon**: два режима деплоя ZeroClaw — контейнер per user (максимальная изоляция) или daemon + channel binding (экономия ресурсов).
4. **Единая сеть**: все сервисы в Docker-сети `kus-internal` — прямая адресация по имени сервиса.
5. **Centralized logging**: structlog → JSON → Loki (или ELK) для агрегации логов со всех сервисов.
6. **Kubernetes migration path**: при >500 users рассмотреть Docker Swarm → K8s. Динамический scaling: скрипт для автостарта второго vLLM при нагрузке >70%.

---

## 6. Технологический стек

### Backend

| Технология | Версия | Назначение |
|------------|--------|------------|
| Python | >= 3.12 | Основной язык |
| FastAPI | >= 0.115 | REST API, health checks |
| aiogram | >= 3.10 | Telegram Bot API (async, FSM, Telegram Stars) |
| SQLAlchemy | >= 2.0 (async) | ORM для PostgreSQL |
| asyncpg | >= 0.29 | Async PostgreSQL драйвер |
| redis[hiredis] | >= 5.0 | Кэш, rate limiting, история чата |
| LiteLLM | >= 1.0 | Унифицированный LLM-клиент |
| Docker SDK | >= 7.0 | Управление контейнерами ZeroClaw |
| cryptography | >= 42.0 | Fernet-шифрование токенов |
| httpx | >= 0.27 | HTTP-клиент (валидация токенов) |
| structlog | >= 24.1 | Структурированное логирование |
| pydantic | >= 2.7 | Валидация и настройки |
| pydantic-settings | >= 2.3 | Конфигурация из .env (nested delimiter `__`) |
| pgvector | >= 0.3 | Векторные embeddings для RAG |
| sentry-sdk | >= 2.0 | Error tracking (production) |
| alembic | >= 1.13 | Database migrations version control |

### Frontend (веб-панель)

| Технология | Версия | Назначение |
|------------|--------|------------|
| Next.js | >= 15 | React-фреймворк (SSR, App Router) |
| Tailwind CSS | >= 4 | Utility-first CSS |
| shadcn/ui | latest | UI-компоненты |
| next-auth | >= 5 | Аутентификация (Telegram Login Widget) |

### Инфраструктура

| Технология | Версия | Назначение |
|------------|--------|------------|
| PostgreSQL | 16 + pgvector | Основная БД |
| Redis | 7 (Alpine) | Кэш, сессии, лимиты |
| LiteLLM Proxy | latest | LLM-шлюз |
| vLLM | latest | Inference-сервер для LLM |
| ZeroClaw | latest | Персональный AI-агент (Rust, ~5 MB RAM) |
| Docker Compose | v2 | Оркестрация сервисов |
| Nginx | latest | Reverse proxy + SSL (production) |
| Prometheus | latest | Метрики |
| Grafana | latest | Дашборды |
| Loki | latest | Агрегация логов |

### Тестирование и качество

| Инструмент | Назначение |
|------------|------------|
| pytest | Юнит-тесты |
| pytest-asyncio | Async тесты |
| pytest-bdd | E2E сценарии |
| locust | Нагрузочное тестирование |
| ruff | Линтер + форматтер |
| coverage | Покрытие кода (цель >80%) |
| FakeRedis (custom) | In-memory мок Redis |
| Sentry | Error tracking |
| pip-audit | Проверка зависимостей на CVE |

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
   │ Если превышен → "Превышен лимит запросов..."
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
8. [Pro/ZeroClaw] RAG-поиск по базе знаний (top_k=5, threshold=0.7)
                │
                ▼
9. Вызов LLM-агента (stream или batch)
   │ Retry: до 3 попыток при LLM-failure
   │ Fallback: при 70B timeout → retry на 24B
   │ При ошибке → "Произошла ошибка при обращении к модели"
                │
                ▼
10. Сохранение в историю (user + assistant messages)
                │
                ▼
11. Token accounting (подсчёт использованных токенов)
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

**Fallback**: если ключевые слова не сработали (ни одного совпадения), используется 8B как meta-classifier: отправляется короткий prompt "Classify complexity: simple/medium/complex" → маршрутизация по ответу.

### 7.3 Классификация намерений (chat vs coder)

Отдельный классификатор определяет роль (chat или coder) по ключевым словам для выбора системного промпта.

Ключевые слова coder: `код`, `code`, `python`, `function`, `debug`, `bug`, `script`, `sql`, `git`, `algorithm`, `regex`, `json`, `yaml`, `bash`, `npm`, `pip` и др.

Порог: `_CONF_PER_MATCH=0.5`, `_CODER_THRESHOLD=0.4` → одно совпадение ключевого слова маршрутизирует на coder.

### 7.4 Управление доступом

Три режима контроля доступа (настраивается через `DM_POLICY`):

- **open** — доступен всем
- **allowlist** — только по белому списку (admin добавляет через `/approve`)
- **pairing** — пользователь запрашивает код, admin подтверждает (6-значный код, TTL 1 час)

### 7.5 Система рейт-лимитирования

Redis-based с TTL:

| Ключ | TTL | Описание |
|------|-----|----------|
| `rate:rpm:{tid}` | 60 сек | Запросов в минуту |
| `rate:rpd:{tid}` | 86400 сек | Запросов в день |
| `rate:tpd:{tid}` | 86400 сек | Токенов в день |

Сообщения об ошибках на русском: *"Превышен лимит запросов: 10/10 rpm. Сброс через 45 с."*

Дополнительно: LiteLLM Proxy обеспечивает rate limiting на уровне моделей (`enforce_model_rate_limits`) — защита от перегрузки inference-серверов.

### 7.6 Чат-история

Redis-backed JSON list по ключу `chat:history:{tid}`:

- **Загрузка**: `load_history(redis, tid)` → `list[{role, content}]`
- **Добавление**: `append_message(redis, tid, role, content)`
- **Обрезка**: `trim_history(redis, tid, max_messages)` — оставляет последние N
- **Очистка**: `clear_history(redis, tid)` — полное удаление
- **TTL**: Free=24ч, Pro=7д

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

- **Embeddings**: SHA-256 stub (будет заменён на BAAI/bge-m3 через LiteLLM)
- **Хранилище**: PostgreSQL + pgvector (IVFFlat cosine index)
- **Tenant isolation**: каждый пользователь видит только свои документы
- **Параметры**: `top_k=5`, `score_threshold=0.7`
- **Auto-indexing**: пользователи загружают файлы через бот → автоматическая индексация (Pro/ZeroClaw)
- **Fallback**: при GPU-перегрузке embedding CPU fallback

### 7.9 Инструменты (Tools)

| Инструмент | Статус | Описание |
|------------|--------|----------|
| Search | Реализован | Tavily (платный) + DuckDuckGo (fallback) |
| Voice | Stub | Whisper STT + TTS (заглушки) |
| Sandbox | Реализован | Выполнение Python-кода в Docker-контейнере |
| Calendar | TODO | Интеграция с Google Calendar API (Pro) |

Инструменты гейтятся по плану: `check_feature(plan, feature)` → `FeatureNotAvailableError`.

---

## 8. Модуль 2: ZeroClaw (персональный бот)

### 8.1 Что такое ZeroClaw

[ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw) — security-first Rust-based AI-ассистент (~16k GitHub stars). Выбран вместо OpenClaw из-за критических уязвимостей последнего (CVE-2026-25253 RCE, 341 вредоносный скилл в ClawHub, 42k открытых инстансов).

Преимущества ZeroClaw:

- **~5 MB RAM** в простое (vs ~200–400 MB у OpenClaw)
- **<10 мс** холодный старт
- Нет skill marketplace (нет supply chain атак)
- Localhost-only gateway по умолчанию
- Non-root контейнер (UID 65534)
- Нативная поддержка vLLM/LiteLLM через `custom:` провайдер
- WASM sandboxing, encrypted credential storage
- Поддержка каналов: Telegram, Discord, Slack, Matrix и др.

### 8.2 Режимы деплоя

#### Режим A: Docker-контейнер per user (текущий, рекомендуется для старта)

Каждый пользователь получает изолированный Docker-контейнер. Максимальная изоляция, проверенный подход.

```
# Docker container spec
Name: zeroclaw-{telegram_id}
Image: ghcr.io/zeroclaw-labs/zeroclaw:latest
User: "65534" (nobody — non-root)
Memory limit: 256 MB
CPU limit: 0.25 cores
Network: kus-internal
Restart: unless-stopped

Environment:
  TELEGRAM_BOT_TOKEN: {decrypted_user_token}
  API_KEY: {litellm_master_key}
  PROVIDER: "custom:http://litellm-proxy:4000/v1"
  ZEROCLAW_MODEL: "kus-ai-24b"
```

#### Режим B: ZeroClaw daemon + channel binding (будущая оптимизация)

Один ZeroClaw daemon-процесс с привязкой Telegram-каналов:

```bash
zeroclaw daemon  # Запуск daemon
zeroclaw channel bind-telegram {user_telegram_id}  # Привязка канала
```

Экономия: один процесс (~5 MB) вместо N контейнеров. Но требует проверки isolation между каналами.

**Рекомендация**: начать с Режима A (уже реализован). Мигрировать на Режим B после тестирования изоляции на этапе Beta.

### 8.3 Пользовательский сценарий подключения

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
5. Запуск Docker-контейнера / daemon binding
    │
    ▼
Бот: "✅ ZeroClaw запущен! Ваш бот: @username_bot"
```

### 8.4 Жизненный цикл

| Операция | Метод | Описание |
|----------|-------|----------|
| Создание | `orchestrator.create()` | `docker.containers.run()` — запуск нового контейнера |
| Остановка | `orchestrator.stop()` | `container.stop(timeout=10)` — graceful shutdown |
| Запуск | `orchestrator.start()` | `container.start()` — возобновление |
| Удаление | `orchestrator.remove()` | `container.remove(force=True, v=True)` |
| Статус | `orchestrator.get_status()` | `container.status` или `"not_found"` |
| Auto-suspend | cron (30 мин) | Suspend после `zeroclaw_idle_timeout` неактивности |

### 8.5 Ресурсный бюджет

- 1 контейнер ZeroClaw idle: ~5 MB RAM
- 50 контейнеров: ~250 MB RAM
- 100 контейнеров: ~500 MB RAM
- Лимит на сервере: ~400 GB свободной RAM → теоретически до 80 000 контейнеров

### 8.6 Сервисный слой

`ZeroClawService` координирует:
1. Шифрование токена (Fernet) через `crypto.tokens.encrypt_token()`
2. Docker-операции через `ContainerOrchestrator`
3. Сохранение в БД (zeroclaw_instances)
4. Возвращает: `{container_id, token_enc, bot_username, status}`

### 8.7 Мониторинг ZeroClaw

- Container health checks (Docker healthcheck)
- Auto-restart при OOM Kill (restart policy: `unless-stopped`)
- Fluentd/Loki для агрегации container logs
- Алерт при >10 restarts за час
- Пользователям: модель можно выбрать в настройках (8B/24B по умолчанию, 70B для ZeroClaw+Enterprise)

---

## 9. База данных

### 9.1 PostgreSQL + pgvector

**Миграции**: переход на Alembic для version control (текущие SQL-миграции через `docker-entrypoint-initdb.d` сохраняются для initial setup).

**Схема таблиц:**

```sql
-- users
users (
    id UUID PK DEFAULT gen_random_uuid(),
    telegram_id BIGINT UNIQUE NOT NULL,
    role user_role DEFAULT 'user',  -- user | admin
    plan user_plan DEFAULT 'free',  -- free | pro | zeroclaw | enterprise
    is_active BOOLEAN DEFAULT true,
    created_at TIMESTAMPTZ DEFAULT now(),
    last_seen_at TIMESTAMPTZ
)

-- user_profiles
user_profiles (
    id UUID PK,
    user_id UUID FK→users UNIQUE,
    display_name VARCHAR(255),
    birth_date DATE,
    timezone VARCHAR(64),
    language VARCHAR(5) DEFAULT 'ru',  -- ru | en
    goals TEXT,
    preferences JSONB DEFAULT '{}',
    notes TEXT,
    onboarding_complete BOOLEAN DEFAULT false,
    updated_at TIMESTAMPTZ DEFAULT now()
)

-- user_settings
user_settings (
    id UUID PK,
    user_id UUID FK→users UNIQUE,
    model_preference VARCHAR(32),
    rag_enabled BOOLEAN DEFAULT false,
    voice_enabled BOOLEAN DEFAULT false,
    updated_at TIMESTAMPTZ DEFAULT now()
)

-- embeddings
embeddings (
    id UUID PK,
    user_id UUID FK→users,
    content TEXT NOT NULL,
    content_hash VARCHAR(64),
    embedding vector(1536),
    source VARCHAR(255),
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(user_id, content_hash)
)
-- INDEX: IVFFlat cosine on embedding

-- user_access
user_access (
    id UUID PK,
    telegram_id BIGINT UNIQUE,
    status VARCHAR(20) DEFAULT 'pending',  -- pending | approved | denied
    created_at TIMESTAMPTZ DEFAULT now(),
    approved_at TIMESTAMPTZ,
    approved_by BIGINT,
    last_pairing_code VARCHAR(10)
)

-- zeroclaw_instances
zeroclaw_instances (
    id UUID PK,
    user_id UUID FK→users,
    telegram_token_enc BYTEA NOT NULL,
    bot_username VARCHAR(255),
    container_id VARCHAR(64),
    status VARCHAR(20) DEFAULT 'creating',
    created_at TIMESTAMPTZ DEFAULT now(),
    last_active_at TIMESTAMPTZ,
    CHECK (status IN ('creating','running','stopped','error'))
)

-- subscriptions
subscriptions (
    id UUID PK,
    user_id UUID FK→users,
    plan VARCHAR(20) NOT NULL,
    started_at TIMESTAMPTZ DEFAULT now(),
    expires_at TIMESTAMPTZ,
    active BOOLEAN DEFAULT true,
    payment_method VARCHAR(20),  -- stars | yukassa | crypto | manual
    CHECK (plan IN ('free','pro','zeroclaw','enterprise'))
)

-- audit_logs (НОВАЯ)
audit_logs (
    id BIGSERIAL PK,
    user_id UUID FK→users,
    action VARCHAR(64) NOT NULL,  -- login | plan_change | zeroclaw_create | ...
    details JSONB,
    ip_address INET,
    created_at TIMESTAMPTZ DEFAULT now()
)
-- INDEX: btree on (user_id, created_at)

-- payments (НОВАЯ)
payments (
    id UUID PK,
    user_id UUID FK→users,
    amount INTEGER NOT NULL,
    currency VARCHAR(3) DEFAULT 'XTR',  -- XTR (Stars) | RUB
    status VARCHAR(20) DEFAULT 'pending',  -- pending | completed | refunded
    provider VARCHAR(20),  -- stars | yukassa | crypto | manual
    external_id VARCHAR(255),  -- Telegram payment charge ID
    created_at TIMESTAMPTZ DEFAULT now()
)
```

### 9.2 Redis

Используется для:

| Ключ | Назначение | TTL |
|------|------------|-----|
| `rate:rpm:{tid}` | Запросов в минуту | 60 сек |
| `rate:rpd:{tid}` | Запросов в день | 86400 сек |
| `rate:tpd:{tid}` | Токенов в день | 86400 сек |
| `chat:history:{tid}` | JSON list сообщений | Free=24ч, Pro=7д |
| `plan:{tid}` | Кэш тарифного плана | 300 сек |
| `pair:{telegram_id}` | Pairing code | 3600 сек |
| FSM states | aiogram FSM | Session-based |

### 9.3 Data Retention Policy

- **Inactive users** (no activity 6 months): soft-delete, данные анонимизируются
- **Chat history**: автоматическая очистка через Redis TTL
- **Audit logs**: хранятся 12 месяцев, затем архивируются
- **Embeddings**: удаляются при удалении пользователя (CASCADE)

---

## 10. REST API

### 10.1 Health & Operations

| Метод | Путь | Описание |
|-------|------|----------|
| GET | `/health` | Статус "ok" + uptime |
| GET | `/health/ready` | Readiness: postgres + redis + vLLM (degraded-aware) |
| GET | `/metrics` | Prometheus-метрики |
| GET | `/docs` | Swagger UI (только dev, отключён в production) |

### 10.2 ZeroClaw Management

| Метод | Путь | Описание | Auth |
|-------|------|----------|------|
| GET | `/api/zeroclaw/my?tid={id}` | Список инстансов | JWT |
| POST | `/api/zeroclaw/{id}/stop` | Остановить контейнер | JWT |
| POST | `/api/zeroclaw/{id}/start` | Запустить контейнер | JWT |
| DELETE | `/api/zeroclaw/{id}` | Удалить контейнер | JWT |

### 10.3 Subscriptions

| Метод | Путь | Описание | Auth |
|-------|------|----------|------|
| GET | `/api/subscriptions/my?tid={id}` | Текущая подписка | JWT |
| POST | `/api/subscriptions/renew` | Продление подписки | JWT |
| POST | `/api/webhooks/stars` | Telegram Stars webhook | HMAC |
| POST | `/api/webhooks/yukassa` | ЮKassa webhook | HMAC |

### 10.4 Аутентификация API

- **JWT**: генерируется при login через Telegram (Telegram Login Widget для веб-панели)
- **API rate limiting**: FastAPI middleware, 100 req/min per IP
- **HMAC**: для webhook-ов от платёжных систем
- **OpenAPI spec**: автогенерация через FastAPI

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
| `/activate {tid} {plan} {days}` | admin_commands | Ручная активация подписки |

### 11.4 ZeroClaw-команды

| Команда | Router | Описание |
|---------|--------|----------|
| `/zeroclaw` | zeroclaw_commands | Начать подключение ZeroClaw (FSM) |

### 11.5 Новые команды (v2)

| Команда | Router | Описание |
|---------|--------|----------|
| `/feedback` | feedback_router | Отправить отзыв (сохраняется в DB) |
| `/upgrade` | subscription_router | Информация о Pro/ZeroClaw + ссылка на оплату |
| `/privacy` | info_router | Политика конфиденциальности |
| `/help` | info_router | Справка по командам (локализовано ru/en) |

### 11.6 Порядок регистрации роутеров (приоритет)

```
1. AccessMiddleware          # Проверка доступа (все сообщения)
2. admin_commands            # /approve, /deny, /broadcast, /activate
3. session_commands          # /new, /reset, /status, /usage
4. onboarding               # /start, /skip, /cancel, /profile
5. zeroclaw_commands         # /zeroclaw (FSM)
6. subscription_router       # /upgrade
7. feedback_router           # /feedback
8. info_router               # /privacy, /help
9. main_router (handlers.py) # Текстовый fallback → LLM
```

**Локализация**: все ответы бота на ru/en в зависимости от `user_profiles.language`. Команды работают одинаково на обоих языках.

**Unknown commands**: custom reply "Неизвестная команда. Отправьте /help для списка команд."

---

## 12. LLM-инфраструктура

### 12.1 vLLM — inference-серверы

Три экземпляра vLLM, каждый обслуживает одну модель:

| Сервис | Модель | Порт | Назначение |
|--------|--------|------|------------|
| vllm-8b | dphn/Dolphin3.0-Llama3.1-8B | 8001 | Простые запросы |
| vllm-24b | dphn/Dolphin-Mistral-24B-Venice-Edition | 8002 | Средние задачи |
| vllm-70b | * см. ниже * | 8003 | Сложные (код, математика) |

**Docker запуск** (из документации vLLM):
```bash
docker run --runtime nvidia --gpus all \
    -v ~/.cache/huggingface:/root/.cache/huggingface \
    --env "HF_TOKEN=$HF_TOKEN" \
    -p 8001:8000 \
    --ipc=host \
    vllm/vllm-openai:latest \
    --model dphn/Dolphin3.0-Llama3.1-8B \
    --enable-auto-tool-choice \
    --tool-call-parser hermes \
    --max-model-len 4096
```

**Проблема 70B модели (GGUF):**

vLLM не поддерживает GGUF-формат нативно. Стратегия решения:

| Вариант | Описание | Плюсы | Минусы |
|---------|----------|-------|--------|
| A: AWQ/GPTQ конвертация | Конвертировать 70B в AWQ формат | Работает с vLLM | Потеря качества при конвертации |
| B: llama.cpp сервер | Использовать llama.cpp для 70B GGUF | Нативная GGUF поддержка | Другой API (нужен адаптер в LiteLLM) |
| C: Другая модель | Найти FP16/AWQ версию Qwen3-Coder | Чистая интеграция | Может не быть нужной версии |

**Рекомендация**: Вариант C (найти AWQ-версию) → fallback на Вариант B (llama.cpp). Определяется при первом запуске на сервере.

### 12.2 LiteLLM Proxy — единый шлюз

Конфигурация `litellm-config.yaml`:

```yaml
model_list:
  - model_name: kus-ai-8b
    litellm_params:
      model: hosted_vllm/dphn/Dolphin3.0-Llama3.1-8B
      api_base: http://vllm-8b:8001/v1
    rpm: 120
    tpm: 200000

  - model_name: kus-ai-24b
    litellm_params:
      model: hosted_vllm/dphn/Dolphin-Mistral-24B-Venice-Edition
      api_base: http://vllm-24b:8002/v1
    rpm: 60
    tpm: 100000

  - model_name: kus-ai-70b
    litellm_params:
      model: hosted_vllm/unsloth/Qwen3-Coder-Next-GGUF  # или llama.cpp endpoint
      api_base: http://vllm-70b:8003/v1
    rpm: 30
    tpm: 50000

  - model_name: kus-embed
    litellm_params:
      model: hosted_vllm/BAAI/bge-m3
      api_base: http://vllm-8b:8001/v1

litellm_settings:
  drop_params: true
  set_verbose: false

router_settings:
  optional_pre_call_checks:
    - enforce_model_rate_limits  # Жёсткое ограничение RPM/TPM

general_settings:
  master_key: sk-kus-master-key  # Заменить на сгенерированный ключ
```

### 12.3 Embedding-модель

- **Модель**: BAAI/bge-m3 (multilingual, 1536 dimensions)
- **Запускается** на том же vLLM-инстансе (8B) или отдельно
- **Fallback**: при GPU-перегрузке — CPU-based sentence-transformers
- **Мониторинг latency**: алерт если embedding >500ms

### 12.4 Мониторинг LLM

- **Latency alerting**: алерт при среднем response time >5с
- **VRAM monitoring**: алерт при usage >90%
- **Model health**: периодический curl к `/health` каждого vLLM
- **Token usage tracking**: LiteLLM автоматически считает usage per request

### 12.5 Модели Dolphin — compliance note

Dolphin-модели являются uncensored (без RLHF safety alignment). Это:
- **Плюс**: нет отказов, гибкость для любых задач
- **Риск**: может генерировать нежелательный контент
- **Mitigation**: prompt-level safety instructions в системном промпте, content filtering middleware (TODO на этап 3)

---

## 13. Безопасность

### 13.1 Шифрование токенов

- **Алгоритм**: Fernet (AES-128-CBC + HMAC-SHA256)
- **Ключ**: `cryptography.fernet.Fernet.generate_key()` (44 байта, base64)
- **Хранение ключа**: переменная окружения `TOKEN_ENCRYPTION_KEY`
- Токены шифруются перед сохранением в БД (`telegram_token_enc BYTEA`)

### 13.2 Изоляция ZeroClaw-контейнеров

- Non-root (UID 65534 — nobody)
- Ограничение ресурсов: 256 MB RAM, 0.25 CPU
- Нет доступа к хост-файловой системе
- Нет Docker socket внутри контейнера
- Изолированная Docker-сеть `kus-internal`
- `restart: unless-stopped`

### 13.3 Контроль доступа к боту

- `AccessMiddleware` проверяет каждое входящее сообщение
- Три режима: open / allowlist / pairing
- Admin-команды доступны только из `ADMIN_TELEGRAM_IDS`

### 13.4 Безопасность API

- `/docs` (Swagger) отключён в production (`APP_ENV=production`)
- Health-эндпоинты не требуют авторизации (для Docker healthcheck)
- ZeroClaw/Subscription API: JWT-аутентификация
- Webhook endpoints: HMAC-верификация
- API rate limiting: 100 req/min per IP

### 13.5 Безопасность данных

- Все пароли и ключи — в `.env` файле (не в коде)
- Docker-сеть `kus-internal` не проброшена наружу (кроме Nginx reverse proxy)
- PostgreSQL без внешнего доступа
- Redis `save 60 1` для persistence

### 13.6 Дополнительные меры (v2)

- **OWASP Top-10 audit**: ручная проверка перед Beta-запуском
- **Secrets management**: рассмотреть HashiCorp Vault при масштабировании (>100 users)
- **DDoS protection**: Cloudflare или Nginx rate limiting для API
- **pip-audit**: автоматическая проверка зависимостей на CVE в CI
- **Prompt injection defense**: ZeroClaw имеет встроенную защиту; для основного бота — добавить input sanitization middleware
- **Команда `/privacy`**: показывает пользователю политику обработки данных

---

## 14. Docker / DevOps

### 14.1 docker-compose.yml (development)

| Сервис | Образ | Порт | Описание |
|--------|-------|------|----------|
| api | kycai-api:latest (build) | 8000 | FastAPI + Telegram bot |
| litellm-proxy | ghcr.io/berriai/litellm:main-latest | 4000 | LLM-шлюз |
| postgres | pgvector/pgvector:pg16 | 5432 | БД |
| redis | redis:7-alpine | 6379 | Кэш |

### 14.2 docker-compose.prod.yml (production overrides)

- Убраны все port bindings (только внутренняя сеть)
- JSON logging driver с ротацией (50m max, 5 files)
- Resource limits: api 1GB, litellm-proxy 512MB
- Nginx reverse proxy для внешнего доступа

### 14.3 docker-compose.vllm.yml (GPU inference)

| Сервис | Модель | Порт | VRAM |
|--------|--------|------|------|
| vllm-8b | Dolphin3.0-Llama3.1-8B | 8001 | ~16 GB |
| vllm-24b | Dolphin-Mistral-24B-Venice | 8002 | ~48 GB |
| vllm-70b | Qwen3-Coder-Next | 8003 | ~32 GB |

Каждый сервис: `--runtime nvidia --gpus all`, `--ipc=host`, `--enable-auto-tool-choice --tool-call-parser hermes`.

### 14.4 Dockerfile (backend)

```dockerfile
FROM python:3.12-slim
# Single-stage build, editable install
# uvicorn CMD
EXPOSE 8000
```

### 14.5 Health Checks

| Сервис | Команда | Интервал |
|--------|---------|----------|
| api | `urllib.request.urlopen('/health/ready')` | 10s |
| postgres | `pg_isready -U kycai -d kycai` | 5s |
| redis | `redis-cli ping` | 5s |
| vllm-* | `curl http://localhost:8000/health` | 30s |

### 14.6 Переменные окружения (.env)

```bash
# === Обязательные ===
TELEGRAM_BOT_TOKEN=         # Токен основного бота @KuSAIBot
DATABASE_URL=               # postgresql+asyncpg://kycai:kycai@postgres:5432/kycai
REDIS_URL=                  # redis://redis:6379/0
TOKEN_ENCRYPTION_KEY=       # Fernet key (python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
LITELLM_PROXY_URL=          # http://litellm-proxy:4000/v1
LITELLM_MASTER_KEY=         # Master key для LiteLLM Proxy

# === Опциональные ===
APP_ENV=development         # development | staging | production
LOG_LEVEL=INFO
ADMIN_TELEGRAM_IDS=         # Через запятую: 123456,789012
ALLOW_FROM_IDS=             # Whitelist (если dm_policy=allowlist)
DM_POLICY=pairing           # open | allowlist | pairing
STREAM_MODE=true            # Streaming ответов
TAVILY_API_KEY=             # Для инструмента поиска

# === Rate limits ===
RATE_RPM_FREE=10
RATE_RPD_FREE=5
RATE_TPD_FREE=50000
RATE_RPM_PRO=60
RATE_TPD_PRO=500000

# === Monitoring ===
SENTRY_DSN=                 # Sentry error tracking
```

### 14.7 Staging Environment

Отдельный `docker-compose.staging.yml`:
- Те же сервисы, но с тестовыми данными
- 8B модель only (экономия VRAM для тестов)
- Отдельная БД `kycai_staging`

### 14.8 Backup Strategy

```bash
# Cron job (daily at 3 AM):
# 1. pg_dump
pg_dump -U kycai kycai | gzip > /backups/pg_$(date +%Y%m%d).sql.gz
# 2. Redis dump
redis-cli BGSAVE && cp /data/dump.rdb /backups/redis_$(date +%Y%m%d).rdb
# 3. Rsync to cloud
rsync -avz /backups/ user@backup-server:/backups/kus-ai/
# 4. Retention: keep 30 days
find /backups/ -mtime +30 -delete
```

---

## 15. Тестирование

### 15.1 Текущий результат

```
219 passed, 4 skipped, 0 failed
Coverage: 51%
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

### 15.4 Цели тестирования (v2)

| Тип | Инструмент | Цель |
|-----|------------|------|
| Unit tests | pytest | Coverage >80% |
| E2E tests | pytest-bdd | 10+ сценариев ("user sends message → gets AI reply") |
| Load testing | Locust | 100 concurrent users, <5s p95 latency |
| Integration | pytest + testcontainers | ZeroClaw lifecycle с реальным Docker |
| Security | pip-audit + bandit | 0 critical CVE |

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
| 10 | Crypto | Fernet token encryption | 2d699b9 |
| 11 | DB | ZeroClaw instances + subscriptions migration | b9856cb |
| 12 | Settings | ZeroClaw settings, zeroclaw plan tier | afd8f5b |
| 13 | Validation | Telegram token format + online validation | 1e2bb68 |
| 14 | Orchestrator | Docker container lifecycle | ef85bb0 |
| 15 | Service | ZeroClaw service layer | 650efc5 |
| 16 | Routing | 3-tier complexity routing (8B/24B/70B) | c74399c |
| 17 | Telegram | /zeroclaw FSM command | 5792fbe |
| 18 | REST API | ZeroClaw endpoints (stubs) | d1b50c2 |
| 19 | Integration | Bot + docker-compose wiring | 66485d0 |
| 20 | Handlers | Main text handler с 3-tier routing | 87acbaa |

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

## 17. Оставшиеся задачи (TODO — MoSCoW)

### Must Have (перед Alpha-запуском)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| M1 | vLLM docker-compose | Средняя | Финализировать docker-compose.vllm.yml с GPU passthrough, решить проблему GGUF для 70B |
| M2 | Скачивание моделей | Простая | Первый запуск vLLM скачает модели с HuggingFace (~100+ GB) |
| M3 | Генерация TOKEN_ENCRYPTION_KEY | Простая | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| M4 | Заполнение .env | Простая | Создать .env с реальными значениями (бот-токен, ключи) |
| M5 | E2E тест на сервере | Высокая | Полный pipeline: бот → LiteLLM → vLLM → ответ |
| M6 | Model wiring | Средняя | Передавать `get_model_for_tier(tier)` в `run_agent()`/`stream_agent()` |
| M7 | Security audit | Средняя | OWASP Top-10 ручная проверка |

### Should Have (первая неделя после Alpha)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| S1 | REST API → real service | Средняя | Подключить /api/zeroclaw/* к реальному ZeroClawService |
| S2 | ZeroClaw instance DB | Средняя | Сохранять instances в PostgreSQL (сейчас только Docker) |
| S3 | Auto-suspend ZeroClaw | Средняя | Suspend после 30 мин неактивности |
| S4 | Error recovery | Средняя | Health monitor для контейнеров ZeroClaw |
| S5 | Webhook mode | Средняя | Переключить Telegram с long-polling на webhooks |
| S6 | SSL/HTTPS | Простая | Nginx reverse proxy + Let's Encrypt |
| S7 | Backup cron | Средняя | pg_dump + Redis dump → cloud storage |

### Could Have (первый месяц)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| C1 | Telegram Stars оплата | Средняя | Нативная оплата через `SendInvoice(currency="XTR")` |
| C2 | Real embeddings | Средняя | Заменить SHA-256 stub на BAAI/bge-m3 через LiteLLM |
| C3 | Voice | Средняя | Whisper STT + TTS (faster-whisper + Edge-TTS) |
| C4 | Monitoring stack | Средняя | Prometheus + Grafana + Loki |
| C5 | CI/CD pipeline | Средняя | GitHub Actions: build → test → deploy |
| C6 | Веб-панель (MVP) | Высокая | Next.js + Tailwind: admin dashboard + user panel |
| C7 | /feedback + /upgrade | Простая | Новые Telegram-команды |
| C8 | Sentry integration | Простая | Error tracking в production |
| C9 | Localization en/ru | Средняя | Полная локализация ответов бота |

### Won't Have (для масштабирования, не сейчас)

| # | Задача | Сложность | Описание |
|---|--------|-----------|----------|
| W1 | Реферальная программа | Средняя | Invite links + бонус к плану |
| W2 | Enterprise тариф | Высокая | Кастомные модели, приоритет GPU |
| W3 | Admin web panel | Высокая | Полный веб-интерфейс администрирования |
| W4 | Rate limit per ZeroClaw | Средняя | Per-user API key в LiteLLM |
| W5 | Model fine-tuning | Высокая | LoRA дообучение на данных пользователей |
| W6 | ЮKassa интеграция | Средняя | Банковские карты РФ |
| W7 | ZeroClaw daemon mode | Средняя | Миграция с контейнеров на daemon + channel binding |
| W8 | Второй сервер | Высокая | Резервирование, failover |
| W9 | User analytics | Средняя | Mixpanel/PostHog для behavior tracking |
| W10 | Content filtering | Средняя | Промпт-инъекции и модерация |

---

## 18. Контрольный чек-лист запуска

### Pre-Alpha (сервер)

- [ ] Ubuntu 22.04 LTS установлена
- [ ] NVIDIA драйверы установлены (>= 535)
- [ ] Docker + Docker Compose v2 установлены
- [ ] NVIDIA Container Toolkit установлен
- [ ] Статический IP настроен
- [ ] Firewall: открыты порты 22 (SSH), 8000 (API), 443 (HTTPS)

### Pre-Alpha (код)

- [ ] Репозиторий склонирован на сервер
- [ ] `.env` файл создан с реальными значениями
- [ ] `TOKEN_ENCRYPTION_KEY` сгенерирован
- [ ] Telegram бот создан через @BotFather
- [ ] Токен бота записан в `.env`

### Pre-Alpha (LLM)

- [ ] docker-compose.vllm.yml финализирован
- [ ] Проблема GGUF 70B решена (AWQ/llama.cpp)
- [ ] Модели скачаны (~100+ GB, первый запуск ~2–4 часа)
- [ ] vLLM-8b: `curl http://localhost:8001/health` → ok
- [ ] vLLM-24b: `curl http://localhost:8002/health` → ok
- [ ] vLLM-70b: `curl http://localhost:8003/health` → ok
- [ ] LiteLLM Proxy: маршрутизирует запросы ко всем моделям

### Alpha (платформа)

- [ ] `docker compose up -d` выполнен
- [ ] PostgreSQL: `pg_isready` проходит
- [ ] Redis: `redis-cli ping` → PONG
- [ ] API: `curl http://localhost:8000/health` → `{"status":"ok"}`
- [ ] API: `curl http://localhost:8000/health/ready` → `{"status":"ready"}`

### Alpha (бот)

- [ ] `/start` → приветствие + онбординг
- [ ] Текстовое сообщение → AI-ответ (проверить 8B/24B/70B routing)
- [ ] `/status` → план и использование
- [ ] Rate limiting: 6-е сообщение Free-пользователя → блокировка
- [ ] Streaming: ответ приходит поток, а не одним блоком

### Alpha (ZeroClaw)

- [ ] `/zeroclaw` → описание + кнопки
- [ ] "Подключить ZeroClaw" → запрос токена
- [ ] Отправить токен тестового бота → "ZeroClaw запущен!"
- [ ] Написать тестовому боту → AI-ответ через LiteLLM

### Post-Launch (первая неделя)

- [ ] UptimeRobot мониторинг настроен
- [ ] User feedback survey отправлен (после 3 дней)
- [ ] Backup test: restore from pg_dump
- [ ] Performance benchmark: p95 latency <5s
- [ ] Логи проверены на ошибки

---

## 19. Риски и ограничения

### Технические риски

| Риск | Вероятность | Влияние | Mitigation |
|------|-------------|---------|------------|
| 96 GB VRAM не хватит для 3 моделей | Средняя | Высокое | 70B в Q4; при нехватке убрать 70B, оставить 8B+24B |
| vLLM не поддерживает GGUF | Высокая | Высокое | AWQ конвертация или llama.cpp сервер для 70B |
| vLLM нестабильность | Низкая | Среднее | Зафиксировать версии; тестировать перед обновлением |
| Docker socket exposure | Низкая | Высокое | Ограничить доступ к API; rootless Docker |
| ZeroClaw OOM Kill | Средняя | Низкое | `mem_limit=256m` + мониторинг |
| Redis потеря данных | Низкая | Среднее | `save 60 1`; backup cron |
| HuggingFace недоступен | Низкая | Среднее | Локальный кэш моделей, не обновлять без проверки |
| Single point of failure | Высокая | Высокое | Cloud backup, manual failover plan |

### Бизнес-риски

| Риск | Вероятность | Влияние | Mitigation |
|------|-------------|---------|------------|
| Низкий спрос | Средняя | Высокое | Начать с бесплатного; монетизация после набора базы |
| Конкуренция (ChatGPT/Claude) | Высокая | Среднее | Акцент на приватность + бесплатность базового уровня |
| Блокировка Telegram API | Низкая | Высокое | Webhook fallback; VPN на сервере |
| Правовые вопросы (ПДн) | Средняя | Среднее | 152-ФЗ compliance; /privacy; всё на своём сервере |
| Колебания курса рубля | Средняя | Низкое | Цены в рублях; hardware уже куплен |

**Quarterly review**: пересмотр матрицы рисков каждые 3 месяца.

---

## 20. Глоссарий

| Термин | Определение |
|--------|------------|
| KuS AI | Название AI-платформы (KuS = бренд) |
| ZeroClaw | Security-first Rust-based AI-ассистент (~5 MB RAM, <10ms startup) |
| LiteLLM | Открытый прокси для унификации доступа к LLM |
| vLLM | Высокопроизводительный inference-сервер для LLM |
| Fernet | Схема симметричного шифрования (AES-128-CBC + HMAC-SHA256) |
| RPM | Requests per minute — запросов в минуту |
| RPD | Requests per day — запросов в день |
| TPD | Tokens per day — токенов в день |
| FSM | Finite State Machine — конечный автомат (aiogram) |
| RAG | Retrieval-Augmented Generation — генерация с извлечением контекста |
| pgvector | PostgreSQL расширение для векторного поиска |
| IVFFlat | Алгоритм приближённого поиска ближайших соседей |
| aiogram | Async Python фреймворк для Telegram Bot API |
| structlog | Библиотека структурированного логирования |
| BotFather | Официальный Telegram-бот для создания ботов |
| Hermes | Формат tool calling для Dolphin/Mistral моделей |
| GGUF | Формат квантизованных моделей (llama.cpp) |
| AWQ | Activation-aware Weight Quantization — формат для vLLM |
| MoSCoW | Метод приоритизации: Must/Should/Could/Won't |
| OOM | Out Of Memory — нехватка памяти |
| CAC | Customer Acquisition Cost — стоимость привлечения пользователя |
| LTV | Lifetime Value — пожизненная ценность пользователя |
| E2E | End-to-End — сквозное тестирование |
| XTR | Валюта Telegram Stars |
| WASM | WebAssembly — формат sandboxing в ZeroClaw |

---

## 21. Юридические аспекты

### 21.1 Персональные данные (152-ФЗ)

KuS AI Platform обрабатывает персональные данные пользователей:
- Telegram ID, имя пользователя
- Профильные данные (дата рождения, цели, заметки)
- Текст запросов (чат-история)
- Embedding-документы пользователей

**Требования:**
- Уведомление Роскомнадзора об обработке ПДн (если сервер в РФ)
- Согласие пользователя при онбординге (`/start` → текст согласия + кнопка "Принимаю")
- Право на удаление: `/delete_my_data` → полное удаление всех данных пользователя
- Хранение на территории РФ: сервер физически в РФ → compliant

### 21.2 Политика конфиденциальности

Документ `privacy_policy.md` доступный через:
- Telegram: команда `/privacy`
- Веб-панель: страница /privacy
- При онбординге: ссылка на текст

Содержание:
- Какие данные собираем и зачем
- Как храним (шифрование, изоляция)
- Кому передаём (никому — всё на своём сервере)
- Срок хранения (6 мес неактивности → удаление)
- Права пользователя (доступ, изменение, удаление)

### 21.3 Условия использования (Terms of Service)

- Запрет на использование для незаконных целей
- Ограничение ответственности за генерированный контент
- Право блокировки за нарушение правил
- Порядок возврата средств (Telegram Stars — через Telegram, ЮKassa — 14 дней)

### 21.4 PCI DSS Compliance

- Карточные данные **не хранятся** на сервере
- Все платежи делегируются: Telegram Stars (Telegram), ЮKassa (процессинг)
- Webhook-ы верифицируются через HMAC

---

## 22. CI/CD Pipeline

### 22.1 GitHub Actions (текущий)

```yaml
# .github/workflows/ci.yml
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install -e ".[dev]"
      - run: ruff check src tests
      - run: ruff format --check src tests
      - run: pytest --cov=src/kycai -q
```

### 22.2 Расширения (v2)

| Этап | Триггер | Действия |
|------|---------|----------|
| Lint + Test | push / PR | ruff check, pytest, pip-audit |
| Build | merge to main | Docker image build + push to GHCR |
| Deploy staging | merge to main | SSH → docker compose pull + up |
| Deploy production | manual / tag | SSH → docker compose -f prod up |

### 22.3 Pre-commit Hooks

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    hooks:
      - id: ruff
      - id: ruff-format
```

### 22.4 Auto-deploy

```bash
# Webhook от GitHub → сервер (через ngrok или Cloudflare Tunnel):
git pull origin main
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

---

## 23. Мониторинг и Alerting

### 23.1 Стек мониторинга

| Компонент | Назначение | Порт |
|-----------|------------|------|
| Prometheus | Сбор метрик | 9090 |
| Grafana | Визуализация | 3000 |
| Loki | Агрегация логов | 3100 |
| Sentry | Error tracking | SaaS |
| UptimeRobot | Uptime monitoring | SaaS |

### 23.2 Ключевые метрики

| Метрика | Источник | Алерт |
|---------|----------|-------|
| API response time p95 | Prometheus | >5s |
| vLLM inference latency | LiteLLM | >10s |
| VRAM usage | nvidia-smi exporter | >90% |
| CPU usage | node_exporter | >80% (5 мин) |
| RAM usage | node_exporter | >85% |
| Redis memory | redis_exporter | >1 GB |
| PostgreSQL connections | pg_exporter | >80% pool |
| Error rate | Sentry | >10 errors/min |
| ZeroClaw restarts | Docker events | >5/hour |
| Bot response success rate | custom counter | <95% |

### 23.3 Alerting Rules

Оповещения через:
1. **Telegram**: алерт-бот отправляет сообщение в admin-группу
2. **Email**: для критических алертов (server down)

### 23.4 Grafana Dashboards

1. **Overview**: RPM, active users, response time, error rate
2. **LLM Performance**: per-model latency, token usage, VRAM
3. **ZeroClaw**: active containers, memory, restarts
4. **Business**: DAU, conversion, revenue

---

## 24. Маркетинг и Growth

### 24.1 Каналы привлечения

| Канал | Этап | Описание |
|-------|------|----------|
| Сарафанное радио | Alpha | Друзья → знакомые |
| Telegram-канал @KuSAI | Beta | Новости, tips, use cases |
| AI/ML Telegram-группы | Beta | Посты в тематических чатах |
| SEO (kus-ai.ru) | Launch | Landing page + блог |
| Коллаборации | Launch | Инфлюенсеры в AI-нише |
| Реферальная программа | Scale | +7 дней Pro за приглашённого |

### 24.2 Вирусные механики

- **Inline mode**: использование бота в любом чате (@KuSAIBot текст запроса)
- **Shareable промокоды**: `FRIEND-ABC123` → +50 запросов бесплатно
- **"Powered by KuS AI"** footer в ответах бота (настраивается)

### 24.3 Growth-метрики

| Метрика | Инструмент | Цель |
|---------|------------|------|
| DAU/MAU | Telegram Stats + custom | 30%+ ratio |
| Conversion (free→pro) | PostgreSQL queries | 20% |
| Churn rate | Subscription tracking | <10% |
| Viral coefficient | Referral tracking | >1.0 |
| CAC | Marketing spend / new users | <500 руб |

### 24.4 A/B тестирование

- Цены Pro: 499 vs 799 vs 990 руб (когорты по дате регистрации)
- Онбординг: длинный (5 шагов) vs короткий (2 шага)
- Upsell message: после 3-го запроса vs после 5-го

---

## 25. Веб-панель (Dashboard)

### 25.1 Стек

- **Next.js 15** (App Router, SSR)
- **Tailwind CSS 4** + **shadcn/ui**
- **next-auth 5** (Telegram Login Widget для аутентификации)
- **Деплой**: тот же сервер, Nginx reverse proxy на порт 3000

### 25.2 Страницы

**Публичные:**
- `/` — Landing page (описание, тарифы, CTA)
- `/privacy` — Политика конфиденциальности
- `/terms` — Условия использования

**User Dashboard (авторизация через Telegram):**
- `/dashboard` — Обзор: план, использование, ZeroClaw статус
- `/dashboard/usage` — Детальная статистика (графики)
- `/dashboard/zeroclaw` — Управление ZeroClaw (старт/стоп/логи)
- `/dashboard/subscription` — Управление подпиской
- `/dashboard/settings` — Настройки профиля

**Admin Panel:**
- `/admin` — Обзор: пользователи, доход, метрики
- `/admin/users` — Управление пользователями
- `/admin/zeroclaw` — Все ZeroClaw-инстансы
- `/admin/logs` — Логи системы (iframe Grafana)

### 25.3 Приоритет реализации

1. Landing page (этап Beta — маркетинг)
2. User dashboard (этап Launch — self-service)
3. Admin panel (этап Scale — операционная эффективность)

---

*Документ подготовлен на основе анализа текущей кодовой базы (62 файла, 219 тестов), официальной документации vLLM, LiteLLM, aiogram, ZeroClaw, Docker SDK, FastAPI, и бизнес-требований.*
