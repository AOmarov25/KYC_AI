# Operations Scripts

Day-2 operational tooling. These scripts are run **repeatedly** during normal
operations — backups, billing reconciliation, SLO tracking, perf gates, etc.

> **Bootstrap / one-time deployment scripts** (e.g. mounting the HDD, downloading
> model weights, quantizing a model) live separately in
> [`deployment/scripts/`](../deployment/scripts/README.md).

---

## Structure

```
scripts/
├── billing/       — payment + plan lifecycle tooling
├── capacity/      — capacity planning calculators
├── deploy/        — continuous deployment / rollout
├── dr/            — disaster recovery (backup, restore, drills)
├── perf/          — performance gate for CI/CD
└── slo/           — SLO + error-budget monitoring
```

---

## `billing/`

| Script | What it does | When to run |
|---|---|---|
| `reconcile_transactions.py` | Basic reconciliation report: invoices vs. transactions | Daily or on-demand before closing the books |
| `seed_plans.py` | Idempotent seed of billing plans (free/pro/enterprise) into Postgres | Once per fresh DB, re-runnable safely |

## `capacity/`

| Script | What it does |
|---|---|
| `calc_capacity.py` | Simple capacity calculator for code-only baseline planning (throughput vs. LLM budget) |

## `deploy/`

| Script | What it does |
|---|---|
| `autodeploy.sh auto\|docker\|helm` | Entry-point rollout script. Selects docker-compose or Helm path based on env/arg. |

See `docs/architecture/kubernetes-helm-dev.md` for when to use each mode.

## `dr/`

Disaster recovery runbook tooling. See `docs/ops/disaster-recovery.md` for full runbook.

| Script | What it does |
|---|---|
| `backup_all.sh` | Snapshot Postgres + Redis + Vault to `backups/` (compressed) |
| `restore_all.sh` | Restore from backup artefacts (expects `PG_BACKUP`, `REDIS_BACKUP`, `VAULT_BACKUP` envs) |
| `backup_cron.sh` | Scheduled backup runner (invoked by `backup-cron` container) |
| `drill_staging.sh` | End-to-end DR drill on staging: backup → wipe → restore → sanity check |
| `common.sh` | Shared helpers (sourced by other DR scripts, not run directly) |

All scripts support `DRY_RUN=1` to preview without mutating state.

## `perf/`

| Script | What it does |
|---|---|
| `perf_gate.py` | Consumes k6-shaped perf summary JSON, emits pass/fail for CI. Non-blocking by default (warning mode). |

## `slo/`

| Script | What it does |
|---|---|
| `calc_burn_rate.py` | Query Prometheus API and print SLO burn-rate snapshots (1h / 6h / 24h windows). Safe-by-default — read-only. |

---

## Conventions

- All shell scripts start with `set -euo pipefail`.
- Python scripts are executable (`chmod +x`) and shebang-runnable.
- Scripts that mutate state (DB, backups, deploys) accept `DRY_RUN=1`.
- Scripts that query Prometheus / external APIs degrade gracefully (no hard fail on timeout).
- All scripts expect to run from project root (`/data/projects/kyc/`); they `cd` to `$(git rev-parse --show-toplevel)` or use `$ROOT_DIR` helpers.

## Related

- Bootstrap / first-run scripts → [`deployment/scripts/`](../deployment/scripts/README.md)
- Runbooks → `docs/ops/` (DR, SLO, incident response)
