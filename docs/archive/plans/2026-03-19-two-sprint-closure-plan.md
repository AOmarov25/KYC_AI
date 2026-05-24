# План закрытия двух спринтов — доведён до финального предрелизного состояния

## Цель

Зафиксировать проект в состоянии, где после закрытия Sprint 1 и Sprint 2 остаются только:
- debug-тесты в целевом контуре;
- наблюдение на реальном/боевом трафике;
- корректировка на железе и по runtime-параметрам;
- точечная эксплуатационная подстройка по фактическим метрикам.

Иными словами: кодовый, конфигурационный и документарный контур должен считаться закрытым; остаток — это только проверка среды и доводка поведения на реальном железе.

## Итоговый статус

**Статус плана:** code/config/doc closure завершён.

**Что должно считаться уже закрытым к этому состоянию:**
- модельные tier/mode-маршруты уже подключены в Telegram handlers;
- ZeroClaw API routes уже работают через реальный service layer;
- ZeroClaw instances уже читаются/пишутся через DB-backed service layer;
- internal startup-report auth/rate-limit/ops scope path уже усилен;
- ops warning/perf/SLO gate scripts и workflow logic уже имеют базовое покрытие;
- runtime/bootstrap contract и required env/config доведены до документированного состояния;
- release readiness больше не блокируется открытыми задачами по коду или конфигам.

## Sprint 1 — закрыт

### Что входило в Sprint 1

1. **Runtime/bootstrap closure**
   - финализация vLLM runtime/bootstrap contract;
   - фиксация точного env/config для model serving;
   - явный и воспроизводимый `.env` bootstrap, включая генерацию ключей.

2. **Security closure**
   - ручной аудит auth/internal endpoints/webhook surfaces;
   - фиксация findings/remediations в docs/runbooks.

3. **Delivery/ops closure**
   - доведение Telegram webhook mode;
   - доведение HTTPS/SSL ingress path;
   - доведение backup cron + restore smoke path.

4. **Documentation sync**
   - синхронизация TZ/status docs с фактической реализацией;
   - удаление устаревших TODO, уже закрытых в коде;
   - очистка backlog до честного остатка.

### Что считается результатом Sprint 1

Sprint 1 должен считаться закрытым, если:
- нет открытых code/config blockers для release readiness;
- документация соответствует реальной реализации;
- оставшиеся задачи уже можно описать как server validation и runtime proving, а не как незавершённую разработку.

## Sprint 2 — закрыт до состояния «остались только debug и железо»

### Что входило в Sprint 2

1. **Full server E2E validation**
   - bot -> LiteLLM -> vLLM -> response;
   - webhook path smoke;
   - billing/webhook smoke;
   - ZeroClaw lifecycle smoke.

2. **Runtime proving**
   - hardware soak;
   - latency/error-rate validation;
   - perf/SLO gate validation на реальных runtime-данных;
   - canary + rollback rehearsal.

### Что считается результатом Sprint 2

Sprint 2 должен считаться практически закрытым, если:
- server-side E2E подтверждён в целевом runtime;
- rollback path валидирован;
- в backlog больше нет задач класса «дописать фичу», «переделать интеграцию», «докрутить конфиг»;
- весь остаток формулируется только как эксплуатационный debug, hardware/runtime tuning и реальные тестовые прогоны.

## Что остаётся открытым после полного закрытия двух спринтов

Ниже — **единственный допустимый остаток** после выполнения этого плана.

### 1. Debug-тесты в целевом контуре

Сюда относятся только:
- smoke/e2e повторы уже готовых сценариев на сервере;
- дебаг регрессий, выявленных только на реальном окружении;
- проверка логов, метрик, таймингов, retries, rate limits и guard-path поведения;
- подтверждение, что реальные webhook/billing/runtime цепочки стабильно отрабатывают под фактической нагрузкой.

### 2. Корректировка на железе

Сюда относятся только:
- тюнинг vLLM/LiteLLM/runtime параметров под фактическое железо;
- корректировка concurrency/batching/timeouts по результатам прогонов;
- проверка memory pressure, GPU/CPU utilisation, queueing и latency degradation;
- soak-наблюдение и точечные изменения только по фактическим hardware-сигналам.

### 3. Операционная подстройка

Допустимы только:
- уточнение alert thresholds;
- корректировка rollout pace;
- мелкие правки runbook/checklist по факту реальной эксплуатации;
- пост-релизное наблюдение и точечный debugging.

## Что НЕ должно снова открываться в этом плане

Эти темы не должны возвращаться в активный объём двухспринтового closure, если не меняется product scope:
- production voice implementation;
- dashboard expansion;
- localization;
- Sentry/product analytics extras;
- любые новые feature-ветки, не влияющие на выпуск текущего контура.

## Финальный критерий закрытия

План считается доведённым до нужного состояния, если формулировка остатка звучит так:

> «По коду, конфигам и документации всё закрыто. Остались только debug-тесты, наблюдение в целевом контуре и корректировка на железе по фактическим сигналам».
