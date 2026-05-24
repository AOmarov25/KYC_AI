## PR checklist (alpha hardening gates)

- [ ] `python ci/validate_requirements_sync.py` passes
- [ ] `python ci/check_traefik_security.py` passes
- [ ] startup-report guard tests pass (`pytest -q tests/test_startup_report.py tests/test_api_auth_static_scopes.py`)
- [ ] rollout/rollback impact reviewed (`docs/ops/runbooks/runbook-rollout-run-card.md`)
- [ ] internal endpoint policy impact reviewed (`docs/ops/runbooks/runbook-internal-endpoints-policy.md`)
