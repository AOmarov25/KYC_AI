# Payments hardening (enterprise-grade)

## 1) Required env vars (placeholders)

```env
# Feature flag
PAYMENTS_USDT_ENABLED=true

# Webhook auth (MUST replace)
PAYMENTS_USDT_WEBHOOK_SECRET=REPLACE_ME_USDT_WEBHOOK_SECRET

# Wallets
PAYMENTS_USDT_TRC20_WALLET=REPLACE_ME_TRC20
PAYMENTS_USDT_ERC20_WALLET=REPLACE_ME_ERC20
PAYMENTS_BTC_WALLET=REPLACE_ME_BTC
PAYMENTS_LTC_WALLET=REPLACE_ME_LTC
PAYMENTS_SOL_WALLET=REPLACE_ME_SOL
PAYMENTS_XRP_WALLET=REPLACE_ME_XRP
PAYMENTS_BNB_WALLET=REPLACE_ME_BNB

# QR style (dark theme)
PAYMENTS_QR_ENABLED=true
PAYMENTS_QR_FILL_COLOR=#49cf48
PAYMENTS_QR_BACK_COLOR=#010101
```

## 2) Secret generation commands

Use high-entropy random secrets (32+ bytes).

```bash
# Option A: OpenSSL (hex)
openssl rand -hex 32

# Option B: Python (URL-safe)
python - <<'PY'
import secrets
print(secrets.token_urlsafe(48))
PY
```

Set the generated value into `PAYMENTS_USDT_WEBHOOK_SECRET`.

## 3) Webhook endpoint

Current API path:

- `POST /api/billing/webhooks/usdt`

Recommended public route:

- `https://pay.kycai.net/api/billing/webhooks/usdt`

### Verifier options

The `/api/billing/webhooks/usdt` endpoint expects `HMAC-SHA256(raw_body, PAYMENTS_USDT_WEBHOOK_SECRET)` in the `X-Signature` header and a unique `X-Tx-ID` per transaction. Pair it with one of:

#### Option A: dv.net Cloud Merchant (recommended)

1. Register at https://dv.net (non-custodial — your private keys stay with you).
2. Add wallets for each network in the dashboard (USDT TRC20/ERC20, BTC, LTC, SOL, XRP, BNB).
3. Open **Webhooks / Callbacks**, add:
   - URL: `https://api.kycai.net/api/billing/webhooks/usdt`
   - Method: `POST`, body: `application/json`
   - Signing: `HMAC-SHA256` over **raw body**, hex
   - Secret: value of `PAYMENTS_USDT_WEBHOOK_SECRET` from `.env`
   - Headers: `X-Signature`, `X-Tx-ID`
   - Retry: enable, ≥3 attempts (we cap at `PAYMENTS_WEBHOOK_RETRY_MAX_ATTEMPTS=3`)

#### Option B: dv-bundle self-host (ACTIVE)

Развёрнут в `/data/dv-bundle/` (отдельный compose-стек, не часть kyc):
- dv-postgres on `127.0.0.1:55432`
- dv-redis on `127.0.0.1:56379` (без auth — dv-merchant клиент строит redis URL без пароля, см. issue в `internal/storage/storage.go`)
- dv-merchant UI on `0.0.0.0:8092` (форма-логин-auth внутри; снаружи закрыть через iptables/Tailscale)
- dv-processing gRPC on `:9095`

**Webhook scheme** dv-merchant'а **несовместим** с нашим `/webhooks/usdt`, поэтому есть отдельный адаптер:

- Endpoint: `POST /api/billing/webhooks/dvnet`
- Signature: `SHA256(raw_body || secret)` hex, header `X-Sign`
- Secret: `PAYMENTS_DVNET_WEBHOOK_SECRET` из нашего `.env` (отличается от `PAYMENTS_USDT_WEBHOOK_SECRET`)
- Correlation: `wallet.store_external_id` в payload должен совпадать с нашим `BillingInvoice.id` (UUID). Это значит при создании инвойса бот должен зарегистрировать его как `external_id` в dv-merchant через их API — TODO.
- Только `type=PaymentReceived` триггерит upgrade; `PaymentNotConfirmed` и пр. — 200 ack без действий.

**Operator setup в dv-merchant UI** (после браузера на http://127.0.0.1:8092):
1. Зарегистрироваться (создать admin user).
2. Импортировать ваши кошельки (USDT TRC20/ERC20 + BTC/LTC/SOL/XRP/BNB).
3. Создать "Store", добавить webhook:
   - URL: `http://10.42.53.183:8001/api/billing/webhooks/dvnet`
   - Secret: значение `PAYMENTS_DVNET_WEBHOOK_SECRET` из `/data/projects/kyc/.env`
   - События: `PaymentReceived` (минимум).
4. Прогнать "Send test webhook" из UI — должно вернуться `{"success":true,"skipped":"PaymentReceived"}` если invoice не найден (мок) или `{"success":true,"invoice_id":"..."}` для реального инвойса.

#### Option C: Custom watcher (TODO)

Свой Python-сервис с поллингом публичных API (Tronscan, blockstream.info, etherscan/bscscan, Solana RPC, rippled subscribe) → POST на наш webhook. Не реализовано.

### Быстрая локальная проверка webhook вручную

```bash
SECRET=$(grep ^PAYMENTS_USDT_WEBHOOK_SECRET= .env | cut -d= -f2)
BODY='{"invoice_id":"00000000-0000-0000-0000-000000000000","provider":"dvnet","network":"trc20","to_address":"TZ5cYLwWkEzSq84xDo39BcyHJ3mPKrdW8d","from_address":"TTESTFROM","amount_minor":3000,"currency":"USD","confirmations":12,"retry_attempt":1,"timestamp":'$(date +%s)'}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$SECRET" -hex | sed 's/^.* //')

curl -X POST 'http://10.42.53.183:8001/api/billing/webhooks/usdt' \
  -H "Content-Type: application/json" \
  -H "X-Signature: $SIG" \
  -H "X-Tx-ID: smoke-test-001" \
  -d "$BODY"
# Expected: 400 "invoice not found" — full HMAC + network + wallet chain passed
```

## 4) Traefik routing

If you create `pay.kycai.net`, route it to the same service as `api-v1`
on port `8000` inside container (`api-v1` listens there), external bind is
already `:8001` in compose.

## 5) Operational checklist

1. Set env values and restart `api-v1`.
2. Configure provider webhook URL + secret.
3. Send test callback with valid signature.
4. Verify invoice goes `pending -> paid` and user plan is upgraded.
5. Confirm user received Telegram success message and `/plan` reflects tier.

## 6) What's deployed today

- ✅ `commerce_commands.py` — 7 payment-method buttons (USDT TRC20/ERC20, BTC, LTC, SOL, XRP, BNB), QR PNG via `qrcode[pil]` with custom fill/back colors from `.env`.
- ✅ `api/billing.py` — `/webhooks/usdt` accepts callbacks for all 7 networks, validates HMAC-SHA256, network→wallet mapping, timestamp window, confirmations.
- ✅ `billing/qr.py` — generator + BIP-21 / EIP-681 / tron / solana / ripple URI builders.
- ⏸️ Verifier (Options A/B/C above) — **operator action required**, see §1 for env, §2 for secret, §3 for wiring.
