# Эксплуатационная документация

## Основные документы

- `monitoring.md`
- `slo.md`
- `disaster-recovery.md`
- `capacity-and-chaos-planning.md` (merged Pass B.5 2026-04-21 from
  capacity-planning-template.md + production-e2e-chaos.md + chaos-e2e-matrix.md)
- `release-controlled-alpha-checklist.md`

## Runbook’и

### Platform (API / bot / DB / Vault / deploy)

- `runbooks/runbook-api-down.md`
- `runbooks/runbook-bot-lag.md`
- `runbooks/runbook-db-saturation.md`
- `runbooks/runbook-internal-endpoints-policy.md`
- `runbooks/runbook-rollout-run-card.md`
- `runbooks/runbook-vault-issues.md`

### LLM stack (vLLM / LiteLLM / llama.cpp)

Incidents:
- `runbooks/incident-high-latency.md` — TTFT > 10 s or e2e p95 > 30 s
- `runbooks/incident-oom.md` — GPU OOM on Alex1
- `runbooks/incident-alex2-offline.md` — Alex2 unreachable, fallback check
- `runbooks/incident-model-hallucination.md` — weird/garbled outputs, rollback

Maintenance:
- `runbooks/maintenance-model-update.md` — swap huihui/sakamakismile/etc. model weights
- `runbooks/maintenance-scale-out.md` — add second GPU or third host

### Phase 5.3 — Web search stack

- `runbooks/phase-5-3-searxng-down.md`
- `runbooks/phase-5-3-auto-detection-broken.md`
- `phase-5-3-rollout.md` — postmortem
- `LLM_INTERNET_ACCESS.md` — shipped-state reference

### Phase 5.4 / 5.5 / 6A — eval, memory, ticket history

- `phase-5-4-TICKET.md` · `phase-5-5-TICKET.md`
- `phase-6A-TICKET.md` (closed 2026-04-20)
- `phase-6B-TICKET.md` · `phase-6C-TICKET.md` (open)
- `eval-runbook.md` — Phase 6A daily eval on-call guide

### INT-2 audit deliverables

- `ci-hygiene-post-mortem.md` — closure-report format enforcement
- `runbook-sweep-TICKET.md` — deferred Phase 1-4 runbook review
- `dormant-modules-TICKET.md` — zeroclaw / streaming / sandbox / voice decision
