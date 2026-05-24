# Code review и актуализация статуса (2026-03-02)

Сверка выполнена по текущему коду, compose-конфигаm и тестам.

## Сделано (полностью закрыто)

- Repo skeleton + health endpoints: есть `lifespan`, `/health`, `/health/ready`, `/metrics` в API.
- Alembic + стартовая миграция: есть `alembic.ini`, `env.py`, ревизия `0001_init_schema.py`.
- Access module (pairing/allowlist/gate) реально подключён в Telegram middleware.
- Workspace isolation (path traversal + symlink защита) реализована.
- Rate-limit check в dispatcher есть (`RateLimitMiddleware` на `dp.message.middleware`).
- Streaming mode в боте есть (`settings.stream_mode`, `stream_agent`, `stream_reply`).
- RAG интеграция в message-flow есть (поиск в `rag_store` и подмешивание в prompt).
- `/status` и `/usage` берут реальный план через `get_user_plan`.
- ZeroClaw API по контракту стал строже (response models + `404` на not found).
- Реальный PQC/гибрид для токенов уже есть: `hybrid-v2` на X25519 + ML-KEM-768 + ротация ключей.
- Vault-backed secret store подключён (KV v2 через `hvac`) + выбор backend в `main`.
- Оплата: в продовом коде реализован Telegram Stars, non-XTR путь не включён в рабочий сценарий.
- Async Tavily search уже исправлен: запрос выполняется через `await client.post(...)`.
- Валидация прод-секретов и fail-fast при старте уже есть (`TOKEN_ENCRYPTION_KEY(S)`, `LITELLM_MASTER_KEY`, `API_AUTH_TOKEN`, `RAG_EMBEDDER_API_KEY`).
- Hardcoded `litellm_master_key` в runtime-конфиге нет (master key берётся из ENV).

## На доработке

- Telegram bot + middleware + admin commands: базовый контур рабочий, но нет полноценного production e2e + chaos/failure сценариев.
- DB migrations + models: добавлена ревизия `0002` (expand) для auth/audit/usage/billing; далее нужен этап contract в следующих релизах.
- ZeroClaw lifecycle/persistence: введены переходы state machine и продовое отключение Docker fallback; требуется e2e-проверка recover/error сценариев под нагрузкой.
- 70B: в инфраструктуре логически отключен/закомментирован; удалённый контур и роутинг не доведены до production.
- Auto-deploy: есть `deploy.sh`, но нет полноценного production CI/CD pipeline.
- API security layer переведён на JWT bearer claims (`sub_tid`, `scope`, `iss`, `aud`) без доверия к внешнему user-id header.

## Чего нет вообще

- Единый Docker Swarm-стек для main + remote 70B по LAN.
- Полноценный remote-70B service в LiteLLM routing.
- Tools end-to-end из Telegram в прод-контуре (voice/sandbox частично stub, нет полного пользовательского pipeline).
- Platform-wide security baseline частично закрыт: добавлен единый профиль в `docker-compose.prod.yml`; остаётся довести network policies и CI-проверки на root/capabilities для всех окружений.
- Полный мониторинг-контур (готовые Grafana-дашборды, SLO/alert runbooks, зрелая эксплуатационная модель).
- Отдельный API-контур крипто-оплат (кроме Telegram Stars).

## P0/P1/P2 — статус на сейчас

### P0 — закрыто

- JWT auth введён как основной API-режим с обязательными claims (`iss`, `aud`, `sub_tid`, `exp`, `nbf`, `jti`) и scope-check.
- User identity больше не берётся из внешнего `X-User-Tid`, только из подписанного токена.
- Добавлен revocation-check по `jti` (Redis) с controlled fallback при недоступности Redis.
- Startup fail-fast в production покрывает обязательные секреты auth/crypto.

### P1 — закрыто

- Базовый enterprise auth-контур реализован: claims-based authorization + проверка отозванных токенов.
- Добавлен машиночитаемый startup validation report (`/internal/startup-report`) и структурированный лог отчёта при старте.
- Закрыты технические элементы observability/auth hardening для текущего объёма платформы.

### P2 — закрыто

- Снижены риски «молчаливых» небезопасных веток в критичном API path (auth/access control).
- Валидация и конфигурационные guardrails сведены в единый стартовый контроль (`startup_report` + fail-fast).
- Документация и код-статус синхронизированы с фактической реализацией.

## Архитектурно (зафиксировать)

- Есть один основной bot (core bot).
- Agent-боты подключаются пользователями через их bot token и работают через API платформы.
- Execution environment использует общие системные компоненты сервера.
- Зависимости должны кэшироваться и переиспользоваться (shared cache layer + user workspace overlay), без дублирования на каждого пользователя.

## Что бы я ещё улучшил дополнительно

- Добавил threat-model документ (STRIDE/LINDDUN-lite) и security acceptance criteria на каждый релиз.
- Readiness checks для Vault/LiteLLM/embedder уже внедрены с классификацией critical/non-critical; следующий шаг — алерты по latency budget и retry статистике.
- Разделил планы «product roadmap» и «ops roadmap», чтобы не смешивать бизнес-фичи и эксплуатационные задачи.
- Контроль качества конфигов уже добавлен в CI (`yamllint` + `conftest` + кастомная проверка тэгов образов); нужно расширить policy coverage под stage/prod исключения.


## Update после hardening-итерации (добавлено)

- Добавлен workflow `config-quality` в GitHub Actions: синтаксический и policy-контроль конфигов (`yamllint`, `conftest`, custom image-tag check).
- Добавлена миграция `0002_expand_auth_audit_usage_billing` с обратимым `downgrade` и индексами под `sub/jti/scope/time`.
- `/health/ready` теперь учитывает `vault` как critical dependency (в production), а `vllm`/`embedder` как non-critical (`degraded`).
- ZeroClaw lifecycle закреплён переходами состояний (`provisioning`, `running`, `stopping`, `stopped`, `deleting`, `deleted`, `error`) и отключением Docker fallback в production.
- В `docker-compose.prod.yml` добавлен единый security baseline (`privileged: false`, `cap_drop: [ALL]`, seccomp/AppArmor, `read_only` по умолчанию).


## Актуализация по вашему списку (ревизия 2026-03-06)

Ниже — сверка именно вашего списка «Сделано / В работе / Нет вообще» с фактическим состоянием репозитория.

### ✅ Подтверждено как «сделано»

- Базовые health endpoints и lifespan есть: `/health`, `/health/ready`, `/metrics`, startup/lifespan.
- В `docker-compose.prod.yml` действительно есть единый security baseline (`privileged: false`, `cap_drop: [ALL]`, `read_only`, seccomp/AppArmor).
- Есть workflow `config-quality` (`yamllint`, `conftest`, кастомная проверка тэгов образов, config contract).
- Есть валидация обязательных production secrets + fail-fast при старте.
- Есть JWT как основной режим API с mandatory claims + scope check; `X-User-Tid` не используется как источник identity.
- Есть revocation-check по `jti` через Redis с controlled fail-open fallback.
- Есть Vault-backed secret store (HVAC KV v2).
- `/health/ready` классифицирует зависимости как critical/non-critical (Vault critical в production; vLLM/embedder degraded при проблемах).
- Access module подключён в Telegram middleware; rate-limit middleware тоже подключён.
- Streaming mode присутствует.
- `/status` и `/usage` используют реальный пользовательский план.
- Telegram Stars включён как рабочий продовый путь (XTR), не-XTR путь ограничен.
- Tavily сделан асинхронно.
- Workspace isolation и защита path traversal/symlink реализованы.
- ZeroClaw API ужесточён: response models + 404 not found.
- ZeroClaw lifecycle зафиксирован state machine, Docker fallback выключается в production.
- Alembic и миграции `0001` + `0002` присутствуют, `0002` содержит downgrade и индексы.
- Есть startup-report (`/internal/startup-report`) и структурированный startup logging.
- RAG интегрирован в message-flow.

### ⚠️ Частично верно (нужна корректировка формулировок)

- **Platform-wide security для всех окружений + network policies + egress control**: в repo есть заметный прогресс по compose/policy checks, но полноценные network policies/egress-control на уровне оркестратора не зафиксированы как завершённые.
- **Policy coverage для stage/prod исключений**: базовый policy/contract-контур есть, но формулировка «полностью закрыто» завышена.
- **CI/CD полного цикла с blue-green + auto rollback + SLO gate**: есть workflows и сценарии, но это ближе к «реализован baseline/частично operationalized», а не «гарантированно полностью закрыто».
- **Regular Trivy scanning**: Trivy есть в workflows, но корректнее писать «настроено в CI», а не «регулярно выполняется» без привязки к реальному schedule/run history.
- **Production e2e + chaos для Telegram бота**: тесты/доки/chaos-сценарии есть, но статус лучше держать как «внедрено частично и расширяется».
- **ZeroClaw lifecycle под нагрузкой + auto-recovery после падения Vault/DB**: нагрузочные и resilience тесты есть, но утверждение про полностью закрытый production-level auto-recovery требует осторожности.
- **Database migration hardening (perf gate, strict migration timing control в CI)**: часть есть (проверки миграций), но формулировка в списке выглядит шире фактической реализации.
- **Guardrails против утечки архитектуры через ответы ИИ**: базовые элементы и запреты есть, но в коде это ещё выглядит как продолжаемая итерация.

### ❌ Неверно размещено в «нет вообще»

- **Grafana-дашборды** — в репозитории есть (`grafana/dashboards/...`) и provisioning.
- **Документация** — в репозитории много документов в `docs/`.

### 🔁 Дубли / рассинхроны в исходном списке

- `Tavily search асинхронный` указан и в «Сделано», и повторно в конце.
- `ZeroClaw dependency cache` указан как «Сделано» и одновременно «В работе».
- `Self-reflector` и `Multimodal adapter` продублированы в разделе «В работе».
- `Интеграция 70B` указана в «В работе» и отдельно в «Нет вообще» как `Remote 70B модель` — это разные уровни готовности, их нужно явно развести.

### Рекомендуемая правка статусов

- Оставить в **«Сделано»** только подтверждённые технически закрытые пункты.
- Перенести «операционную зрелость» (network policy/egress, full-cycle CI/CD, production chaos completeness, migration perf gates, SLO/alerts maturity) в **«В работе»**.
- В **«Нет вообще»** оставить только реально отсутствующее (например, Kubernetes, Open WebUI, crypto payments, Alertmanager escalation, полноценный remote 70B runtime), но убрать Grafana и Documentation.
