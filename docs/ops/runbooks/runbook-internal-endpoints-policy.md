# Runbook: политика внутренних endpoint’ов

## Цель

Зафиксировать единый policy для внутренних endpoint’ов (`/internal/*`, `/metrics`, служебные health/debug ручки), чтобы они не утекали в публичный контур и имели предсказуемую защиту.

## Базовые правила

1. **Запрет по умолчанию**
   - internal endpoint должен быть выключен по умолчанию конфигом.
2. **Обязательная авторизация**
   - доступ только по bearer token + минимально необходимый scope.
3. **Rate limiting**
   - каждый endpoint должен иметь ограничение RPS / RPM.
4. **Audit logging**
   - логируем grant / deny / rate-limit, не раскрывая секреты.
5. **Ingress / network isolation**
   - internal endpoints публикуются только во внутреннем сегменте / VPN.

## Применение к текущему API

- `GET /internal/startup-report`
  - флаг: `INTERNAL_STARTUP_REPORT_ENABLED=false` по умолчанию
  - scope: `ops:read`
  - rate-limit: `INTERNAL_STARTUP_REPORT_RATE_LIMIT_RPM`
  - аудит: события `startup_report_access_granted|denied|rate_limited|disabled`

## Checklist для новых internal endpoint’ов

- [ ] Есть feature flag со значением по умолчанию `false`
- [ ] Есть scope-check в handler
- [ ] Есть rate-limit
- [ ] Есть audit logging
- [ ] Есть тесты на 401/403/429 и success path
- [ ] Endpoint не экспонируется в публичный ingress
