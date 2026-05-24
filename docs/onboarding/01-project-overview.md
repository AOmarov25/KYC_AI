# 01 — Project Overview

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

## What is KYCai

KYCai is a Russian-speaking B2C SaaS LLM assistant with an integrated
Obsidian-style personal knowledge base ("vault"). Users interact
primarily through a Telegram bot and secondarily through a public
REST API (`api.kycai.net/api/v1/*`). The backend runs three in-house
LLMs (chat, reasoning, coder) hosted on own hardware, routed by
LiteLLM with a 5-signal complexity router.

The product name in the repo is sometimes called **KycAI** (the
Telegram bot persona) or **KuS AI** (brand variant) — they all refer
to the same system. External public domain: `kycai.net`.

## Who uses it

**Today (pre-launch):** operator + early testers via Telegram.

**Target audience:** Russian-speaking power users who want:

- An LLM assistant with coding / reasoning depth, not just chat
- A personal knowledge base they can dump notes into and query with
  RAG (retrieval-augmented generation)
- A Telegram-native UX (no separate web app required)
- A public API surface so they can automate (`curl
  https://api.kycai.net/api/v1/notes` with a `ck_live_...` API key)

## Business model

Four tiers. Codes live in [src/kycai/config/plans.py](../../src/kycai/config/plans.py):

| Tier | Price | Approx caps |
|---|---|---|
| `free` | $0 | 60 req/min, 1,000 req/day, 50 notes |
| `pro` | $30/mo | 600 req/min, 20,000 req/day, 2,000 notes, RAG, wikilinks, revisions |
| `zeroclaw` | $100/mo | 6,000 req/min, 200,000 req/day, 5,000 notes, dedicated infra |
| `enterprise` | custom | unlimited, contract terms |

Today only `free` and `pro` are actually purchaseable via the bot —
`zeroclaw` and `enterprise` route to a "contact us" message (the
Postgres `user_plan` enum only holds {free, pro} as of Phase 12; a
future migration extends it).

Commerce runs on two parallel surfaces:

- **Telegram Stars** (`/upgrade`, `/pay_pro`, `/pay_zeroclaw`) —
  legacy Phase-prior flow, still live. See [kycai/telegram/subscription.py](../../src/kycai/telegram/subscription.py).
- **USDT crypto via webhook** (`/subscribe`, `/buy`) — Phase 12 flow
  with full invoice + tier_upgrade + notification chain. See
  [kycai/telegram/commerce_commands.py](../../src/kycai/telegram/commerce_commands.py).

A future phase will unify these into a single `/subscribe` entry
presenting all methods.

## Current status (as of commit `c3d0042`)

| Capability | Status |
|---|---|
| On-box: api-v1 service (FastAPI + `/api/v1/*`) | Live, healthy |
| External: `api.kycai.net` via Cloudflare Tunnel | Live (operator-verified) |
| Telegram bot with 20+ commands | Live (polling mode) |
| Postgres 16 + Redis 7 + Kafka + Vault | Live |
| 3-model LLM stack (vLLM Alex1 + llama.cpp Alex2) | Live |
| LiteLLM complexity router | Live |
| Obsidian vault (notes, folders, wikilinks, revisions, RAG) | Live |
| Public API authentication (JWT + API keys) | Live |
| Backups (hourly Postgres + offsite Alex2 mirror) | Live |
| Monthly DR drill cron | Live |
| Phase 12 commerce scaffold (invoices, /subscribe, tier upgrade) | Code-complete, operator-gated |
| Grafana dashboards (10+) + Prometheus alerts (60+) | Live |
| Landing page at `kycai.net` root | **Not yet** (Phase 13+ scope) |

## Non-goals

Things KYCai deliberately does **not** try to be:

- Not a general-purpose team collab tool — this is single-user.
- Not a model marketplace — the LLM selection is curated and
  fixed-for-now.
- Not a payment provider / escrow — USDT flows through an external
  provider; YooKassa integration is coded but merchant creds are
  operator-managed.
- Not multi-tenant in the SaaS sense — every user gets the same
  feature matrix filtered by tier, not a per-tenant schema.

## Roadmap sketch

Rough forward order, with explicit deferrals documented in
[13-phase-history.md](13-phase-history.md) and [12-known-gotchas.md](12-known-gotchas.md):

- **Immediate:** operator fills payment secrets, runs $1 end-to-end
  test, opens early-access signups.
- **Next:** landing page at `kycai.net` root with a signup CTA.
- **After:** ZeroClaw tier actually sellable (enum extension migration),
  YooKassa integration, refund/cancellation flow.
- **Later:** blue/green deployment revival for zero-downtime api-v1
  updates (currently single-instance with 30–60s downtime), public
  SDK hardening, referral system GA, mobile app.

## Who the operator is

One person runs this. The Phase 11.5.2 bus-factor work
([docs/dr/runbooks/tunnel-infrastructure.md](../dr/runbooks/tunnel-infrastructure.md)
and [docs/dr/emergency-contacts.md](../dr/emergency-contacts.md))
exists because the tunnel + Cloudflare + VPS details live only in
operator's head; those templates are explicitly to shrink the
bus-factor to 2.

## See also

- [02-architecture.md](02-architecture.md) — the whole system in one picture
- [13-phase-history.md](13-phase-history.md) — how we got here
- [14-glossary.md](14-glossary.md) — unfamiliar terms
