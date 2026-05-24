# Extend the pinned LiteLLM proxy image with the DB client libraries the
# Stage 5 pre-call budget gate needs to talk to Postgres.
#
# Why this exists:
# ----------------
# The base ghcr.io/berriai/litellm image ships without sqlalchemy and
# asyncpg. Our AutoRouterHook's pre-call gate
# (kycai.llm.cloud_budget.check_budget) builds an async SQLAlchemy
# engine against user_cloud_budget on every cloud promotion. Without
# these libraries the import raises inside the container and the gate
# fail-closes with reason="db_unavailable" — which in turn blocks every
# cloud call even when the caller has budget.
#
# Version constraints:
# --------------------
# - sqlalchemy >=2.0 for async engine + ``sqlalchemy.text`` imports used
#   by the cloud_cost / cloud_budget modules.
# - asyncpg >=0.29 for the asyncpg driver referenced by the project's
#   DATABASE_URL. Anything earlier lacks the Python 3.13+ wheels we
#   need under the LiteLLM image's interpreter.
#
# Tag:
# ----
# Compose builds this as ``kyc-litellm-extended:latest``. To rebuild
# after a LiteLLM base bump, change the @sha256 digest below, run
# ``docker compose build litellm-proxy``, and recreate.

ARG LITELLM_BASE=ghcr.io/berriai/litellm@sha256:7c311546c25e7bb6e8cafede9fcd3d0d622ac636b5c9418befaa32e85dfb0186

FROM ${LITELLM_BASE}

RUN pip install --no-cache-dir \
    "sqlalchemy>=2.0,<3.0" \
    "asyncpg>=0.29,<1.0" \
    "structlog>=24.1,<26.0" \
    "pgvector>=0.2,<1.0"
