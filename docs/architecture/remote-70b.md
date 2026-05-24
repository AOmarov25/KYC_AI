# Удалённая 70B-модель — шаблон интеграции

Текущий runtime держит 70B логически отключённым (с fallback в 24B), но этот шаблон готовит безопасное подключение удалённой 70B-модели.

## Placeholder-переменные

- `REMOTE_70B_ENABLED`
- `REMOTE_70B_API_BASE`
- `REMOTE_70B_MODEL`
- `REMOTE_70B_API_KEY`

## Рекомендуемый rollout

1. Включать сначала только в staging.
2. Настроить жёсткие timeout / retry и fallback на 24B.
3. Добавить отдельную dashboard-panel: error rate + p95 latency для 70B route.
4. Продвигать в production только после burn-in window.

---

## Status as of Phase 6A (2026-04-20)

**Archival.** The current 3-model stack is defined in
`docker-compose.models.v2.yml`:

- Alex1 NVFP4: `sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4`
  (served as `kus-reasoning`)
- Alex1 FP8: `Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8` (served as
  `kus-coder`)
- Alex2 GGUF: `Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF` Q4_K_M
  (served as `kus-chat` via llama.cpp ROCm)

No 70B endpoint is wired. The `REMOTE_70B_*` env placeholders remain
in `.env.example` as a template for future Phase 7+ remote-70B
integration but are not active.
