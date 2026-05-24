# ТЗ: Реферальная система v1 (KycAI)

## 1) Цель

Сделать реферальную систему, которая:
- стимулирует органический рост,
- безопасно начисляет бонусы,
- не ломает биллинг и текущую модель планов,
- защищена от базового фрода (self-referral, multi-account abuse).

## 2) Бизнес-правила (v1)

1. Каждый пользователь имеет уникальный `referral_code`.
2. Новый пользователь может один раз ввести/применить код приглашения.
3. Бонус за валидацию реферала:
   - реферер: +7 дней Pro,
   - приглашенный: +3 дня Pro.
4. Реферал считается валидным, если приглашенный выполняет условие активации:
   - вариант A: оплачивает Pro,
   - вариант B: достигает порога активности (например, 3 активных дня).
5. Self-referral запрещен (по user_id/telegram_id/device heuristics).
6. Начисление идемпотентное: повторная обработка не дает дублей.

## 3) Термины

- **Referrer** — пользователь, который пригласил.
- **Referee** — приглашенный пользователь.
- **Referral link** — deep-link Telegram вида `/start ref_<code>`.
- **Qualified referral** — реферал, выполнивший условие активации.

## 4) Функциональные требования

### 4.1 Генерация и хранение кода
- При создании пользователя генерируется `referral_code` (8–12 символов, base36, без неоднозначных символов).
- Код уникален глобально.
- Возможность ручной ротации кода (опционально, admin only).

### 4.2 Применение кода
- При первом `/start` можно передать `ref_<code>`.
- Если код валиден, создается `referral_event` в статусе `pending`.
- Один пользователь может иметь максимум одного referrer.
- Попытка повторного применения кода -> `409`/user-friendly ответ.

### 4.3 Квалификация реферала
- Событие `pending -> qualified` по триггеру:
  - платеж подтвержден (billing webhook) ИЛИ
  - выполнено activity-rule.
- При `qualified` начисляются бонусы обеим сторонам.
- Начисление логируется в audit events.

### 4.4 Начисление бонусов
- Бонусы применяются к подписке как `bonus_days`.
- Если у пользователя нет активной подписки — создается/продлевается trial/pro период по policy.
- Повторная обработка одного и того же события не изменяет баланс (idempotency key).

### 4.5 Отображение в Telegram
- Команда `/referral`:
  - мой код,
  - моя ссылка,
  - приглашено: pending/qualified,
  - начислено бонус-дней.
- Команда `/invite` (алиас) отправляет shareable ссылку.

### 4.6 Админ-функции
- Просмотр топ-рефереров.
- Ручная блокировка подозрительных referral chains.
- Ручная корректировка бонусов (с audit trail).

## 5) Нефункциональные требования

1. **Безопасность**: self-referral блокируется, admin actions аудируются.
2. **Идемпотентность**: все mutation-пути устойчивы к retry.
3. **Наблюдаемость**: RED + бизнес-метрики рефералок.
4. **Производительность**: операции referral < 100ms p95 (без внешних API).
5. **Расширяемость**: конфигурируемые бонусы/критерии qualification.

## 6) Модель данных (предложение)

### 6.1 Таблица `referrals`
- `id` UUID PK
- `referrer_user_id` UUID FK users(id)
- `referee_user_id` UUID FK users(id), UNIQUE
- `referral_code` VARCHAR(32)
- `status` ENUM(`pending`,`qualified`,`rejected`,`blocked`)
- `qualified_at` TIMESTAMPTZ NULL
- `created_at` TIMESTAMPTZ default now()
- `updated_at` TIMESTAMPTZ default now()

Индексы:
- `(referrer_user_id, status)`
- UNIQUE `(referee_user_id)`

### 6.2 Таблица `referral_rewards`
- `id` UUID PK
- `referral_id` UUID FK referrals(id)
- `user_id` UUID FK users(id)
- `reward_type` ENUM(`pro_days`)
- `reward_value` INT
- `idempotency_key` VARCHAR(128) UNIQUE
- `created_at` TIMESTAMPTZ default now()

### 6.3 Таблица `user_referral_codes`
- `user_id` UUID PK FK users(id)
- `referral_code` VARCHAR(32) UNIQUE
- `is_active` BOOL default true
- `created_at` TIMESTAMPTZ

## 7) API/контракты

### 7.1 REST (внутренний API)
- `GET /api/referrals/me`
  - returns code, link, counters, total_bonus_days
- `POST /api/referrals/apply`
  - body: `{ "code": "ABC123" }`
  - only once per user
- `POST /api/referrals/qualify/{referral_id}`
  - internal/admin trigger, idempotent

### 7.2 Telegram
- `/referral` -> summary
- `/invite` -> share link
- `/start ref_<code>` -> apply flow

## 8) Интеграции

1. **Billing**: триггер qualification при подтвержденной оплате.
2. **Subscription**: начисление бонус-дней через единый subscription service.
3. **Observability**: export метрик в Prometheus.

## 9) Anti-fraud (v1)

Минимальные правила:
1. `referrer_user_id != referee_user_id`.
2. `telegram_id` не может реферить сам себя.
3. Ограничение на массовые регистрации с одного fingerprint/IP (soft-limit + review).
4. Подозрительные цепочки переводятся в `blocked` до ручной проверки.

## 10) Метрики и алерты

Метрики:
- `kycai_referrals_created_total{status}`
- `kycai_referrals_qualified_total`
- `kycai_referral_rewards_days_total{role=referrer|referee}`
- `kycai_referral_apply_errors_total{reason}`
- `kycai_referral_qualification_latency_ms`

Алерты:
- аномальный рост apply_errors,
- резкий скачок blocked/referrals ratio,
- проблемы идемпотентности (duplicate key spikes).

## 11) Тест-план

### Unit
- генерация/уникальность кодов
- apply flow (ok, duplicate, self-referral)
- qualification idempotency
- reward accrual math

### Integration
- webhook billing -> qualification -> reward
- telegram `/start ref_<code>` end-to-end
- race condition на apply/qualify (concurrent requests)

### Security
- попытки bypass self-referral
- replay attack на qualify endpoint

## 12) Миграции и совместимость

1. Добавить alembic migration для таблиц referral.
2. Backfill `user_referral_codes` для существующих users.
3. Включать фичу через `REFERRAL_ENABLED=false/true`.

## 13) Порядок внедрения (1 спринт)

1. Схема БД + модели + репозитории.
2. Сервис referral + anti-fraud checks + idempotency.
3. API + Telegram команды.
4. Интеграция с billing/subscription.
5. Метрики + алерты + runbook.
6. Тесты + rollout (feature flag).

## 14) Критерии приемки

1. Новый пользователь может применить код ровно один раз.
2. Self-referral невозможен.
3. Qualified referral начисляет бонусы обеим сторонам ровно один раз.
4. `/referral` показывает корректные счетчики и ссылку.
5. Все critical тесты зеленые; метрики и алерты опубликованы.
