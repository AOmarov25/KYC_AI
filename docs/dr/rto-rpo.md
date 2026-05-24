# Recovery Objectives — RTO / RPO

**RPO** (Recovery Point Objective): the maximum acceptable data loss,
measured in wall-clock time between the last recoverable state and the
moment of failure.

**RTO** (Recovery Time Objective): the maximum acceptable downtime,
measured from detection to restored service.

These are *commitments to ourselves*. They drive backup cadence,
monitoring, and drill frequency.

---

## Targets by incident class

| Class | Example | RPO target | RTO target | Current backing |
|---|---|---|---|---|
| Bot restart / crash-loop | Container OOM, bad env var | 0 | < 5 min | Docker restart policy, supervisor health check |
| Postgres data loss (silent truncate, accidental DELETE) | Phase 9C Commit 11 incident | ≤ 1 h | ≤ 10 min | Phase 9B hourly pg_dump |
| Postgres disk corruption | Bad block, filesystem failure | ≤ 1 h | ≤ 30 min | Phase 9B hourly pg_dump + weekly snapshot |
| Vault files loss / drift | Manual `rm`, filesystem corruption | ≤ 24 h | ≤ 20 min | Phase 9B daily vault tarball |
| Alex1 host loss | Hardware, theft, datacenter event | ≤ 1 h | 1–4 h | Offsite rsync to Alex2 (Tailscale) |
| Alex2 host loss | Same as above, other node | ≤ 24 h | 4–24 h | Rebuild on new hardware from git + backups |
| Secret compromise | Leaked API key, stolen env file | 0 (keys rotated) | ≤ 60 min | Manual rotation playbook |

---

## Observed vs. target

Backfilled after each real incident. Entries here are the honest record
of what recovery *actually* took, not what we hoped.

| Date | Incident | Class | RPO achieved | RTO achieved | Notes |
|---|---|---|---|---|---|
| 2026-04-22 | Phase 9C Alembic silent truncate of `users`, `user_notes`, `note_chunks` | Postgres data loss | ≤ 1 h (hourly backup at 00:15:14 UTC, truncate at 00:46 UTC) | ~2 min | First production use of Phase 9B backups. See [incidents/2026-04-22-alembic-silent-truncate.md](incidents/2026-04-22-alembic-silent-truncate.md) |

---

## Why these numbers

**1 h RPO for Postgres** comes from the cost of pg_dump at current scale
(< 2 MB, ~ 4 s runtime). Going sub-hour is cheap but adds noise to the
backup directory. Going above 1 h violates the "single day of work at
most lost" principle.

**24 h RPO for vault** comes from the size of the vault tarball. At
current scale (< 100 notes), daily is overkill; at 10 k notes the
tarball will be 10s of MB and 24 h is still fine. Revisit when vaults
approach 1 GB.

**10 min RTO for DB restore** is the empirical number from the 9C
incident. The runbook is tuned to this target; if any recovery step
takes > 2 min, investigate before trusting the number.

**1–4 h RTO for full Alex1 loss** covers: DNS cut-over, Alex2 or new
host provisioning, pulling Docker images, restoring from offsite,
validating. The upper bound is conservative; the lower bound assumes
Alex2 is already provisioned as a warm standby.

---

## Revision policy

- Review this file after every real incident.
- Tighten targets only when we have three consecutive drills or real
  incidents beating the current number.
- Relax targets only when a dependency changes (e.g. switching DB
  provider adds latency to dumps) — not because we missed one.
