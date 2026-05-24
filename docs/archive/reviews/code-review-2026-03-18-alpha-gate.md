# Code review: alpha-prod readiness gate (2026-03-18)

## TL;DR

**Вердикт:** для **закрытой альфы** (малый пул пользователей, ручной мониторинг, быстрый rollback) проект можно запускать после минимальных правок в release-процессе.

Для **«alpha-prod» как публичного стабильного контура** — пока рано.

---

## Что уже хорошо

- Есть явный startup/runtime health контур (`/health`, `/health/ready`) и разделение critical/degraded checks.
- Есть API auth слой со scope-проверками и проверкой JWT-клеймов (exp/nbf/iss/aud/sub/jti).
- Есть базовое observability middleware для API и endpoint `/metrics`.
- В проде есть жёсткие проверки обязательных секретов и ограничений конфигурации.

---

## Критичные блокеры перед публичной альфой

### 1) Неполный bootstrap зависимостей для тестов/локальной валидации

`requirements.txt` содержит только небольшой поднабор библиотек и не включает ключевые runtime-зависимости (FastAPI, SQLAlchemy, structlog, cryptography, pydantic-settings и др.), которые при этом перечислены в `pyproject.toml`.

**Риск:** CI/локальная валидация «на requirements» падает ещё на этапе импорта, а не на реальной логике.

**Минимальный фикс:**
- либо синхронизировать `requirements.txt` с `pyproject.toml`,
- либо официально использовать только `pip install -e .[dev]`/`uv sync` и убрать двусмысленность из README/CI.

### 2) Открытый internal endpoint по умолчанию

`/internal/startup-report` отдается без auth-проверки; при этом флаг `internal_startup_report_enabled` включён по умолчанию.

**Риск:** утечка служебного статуса/конфигурационных деталей в средах, где endpoint случайно доступен извне.

**Минимальный фикс:**
- выключить endpoint по умолчанию,
- либо ограничить доступ (auth + network policy/ingress allowlist).

### 3) Небезопасный Traefik dashboard в compose

В `docker-compose.yml` включён `--api.insecure=true` и открыт порт `8080`.

**Риск:** админская поверхность управления доступна без достаточной защиты при неправильной экспозиции.

**Минимальный фикс:**
- отключить insecure API,
- dashboard только за auth/внутренней сетью/VPN.

---

## Важно, но не блокер для закрытой альфы

1. Remote 70B path остаётся feature-flag сценарным и не выглядит «production-hardened» без отдельного SLO/alert runbook.
2. Billing webhook слой реализован как skeleton — для реальных платежей нужен полный idempotency/replay/audit контур.
3. В репозитории есть локальная БД (`kycai.db`), стоит явно зафиксировать policy по артефактам данных в git.

---

## Практический go/no-go

### Можно идти в закрытую альфу, если зафиксировать до релиза

- [ ] Привести dependency bootstrap к единому стандарту (`pyproject`/`requirements`/CI).
- [ ] Закрыть `/internal/startup-report` (off by default + auth).
- [ ] Убрать insecure Traefik dashboard из релизного compose профиля.
- [ ] Обновить release checklist: smoke health + rollback + owner on-call.

### Для публичной alpha-prod

Нужен ещё один короткий hardening-спринт (security + observability + payment-runtime completion).

---

## Итог

На текущем состоянии: **«скорее да» для controlled alpha**, **«нет» для широкого публичного alpha-prod** до закрытия трёх блокеров выше.
