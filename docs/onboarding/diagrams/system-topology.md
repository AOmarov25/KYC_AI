# System Topology

> Mermaid source for the high-level picture in
> [02-architecture.md](../02-architecture.md).

```mermaid
flowchart TB
  subgraph Ext[Internet / external services]
    User((End User))
    TG[Telegram<br/>api.telegram.org]
    CFEdge[Cloudflare edge<br/>anycast 104.21.x, 172.67.x]
    CFAcct[Cloudflare account<br/>kycai.net zone]
    PayProv[Payment provider<br/>USDT webhook]
  end

  subgraph OpHost[Operator-managed host]
    CFD[cloudflared<br/>tunnel efdcead6-…]
  end

  subgraph ZT[ZeroTier VLAN 10.42.53.0/24]
    direction LR
    OpHost -.-> Alex1
  end

  subgraph Alex1[Alex1 — NVIDIA Blackwell, 10.42.53.183]
    subgraph Apps[App / API containers]
      Traf[traefik<br/>:80]
      API[kyc-api-v1-1<br/>FastAPI :8000]
      Bot[kyc-telegram-bot-1<br/>aiogram polling]
      BackupCron[kyc-backup-cron-1]
      EvalCron[kyc-eval-cron]
    end
    subgraph Data[Data stores]
      PG[(postgres<br/>kycai DB)]
      Redis[(redis)]
      Valkey[(valkey)]
      Vault2[(vault<br/>HashiCorp)]
      Kafka[kafka]
    end
    subgraph LLM[LLM stack]
      LiteLLM[litellm-proxy :4000]
      VllmR[vllm-reasoning<br/>Qwen3.6 NVFP4]
      VllmC[vllm-coder<br/>Qwen3-Coder FP8]
      Reader[readerlm]
      Searx[searxng]
    end
    subgraph Obs[Observability]
      Prom[prometheus]
      Graf[grafana]
      AM[alertmanager]
      Cad[cadvisor]
      BB[blackbox-exporter]
      Node[node-exporter]
      PGExp[postgres-exporter]
      MetExp[metrics-exporter]
      Push[pushgateway]
    end

    Alex1CFD[Alex1's own cloudflared<br/>tunnel 4576102d-… vllm-api<br/>UNRELATED: points at dead matrixx.website]
  end

  subgraph Alex2[Alex2 — AMD ROCm, private link only]
    LC[llama.cpp chat<br/>Qwen3.6-Heretic Q4_K_M]
  end

  User -->|HTTPS| CFEdge
  CFEdge --> CFAcct
  CFAcct --> CFD
  CFD -.QUIC.-> Alex1
  User -->|DM| TG
  TG -.long poll.-> Bot
  PayProv -->|HMAC POST| CFEdge

  Traf -.label route /api/v1.-> API
  API --> PG
  API --> Redis
  API --> LiteLLM
  Bot --> PG
  Bot --> Redis
  Bot --> LiteLLM
  LiteLLM --> VllmR
  LiteLLM --> VllmC
  LiteLLM -.REMOTE_CHAT_API_BASE.-> LC

  Obs --> API
  Obs --> Bot
  Obs --> PG
  Obs --> LiteLLM

  classDef unrelated stroke-dasharray:5 5,color:#888
  class Alex1CFD unrelated
```

## Legend

- **Solid arrows** — active data flow during a normal request.
- **Dotted arrows** — tunnel / polling / out-of-band.
- **Dashed box** — unrelated infrastructure (kept in diagram to
  prevent confusion during debugging).

## See also

- [../02-architecture.md](../02-architecture.md) — prose walkthrough
- [request-flow-api.md](request-flow-api.md) — how one HTTP request moves through this
- [request-flow-bot.md](request-flow-bot.md) — how one bot command moves through this
