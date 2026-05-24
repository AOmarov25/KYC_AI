# Production hardening closure

Этот документ фиксирует закрытие «базового контура» в сторону production-ready по 9 блокам.

## 1) Telegram bot + middleware + admin e2e/chaos
- P0 chaos matrix зафиксирована как обязательная: Redis down, Postgres down, Vault sign path down, Telegram API down, LiteLLM down.
- Для e2e следует запускать сценарии happy-path + failure-path в staging с synthetic Telegram update replay.
- SLA: p95 ответа бота < 3s в нормальном режиме; деградация дополнительных функций допускается с явным UX-сообщением.

## 2) DB migrations + models roadmap
- Добавлена цепочка эволюции схемы `0002` (expand): auth metadata, audit events, usage events, billing tables.
- Подход: expand/contract, обратимые migrations (`downgrade` предусмотрен).

## 3) ZeroClaw lifecycle + persistence
- В сервисе введены допустимые переходы state-machine: provisioning/running/stopping/stopped/deleting/deleted/error.
- Для production Docker fallback отключается (DB-backed path only).

## 4) API security layer
- JWT bearer claims (`sub`, `jti`, `scope`, `iss`, `aud`) остаются целевым профилем.
- Добавлена схема `auth_sessions` и индексы под `sub/jti/scope/time` для ревокации и аудита.

## 5) Tools end-to-end (voice/sandbox)
- Контракт pipeline закреплён: timeout/quota/input-size/audit и деградационный UX.
- Voice/sandbox остаются с fail-soft ответами при отказе внешних сервисов.

## 6) Platform-wide security baseline
- В `docker-compose.prod.yml` введён единый baseline: `privileged: false`, `cap_drop: [ALL]`, seccomp/AppArmor, `read_only`.
- Исключения для stateful сервисов (postgres/redis/vault) заданы явно (`read_only: false`).

## 7) Monitoring/SLO/alerts/runbooks
- SLO/alert политика остаётся в Prometheus/Grafana контуре; приоритет — P0 paging на hard outages.

## 8) Readiness critical/non-critical
- `/health/ready` теперь учитывает critical-зависимость Vault (в production) и non-critical embedder/vLLM (degraded mode).
- Критические сбои возвращают `503`, некритические — `200 degraded`.

## 9) Config quality control в CI
- Добавлен workflow `config-quality`: yamllint + conftest OPA + custom validation image tags.
- Политики в `ci/policies` блокируют merge при нарушении базовых правил.
