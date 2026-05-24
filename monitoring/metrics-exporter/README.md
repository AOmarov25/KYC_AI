# kycai-metrics-exporter

Standalone Prometheus exporter for KycAI business metrics.

Runs as its own Docker service (see [`docker-compose.yml`](../../docker-compose.yml))
so bot restarts and scheduler hiccups don't create gaps in MAU/WAU, revenue,
or vault-usage data.

## Metrics exposed on `:9201/metrics`

| Metric | Type | Labels |
|---|---|---|
| `kycai_users_total` | gauge | `plan` |
| `kycai_users_active_7d` | gauge | `plan` |
| `kycai_users_active_30d` | gauge | `plan` |
| `kycai_users_new_24h_total` | gauge | — |
| `kycai_users_new_7d_total` | gauge | — |
| `kycai_users_new_30d_total` | gauge | — |
| `kycai_users_pro_ratio` | gauge | — |
| `kycai_vault_notes_active_total` | gauge | `plan` |
| `kycai_vault_notes_soft_deleted_total` | gauge | `plan` |
| `kycai_vault_notes_size_bytes` | gauge | `plan` |
| `kycai_vault_users_with_notes_total` | gauge | `plan` |
| `kycai_vault_chunks_total` | gauge | — |
| `kycai_vault_chunks_embedded_total` | gauge | — |
| `kycai_vault_chunks_pending_total` | gauge | — |
| `kycai_revenue_estimate_monthly_usd` | gauge | — |
| `kycai_revenue_estimate_monthly_usd_per_plan` | gauge | `plan` |
| `kycai_exporter_last_success_timestamp` | gauge | — |
| `kycai_exporter_scrape_duration_seconds` | gauge | — |
| `kycai_exporter_scrape_errors_total` | counter | `error_type` |

## Configuration (environment)

| Var | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql://kycai:kycai@postgres:5432/kycai` | Read-only connection enforced via `SET TRANSACTION READ ONLY` |
| `METRICS_PORT` | `9201` | |
| `UPDATE_INTERVAL_SECONDS` | `60` | Time between scrape cycles |
| `QUERY_TIMEOUT_SECONDS` | `15` | Per-query soft limit |
| `REVENUE_PRO_USD` | `20` | Monthly price baked into revenue estimate |
| `REVENUE_ZEROCLAW_USD` | `50` | |
| `REVENUE_ENTERPRISE_USD` | `500` | |
| `LOG_LEVEL` | `INFO` | |

## Safety

- All transactions are set to `READ ONLY` on acquire. Even with the full
  `kycai` role, any accidental DML raises inside the session.
- Password in `DATABASE_URL` is redacted in log output.
- No bot code is imported, so a schema change that breaks ORM models does
  not cascade into the exporter.
