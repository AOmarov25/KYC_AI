# 14 — Glossary

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

Project-specific terms, acronyms, and jargon.

## Branding & scope

- **KYCai** — canonical brand. Domain: `kycai.net`. Public API at
  `api.kycai.net`.
- **KycAI** — internal name for the Telegram bot persona. Used in
  code (`src/kycai/`, `kyc-telegram-bot-1`).
- **KuS AI** — brand variant sometimes seen in user-facing copy.
- **kusai.net / kusai.ai** — historical mis-brand; explicitly NOT the
  canonical brand. See Phase 11.6 commit 6.

## Tiers

- **Free** — default tier; rate-limited; no RAG, no voice, no coder
  model access.
- **Pro** — $30/mo; expanded caps, RAG, wikilinks, revisions.
- **ZeroClaw** — $100/mo; dedicated infra, highest caps. Today:
  half-wired (not DB-settable until user_plan enum is extended).
- **Enterprise** — custom; unlimited. Today: manual-contact only.

## LLM-side terminology

- **LiteLLM** — unified LLM gateway. Manages per-user virtual keys
  and routes by model name to backend(s).
- **vLLM** — a high-throughput LLM inference engine. Runs on Alex1
  CUDA (NVIDIA Blackwell) for reasoning + coder models.
- **llama.cpp** — alternative inference engine. Runs on Alex2 ROCm
  (AMD RX 7900 XTX) for the chat model. GGUF Q4_K_M quantisation.
- **ROCm** — AMD's CUDA-equivalent GPU compute stack.
- **Q4_K_M** — llama.cpp 4-bit quantisation (K-means, Medium).
- **FP8 / NVFP4** — floating-point formats used in model
  quantisation (FP8 for Qwen3-Coder; NVFP4 for Huihui-Qwen3.6
  abliterated).
- **MTP** — Multi-Token Prediction speculative decoding. **Disabled**
  on vllm-reasoning (0% acceptance measured; NVFP4 quantisation
  doesn't preserve the prediction head). Do not re-enable without
  measuring — see CLAUDE.md.
- **Abliterated** — a model variant with safety filters removed
  (reasoning + chat in our stack). Hard NO without disclaimer on
  user-facing surfaces (CLAUDE.md).
- **complexity router** — 5-signal rule-based-before-score-based
  layer in `deployment/litellm/complexity_router.py` mapping user
  queries to `kus-chat` / `kus-reasoning` / `kus-coder`.
- **BBDA** — not a term we use (listed to forestall confusion).

## Rate limits

- **RPM** — requests per minute (fixed-window counter).
- **RPD** — requests per day (fixed-window counter, resets at UTC
  midnight).
- **TPD** — tokens per day.
- **burst guard** — sliding 10-second window counter on top of the
  per-minute RPM, catches thundering-herd patterns; public API only.

## Vault

- **vault** — the Obsidian-style personal knowledge base (notes,
  folders, wikilinks, revisions). Not to be confused with HashiCorp
  Vault (the secrets store).
- **wikilink** — inter-note reference via `[[note-slug]]` syntax;
  stored in `note_links` table.
- **revision** — a historical snapshot of a note's body at a write
  time; stored in `note_revisions`; tier-capped count.
- **RAG** — Retrieval-Augmented Generation; semantic search over
  note chunks to feed an LLM context.
- **note_chunks** — per-note semantic chunks with pgvector embeddings
  for RAG.
- **HNSW** — Hierarchical Navigable Small World; the pgvector index
  type we use.
- **BM25** — classic IR ranking function (used alongside semantic
  search).
- **RRF** — Reciprocal Rank Fusion; combines semantic + BM25 scores.

## Billing

- **invoice** — a `billing_invoices` row representing an intent-to-pay.
- **subscription** — a `subscriptions` row representing current
  active plan state.
- **SubscriptionEvent** — a `subscription_events` row representing
  a historical plan transition (audit log).
- **tier_upgrade** — the `kycai.billing.tier_upgrade` module +
  `upgrade_user_tier` / `handle_invoice_paid` functions.
- **HMAC** — Hash-based Message Authentication Code; used to verify
  payment webhook payloads.
- **webhook** — HTTP callback from a payment provider (or any
  external service) signalling an event.
- **ck_live_** — prefix of a public API key (Stripe-style). Format:
  `ck_live_<32 url-safe chars>`. Shown once at creation.

## Infrastructure / networking

- **api-v1** — the Phase 11 FastAPI container serving `/api/v1/*`;
  single-instance since Phase 11.6.
- **tier / api-blue / api-green** — the (now-decommissioned) Phase-
  prior blue-green deployment pair. Removed in Phase 11.6.
- **Cloudflare Tunnel** — outbound-only QUIC tunnel from an origin
  host to Cloudflare's edge; no inbound ports opened.
- **cloudflared** — the Cloudflare Tunnel daemon.
- **tunnel UUID** — uniquely identifies a CF Tunnel; our `api.kycai.net`
  tunnel uses UUID prefix `efdcead6-…` (full UUID with operator).
- **ingress rule** — a hostname → origin mapping in
  `/etc/cloudflared/config.yml`.
- **ZeroTier** — overlay mesh networking; our VLAN is `10.42.53.0/24`.
- **VLAN** (as used here) — the ZeroTier network, loosely.
- **Traefik** — Docker-native reverse proxy with label-driven routing.
- **docker-proxy** — Docker's userspace port-forwarder (what listens
  on `10.42.53.183:8001` for api-v1).
- **Mihomo** — proxy software running as a systemd service on Alex1;
  hijacks DNS with fake-IPs. Root cause of several gotchas.
- **fake-IP** — a synthetic 198.18.0.x IP Mihomo returns instead of
  the real resolved IP.

## Ops

- **APScheduler** — Python background-job scheduler; stores job state
  in the `apscheduler_jobs` Postgres table; 7 jobs expected.
- **alembic** — SQLAlchemy's schema migration tool. Migration files at
  `src/kycai/db/alembic/versions/`.
- **alembic_sanity** — `scripts/alembic_sanity.sh`; pre-check that
  refuses a migration if it would silent-truncate a populated table.
- **pre_rebuild_snapshot** — `scripts/pre_rebuild_snapshot.sh <tag>`;
  takes a Postgres dump + runs alembic sanity. Canonical pre-change
  safety gate.
- **offsite sync** — systemd timer that rsyncs Postgres backups to
  Alex2 every 15 min. Metric file at `logs/metrics/kycai_offsite_sync.prom`.
- **DR drill** — Disaster Recovery drill; monthly APScheduler job that
  validates restore procedure.

## Hardware

- **Alex1** — NVIDIA Blackwell host (RTX PRO 6000, 96 GB). Runs the
  main Docker stack, Postgres, bot, api-v1, vllm-reasoning,
  vllm-coder.
- **Alex2** — AMD ROCm host (RX 7900 XTX, 24 GB). Runs llama.cpp
  chat model. Reached from Alex1 via SSH alias `alex2` or private
  link `10.200.0.1 ↔ 10.200.0.2`.

## Developer toolchain

- **uv** — fast Python package manager (Astral). Used throughout the
  Makefile.
- **pytest-asyncio** — async test support.
- **aiogram** — Python async Telegram bot framework.
- **structlog** — structured logging (JSON-friendly).
- **pydantic-settings** — env-var-driven typed settings.

## Miscellaneous

- **CLAUDE.md** — the file at repo root with LLM-operator
  instructions (hard NOs, canonical paths, sampling, etc.). Treat
  as binding when working with an LLM on this repo.
- **Phase N.M closure report** — `logs/phase-<N.M>-complete.md`; the
  canonical record of what each phase shipped.
- **pre-departure state** — `logs/pre-departure-state.md`; an
  operator-trip-start baseline captured before the operator
  travels.
- **operator** — the person running this; currently a single
  individual (see Phase 11.5.2 bus-factor work).

## See also

- [README.md](README.md) — the onboarding entry point
- [CLAUDE.md](../../CLAUDE.md) — hard rules, canonical paths, sampling
