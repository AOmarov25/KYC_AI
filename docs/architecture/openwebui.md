# Базовая конфигурация Open WebUI (безопасный режим по умолчанию)

Выбран безопасный режим по умолчанию:

- `OPEN_WEBUI_ENABLED=false`
- `ENABLE_SIGNUP=false`
- отдельный secret key (`OPEN_WEBUI_SECRET_KEY`)
- публикация через Traefik ingress только при явном включении

## Почему именно так

Это снижает риск несанкционированного доступа и случайной публикации сервиса в dev / stage.

## Что нужно для production

- SSO / OIDC
- TLS + domain policy
- RBAC + audit logging
- rate limits на ingress

---

## Status as of Phase 6A (2026-04-20)

**Template / not active.** OpenWebUI service + env vars
(`OPEN_WEBUI_*` in `.env.example`) are retained as a template. The
live bot path is Telegram-only today.
