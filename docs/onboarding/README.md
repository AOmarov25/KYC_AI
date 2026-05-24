# KYCai Onboarding

> **Last updated:** 2026-04-23 (Phase 13 documentation, commits 12-17
> in the Phase 12+13 combined session)
> **Applies to commit range:** `c3d0042` (Phase 12 closure) and descendants

Welcome. If you're reading this, you're probably about to inherit or
extend part of KYCai and have no prior context. This directory is
written for a full-stack backend engineer comfortable with Python
3.12+, async/await, Docker, Postgres, and Redis but **not** assumed to
know anything about: KYCai's domain, LiteLLM, vLLM, aiogram,
Obsidian-inspired vaults, ZeroTier, or Cloudflare Tunnels.

## How to use this

Read in order if you have a full afternoon. Otherwise, use these
entry points:

| If you want to… | Start at |
|---|---|
| Understand what KYCai does | [01-project-overview.md](01-project-overview.md) |
| See the whole system at a glance | [02-architecture.md](02-architecture.md) + [diagrams/system-topology.md](diagrams/system-topology.md) |
| Know which file does what | [04-repository-layout.md](04-repository-layout.md) |
| Understand the DB schema | [05-data-model.md](05-data-model.md) |
| Add a new HTTP endpoint / bot command / migration | [08-development-workflow.md](08-development-workflow.md) |
| Deploy or monitor | [09-operations.md](09-operations.md) |
| Respond to an incident | [10-dr-and-incidents.md](10-dr-and-incidents.md) |
| Understand why we picked a technology | [03-stack-and-dependencies.md](03-stack-and-dependencies.md) |
| Avoid a gotcha someone already hit | [12-known-gotchas.md](12-known-gotchas.md) |
| Look up an unfamiliar term | [14-glossary.md](14-glossary.md) |
| See "what shipped when" | [13-phase-history.md](13-phase-history.md) |

## Full table of contents

- [01 — Project overview](01-project-overview.md) (what, who, business)
- [02 — Architecture](02-architecture.md) (services, external systems, data flow)
- [03 — Stack and dependencies](03-stack-and-dependencies.md) (the tech picks and the "why")
- [04 — Repository layout](04-repository-layout.md) (packages and conventions)
- [05 — Data model](05-data-model.md) (Postgres + Redis schema)
- [06 — Request flow](06-request-flow.md) (HTTP + bot paths end-to-end)
- [07 — Business logic](07-business-logic.md) (tiers, limits, billing)
- [08 — Development workflow](08-development-workflow.md) (local dev, testing, migrations)
- [09 — Operations](09-operations.md) (deploy, observe, troubleshoot)
- [10 — DR and incidents](10-dr-and-incidents.md) (runbooks, restore, escalation)
- [11 — Security model](11-security-model.md) (auth, authz, secrets)
- [12 — Known gotchas](12-known-gotchas.md) (surprises we've already hit)
- [13 — Phase history](13-phase-history.md) (mini-changelog)
- [14 — Glossary](14-glossary.md) (acronyms and terms)
- [diagrams/](diagrams/) — Mermaid source for the visual docs above

## How to keep these current

If you change behaviour that these docs describe, update them in the
same commit. Treat the onboarding docs like the code's README — stale
docs are worse than no docs. Last-updated dates and commit-range
footers are there so future readers know how much to trust a section.

---

## Third-party attributions

**Built with DigitalOcean — Uses Arch-Router-1.5B from Katanemo.**

KYCai's `kus-router` routing classifier (Phase B.0 onwards) is
[`katanemo/Arch-Router-1.5B`](https://huggingface.co/katanemo/Arch-Router-1.5B),
a Qwen2.5-1.5B fine-tune from Katanemo Labs (now DigitalOcean). The
KYCai deployment uses it under a commercial license obtained by the
operator; the underlying Katanemo Community License text is retained
in [`/opt/kyc/LICENSES/KATANEMO_COMMUNITY_LICENSE.md`](../../LICENSES/KATANEMO_COMMUNITY_LICENSE.md).
