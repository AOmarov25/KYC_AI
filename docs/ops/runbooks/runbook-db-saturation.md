# Runbook: насыщение БД

1. Проверить slow queries и saturation connection pool.
2. Временно увеличить ресурсы (CPU / RAM / IO) или read-replica.
3. Добавить или проверить индексы для hot-path (`sub`, `jti`, `scope`, timestamps).
4. Ввести throttling на тяжёлые операции.
5. Подтвердить возврат в SLO по p95 / p99.
