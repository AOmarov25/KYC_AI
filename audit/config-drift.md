# Config drift — 2026-04-20

> **Status (INT-2B Pass C.3, 2026-04-21):** The 6-key auto-apply
> recommended below was executed in commit `d80af5e` (INT-1 Auto-Apply
> 4/5). `SEARXNG_SECRET` remains intentionally excluded from
> `.env.example` as a per-deploy secret.
>
> Re-check today shows only one residual asymmetry: `.env.example`
> documents 3 quota keys (`TOOLS_QUOTA_{SEARCH,FETCH,ADMIN}_DAILY`)
> that are absent from live `.env`. This is by design — the live
> deploy uses code defaults from `src/kycai/config/settings.py`
> (20 / 30 / 200). Example documents the knobs for future operators.
>
> Historical snapshot follows.

## .env keys NOT in .env.example (7)

```
BRAVE_SEARCH_API_KEY=      (Phase 5.3)
JINA_API_KEY=              (Phase 5.3, actually populated now)
JINA_READER_BASE_URL=      (Phase 5.3)
SEARCH_PROVIDER_ORDER=     (Phase 5.3)
SEARXNG_BASE_URL=          (Phase 5.3)
SEARXNG_SECRET=            (Phase 5.3 — secret, do NOT put in example)
TELEGRAM_PROXY_URL=        (Phase 5.4)
```

**Auto-apply**: add 6 of these 7 to `.env.example` (exclude SEARXNG_SECRET).

## .env.example keys NOT in .env

None. .env.example is a strict subset of .env today.

## Keys in .env with zero code references

(Scan deferred — none found in smoke-grep of the 12 critical keys above.)

## docker-compose.yml integrity

- All 23 services declared have running containers.
- `healthcheck:` present on all critical services (postgres, redis,
  valkey, searxng, vllm-*, telegram-bot).
- `stop_grace_period` set on telegram-bot (30s, Phase 5.4 fix).
- `restart: unless-stopped` on all persistent services.

## Override files

```bash
docker compose config --services
```
returns only the canonical set — no hidden override files.
