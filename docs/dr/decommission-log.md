# Service Decommission Log

Chronological record of services intentionally removed from the KYCai
production stack. Each entry should document what was removed, why,
when, and how to recover if the decision turns out wrong.

---

## 2026-04-23 — Blue/Green stack (api-blue / api-green)

### Services removed

- `kyc-api-blue-1` (Docker compose service `api-blue`)
- `kyc-api-green-1` (Docker compose service `api-green`)

### Reason

Pre-existing crash loop since Phase 11A (see
[logs/phase-11.5-investigation.md](../../logs/phase-11.5-investigation.md) §1
and [logs/phase-11.5-complete.md §7.1](../../logs/phase-11.5-complete.md)):

- Both containers were created 2026-04-22 17:52Z and accumulated
  **109+ restarts each** (~1 restart every 2.3 min) over the
  following 4 hours before being manually stopped on 2026-04-22 via
  `docker compose stop api-blue api-green` (Phase 11.5 Track 2,
  commit `6a8aaf0`).
- Root cause: module-load-time blocking HTTP GET inside
  [src/kycai/vault/chunker.py:30](../../src/kycai/vault/chunker.py) —
  `tiktoken.get_encoding("cl100k_base")` fetches from
  `openaipublic.blob.core.windows.net`, and the host runs Mihomo with
  a fake-IP DNS sinkhole (198.18.0.x) for every public hostname, so
  the fetch hits ConnectTimeout and the process exits before uvicorn
  can serve. Docker restart policy re-launches, infinite loop.
- The Phase 11.5 `api-v1` service sidesteps the bug with an explicit
  `dns: [1.1.1.1, 8.8.8.8]` override (see
  [docker-compose.yml](../../docker-compose.yml) api-v1 block).
- Blue/green were not serving any traffic as of decommission time —
  the live `api.kycai.net` external path routes via an
  operator-managed Cloudflare Tunnel directly to
  `api-v1:10.42.53.183:8001`, and Traefik label-routing on Alex1
  prefers `api-v1` via higher priority.

Phase 11.6 workshop picked **decommission** from the three options
recorded in Phase 11.5 closure §7.1:

| Option | Decision | Why |
|---|---|---|
| Repair (apply DNS override to blue/green) | ✗ not picked | Keeps complexity for a pattern (zero-downtime blue/green) not currently in use |
| Leave stopped | ✗ not picked | Dead compose blocks are drift-inviting; cleaner to remove |
| **Decommission** | ✓ | Matches current reality (single-instance api-v1), defers blue/green architectural revival to Phase 13+ |

### Pre-decommission snapshot

```
/opt/kyc/logs/backups/postgres/pre-rebuild/kycai-pre-rebuild-20260423-003213-6a96b3a.dump
(1,777,591 bytes, tagged pre-blue-green-decommission,
 alembic head 0012_user_api_keys, sanity gate PASS)
```

Earlier snapshots still on disk for rollback before blue/green were
stopped:

- `kycai-pre-rebuild-20260423-001602-476fc50.dump` (pre-phase-11.6-and-12, 1.78 MB)
- `kycai-pre-rebuild-20260422-231902-6a8aaf0.dump` (operator-trip-start)
- `kycai-pre-rebuild-20260422-231553-daacb5b.dump` (pre-bg-stop — blue/green still restarting when this was taken)

### Recovery if decommission was wrong

**Step 1 — restore blue/green compose service definitions.**
Retrieved via `git show <commit-before-decommission>:docker-compose.yml`
or revert of the decommission commit:

```bash
cd /opt/kyc
# Identify the commit that removed the blocks:
git log --oneline --all -- docker-compose.yml | head
# Revert it:
git revert <decommission-commit-sha>
# ...or surgical: git show <prior-sha>:docker-compose.yml | editor merge
```

**Step 2 — bring services back.**
```bash
docker compose up -d api-blue api-green
docker ps -a | grep -E "api-blue|api-green"
# Will re-enter crash loop unless the DNS bug is first fixed:
#   Apply dns: [1.1.1.1, 8.8.8.8] to each service block, matching
#   api-v1. Verify with:
#     docker inspect kyc-api-blue-1 --format '{{.HostConfig.Dns}}'
```

**Step 3 — restore DB snapshot (only if needed).**
Phase 11.6 did not modify any DB schema or data — the snapshot above
is a belt-and-suspenders backup, not a required restore point. Only
use if unrelated data loss occurred between snapshot and rollback.

```bash
# Standard restore procedure (see docs/dr/runbooks/db-restore.md):
bash /opt/kyc/scripts/dr/restore_postgres.sh \
  /opt/kyc/logs/backups/postgres/pre-rebuild/kycai-pre-rebuild-20260423-003213-6a96b3a.dump
```

### Architectural follow-up

Blue/green as a **zero-downtime deployment pattern** is out of scope
for Phase 11.6. When scale requirements demand it (estimated Phase 13+
per [docs/ops/phase-11.6-12-polish-brief.md §Locked architectural
decisions](../ops/phase-11.6-12-polish-brief.md)), revive the pattern
from scratch with:

- Fresh image (current image is 6+ months old if blue/green are ever
  revived naïvely)
- DNS override baked into the compose service definition
- Separation between "public API surface" and "bot-internal rotation"
  considered at the architectural level (Phase 11.5 closure §7.2)
- Traefik weighted routing reconfigured from its current single-target
  state
