# Checklist управляемого alpha-релиза

## Перед merge

- [ ] CI зелёный (lint, tests, migration checks, security checks)
- [ ] `ci/validate_requirements_sync.py` — OK
- [ ] `ci/check_traefik_security.py` — OK
- [ ] Проверен scope-доступ к `/internal/startup-report` (`ops:read`)

## Перед rollout

- [ ] Подготовлен rollback plan (кто и как откатывает)
- [ ] Подтверждены алерты и каналы on-call
- [ ] Зафиксированы базовые метрики (latency / error / 429)

## Во время rollout

- [ ] Канареечный шаг 0% -> 5%: наблюдение 15 минут
- [ ] Канареечный шаг 5% -> 25%: наблюдение 30 минут
- [ ] Канареечный шаг 25% -> 100%: наблюдение 60 минут

## Stop / rollback-критерии

- [ ] Резкий рост 5xx выше согласованного baseline
- [ ] Аномальный рост 429 на internal ops endpoint
- [ ] Ошибки auth / scope не соответствуют ожидаемому профилю
- [ ] Потеря доступности критичных health checks

## После rollout

- [ ] 24-часовой post-release review
- [ ] Обновлён changelog / инцидентный журнал
