# Базовый event-driven и agentic-контур платформы

## Решения, применённые сейчас

- Event bus: **Kafka** (совместимый с Redpanda локальный runtime).
- Event contracts: базовый enterprise-набор topic’ов для task lifecycle и fallback/code jobs.
- Temporal: заготовлены workflow-контракты по умолчанию для:
  - `multi_step_llm`
  - `code_verify`
- LiteLLM routing: task-type router с fallback-цепочкой:
  - `simple_qa`
  - `code_analysis`
  - `multimodal_vision`
- Self-reflector: включён для сложных задач (`code_analysis`, `multimodal_vision`).
- Multimodal adapter: нормализация payload для vision/OCR, совместимая с bot + API.
- ZeroClaw cache: SHA-256 pooled cache + symlink index + защита от path traversal + LRU cleanup.
- MCP integration: стандартизованный контракт registry для адаптеров.

## Что отложено по запросу

- Kubernetes autoscaling (HPA / KEDA).
- Нагрузочный / performance gate (k6 / locust) как отдельная фаза.

## Kafka event contracts (по умолчанию)

- `tasks.requested.v1`
- `tasks.started.v1`
- `tasks.completed.v1`
- `tasks.failed.v1`
- `models.fallback.v1`
- `code.jobs.requested.v1`
- `code.jobs.completed.v1`
- `code.jobs.failed.v1`

## Secure-by-default принципы

- Жёсткая нормализация путей и защита от traversal при индексировании кэша.
- Multimodal adapter валидирует, что ссылка указывает на существующий файл, а не на директорию или неверный путь.
- Fallback-first LLM routing сохраняет доступность при отказах отдельных моделей.
- Kafka runtime остаётся опциональным (`kafka_enabled`) для controlled rollout.

---

## Status as of Phase 6A (2026-04-20)

Scaffolding modules (`src/kycai/events/`, `temporal/`, `mcp/`,
`multimodal/`) are committed but have **zero external imports** in
the live runtime. They are retained as Phase 7+ scaffolding —
TODO markers in each `__init__.py` describe current state. Kafka
(`kyc-kafka-1` / Redpanda) is running but not consumed on any bot
code path today. See `docs/ops/dormant-modules-TICKET.md` for the
keep-or-delete decision tracker.
