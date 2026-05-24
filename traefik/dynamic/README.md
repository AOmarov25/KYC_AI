# Traefik dynamic config

This directory is mounted into the Traefik container at
`/etc/traefik/dynamic`, loaded via the file provider
(`--providers.file.directory=/etc/traefik/dynamic`). Together with the
Docker provider (`--providers.docker=true`), Traefik merges routes from
both sources.

## Current routes

| Path | Source | Target | Status |
|---|---|---|---|
| `PathPrefix(/api/v1)` priority=100 | Docker labels on `api-v1` | `kyc-api-v1-1:8000` | **LIVE** |
| *(anything else on port 80)* | — (no catch-all router) | Traefik 404 | expected |

## Why /api/v1 uses Docker labels (not a file-provider rule)

The service is defined in `docker-compose.yml`, so keeping its routing
alongside the service definition colocates intent. A container label
also disappears with the container, so if `api-v1` is ever
decommissioned its Traefik route goes with it (no stale file entry to
clean up).

## History

### Pre-Phase-11.6

`config.yml` used to hold a `PathPrefix(/)` catch-all router pointing
at `api-weighted` → `api-blue` (weight 100) + `api-green` (weight 0).
This was the original blue/green rotation pattern. It stopped working
when api-blue and api-green fell into a crash loop on the tiktoken /
Mihomo DNS bug (Phase 11A), and Traefik emitted a continuous
`api-green@file does not exist` error because the services were only
registered via the Docker provider.

### Phase 11.6 — 2026-04-23

The `api` router and `api-weighted` service were removed when
api-blue / api-green were decommissioned
(see [docs/dr/decommission-log.md](../../docs/dr/decommission-log.md)).
`config.yml` is now an empty placeholder — the only live route is the
Docker-label one for api-v1.

## Primary ingress path

External traffic to `https://api.kycai.net/api/v1/*` does NOT traverse
this Traefik. It reaches `api-v1` directly via a Cloudflare Tunnel on
an operator-managed host joined to ZeroTier:

```
Cloudflare edge → CF Tunnel (operator-managed host)
  → ZeroTier VLAN 10.42.53.0/24
  → Alex1 10.42.53.183:8001
  → docker-proxy → kyc-api-v1-1:8000 (FastAPI)
```

The Docker-label route through Traefik is a secondary path, useful for
internal consumers on the `kus-internal` Docker network or clients
reaching Alex1's `:80` directly.
