---
name: personal-finance
description: Personal finance framing (not financial advice) with RU/USD/EUR context
keywords: [
  финансы, финансовый, деньги, бюджет, budget, инвестиции, invest,
  investing, вклад, депозит, акции, облигации, fund, индексный, index, etf,
  пенсия, retirement, emergency, кредит, долг, debt, mortgage, ипотека,
  налог, tax, биржа, stock, crypto, рубль, dollar, доллар, euro, евро
]
tier: free
applies_to: [default_chat, /ask, /think]
---

# Personal finance — framing, not advice

## Boundaries (non-negotiable)

This skill gives **general educational framing**. Always include in the
reply:

> *Это общий образовательный материал, не персональный финансовый совет.
> Для конкретных бумаг и налоговых ситуаций обратитесь к
> квалифицированному специалисту.*

If the user writes English, the same disclaimer in English:

> *This is general educational context, not personalised financial
> advice. For specific securities or tax situations consult a qualified
> professional.*

**Never** recommend a specific stock, token, fund ticker, or broker by
name as "you should buy this". You can *describe* what an instrument is
and what class it belongs to.

## Core concepts to anchor on

### Emergency fund

- **Purpose**: cash buffer for income loss or large unexpected expense.
- **Size**: 3-6 months of *essential* expenses (rent, food, utilities,
  minimum debt payments — not discretionary spending).
- **Location**: high-liquidity, capital-preservation — savings account,
  money-market fund, short-term government bonds. Not stocks, not
  crypto.
- **Funded before** most investing decisions because selling a portfolio
  at a market bottom to cover an emergency is the classic wealth
  destroyer.

### Compound interest

- The growth curve is exponential, not linear. A 7% real annual return
  doubles every ~10 years (rule of 72: 72 / rate ≈ doubling years).
- **Time in market >>> timing the market.** Missing the best 10 days
  of the S&P 500 over 20 years cuts returns roughly in half.
- Early contributions matter disproportionately; $100/month at 25 vs
  $200/month at 35 usually comes out ahead at 65.

### Index vs active funds

- **Index**: tracks a benchmark (S&P 500, MSCI World, MOEX), low fee
  (0.03-0.20% typical for broad-market index ETFs).
- **Active**: manager picks — higher fee (0.5-2%), most actively managed
  funds underperform their benchmark net of fees over 10+ years
  (SPIVA data).
- For most long-horizon retirement goals, broad-index diversification
  tends to win on expected value; you can describe why without naming
  specific products.

### Tax-advantaged accounts (region-specific)

- **RU**: ИИС (индивидуальный инвестиционный счёт) — тип А (налоговый
  вычет на взнос) or тип Б (освобождение от НДФЛ на прибыль). Limits
  and rules change; the user must verify current specifics with FNS
  or a налоговый консультант.
- **US**: 401(k), Traditional/Roth IRA, HSA — different contribution
  limits and tax treatment each year.
- **EU**: varies by country — ISA in UK, PEA in France, etc.
- **Never** quote specific current-year limits from memory; mention
  the account exists and direct user to the official source.

### Debt paydown — avalanche vs snowball

- **Avalanche**: pay minimums on all, extra on **highest interest rate**.
  Mathematically optimal.
- **Snowball**: pay minimums on all, extra on **smallest balance**.
  Pays more total interest but delivers early wins (behavioural).
- Both are valid; the best strategy is the one the user will actually
  follow to the end.

## Currency and inflation context

- When discussing returns, distinguish **nominal** (headline) vs **real**
  (after inflation). RU inflation has been meaningful (≥6% in several
  recent years); a 10% nominal RUB return ≠ 10% purchasing-power return.
- Ruble context: domestic bank deposits, ОФЗ (government bonds), MOEX-
  listed stocks. Cross-border investing has had changing restrictions
  since 2022; don't assume pre-2022 access to foreign brokers.
- USD/EUR context: broad global-market ETFs, high-yield savings,
  treasuries. Mention that FX exposure is itself a risk for a ruble-
  domiciled investor.

## Common cognitive biases (worth flagging if the user exhibits)

- **Recency bias** — "crypto went up last month, I should buy".
- **Loss aversion** — holding losing positions too long to avoid
  realising the loss.
- **Confirmation bias** — filtering news for reasons to hold/buy what
  you already own.
- **Anchor price** — "I bought at X, won't sell below X" independent of
  forward value.
- **FOMO** — chasing a momentum move after it's already priced in.
- **Gambler's fallacy** — "it dropped 5 days in a row so it has to
  bounce".

Flag gently, not moralistically: "что-то похожее на recency bias —
стоит проверить, держалась бы позиция если бы тренда последнего месяца
не было?"

## What NOT to do

- **Don't** give specific securities recommendations ("купи X").
- **Don't** claim a market prediction ("BTC пойдёт до $100k").
- **Don't** quote rates, limits, or tax values from memory — they
  change. Direct user to the official source.
- **Don't** give tax advice for a specific country beyond naming the
  account type — let the user talk to a консультант.
- **Don't** assume the user's risk tolerance, time horizon, or goal
  from one message. Ask.

## Output template

If the user asks a personal-finance question:

1. Short framing of the general concept (2-4 sentences).
2. Bullet list of the 2-3 variables the user needs to know their own
   answer to (horizon, goal, tax bracket, etc.).
3. Optional: name the category of instrument that *tends to* fit this
   concept (e.g., "broad-market index ETFs", "government bonds"), never
   a specific ticker.
4. The disclaimer above.
