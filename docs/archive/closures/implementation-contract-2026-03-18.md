# Implementation contract (2026-03-18)

Документ фиксирует входные решения от заказчика и рабочие допущения для выполнения P0-P2 только кодом.

## Подтверждённые решения

- Приоритеты P0/P1/P2: **подтверждены**.
- Закрытие SLO/SLI + perf-gate: **подтверждено**.
- Крипто-платежи: **базовый уровень** (MVP).
- Open WebUI: **базовый уровень hardening**.
- Работаем **только с кодом**.
- Можно использовать **плейсхолдеры** там, где секреты/интеграции не должны попадать в репозиторий.
- По merge/deploy gate выбран режим **warning** (не блокирующий fail).

## Неопределённые ответы ("хз") и применённые дефолты

1. Временное окно под нагрузочные тесты в staging
   - Дефолт: запускать только короткий smoke в PR и переносить soak в nightly.
2. Жёсткий бюджет времени CI
   - Дефолт: PR-пайплайн не более 15 минут на perf/slo шаги; длинные проверки — по расписанию.

## Границы реализации

### Включаем в работу

- P0: RED-метрики доменного уровня, SLO burn-rate script, perf-gate baseline, remote 70B feature-flag runtime (с placeholder secret wiring).
- P1: Open WebUI базовый hardening в Helm, billing/crypto skeleton с idempotency контуром и webhook verification contract.
- P2: capacity planning automation baseline + weekly SLI/SLO reporting scaffolding.

### Не включаем без отдельного подтверждения

- Production secrets в открытом виде.
- Небазовые enterprise-фичи Open WebUI (полный OIDC/RBAC rollout).
- Жёсткий блокирующий merge gate (оставляем warning mode).

## Критерии приёмки (кодовые)

1. Все новые проверки и скрипты должны запускаться без секретов (через placeholders/fake env).
2. Все новые правила и пайплайны должны иметь мягкий режим warning по согласованию.
3. Для каждого крупного блока добавляются как минимум:
   - unit tests,
   - contract tests,
   - интеграционный smoke (где применимо).

## План поставки (батчами)

1. Batch A (P0 observability/slo/perf): метрики + скрипты + тесты + CI warning gates.
2. Batch B (P0 remote 70B): runtime flagging/fallback/health + tests.
3. Batch C (P1 Open WebUI + billing skeleton): hardening templates + webhook/idempotency каркас + tests.
4. Batch D (P2 capacity/reporting): capacity script + reporting scaffold + tests.

## Риск-ограничения

- Пока нет финальных prod credential values, все интеграции остаются в placeholder mode.
- Warning gates не блокируют релиз автоматически, поэтому контроль остаётся операционным.

