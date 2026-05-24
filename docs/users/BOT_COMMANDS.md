# KycAI — user commands

Short reference for Telegram users. Phase 5.3 adds web-search
capability; the existing LLM commands now decide on their own whether
to consult the internet.

## Quick reference

| Command | Model | Web search | Use it when |
|---|---|---|---|
| `/ask <text>` | reasoning (Qwen3.6) | **auto-detect** | Any general question. Bot decides whether to search based on the query. |
| `/search <text>` | reasoning | **forced** | `/ask` answered from stale memory and you want fresh data. |
| `/code <text>` | coder (Qwen3-Coder) | rarely | Writing, refactoring, debugging code. |
| `/think <text>` | reasoning | never | You want to see the `<think>` chain-of-thought alongside the answer. |

## Personalization & history (Phases 15–20, 23)

| Command | Tier | What it does |
|---|---|---|
| `/memory [set\|append\|clear] <text>` | all | A 4 000-char preferences blob shown to the bot under a `USER PREFERENCES` header below core rules. `append` runs the Phase 23 smart-compressor when full. |
| `/chats [page]` | all | List your chats in the current scope (root or active project). |
| `/chat new\|<n>\|rename\|delete` | per-tier cap (free 10 / pro 50 / ent 100 / admin ∞) | Switch / manage chats. Auto-named after 4 messages. |
| `/projects [page]` | all | List projects (folders for chats). |
| `/project new\|<n>\|leave\|rename\|delete` | per-tier cap (free 3 / pro 20 / ent 50 / admin ∞) | Switch / manage projects. `delete` is **irreversible** — also removes every chat inside. |
| `/context` | all | Show the per-chat and per-project context prompts. |
| `/context chat\|project set\|clear <text>` | all | Edit the per-chat or per-project context prompt (4 000 chars each). |

Temporary chats (Phase 19, `is_temporary`) and isolated chats (Phase 20,
`is_isolated`) are flags toggled through `/chat`. Temporary chats get
TTL-reaped and are excluded from cross-chat recall. Isolated chats run
without `chat_recall`, project context, or `/memory`.

## Research, cloud, sandbox (Phases 12–14)

| Command | Tier | What it does |
|---|---|---|
| `/research <topic>` | pro+ (10/month for pro, ∞ for ent / admin) | Multi-step workflow: clarify (≤10 turns) → editable plan → live `web_search`+`fetch` execution → format pick (docx/md/txt) → synth report. |
| `/cloud …` | enterprise / admin | Per-user encrypted Nextcloud account (2 GB), server-side encryption with a per-user key. |
| `/micro …` | enterprise / admin | Per-user microsandbox (128 MB RAM, 0.01 CPU, 64 PIDs, no network, 30 s exec, 5 min idle reap, 2 GB persistent `/workspace`). |
| `/manual` | all | Full user manual. |

## Sharing (Phase 25)

| Command | What it does |
|---|---|
| `/chat invite\|join\|members\|kick` | Multi-user chats — invite, accept, list members, kick. |
| `/project invite\|join\|members\|kick` | Multi-user projects (with all their chats). |

## When does `/ask` search?

The bot runs a pre-router heuristic on your query and picks one of four
intensities:

- **strong_yes** — `/ask` will call `web_search` first. Examples:
  *"какая сейчас цена биткоина"*, *"weather in Moscow tomorrow"*,
  *"кто сейчас мэр Москвы"*, any query mentioning a year before
  last year (stale data heuristic).
- **likely_yes** — the bot may search if it's uncertain. Examples:
  *"currently popular JS frameworks"*, *"recently released AI models"*.
- **likely_no** — the bot answers from its own knowledge. Examples:
  *"что такое рекурсия"*, *"напиши функцию сортировки"*,
  *"история развития AI"*.
- **neutral** — defer to the LLM's own judgement.

If you think the bot should have searched but didn't, `/search` forces
it on the first round.

## Citations

When the bot uses `web_search` or `web_fetch`, it appends a Sources
block at the end of the answer listing the URLs it consulted. If the
model forgets, the bot auto-injects the block from the URLs it
actually fetched — there's no way to "fake" a citation.

## Weather queries (Phase 5.5)

Any query matching "погода / weather / temperature / forecast" is
answered via a direct weather API (wttr.in, with Open-Meteo as fallback)
— not via generic `web_search + web_fetch`. Reason: the temperature
numbers on yandex.ru/pogoda and gismeteo.ru are client-side-rendered;
HTML scraping returns empty skeletons. The bot's answer for a weather
query cites `wttr.in/<location>` as the source and the temp matches
Open-Meteo within ~2°C (cross-checked in the Phase 5.5 smoke).

## List queries (Phase 5.5)

Queries asking for a list / examples / top-N ("какие / перечисли /
назови / top / list / examples") activate a strict "LIST-MODE" rule:
the bot enumerates ONLY items it actually fetched from its sources and
refuses to pad the list with plausible-sounding memory content. If
you ask for N items but the source contains fewer, the bot will reply
with what it has and say «Источник содержит N пунктов. Для большего —
уточните запрос.»

## Limits

Each user gets:

- 20 web searches per day
- 30 web-page fetches per day (weather_fetch shares this bucket)
- The daily window rolls at 00:00 UTC.
- Per-minute LLM token/request budgets are enforced separately at the
  LLM-proxy layer; under normal use you won't notice them.

Quota rejections look like *"Превышен дневной лимит search: 20/20…"*
and only count on **successful** or **policy-blocked** calls. If the
backend (SearXNG, Jina, wttr.in, …) is down, you don't lose quota.

## Safety

- Obviously harmful queries (CSAM markers, bomb-making, bioweapon
  synthesis) are blocked before any search. The bot will reply with a
  short policy-block message without telling you which pattern matched.
- Private-network URLs passed to `web_fetch` are refused (SSRF guard).
  Only public http / https endpoints are allowed.
- Phone numbers, card numbers, emails, RU passports etc. inside the
  fetched content are redacted before the bot shows them to you.
