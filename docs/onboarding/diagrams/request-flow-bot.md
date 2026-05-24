# Request Flow — Telegram bot command

> Mermaid source for the sequence diagram in
> [06-request-flow.md](../06-request-flow.md).

## Typical command dispatch (/plan)

```mermaid
sequenceDiagram
  autonumber
  participant U as User
  participant TG as Telegram<br/>api.telegram.org
  participant B as kyc-telegram-bot-1<br/>aiogram polling
  participant Acc as AccessMiddleware
  participant RLM as RateLimitMiddleware
  participant Obs as ObservabilityMiddleware
  participant R as commerce Router
  participant H as cmd_plan handler
  participant S as profile.service
  participant PG as postgres
  participant RD as redis

  loop long-poll cycle
    B->>TG: getUpdates(timeout=long)
    TG-->>B: Update{message:"/plan"}
  end
  B->>Acc: middleware.enter()
  Acc->>PG: user_access check (admin gates)
  Acc-->>RLM: pass
  RLM->>RD: INCR rate:rpm:tid, check RPD, TPD
  RD-->>RLM: counters
  RLM-->>Obs: pass
  Obs->>Obs: start latency timer + counter inc
  Obs-->>R: pass
  R->>H: invoke by Command("plan") filter
  H->>S: get_user_plan(session, redis, tid)
  S->>RD: GET plan:tid (cache)
  RD-->>S: "pro"
  S-->>H: "pro"
  H->>RD: get_usage(tid) → RPM/RPD/TPD counters + TTLs
  RD-->>H: {rpm: 7, rpd: 23, tpd: 45000, ...}
  H->>TG: bot.send_message(tid, formatted_text, parse_mode=HTML)
  TG-->>U: message
  H-->>Obs: success
  Obs->>Obs: observe_telegram_handler(status="ok", latency_ms)
```

## Commands that create state

- `/subscribe` → picks tier → picks method → opens `session_factory()`,
  calls `BillingService.create_invoice` (inserts
  `billing_invoices`), commits, returns wallet address.
- `/note new` → rate-limits per-user ops/day, calls
  `VaultRepository.create_note`, bumps Redis counter.
- `/api_key new` → calls `_create_user_api_key` → SHA-256 hashes +
  stores digest + prefix; full key in response only.

## Commands that mutate bot-external state

- `/ask`, `/code`, `/think` → LLM calls via `LiteLLMClient`.
- Commerce webhook receives on the api-v1 side, calls
  `notify_plan_upgraded` which DMs via `bot.send_message` — crossing
  from HTTP flow back to bot flow.

## See also

- [../06-request-flow.md](../06-request-flow.md) — prose walkthrough
- [request-flow-api.md](request-flow-api.md) — the companion HTTP path
- [system-topology.md](system-topology.md) — full infrastructure
