# Политика scopes (API)

> **Status note (Phase 6A, 2026-04-21):** Политика описывает API
> scopes для dormant-модулей (`zeroclaw/`, billing, ops endpoints)
> которые **не запущены в production сегодня**. Live security surface:
> `src/kycai/security/{guardrails,quotas,audit}.py` — Telegram-bot
> side. Документ хранится как планировочный reference до Phase 7+.

## Принципы

1. Минимально необходимые права (least privilege).
2. Internal endpoint’ы доступны только через scopes вида `ops:*`.
3. Read / write scopes разделяются явно.

## Каталог scopes

- `ops:read`
  - доступ к внутренним operational read endpoint’ам
  - пример: `GET /internal/startup-report`
- `zeroclaw:read`
  - чтение данных инстансов
- `zeroclaw:write`
  - изменение состояния инстансов (start / stop / delete)
- `billing:read`
  - чтение платёжных данных
- `billing:write`
  - изменение / провижининг платёжных сущностей

## Mapping endpoint’ов

| Endpoint | Required scope |
|---|---|
| `GET /internal/startup-report` | `ops:read` |
| `GET /api/zeroclaw/my` | `zeroclaw:read` |
| `POST /api/zeroclaw/{id}/start` | `zeroclaw:write` |
| `POST /api/zeroclaw/{id}/stop` | `zeroclaw:write` |
| `DELETE /api/zeroclaw/{id}` | `zeroclaw:write` |

## Контроль изменений

- Любой новый API endpoint обязан добавить scope-требование в handler.
- Любой новый scope должен быть отражён в:
  1) этом документе,
  2) `docs/security/rbac-scope-matrix.md`,
  3) тестах auth-path.
