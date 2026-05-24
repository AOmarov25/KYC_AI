# 12 — Known Gotchas

> **Last updated:** 2026-04-23 · **Applies to:** `c3d0042`+

Things the codebase has surprised us with. In rough order of "you're
most likely to hit this":

## 1. Docker bind-mount inode trap

**Symptom:** you edit a file that's bind-mounted into a container,
the container keeps serving the old content.

**Why:** editor tools (Claude's `Write`/`Edit`, `mv`, `vim`'s backup-
then-write) do atomic writes via rename. The new file has a new
inode. Docker bind-mounts cache the original inode at container-start
time.

**Fix:** `docker compose up -d --force-recreate <service>`. A plain
restart does **not** fix this. Applies to `litellm-config.yaml`,
`complexity_router.py`, `prometheus.yml`, Traefik dynamic config,
and most other mounted configs.

See CLAUDE.md §5 for the formal statement.

## 2. Mihomo fake-IP DNS on Alex1

**Symptom:** `dig api.kycai.net` on Alex1 returns `198.18.0.150`
instead of a Cloudflare anycast IP. `curl https://api.kycai.net`
times out or returns 502.

**Why:** Mihomo is a systemd-managed proxy on Alex1 that hijacks
UDP :53 and returns fake-IPs for every public hostname. Even
`dig @1.1.1.1` gets intercepted at kernel level.

**Fix for testing:** use DoH + `--resolve` from Alex1 to bypass DNS
entirely, plus `--noproxy '*'` to bypass `ALL_PROXY`:

```bash
REAL_IP=$(curl --noproxy '*' -sH 'accept: application/dns-json' \
  'https://1.1.1.1/dns-query?name=api.kycai.net&type=A' \
  | python3 -c "import json, sys; print(json.load(sys.stdin)['Answer'][0]['data'])")
curl --noproxy '*' --resolve "api.kycai.net:443:$REAL_IP" \
  https://api.kycai.net/api/v1/health
```

Or simpler: probe from a phone on cellular. Full workarounds at
[docs/dr/runbooks/external-diagnostics.md](../dr/runbooks/external-diagnostics.md).

## 3. tiktoken BPE download hang at module import

**Symptom:** a container that imports `kycai.vault.chunker`
(directly or transitively) hangs forever on boot. Logs show
`tiktoken.get_encoding("cl100k_base")` calling
`openaipublic.blob.core.windows.net` and timing out.

**Why:** Mihomo (above) sinkholes `openaipublic.blob.core.windows.net`
to `198.18.0.x`. The fetch hangs until connect timeout.

**Fix:** `dns: [1.1.1.1, 8.8.8.8]` in the service's compose block.
api-v1 has this (see `docker-compose.yml` api-v1 entry). Blue/green
didn't, and crash-looped for 100+ restarts before Phase 11.6
decommissioned them.

## 4. api-v1 is single-instance

Phase 11.6 decommissioned blue/green. `docker compose up -d
--force-recreate api-v1` has ~30–60s of downtime during which
`api.kycai.net` returns 502. Not zero-downtime.

**When zero-downtime is needed:** revive the blue/green pattern from
scratch (Phase 13+ scope). The old compose blocks are gone — not
kept as a revival template — so this is new-design work, not "uncomment
what we had".

## 5. Telegram bot is polling, not webhook

`TELEGRAM_MODE=polling`. The webhook envs (`TELEGRAM_WEBHOOK_URL`,
`TELEGRAM_WEBHOOK_SECRET`, `TELEGRAM_WEBHOOK_PATH`) are pre-
provisioned but runtime-unused. See Phase 11.6 commit 6 for the
brand-consistency fix on those fields. If you flip to webhook mode
later, also add a Cloudflare Tunnel public-hostname mapping for
`telegram.kycai.net`.

## 6. Postgres is single-tenant

We tried separating LiteLLM into its own DB (thought it'd reduce
blast radius on schema changes). It didn't help — added complexity
without benefit. Reverted. One DB, one user, one concern.

## 7. `apscheduler_jobs = 7` is an invariant

Migrations or features that accidentally unregister a job trigger
an incident. `make test-all` does not catch this because the job
registration happens at runtime, not at import.

**Always check** `docker exec kyc-postgres-1 psql -U kycai -d
kycai -c "SELECT count(*) FROM apscheduler_jobs;"` after any
significant deploy.

Growing to 8+ is fine when a new job ships (e.g., the deferred
`active_subscriptions` gauge-refresh job from Phase 12). Update
ops docs to reflect the new baseline.

## 8. Cloudflare Tunnel is on a separate host

The tunnel serving `api.kycai.net` runs **on an operator-managed
host**, NOT on Alex1. Alex1 has its OWN cloudflared daemon for a
different tunnel (UUID `4576102d-…`, name `vllm-api`, ingress
`api.matrixx.website` → dead target). If you SSH into Alex1 and
debug cloudflared there, you're looking at the wrong daemon.

Always refer to [docs/dr/runbooks/tunnel-infrastructure.md](../dr/runbooks/tunnel-infrastructure.md).
Full tunnel UUID (`efdcead6-…`) + host identity live with the
operator — Phase 11.5.2 templates capture them once filled.

## 9. cAdvisor tracks systemd cgroups, not docker containers

`container_last_seen{name="kyc-api-v1-1"}` returns zero series on
Alex1 — the `name` label doesn't exist on this cadvisor install.

Phase 11.6 commit 1 fixed an `ApiV1ContainerMissing` alert that
fired continuously because `absent(container_last_seen{name=…})`
always evaluated true. Two other rules
(`ApiV1RestartLoop`, `ApiV1HighMemory`) used the same selector and
silently never fired.

**If you write an alert that wants a per-container metric on this
host, use `probe_success{instance=…}` from blackbox-exporter or
switch to the api-v1 internal metrics under
`kycai_api_requests_total{…}`.** Future fix: reconfigure cadvisor
with `--docker_only`.

## 10. `ZeroClaw` and `Enterprise` tiers are half-wired

PLANS config has them. Rate-limit code supports them. LiteLLM tier
map has them. But the **Postgres `user_plan` enum only has {free,
pro}**, so `upgrade_user_tier` refuses to set them. `/subscribe`
routes those tier buttons to "contact us" until a future migration
extends the enum.

## 11. `PAYMENTS_USDT_*` env vars are all placeholders

`.env` has `PAYMENTS_USDT_ENABLED=false`,
`PAYMENTS_USDT_*_WALLET=...PLACEHOLDER...`,
`PAYMENTS_USDT_WEBHOOK_SECRET=REPLACE_ME_...`. Phase 12 commerce
scaffold is complete; operator fills these before selling. The
`/subscribe` handler correctly falls back to "временно недоступна"
when `payments_usdt_enabled` is false — does not attempt to create
an invoice against placeholder wallets.

## 12. HF_TOKEN rotation pending

The Phase 7B HF token has been live for months. Rotation is a
known tech-debt item (flagged in every recent closure report). Not
urgent — no known compromise — but on the short list.

## 13. Grafana admin password is `kycsessiond`

A Session D temporary rotation from Phase 7B. Everyone on the team
who needs Grafana access uses it. Rotation is pending.

## 14. Some `/api/billing/*` routes may look dormant but are live

`/api/billing/invoices` (POST) and `/api/billing/webhooks/usdt` are
Phase 11 code. They've been deployed but the webhook path only
activates when `PAYMENTS_USDT_ENABLED=true`. The invoice-create path
activates on the bot-side `/subscribe` flow; if you edit billing
service code, test both surfaces.

## 15. Two commerce flows coexist

`/upgrade` + `/pay_pro` + `/pay_zeroclaw` (Telegram Stars path, XTR
currency) is Phase-prior. `/subscribe` + `/buy` (USDT crypto path) is
Phase 12. They use different payment providers but share the same
users + billing_invoices tables. A Phase 13+ unification could make
`/subscribe` the single entry. Don't remove the other until
unification lands.

## 16. `docs/api/getting-started.md` has off-brand URLs

Contains `https://api.kusai.ai` references from an earlier brand
iteration. Current brand is `kycai.net`. Flagged in Phase 11.6
commit 6; cleanup pending.

## 17. The 7-job invariant + Phase 12 active_subscriptions gauge

Phase 12 defined `kycai_active_subscriptions{plan}` but did NOT
wire an APScheduler job to refresh it. Until someone adds that job
(which grows the baseline to 8), the gauge reads 0 / stale.

## 18. `_resolve_user_id` was split into two helpers

Phase 11.6 commit 4 replaced the old dual `_resolve_user_id`
implementations (note_commands + conflict_commands) with a
canonical pair in `kycai.profile.service`:

- `get_or_create_user(session, telegram_id)` — creates if absent
- `find_user_id_by_telegram(session, telegram_id)` — returns None if absent

Pick based on "does this command make sense for an unknown user?".
Buying implies account creation → `get_or_create_user`. Looking up a
note implies the user must exist → `find_user_id_by_telegram` and
bail with "please /start first".

## 19. Sanity-gate false positives on unrelated migrations

`scripts/alembic_sanity.sh` enumerates a hardcoded list of
`KNOWN_GUARDED_TABLES` and flags "silent-truncate risk" if **any** of
them has rows when the DB trails disk. This can fire even when the
pending migration only adds a new table unrelated to the guarded
list. If you know the migration is safe (reviewed manually), the
remediation is "stamp DB to target head after running migration
manually" as the script itself suggests.

Phase 12 commit 1 hit this — it was a true false-positive because
0013 only created `subscription_events` (never populated by
migration) and seeded `billing_plans` (empty before seed).

## 20. `logs/*.log` is gitignored

The progress log pattern `logs/phase-<N>-progress.log` doesn't land
in commits. Only `logs/phase-<N>-complete.md` (closure reports)
does. If you want a session trace committed, write it to a `.md`
file.

## 21. vllm-reasoning "FlashInfer hang" — actually HF cache drift (resolved 2026-04-23)

> **Status update:** Initially documented as a FlashInfer init hang.
> Root cause turned out to be **HuggingFace model-revision drift**
> blocking `snapshot_download`. Resolved this session; this entry now
> documents the real cause for future reference.

### Actual root cause

Upstream author (`sakamakismile`) published a new revision of
`Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4` on HuggingFace between
2026-04-20 and 2026-04-23. On every restart, vLLM's
`snapshot_download` saw the new revision, began downloading the new
~22 GB `model.safetensors`, stalled partway, wrote a `.incomplete`
marker, and blocked the main thread indefinitely in tqdm's
`thread_map` waiting for the download result.

`py-spy dump` on the hung process was definitive:

```
snapshot_download (huggingface_hub/_snapshot_download.py:455)
download_weights_from_hf (vllm/model_executor/model_loader/weight_utils.py:597)
load_model (vllm/v1/worker/gpu_model_runner.py:4768)
```

The "FlashInfer attention backend" log line was just the last
**unrelated** INFO flush before the download blocked — not the hang
location. Async log ordering made it look like FlashInfer was the
culprit.

### Why previous "fixes" didn't help

- `docker restart`, `stop + 60 s + start`: each restart re-triggered
  the same failing HF download path. No effect.
- `--enforce-eager`: engine config correctly received the flag
  (`enforce_eager=True, cudagraph_mode=NONE`) but that path runs
  **after** `load_model()` returns. Download blocked first, so the
  flag never got exercised.
- Clearing `torch_compile_cache`: irrelevant; compile runs after
  weights load.

### The fix (committed `36fe655`)

Two minimal changes:

1. **`HF_HUB_OFFLINE=1`** added to `vllm-reasoning` environment in
   [docker-compose.models.v2.yml](../../docker-compose.models.v2.yml).
   Forces vLLM to treat the local HF cache as the sole source of
   truth; upstream revision changes won't silently re-trigger downloads.
2. **HF cache volume repair** (not in git; volume data):
   - `refs/main` reverted to `e6c1e7b35489cba26e5737e3d2f193ca734dd27e`
     (the 2026-04-19 snapshot with complete `model.safetensors`,
     matches what the working 2026-04-20 cold start used).
   - Broken `89d32902...` snapshot (configs only, no weights) removed.
   - `.incomplete` partial download removed.
   - Backups preserved: `refs/main.pre-revert-20260423-033757`
     (inside the volume) + full archive
     `logs/backups/vllm_cache-pre-flashinfer-investigation-20260423-033327.tar.gz`.

### Verified working

Container startup after fix: **2 m 30 s** from restart to
`Application startup complete`. `Loading weights took 14.46 s` —
matches historical `14.39 s` from the 2026-04-20 successful start.
All four LiteLLM surfaces (`kus-chat`, `kus-coder`, `kus-reasoning`,
`kycai` virtual) return HTTP 200. End-to-end reasoning query
returns Russian content with `reasoning_content` wrapping (Qwen3
reasoning parser active).

### Related fix in the same session (Alex2 llama.cpp context)

For the fallback path (`kus-reasoning → kus-chat`) to work when
reasoning is down — important for defense-in-depth — Alex2 llama.cpp
per-slot context was also increased:

- Old: `--parallel 8` with `--ctx-size 32768` → per-slot = 4096.
  Bot's default system prompt + history + user message commonly
  exceeded 4096 tokens → "Временная ошибка LLM".
- New: `--parallel 2`, same `--ctx-size 32768` → per-slot = 16384.
  Applied via `/data/kyc/deployment/alex2/docker-compose.alex2.yml` on
  Alex2 (not in this repo). Backup retained: `.pre-ctx-fix-20260423`.

### Operational guidance going forward

- **If a similar hang re-occurs on an HF-loaded vLLM service:** the
  first thing to try is `py-spy dump <engine-pid>`. If the stack shows
  anything in `huggingface_hub/`, this is the same class of bug —
  inspect `/hf-cache/hub/models--.../refs/main`, check for
  `.incomplete` files in `blobs/`, revert `refs/main` to a complete
  snapshot if needed.
- **Other HF-Hub-loaded services to audit:** `readerlm` and Alex2's
  `light` model. Both pull from HF by default. Consider proactively
  setting `HF_HUB_OFFLINE=1` on them once models stabilise.
- **Coder is safe.** It loads from a local path
  (`/data/models/coder:/model:ro`), not HF Hub — can't hit this class
  of bug.

### Misdiagnosis post-mortem — what made this hard

1. **Async log ordering.** vLLM's FlashInfer backend-selection INFO
   was printed from a different thread than the one running the
   blocked `snapshot_download`. The FlashInfer log looked like the
   last step before a hang; the actual hang was on the previous line.
2. **Anchoring on the most visible symptom.** "Hang right after
   FlashInfer" generated the Option 2 / 3 / 5 attempts (restart,
   enforce-eager, stop + wait + start) that all went down the
   FlashInfer-avoidance rabbit hole. None addressed weight-download
   because we never looked there.
3. **py-spy would have cracked this in 5 minutes.** Install it first
   next time before doing any restart experiments. Inside-the-hung-
   process evidence beats outside-the-container inferences every time.

### References

- [logs/flashinfer-investigation-resolved-2026-04-23.md](../../logs/flashinfer-investigation-resolved-2026-04-23.md) — full resolution writeup with timeline and red-herring analysis
- [logs/llm-tier-state-2026-04-23.md](../../logs/llm-tier-state-2026-04-23.md) — state report from before the fix (historical reference; now superseded)
- [logs/chat-tier-investigation.md](../../logs/chat-tier-investigation.md) — Alex2 4096-token context investigation (separate issue, still real)

---

## See also

- [CLAUDE.md](../../CLAUDE.md) — hard rules + canonical paths
- [13-phase-history.md](13-phase-history.md) — which phase introduced each gotcha
- [10-dr-and-incidents.md](10-dr-and-incidents.md) — what to do when a gotcha becomes an incident
