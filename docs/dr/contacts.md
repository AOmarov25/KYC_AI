# Contacts — Escalation + Vendor

> **Status**: Solo founder at time of writing. This file is a skeleton
> so the shape is ready when the team grows.

---

## Operator

| Role | Name | Channel | Response SLA |
|---|---|---|---|
| Primary on-call | Alex (founder) | Telegram bot private alerts | Best-effort |

## Vendors

| Vendor | Service | Account / ref | Contact |
|---|---|---|---|
| Hetzner / server provider | Alex1, Alex2 hosts | TBD | support portal |
| Cloudflare | DNS + proxy | TBD | dash.cloudflare.com |
| Telegram | Bot API | `@BotFather` | in-app |

## Escalation path

1. Alertmanager fires → Telegram private alerts channel (operator).
2. Operator acknowledges within 15 min during business hours; 1 h out-
   of-hours for non-critical alerts.
3. Severity `critical` (data loss, outage > 30 min) paged immediately
   regardless of hour.

When the team grows past one person, update this file before onboarding
the second operator. The incident template assumes contacts.md is the
source of truth for escalation.
