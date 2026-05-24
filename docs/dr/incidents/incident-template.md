# Incident: &lt;short-name&gt;

Filename convention: `YYYY-MM-DD-short-slug.md` — date is *the date of
the incident*, not when the post-mortem was written. Short slug is
lowercase-hyphen (e.g. `alembic-silent-truncate`, `pg-corruption`).

Copy this file, rename, delete this block, fill in the sections below.

---

## Summary

One paragraph. What happened, when it was detected, when it was
resolved, impact. Read this first at 3 AM six months from now — it
should make sense with zero context.

- **Detected**: `YYYY-MM-DD HH:MM UTC` (who / how)
- **Resolved**: `YYYY-MM-DD HH:MM UTC`
- **Duration**: `Xh Ym`
- **Severity**: `SEV-1` / `SEV-2` / `SEV-3`
- **Scope**: (which services affected, which users affected)

## Timeline

All times UTC. Start before detection (the first signal *in hindsight*)
and run to post-resolution verification.

| Time | Actor | Event |
|---|---|---|
| HH:MM | system | Anomaly first present in metrics |
| HH:MM | operator | Alert acknowledged |
| HH:MM | operator | Diagnosis: … |
| HH:MM | operator | Mitigation: … |
| HH:MM | operator | Verified: … |

## Impact

- **Users**: (count / fraction affected, what they experienced)
- **Data**: (lost / corrupted / delayed, with counts)
- **Availability**: (downtime of bot / API / dashboards)
- **Metrics**: RPO / RTO achieved, vs target from `rto-rpo.md`

## Root cause

What actually caused this. Distinguish:

- **Trigger**: the action that lit the fuse (e.g. `docker compose up
  --force-recreate bot`).
- **Contributing cause**: what made that action dangerous (e.g.
  alembic_version stale).
- **Root cause**: what allowed the contributing cause to exist (e.g.
  no sanity check gating recreate).

## Detection

How was the incident detected? Was there an alert? Did a user report it
first? If the latter, why didn't our monitoring catch it — and is the
gap in: (a) the right metric doesn't exist, (b) the metric exists but
isn't alerted on, (c) the alert is too loose?

## Response

What worked. What didn't. What slowed us down.

- Which runbook was consulted? Was it accurate?
- Which commands had to be invented on the spot?
- Were backups / offsite copies / tooling where we expected them?

## What went well

Credit what performed as designed. Important to record so future
investment is directed at the weak layers.

## What went poorly

- Gaps in runbooks, monitoring, tests, or tooling that this incident
  exposed.
- Response delays, dead ends, or miscommunications.

## Action items

Ordered by priority. Each must have an owner and a deadline.
Never blame individuals — attack the system, not the person.

| # | Action | Owner | Due | Status |
|---|---|---|---|---|
| 1 | e.g. Add `scripts/alembic_sanity.sh` as pre-rebuild gate | founder | YYYY-MM-DD | open |
| 2 | e.g. Guard migration 0007 with `IF NOT EXISTS` | founder | YYYY-MM-DD | open |

## Related

- Runbook used: [../runbooks/db-restore.md](../runbooks/db-restore.md)
- Related incidents: (none) / (YYYY-MM-DD-other-slug.md)
- Upstream: (linked PR, commit, issue)
