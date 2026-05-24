# Request Flow — Public HTTP API

> Mermaid source for the sequence diagram in
> [06-request-flow.md](../06-request-flow.md).

## Typical authenticated GET

```mermaid
sequenceDiagram
  autonumber
  participant C as Client<br/>(curl / SDK)
  participant CFE as Cloudflare edge
  participant CFT as CF Tunnel<br/>efdcead6-…
  participant OP as Operator host<br/>cloudflared
  participant ZT as ZeroTier peer
  participant DP as docker-proxy<br/>10.42.53.183:8001
  participant API as kyc-api-v1-1<br/>uvicorn
  participant Auth as authorize()
  participant RL as rate_limit.limiter
  participant H as handler
  participant S as service layer
  participant PG as postgres
  participant RD as redis

  C->>CFE: GET /api/v1/notes<br/>Authorization: Bearer ck_live_…
  CFE->>CFT: QUIC
  CFT->>OP: tunnel proto
  OP->>ZT: HTTP over ZT
  ZT->>DP: TCP
  DP->>API: TCP :8000
  API->>Auth: require_api_auth(authorization)
  Auth->>PG: SELECT UserApiKey WHERE key_hash=sha256(token)
  PG-->>Auth: row (user_id, scopes, revoked_at NULL)
  Auth-->>API: AuthContext{user, scopes}
  API->>RL: check rpm/rpd/tpd/burst for subject
  RL->>RD: INCR rate:vault_api:rpm:key:uid, TTL 60s
  RD-->>RL: counter value
  RL-->>API: pass
  API->>H: route handler
  H->>S: NotesService.list(user.id, ...)
  S->>PG: SELECT user_notes WHERE user_id=? AND deleted_at IS NULL
  PG-->>S: rows
  S-->>H: DTOs
  H-->>API: Pydantic response
  API-->>C: 200 JSON
```

## Auth fallback paths

- **Missing / malformed Authorization** → 401 from `authorize()`.
- **Valid token but revoked** → 401 (active-only lookup).
- **Valid active key but insufficient scope** → 403.
- **Rate limit exceeded** → 429 with `Retry-After`.

## Common edge cases

- **First-time user** — API keys are minted via bot or via
  `/api/v1/api-keys` (JWT-authed); there's no "just send a Telegram
  ID" flow.
- **Clock skew on JWT path** — JWTs verify `exp` and `iat` with a
  few-second tolerance.
- **Database pool exhaustion** — handler waits; alertmanager fires
  on sustained p99 latency.

## See also

- [../06-request-flow.md](../06-request-flow.md) — prose version
- [../11-security-model.md](../11-security-model.md) — auth detail
- [system-topology.md](system-topology.md) — full infrastructure picture
