# ── База ───────────────────────────────────────────────
FROM python:3.14-slim

# ── Настройки Python ───────────────────────────────────
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# ── System packages: postgresql-client for pg_dump/pg_restore ─────────
# APScheduler inside the bot container runs scripts/dr/backup_postgres.sh,
# which now connects to postgres over the compose network (Phase 9B hotfix
# 2026-04-22). The slim base has no psql tooling; without this the hourly
# backup job fails with rc=127 and backup_last_success_timestamp stays stuck
# at whatever manual snapshot ran last.
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# ── Кэшируем зависимости ───────────────────────────────
COPY pyproject.toml ./pyproject.toml

# ── Копируем исходники ────────────────────────────────
COPY src/ ./src/

# ── Phase 9D: bundle operational scripts so APScheduler can reach them ────
# Without this, the backup / dr_drill jobs register successfully but log
# `backup_script_missing` when they try to run (the shell scripts live
# under scripts/ on the host and were not part of the image). Pure
# additive — the image was already idempotent against this directory.
COPY scripts/ ./scripts/

# Welcome-screen asset for the onboarding flow. Path referenced by
# kycai.telegram.onboarding._WELCOME_IMAGE_PATH is /app/assets/hello.png.
COPY assets/ ./assets/

# ── Установка зависимостей, включая alembic ───────────
RUN pip install --no-cache-dir -e . \
    && pip install --no-cache-dir alembic

# ── Порты ─────────────────────────────────────────────
EXPOSE 8000

# ── Entrypoint с миграциями ───────────────────────────
# ENTRYPOINT runs migrations first, then execs whatever CMD says.
# The "$@" + "--" pattern is the standard way to honour an overrideable CMD
# while keeping a fixed prelude: api-{blue,green} use the default uvicorn CMD,
# telegram-bot overrides to ["kycai-telegram"] to run the aiogram loop.
# Previously this was a shell-form string with uvicorn hardcoded, which
# silently swallowed CMD overrides.
ENTRYPOINT ["sh", "-c", "alembic -c src/kycai/db/alembic/alembic.ini upgrade head && exec \"$@\"", "--"]
CMD ["uvicorn", "kycai.main:app", "--host", "0.0.0.0", "--port", "8000"]
