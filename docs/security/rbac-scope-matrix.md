# Матрица RBAC и scopes (enterprise baseline)

> **Status note (Phase 6A, 2026-04-21):** Эта матрица описывает
> проектируемый API-слой (`zeroclaw:*`, `users:*`, `admin:*`) который
> **не развёрнут в текущей сборке**. Shipped-реализация безопасности:
>
> - `src/kycai/security/guardrails.py` — harmful-query blocklist,
>   SSRF guard, PII masking
> - `src/kycai/security/quotas.py` — per-user daily quotas
>   (20 search / 30 fetch, admin 200 each), Redis-backed
> - `src/kycai/security/audit.py` — per-action audit log
>
> Документ сохранён как планировочный reference для Phase 7+.
> Zeroclaw/billing API-эндпоинты, к которым относятся scopes ниже,
> живут в dormant-модулях (`src/kycai/zeroclaw/`,
> `src/kycai/telegram/subscription.py`) — решение keep/delete
> отслеживается в `docs/ops/dormant-modules-TICKET.md`.

Подтверждённые роли: `admin`, `operator`, `viewer`.

## Роли → scopes

- `viewer`
  - `zeroclaw:read`
  - `admin:read`

- `operator`
  - все scopes роли `viewer`
  - `zeroclaw:write`
  - `instances:ops`
  - `tools:run`
  - `ops:read`

- `admin`
  - все scopes роли `operator`
  - `users:read`
  - `users:write`
  - `admin:write`

## Матрица endpoint’ов

| Endpoint | Scope |
|---|---|
| `GET /zeroclaw/instances` | `zeroclaw:read` |
| `POST /zeroclaw/instances` | `zeroclaw:write` |
| `POST /zeroclaw/instances/{id}/stop` | `instances:ops` или `zeroclaw:write` |
| `POST /zeroclaw/instances/{id}/start` | `instances:ops` или `zeroclaw:write` |
| `GET /admin/metrics` | `admin:read` |
| `GET /internal/startup-report` | `ops:read` |
| `POST /users` | `users:write` |

## Политика отзыва токенов

- blacklist по `jti` хранится в Redis с TTL, равным оставшемуся TTL токена (до 15 минут).
- Если Redis недоступен, blacklist verification работает в fail-open режиме.
- Fail-open режим обязан генерировать инцидентный алерт уровня P0 / P1 в зависимости от длительности.
