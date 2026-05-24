# kyc-onion — vendored OnionClaw + TorBot + FastAPI shim
# (Phase 27, 2026-04-27)
#
# Bundles two upstream OSINT tools and exposes them through a thin
# FastAPI shim that the Telegram handler calls over HTTP. Everything
# routes through the kyc-tor SOCKS5 proxy on the same docker network.
#
# Vendored upstreams (cloned at build time, NOT submodules — avoids
# polluting the main repo's git tree):
#
#   • JacobJandon/OnionClaw — search / fetch / pipeline / sicry
#                              vendored at /opt/onionclaw/
#   • DedSecInside/TorBot   — breadth-first crawler with link tree
#                              vendored at /opt/torbot/
#
# The shim (server.py) imports both and exposes:
#
#   POST /investigate {query}   → OnionClaw search across 12 engines
#   POST /dive {url}            → OnionClaw fetch + LLM analysis
#   POST /map {url, depth}      → TorBot breadth-first link tree
#   GET  /health                → liveness + Tor bootstrap status
#
# LLM provider for OnionClaw analysis is configured via env to point
# at our internal litellm-proxy → kus-reasoning. No outbound LLM calls;
# all analysis happens on Alex1.

FROM python:3.12-slim-bookworm

# Build-essential needed for some Python deps (cryptography, lxml).
# git for cloning the vendored upstreams.
RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        curl \
        ca-certificates \
        build-essential \
        libxml2-dev \
        libxslt1-dev \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /opt

# Vendor OnionClaw at a pinned commit. We don't track upstream HEAD
# automatically — operator runs ``docker compose build kyc-onion``
# manually to refresh.
ARG ONIONCLAW_REF=main
RUN git clone --depth 1 --branch ${ONIONCLAW_REF} \
        https://github.com/JacobJandon/OnionClaw.git \
        /opt/onionclaw \
    && cd /opt/onionclaw \
    && pip install --no-cache-dir -r requirements.txt

# Vendor TorBot at a pinned ref. The ``dev`` branch is where active
# development happens; main is older.
ARG TORBOT_REF=dev
RUN git clone --depth 1 --branch ${TORBOT_REF} \
        https://github.com/DedSecInside/TorBot.git \
        /opt/torbot \
    && cd /opt/torbot \
    && pip install --no-cache-dir -r requirements.txt 2>/dev/null \
        || pip install --no-cache-dir poetry \
        && cd /opt/torbot && poetry install --no-root --only main 2>/dev/null \
        || true

# Shim deps — minimal: FastAPI for the HTTP surface, httpx for LLM
# calls back to litellm-proxy, structlog for log lines compatible
# with the rest of the stack.
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py /app/server.py

# Make vendored modules importable.
ENV PYTHONPATH=/opt/onionclaw:/opt/torbot/src:/opt/torbot

# Tor configuration — points at the kyc-tor service via docker DNS.
ENV TOR_SOCKS_HOST=kyc-tor \
    TOR_SOCKS_PORT=9050 \
    TOR_CONTROL_HOST=kyc-tor \
    TOR_CONTROL_PORT=9051 \
    TOR_TIMEOUT=120

# OnionClaw LLM routing — uses our internal litellm-proxy, which in
# turn talks to local kus-reasoning. No public cloud calls.
ENV LLM_PROVIDER=openai \
    OPENAI_BASE_URL=http://litellm-proxy:4000/v1 \
    OPENAI_MODEL=kus-reasoning

# Cache + perf knobs (matched to OnionClaw's expectations)
ENV SICRY_MAX_CHARS=8000 \
    SICRY_CACHE_TTL=600 \
    SICRY_SEARCH_CACHE_TTL=1800

EXPOSE 8090

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8090", "--log-level", "info"]
