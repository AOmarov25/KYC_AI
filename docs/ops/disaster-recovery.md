# Базовый disaster recovery контур (RPO / RTO, backups, restore, failover drills)

Этот документ фиксирует практический baseline в коде (без внешних доступов / секретов) для RPO / RTO, резервного копирования, восстановления и failover-drills.

## 1) RPO / RTO по сервисам

| Сервис | Критичность | RPO | RTO | Примечание |
|---|---|---:|---:|---|
| API | P0 | 15 min | 30 min | Stateless, восстановление через redeploy + зависимости |
| Telegram bot | P1 | 30 min | 45 min | Stateless, главное — доступ к Redis / LLM / API |
| PostgreSQL | P0 | 15 min | 60 min | Источник истины по state |
| Redis | P1 | 60 min | 30 min | Cache + rate limits + transient history |
| Vault | P0 | 15 min | 60 min | Критично для секретов / токенов |
| LiteLLM | P1 | 0 (stateless) | 30 min | Быстрый восстановительный redeploy |
| ZeroClaw control plane | P1 | 30 min | 60 min | Зависит от API + DB + Docker |

## 2) Автоматические backup’ы

Скрипты в `scripts/dr/`:

- `backup_all.sh` — делает backup для PostgreSQL, Redis и Vault.
- `restore_all.sh` — восстанавливает PostgreSQL, Redis и Vault из backup-артефактов.
- `drill_staging.sh` — выполняет failover drill по зависимостям (Redis, Vault, LiteLLM) через stop/start и проверку `/health/ready`.

Поддержка шифрования backup’ов:
- если задан `BACKUP_ENCRYPTION_KEY`, backup-файлы шифруются (`openssl aes-256-cbc + pbkdf2`).

Рекомендуемое расписание:
- PostgreSQL: каждые 15 минут (или hourly при ограниченных ресурсах).
- Redis: hourly.
- Vault: каждые 15–30 минут.
- Retention: 30 дней (операционный минимум).

## 3) Тесты восстановления и failover

### Restore test (staging)

1. Создать backup: `scripts/dr/backup_all.sh`.
2. Восстановить из backup: `scripts/dr/restore_all.sh`.
3. Проверить инварианты:
   - `/health/ready` = `200`;
   - API-операции чтения / записи успешны;
   - ZeroClaw list / start / stop доступны;
   - bot отвечает на типовые команды.

### Failover drill (staging)

`drill_staging.sh` проверяет ожидаемое поведение:

- остановка `redis` => `/health/ready` возвращает `503` (critical dependency);
- остановка `vault` => `/health/ready` возвращает `503` (critical dependency);
- остановка `litellm-proxy` => `/health/ready` остаётся `200` в degraded-режиме (non-critical);
- после старта сервиса — возврат к `200`.

## 4) Что отложено

- Нагрузочные профили / gates `locust` / `k6` — вынесены в отдельный этап.
- Kubernetes autoscaling (HPA / KEDA) — вынесен в отдельный этап.

## 5) Быстрый запуск

```bash
# dry-run без docker side effects
DRY_RUN=1 scripts/dr/backup_all.sh
DRY_RUN=1 scripts/dr/restore_all.sh PG_BACKUP=/tmp/pg.sql.gz REDIS_BACKUP=/tmp/redis.rdb VAULT_BACKUP=/tmp/vault.tar.gz
DRY_RUN=1 scripts/dr/drill_staging.sh

# реальный прогон
BACKUP_DIR=./backups scripts/dr/backup_all.sh
PG_BACKUP=./backups/postgres/<file>.sql.gz REDIS_BACKUP=./backups/redis/<file>.rdb VAULT_BACKUP=./backups/vault/<file>.tar.gz scripts/dr/restore_all.sh
READY_URL=http://localhost/health/ready scripts/dr/drill_staging.sh
```

---

## Phase 5.3 – 6A recovery addenda (2026-04-20)

- **SearXNG down** — see `runbooks/phase-5-3-searxng-down.md`.
  Recovery typically `docker compose up -d --force-recreate searxng`
  (retains `valkey_data` + `searxng_data` volumes).
- **Mihomo proxy down** — `TELEGRAM_PROXY_URL` points at
  `host.docker.internal:7890`. Without it, `r.jina.ai` returns 451
  and aiogram cannot reach api.telegram.org. Restart the host
  Mihomo service; docker DNS maps host.docker.internal via extra_hosts.
- **Pushgateway down** — eval metrics stop updating but eval runs
  still write `/var/log/kycai/eval/<ts>.json`. Restart:
  `docker compose up -d prometheus-pushgateway`.
- **Jina 451 recurrence** — re-check `JINA_API_KEY` in `.env` and
  that the proxy is reachable. Trafilatura fallback path in
  `tools/search.py` handles most static HTML even if Jina is down.
