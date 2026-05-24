# Dependency audit — 2026-04-20

## Declared deps (pyproject.toml)

```
aiogram>=3.10
aiohttp-socks>=0.9       (Phase 5.4 Mihomo proxy)
alembic>=1.13
asyncpg>=0.29
cryptography>=42.0
ddgs>=9.6.0              (Phase 5.3 DuckDuckGo fallback)
docker>=7.0
fastapi>=0.115
httpx[http2]>=0.27
hvac>=2.3
litellm>=1.0
openai>=1.40
pgvector>=0.3
pqcrypto>=0.3.4
prometheus-client>=0.20
pydantic>=2.12.5
pydantic-settings>=2.3
redis[hiredis]>=5.0
sqlalchemy[asyncio]>=2.0
structlog>=24.1
trafilatura>=2.0.0       (Phase 5.5 fallback)
uvicorn[standard]>=0.30
```

## Imports-vs-declared

- Every import outside stdlib resolves to a declared dep OR a known
  transitive (starlette ← fastapi, h2 ← httpx[http2]).
- No implicit imports of undeclared packages.
- No declared deps unused (each of the 22 deps has ≥1 `import`/`from X`
  across src/).

## Version pin discipline

All deps use open upper bounds (`>=X`). For critical libs:
- `aiogram>=3.10` — we're on 3.x anyway, but a 4.0 major bump could break. Consider `<4` pin.
- `pydantic>=2.12.5` — compatible with 2.x only. `<3` pin worth adding.
- `httpx[http2]>=0.27` — 0.x is pre-1.0 and may break. Consider `<1`.

**Flagged for user review** (MEDIUM): add upper bounds on aiogram,
pydantic, httpx, sqlalchemy. Matches the Phase 5.1 pattern of
"pin to avoid silent major breakage".
