# Пошаговый план: закрыть всё, кроме тестовых прогонов и дебага

## Цель

За один проход довести систему до состояния, где остаются только:
1) тестовые прогоны,
2) дебаг/наблюдение на реальном трафике.

---

## Шаг 1 — Freeze требований и конфигурации

**Что делаем:**
- Зафиксировать, что runtime/deps policy уже разделены (`requirements.txt` + `requirements-dev.txt`).
- Зафиксировать auth policy для internal endpoint’ов (`ops:read`, default-off, rate-limit).
- Зафиксировать compose security policy (запрет insecure Traefik dashboard).

**Definition of done:**
- Политики отражены в документации и соответствуют коду/CI.

---

## Шаг 2 — Закрыть CI-гейты как обязательные

**Что делаем:**
- Убедиться, что в CI обязательны:
  - `ci/validate_requirements_sync.py`
  - `ci/check_traefik_security.py`
  - unit/integration тесты API/ops guard-path
- Добавить статус-гейт в PR template/checklist: merge только при green по этим пунктам.

**Definition of done:**
- Нельзя смерджить PR при регрессии зависимостей/Traefik security/ops auth-path.

---

## Шаг 3 — Закрыть эксплуатационную документацию до уровня handoff

**Что делаем:**
- Актуализировать runbook internal endpoint policy.
- Добавить короткий release checklist для controlled alpha (кто/что/когда).
- Актуализировать RBAC matrix по scope `ops:read` и internal маршрутам.

**Definition of done:**
- On-call/ops может действовать только по документации без устных пояснений.

---

## Шаг 4 — Подготовить rollout-процедуру (без реального прогона)

**Что делаем:**
- Описать канареечный сценарий 0% -> 5% -> 25% -> 100%.
- Зафиксировать rollback-триггеры (ошибки, latency, всплеск 429, auth-deny anomalies).
- Зафиксировать список дашбордов и лог-сигнатур для контроля.

**Definition of done:**
- Есть готовый «run card» rollout/rollback, который запускается кнопочно.

---

## Шаг 5 — Формально закрыть code-only этап

**Что делаем:**
- Провести final config review (security + ops + deps).
- Подтвердить, что открытых задач по коду/конфигам нет.
- Перевести оставшиеся задачи в категорию:
  - «Test runs»
  - «Debug/observability tuning»

**Definition of done:**
- Backlog по коду пуст; остались только прогоны и дебаг.

---

## Что останется после выполнения плана

1. Реальные прогоны в целевом контуре.
2. Наблюдение, сбор сигналов и точечный дебаг по факту.
