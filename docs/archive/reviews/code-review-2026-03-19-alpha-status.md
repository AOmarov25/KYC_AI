# Alpha readiness status update (2026-03-19)

## Текущее состояние

### Что уже закрыто кодом

1. Traefik dashboard больше не открыт insecure-профилем в базовом compose.
2. `/internal/startup-report` выключен по умолчанию и требует auth + scope `ops:read`.
3. Bootstrap зависимостей синхронизирован через расширенный `requirements.txt`.
4. Добавлены и проходят тесты на startup-report auth/path и static `ops:read` scope.

### Проверка качества

- Полный набор тестов проходит: `284 passed, 4 skipped`.

---

## Что ещё можно допилить (приоритет)

### P0 (полировка до публичной альфы) — закрыто

Закрыто в текущем спринте:

1. Разделены runtime/dev зависимости (`requirements.txt` + `requirements-dev.txt`).
2. Startup-report защищен auth + scope + rate-limit + audit logs.
3. Дублирование тестовых моков снято через общую fixture.
4. Добавлены release checklist и rollout run-card.

### P1 (операционная зрелость) — закрыто

Закрыто в текущем спринте:

1. Добавлены CI-check'и рассинхронизации `pyproject.toml` и `requirements*.txt`.
2. Добавлен security regression test для Traefik/compose-профилей.
3. Добавлен runbook «internal endpoints policy».

### P2 (не блокер, но даст устойчивость) — закрыто

Закрыто в текущем спринте:

1. Добавлен отдельный scope policy doc (`docs/security/scope-policy.md`) с endpoint mapping.
2. Добавлен pre-commit hook для быстрой локальной валидации критичных auth/health тестов.

---

## Go/No-Go

- **Для controlled alpha:** Go.
- **Для публичной alpha-prod:** Go (по code-only готовности).

---

## Что осталось вне code-only контура

Это уже не «допил кода», а эксплуатационная проверка:

1. Канареечный rollout на ограниченный сегмент трафика.
2. Наблюдение за фактическими 4xx/5xx и latency по `/internal/startup-report`.
3. Проверка on-call процедуры по алертам Traefik/security/ops endpoint.
4. Пост-релизный review через 24–72 часа (ошибки, ложные 429, шум логов).
