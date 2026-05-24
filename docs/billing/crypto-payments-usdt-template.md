# Шаблон USDT-оплаты (TRC20 + ERC20)

Шаблон для будущей интеграции крипто-оплат без подключения реального провайдера.

## Placeholder-переменные

- `PAYMENTS_USDT_ENABLED`
- `PAYMENTS_USDT_TRC20_WALLET`
- `PAYMENTS_USDT_ERC20_WALLET`
- `PAYMENTS_USDT_WEBHOOK_SECRET`

## Предлагаемый workflow

1. Создать invoice в `billing_invoices` (`status=pending`).
2. Сохранить ожидаемую сеть, сумму и маршрут кошелька.
3. Принять webhook callback и провалидировать подпись / secret.
4. Создать идемпотентную запись в `billing_transactions`.
5. Перевести invoice в `paid` и активировать план.

## Security checklist

- валидация webhook signature
- idempotency key по `(provider, provider_tx_id)`
- строгая проверка `amount/currency`
- окно replay protection
