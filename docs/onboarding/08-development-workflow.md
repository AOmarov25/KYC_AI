# 08 — Development Workflow

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

## Local setup

```bash
# Clone
git clone <repo>
cd kyc

# Env from schema
cp .env.example .env
# Edit .env — fill in required secrets:
# TELEGRAM_BOT_TOKEN, LITELLM_MASTER_KEY, API_JWT_SECRET, TOKEN_ENCRYPTION_KEY, etc.
# Leave PAYMENTS_USDT_* as placeholders for now.

# Bring up the stack
docker compose up -d

# Run migrations (auto-runs on api/bot boot, or manually:)
docker exec kyc-telegram-bot-1 \
  alembic -c src/kycai/db/alembic/alembic.ini upgrade head

# Verify health
docker ps                                 # all green
curl -sf http://10.42.53.183:8001/api/v1/health
docker exec kyc-postgres-1 psql -U kycai -d kycai \
  -c "SELECT count(*) FROM apscheduler_jobs;"  # → 7
```

Host prerequisites: Docker + Docker Compose, Python 3.14 (for `uv`-run
tests outside containers), `uv` (`pip install uv` or curl-install).

## Running tests

All tests live under `tests/unit/` and are exercised by the Makefile:

```bash
make test-all          # ~55 s, ~1127 tests — the canonical full suite
make test-live         # tests marked @live (real network / LLM)
make smoke             # Phase 5.5 external ground-truth
make eval              # Phase 6A 40-query eval (~15 min)
```

Running a single file:

```bash
uv run --python 3.14 --with-editable '.[dev]' \
  --with structlog --with prometheus-client --with ddgs \
  --with 'httpx[http2]' --with aiohttp_socks --with trafilatura \
  pytest tests/unit/test_tier_upgrade.py -q --no-header
```

### Test-writing conventions

- Place files under `tests/unit/test_<thing>.py`. `make test-all` only
  picks up `tests/unit/`.
- Use `@pytest.mark.asyncio` for coroutine tests.
- Use `@pytest.mark.live` for tests that require real network / real
  LLM. Those run via `make test-live`, excluded from `make test-all`.
- Mock DB sessions rather than hitting real Postgres in unit tests.
  See [tests/conftest.py](../../tests/conftest.py) for the shared `FakeRedis`
  + mocked PG/Redis/LLM/Docker patchpoints.
- End-to-end flow tests that exercise multiple modules live in
  `tests/unit/test_<feature>_flow_integration.py` (still unit by
  runner criteria, but label documents intent).

## Adding a new Alembic migration

```bash
# Create the file (follow the existing 00NN_<slug>.py naming)
EDITOR src/kycai/db/alembic/versions/0014_my_change.py
# …write upgrade() and downgrade(); be explicit, no autogenerate.

# Update scripts/alembic_sanity.sh: add any new tables to
# KNOWN_GUARDED_TABLES. Omitting this will make the sanity gate
# throw a false-positive next time a populated table exists.

# Apply via the bot container (bind-mount aware: docker cp if the
# container doesn't auto-pick up the new file on alembic call)
docker cp src/kycai/db/alembic/versions/0014_my_change.py \
   kyc-telegram-bot-1:/app/src/kycai/db/alembic/versions/
docker exec kyc-telegram-bot-1 \
  alembic -c src/kycai/db/alembic/alembic.ini upgrade head

# Test reversibility (mandatory)
docker exec kyc-telegram-bot-1 alembic -c ... downgrade -1
docker exec kyc-telegram-bot-1 alembic -c ... upgrade head

# Verify sanity gate passes
bash scripts/alembic_sanity.sh
```

**Always take a pre-snapshot** before applying on the live DB:

```bash
bash scripts/pre_rebuild_snapshot.sh pre-0014-my-change
```

The script runs `alembic_sanity.sh`, dumps Postgres, saves to
`logs/backups/postgres/pre-rebuild/`, tagged with the argument +
short-SHA.

## Adding a new HTTP endpoint

1. Decide if it belongs under `/api/v1/*` (frozen contract — rare
   additions) or `/api/billing/` / `/api/referrals/` / …
2. Create the router file at [src/kycai/api/v1/my_feature.py](../../src/kycai/api/v1/).
3. Define Pydantic request/response models inline.
4. Call through to a service layer (e.g. `vault/repository.py`,
   `billing/service.py`). Keep handlers thin.
5. Use `authorize(request, authorization, required_scopes={"vault:read"})`
   for auth. Match scope to what the endpoint actually does.
6. Wire into [src/kycai/main.py](../../src/kycai/main.py) `create_app`
   via `app.include_router(my_feature.router)`.
7. Add unit tests at `tests/unit/test_v1_my_feature_smoke.py`.
8. Update OpenAPI spec consumers (SDK, docs) as needed.
9. `make test-all` → green → commit.

## Adding a new bot command

1. Pick a module: either extend an existing
   [src/kycai/telegram/<something>_commands.py](../../src/kycai/telegram/) or
   create a new one.
2. Inside the module, define `create_<name>_router() -> Router`.
3. Register handlers on that router with `@router.message(Command("foo"))`
   or `@router.callback_query(F.data.startswith("bar:"))`.
4. Access DI via handler kwargs: `session_factory: Any, redis: Any,
   settings: Any` are auto-injected by aiogram dispatcher (set in
   `create_dispatcher`).
5. For DB writes, open `async with session_factory() as s:` and
   commit inside the block.
6. Wire the router in [src/kycai/telegram/bot.py](../../src/kycai/telegram/bot.py)
   via `dp.include_router(create_<name>_router())`.
7. Write tests that exercise the handler via
   `router.message.handlers` / `router.callback_query.handlers` +
   mocked Message/CallbackQuery (see
   [tests/unit/test_commerce_commands.py](../../tests/unit/test_commerce_commands.py)
   for the pattern).
8. `make test-all` → green.
9. Rebuild the bot image for prod pickup:
   ```bash
   bash scripts/pre_rebuild_snapshot.sh pre-feature-xyz
   docker compose build telegram-bot
   docker compose up -d --force-recreate telegram-bot
   ```

## Adding a new APScheduler job

APScheduler registration lives at service-startup time (either in
bot main or api main, depending on which container owns the job).

- If the job touches Telegram-side state only, register in the bot
  startup.
- If it's a backend job (backup, retention, etc.), register in the
  api / cron container startup.
- Job body is an `async def` coroutine.
- Store state in the `apscheduler_jobs` table (Postgres-backed job
  store — see `apscheduler.jobstores.sqlalchemy`).
- **Growing the job count from 7 → 8+ is fine.** Just update the
  "7 jobs invariant" references in ops docs to reflect the new
  baseline.

## Code conventions

- **Type hints everywhere.** `Mapped[str]`, `AsyncSession`,
  `dict[str, Any]`, `str | None`. No `# type: ignore` without a comment
  explaining the reason.
- **Async everything I/O-bound.** DB, Redis, HTTP, LLM calls — no
  sync-over-async.
- **structlog for logs.** `log = structlog.get_logger(__name__)` and
  `log.info("event_name", key=value)`. Never f-strings into log
  messages.
- **Pydantic V2** for request/response models. `Field(min_length=...)`
  for validation, not ad-hoc checks in handlers.
- **No hardcoded secrets.** Pull from `get_settings()` which reads
  `.env` through pydantic-settings.
- **No magic strings across modules.** Constants live next to the
  code that owns them (e.g., `KEY_PREFIX` in `api/api_keys.py`, plan
  labels in `telegram/commerce_commands.py`).

## PR workflow

- Branch name: `feat/<slug>`, `fix/<slug>`, `refactor/<slug>`, `docs/<slug>`.
- One change per PR; one commit per logical unit. Phase-sized work
  lands as a series of small commits (see recent `logs/phase-12-complete.md`
  for the pattern).
- Commit messages follow Conventional Commits — `feat(scope): title`,
  body describes what + why + verification. Trailing `Co-Authored-By:`
  for collaborators.
- **Do NOT push to `main`/`master`** unless the change series is closed
  in a closure report. The working branch through Phase 11 was
  `refactor/post-deployment-cleanup`; current work lands on `master`
  directly per CLAUDE.md guidance, but only after a full-suite test
  pass + health verification.

## Review checklist (for LLM and human reviewers)

- [ ] `make test-all` passes (note the count; must not drop).
- [ ] If a migration: reversibility round-trip passes (downgrade + upgrade).
- [ ] If a migration: `scripts/alembic_sanity.sh` passes, and any new
      tables added to `KNOWN_GUARDED_TABLES`.
- [ ] If DB schema changed: new columns / tables documented in
      [05-data-model.md](05-data-model.md).
- [ ] No secrets or placeholder tokens committed.
- [ ] If compose changed: `docker compose config --quiet` passes.
- [ ] If Prometheus rules changed: `promtool check rules` passes.
- [ ] APScheduler job count preserved or explicitly grown.
- [ ] api-v1 health check still returns 200 post-change.
- [ ] CLAUDE.md hard-NOs honoured (no `.env` commits, no force-push,
      no sampling tweaks in compose, etc.).

## See also

- [09-operations.md](09-operations.md) — deploy + observe
- [10-dr-and-incidents.md](10-dr-and-incidents.md) — when something breaks
- [docs/dr/runbooks/api-v1-deployment.md](../dr/runbooks/api-v1-deployment.md) —
  single-instance api-v1 update procedure
