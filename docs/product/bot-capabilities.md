# KycAI — Каталог возможностей Telegram-бота

Инвентаризация всех команд, flow, инструментов и ограничений live-бота
(контейнер `kyc-telegram-bot-1`, entrypoint `kycai-telegram`).
Источник истины — модули `src/kycai/telegram/*.py`, `src/kycai/agents/`,
`src/kycai/config/plans.py`, `src/kycai/rate_limit/limiter.py`,
`src/kycai/security/guardrails.py`.

Документ описывает поведение кода, а не UI. Он рассчитан на автора
пользовательского мануала — все факты сопровождаются ссылками
`file_path:line`.

Порядок включения роутеров (определяется в
`src/kycai/telegram/bot.py:102-121`): admin → ai → session → onboarding →
zeroclaw → feedback → referral → subscription → commerce → info → note →
conflict → media → main-text-fallback. Более ранние роутеры перехватывают
`Command`/`F.*` фильтры раньше, чем срабатывает безфильтровый text-handler.

---

## 1. Slash-команды

Все команды, фактически зарегистрированные в роутерах и, как следствие,
доступные пользователю.

### 1.1. Онбординг и профиль

| Команда | Параметры | Кто может вызвать | Что делает | Источник |
|---|---|---|---|---|
| `/start` | — (payload `ref_<code>` опционально) | любой (после прохождения `AccessGate`) | Короткое приветствие, авто-ставит `onboarding_complete=True`, сбрасывает FSM/wizard. Wizard **не** запускается автоматически. | `telegram/onboarding.py:225-265` |
| `/cancel` | — | любой | Сброс FSM wizard, без сохранения профиля. | `telegram/onboarding.py:272-283` |
| `/skip` | — | любой (только внутри wizard) | Пропустить опциональный шаг; на обязательный шаг возвращает ошибку. | `telegram/onboarding.py:288-308` |
| `/profile` | `edit` (опц.) | любой | Без аргументов — показ сохранённого профиля. С `edit` — запустить wizard заново с шага `display_name`. | `telegram/onboarding.py:313-340` |
| `/help` | — | любой | Статическая справка по командам (HTML). | `telegram/info_commands.py:48-50` |
| `/privacy` | — | любой | Статический текст privacy (152-ФЗ, данные в РФ). | `telegram/info_commands.py:52-54` |

Wizard профиля — см. раздел 2.1.

### 1.2. LLM-команды (AI)

Все AI-команды: перед вызовом `handle_tooled_conversation` ставят реакцию
`👀` на исходное сообщение (требует Bot API 7.0+, при ошибке свалится
молча — см. `telegram/ai_commands.py:108-121`), стартуют `StreamingEditor`
и цикл `typing...`.

| Команда | Параметры | Кто может вызвать | Что делает | Источник |
|---|---|---|---|---|
| `/ask` | `<prompt>` | все планы | Авто-режим через agent_loop на `role=reasoning`; heuristic `assess_search_need` при сигнале `strong_yes` принудительно включает tool_use на итерации 1. Hydrate skills (см. §7). | `telegram/ai_commands.py:237-297` |
| `/search` | `<query>` | все планы | Принудительный web-search — `force_tool_use=True` на итерации 1 (tool_choice="required"). Используется, когда `/ask` упорно отвечает без поиска. | `telegram/ai_commands.py:299-340` |
| `/code` | `<task>` | все планы (тариф-gate проверяется только через RPM/TPD) | Прямой `handle_streaming` через `role=coder`; OpenClaw-style partial stream в одно сообщение, без web-tools. | `telegram/ai_commands.py:342-375` |
| `/think` | `<prompt>` | все планы | `handle_reasoning_streaming` — thinking-дельты едут в expandable blockquote preview (до 3500 симв. хвоста), ответ — отдельным сообщением после `</think>`. | `telegram/ai_commands.py:377-425` |

**Plain-text сообщение** (без слеша) — попадает в `create_main_router`
(`telegram/handlers.py:57-212`): профиль + RAG (только Pro+, тариф-гейт
`get_plan(plan)['rag']`) + Phase 8B vault RAG (тариф-гейт
`vault.rag`) + skills → agent_loop `reasoning` со streaming.

### 1.3. Сессия и биллинг (статус)

| Команда | Параметры | Кто | Что делает | Источник |
|---|---|---|---|---|
| `/new` / `/reset` | — | все | `SCAN session:{tid}:*` + `DEL` — очистить историю чата в Redis. | `session_commands.py:68-75, 98-105` |
| `/status` | — | все | Плитка: план, авто-роут tier, RPM/TPD счётчики, допустимые категории. | `session_commands.py:78-83` |
| `/usage` | — | все | ASCII-прогрессбары RPM/TPD, TTL до сброса. | `session_commands.py:86-91` |
| `/plan` | — | все | Детализированная плитка: чат-лимиты, vault_api-лимиты, vault-квоты. | `commerce_commands.py:265-295` |
| `/usage` (commerce) | — | все | *Дубликат* `/usage` определён в `commerce_commands.py:376-403` — регистрируется позже и перекрывается аиогрэмом тем, что раньше зарегистрирован (session_commands). *dead code* — см. §12.1. |  |

### 1.4. Платежи и подписка

| Команда | Параметры | Кто | Что делает | Источник |
|---|---|---|---|---|
| `/subscribe` / `/buy` | — | все | Inline-клавиатура выбора тарифа (Pro / ZeroClaw / Enterprise). См. §2.3. | `commerce_commands.py:220-224` |
| `/api_key` | `list` / `new <name>` / `revoke <prefix>` | все | Управление ключами публичного API (`ck_live_…`). Новый ключ показывается один раз (`commerce_commands.py:336-367`). | `commerce_commands.py:297-374` |
| `/billing_history` | — | все | Последние 10 счётов (`pending/paid/expired/cancelled/refunded`). | `commerce_commands.py:405-435` |
| `/upgrade` | — | все | Текст UPGRADE_TEXT с тарифами в ₽ и ссылками на Stars-оплату. Для планов `pro/zeroclaw/enterprise` отвечает «вы уже на тарифе». | `subscription.py:55-61` |
| `/pay_pro` | — | все | `answer_invoice` — Telegram Stars 250 XTR за 30 дней Pro. | `subscription.py:63-71` |
| `/pay_zeroclaw` | — | все | Stars 999 XTR за 30 дней ZeroClaw. | `subscription.py:73-81` |

**Два параллельных пэймент-flow** (см. docstring `commerce_commands.py:1-13`):
* `/upgrade`+`/pay_*` — legacy Telegram Stars (`XTR`), provider_token пустой,
  на `successful_payment` план кладётся в Redis `plan:{tid}` на 30 дней
  (`subscription.py:90-100`).
* `/subscribe` / `/buy` — USDT-TRC20/ERC20 через `BillingService`, кошелёк из
  `settings.payments_usdt_trc20_wallet` / `payments_usdt_erc20_wallet`.
  Отключён по умолчанию флагом `payments_usdt_enabled=False`
  (`settings.py:90`).

### 1.5. Заметки (Obsidian vault) — `/note <sub>`

Все подкоманды одной команды `/note`, диспетчер —
`note_commands.py:1146-1178` (`handle_note`). Подкоманды:

| `/note <sub>` | Аргументы | Тариф | Что делает | Источник |
|---|---|---|---|---|
| `new` | `<title>\n<body>` | все (vault.crud) | Создать заметку; тело — со второй строки. Квота `note_ops_per_day`. | `note_commands.py:144-204` |
| `list` | `[folder] [page]` | все (crud) | Листинг заметок, группировка по папкам, страницы по 20. `inbox` = NULL-папка. | `note_commands.py:209-319` |
| `open` | `<slug|id>` | все | Показать заметку (preview обрезается до 3500 симв.). | `note_commands.py:780-813` |
| `edit` | `<slug|id>\n<body>` | все (crud) | Полная замена тела (Phase 8A). | `note_commands.py:400-487` |
| `delete` | `<slug|id>` | все (crud) | Soft-delete с inline подтверждением (callback `note:del_confirm:<id>`). | `note_commands.py:489-568` |
| `rename` | `<slug|id> <new title>` | все (crud) | Переименовать. | `note_commands.py:570-624` |
| `tags` | `<slug|id> add|remove|set <tag…>` | все (crud) | Управление тегами. | `note_commands.py:626-700` |
| `search` | `<query>` | crud + (rag?) | Pro/ZeroClaw/Enterprise (tier.vault.rag=true) — hybrid search (embed+BM25+RRF); Free — keyword over title. | `note_commands.py:703-778` |
| `folder` | `<slug|id> [folder|inbox]` | все (crud) | Переложить в папку; без 2-го аргумента — показать текущую. | `note_commands.py:321-398` |
| `backlinks` | `<slug|id>` | все (crud) | Кто ссылается на заметку через `[[wikilinks]]`. | `note_commands.py:815-866` |
| `broken` | `[page]` | все (crud) | Сломанные исходящие wikilinks, страницы по 20. | `note_commands.py:868-952` |
| `history` | `<slug|id> [rev]` | все (crud) | Без `rev` — список ревизий (20 новейших); с `rev` — отрисовка тела в `<pre>` до 1500 симв. | `note_commands.py:954-1048` |
| `rollback` | `<slug|id> <rev>` | crud, квота ops_per_day | Откат к ревизии (сам rollback создаёт новую ревизию, т.е. undoable). | `note_commands.py:1050-1144` |

Справка по всем подкомандам — `_HELP` в `note_commands.py:1181-1202`.

### 1.6. Admin

Admin-роутер защищён `AdminFilter` (проверка по
`settings.admin_ids_set`, `telegram/admin_commands.py:26-33`); вдобавок
`AccessMiddleware` в диспетчере отдельно блокирует любой `text.startswith("/admin")`
от не-админов (`middleware.py:76-77`).

| Команда | Подкоманда | Что делает | Источник |
|---|---|---|---|
| `/admin` | `pairing list` | Список ожидающих pairing-запросов. | `admin_commands.py:91-98` |
| `/admin` | `pairing approve <CODE>` | Одобрить pairing; нотификация пользователю. | `admin_commands.py:100-118` |
| `/admin` | `pairing deny <CODE>` | Отклонить pairing. | `admin_commands.py:100-118` |
| `/admin` | `allowlist list` | Список одобренных TID. | `admin_commands.py:135-144` |
| `/admin` | `allowlist add <TID>` | Добавить TID в allowlist + пуш approved-уведомления. | `admin_commands.py:146-162` |
| `/admin` | `allowlist remove <TID>` | Удалить TID (deny) + пуш revoked. | `admin_commands.py:146-162` |

Broadcast / stats / feature-flag toggle **в коде отсутствуют** — см. §7.

### 1.7. Прочее

| Команда | Параметры | Кто | Что делает | Источник |
|---|---|---|---|---|
| `/feedback` | `<text>` | все | LPUSH `feedback:list` → `"<tid>:<text>"` в Redis. Без текста — usage-подсказка. | `feedback.py:19-29` |
| `/referral` | — | все (если `referral_enabled=True`) | Показ кода, pending/qualified, бонус-дни. При `referral_enabled=False` — «программа отключена». | `referral_commands.py:31-46` |
| `/invite` | — | все (если включено) | Ссылка `/start ref_<code>`, создаёт код при отсутствии. | `referral_commands.py:49-58` |
| `/zeroclaw` | — | все | Запуск FSM для выдачи персонального бота (собирает BotFather token). См. §2.2. | `zeroclaw_commands.py:32-48` |
| `/manual` | — | все | Полный текст пользовательского мануала (HTML). | `info_commands.py:90` |

### 1.9. Исследования (Phase 14) — `/research`

| Команда | Параметры | Тариф | Что делает | Источник |
|---|---|---|---|---|
| `/research` | `<topic>` | pro+ (10/мес pro, ∞ ent/admin) | Стартует FSM `clarify` (≤10 уточняющих вопросов) → редактируемый план через inline-кнопки → `web_search`+`fetch` пошагово с live progress → выбор формата (docx/md/txt) → синтез отчёта. Audit в `research_sessions` (миграция `0019`). | `research_commands.py:446` |

### 1.10. Память пользователя (Phase 15) — `/memory`

`user_profiles.user_memory` — свободно-форматный текст до 4000 симв.,
вшивается в системный промпт под заголовком `USER PREFERENCES` ниже
жёстких правил бота (миграция `0020`).

| `/memory <sub>` | Аргументы | Тариф | Что делает | Источник |
|---|---|---|---|---|
| `/memory` (без аргументов) | — | все | Показать текущую память. | `memory_commands.py:132` |
| `set` | `<text>` | все | Перезаписать. |  |
| `append` | `<text>` | все | Дописать через smart-compressor (Phase 23 — сжимает старые записи при overflow). |  |
| `clear` | — | все | Стереть. |  |

### 1.11. Чаты (Phase 16) и проекты (Phase 17) — `/chat`, `/chats`, `/project`, `/projects`

Несколько чатов на пользователя; чаты группируются в проекты-«папки».
`active_chat_id` и `active_project_id` живут в `user_profiles`.
`chat_recall` LLM-tool ищет по активному чату + 20 соседним.

| Команда | Аргументы | Тариф | Что делает | Источник |
|---|---|---|---|---|
| `/chats` | `[page]` | все | Список чатов в текущей области (root или активный проект). | `chat_commands.py:131` |
| `/chat` | `new`/`<n>`/`rename`/`delete` | per-tier cap (free=10, pro=50, ent=100, admin=∞) | Управление и переключение текущего чата; auto-name после 4 сообщений. Phase 19 — поддержка `is_temporary`-флага; Phase 20 — `is_isolated`. | `chat_commands.py:187` |
| `/projects` | `[page]` | все | Список проектов. | `project_commands.py:110` |
| `/project` | `new`/`<n>`/`leave`/`rename`/`delete` | per-tier cap (free=3, pro=20, ent=50, admin=∞) | Управление проектами. Phase 21 — `delete` необратим (удаляет все чаты). Phase 22 — поддержка merge / move-chat / runtime-flip типа чата. | `project_commands.py:156` |

### 1.12. Контекстный промпт (Phase 18) — `/context`

`user_chats.context_prompt` и `projects.context_prompt` — две колонки
по 4000 симв. (миграция `0023`); инжектируются в agent loop **выше**
`/memory` и **ниже** `extra_system`. Project-блок применяется ко
всем чатам внутри.

| Команда | Аргументы | Кто | Что делает | Источник |
|---|---|---|---|---|
| `/context` | — | все | Показать оба контекста. | `context_commands.py:97` |
| `/context chat set` | `<text>` | все | Установить контекст чата. |  |
| `/context chat clear` | — | все | Очистить контекст чата. |  |
| `/context project set` | `<text>` | все | Установить контекст проекта. |  |
| `/context project clear` | — | все | Очистить контекст проекта. |  |

### 1.13. Временные / изолированные чаты (Phase 19, 20)

Флаги на чате (`is_temporary`, `is_isolated`); создаются через
подкоманды `/chat`.

- **Phase 19 — `is_temporary`** (миграция `0024_temp_chats`): чат
  ведёт себя как обычный, но исключён из `chat_recall` и реапается
  по TTL.
- **Phase 20 — `is_isolated`** (миграция `0025_isolated_chats`): в
  агент-цикле выключаются cross-chat recall, project context и
  `/memory`. Истинный single-chat режим.

### 1.14. Cloud-хранилище (feature Phase 12) — `/cloud`

Per-user Nextcloud-аккаунт (миграция `0018_nextcloud_storage`),
2 GB, server-side encryption с ключом на пользователя. Тариф —
`enterprise`/`admin`. Provisioning — `kycai.cloud.provisioning`,
клиент — `kycai.cloud.nextcloud`.

| Команда | Аргументы | Кто | Что делает | Источник |
|---|---|---|---|---|
| `/cloud` | подкоманды для list/upload/download/share | enterprise/admin | Управление личным Nextcloud. См. также 5 LLM-tools `cloud_*`. | `cloud_commands.py:288` |

### 1.15. Microsandbox (feature Phase 13) — `/micro`

Per-user изолированный Docker-контейнер: 128 MB RAM, 0.01 CPU,
64 PIDs, persistent `/workspace` 2 GB, `network=none`, 30 s exec,
5 min idle reap. Тариф — `enterprise`/`admin`. Reaper-job — 60 s
интервал в `jobs/scheduler.py`. Образ + seccomp — в
`deployment/sandbox/`.

| Команда | Аргументы | Кто | Что делает | Источник |
|---|---|---|---|---|
| `/micro` | подкоманды для exec/files/reset | enterprise/admin | Управление личной мини-VPS. См. также 5 LLM-tools `micro_*`. | `micro_commands.py:269` |

### 1.16. Sharing (Phase 25) — `/chat invite`, `/project invite`

Миграция `0026_sharing` (`chat_invites`, `chat_members`,
`project_members`). Многопользовательский broadcast в обработчиках
(`chats/sharing.py`).

- `/chat invite|join|members|kick` — приглашение в один чат.
- `/project invite|join|members|kick` — приглашение в проект (со
  всеми его чатами).

13/13 unit-тестов; e2e зелёный на live-БД.

### 1.8. Упомянутые в текстах, но не зарегистрированные (dead code / roadmap)

| Команда | Где упомянута | Статус |
|---|---|---|
| `/delete_my_data` | `info_commands.py:42` (PRIVACY_TEXT) | В тексте privacy-политики, но **нет handler** — dead reference. |
| `/usage` (из commerce_commands.py) | `commerce_commands.py:376` | Второй роут `Command("usage")` регистрируется позже session_commands. В aiogram 3.x первый выигрывает → commerce-вариант — dead code. |

---

## 2. Интерактивные flow (FSM + callback)

### 2.1. Wizard профиля (`onboarding.py`)

FSM-группа `WizardStates` (`onboarding.py:58-65`), 7 шагов:

| Шаг | Поле | Обязат. | Валидатор | Источник |
|---|---|---|---|---|
| 1 | `display_name` | ✅ | `validate_display_name` (1-40 симв.) | `_STEPS[0]` |
| 2 | `birth_date` | ✅ | `validate_birth_date` (ГГГГ-ММ-ДД) | `_STEPS[1]` |
| 3 | `timezone` | ❌ (`/skip`) | `validate_timezone` (IANA) | `_STEPS[2]` |
| 4 | `language` | ❌ | `validate_language` (ru/en) | `_STEPS[3]` |
| 5 | `goals` | ❌ | `validate_goals` (до 2000 симв.) | `_STEPS[4]` |
| 6 | `preferences` | ❌ | `validate_preferences` (k=v,…) | `_STEPS[5]` |
| 7 | `notes` | ❌ | `validate_notes` | `_STEPS[6]` |

Особенность: `/start` **сам wizard не запускает** (`onboarding.py:232-241`
проставляет `onboarding_complete=True`). Вход — только через `/profile edit`.
Снапшот FSM дополнительно дублируется в Redis
`profile_wizard:{tid}` с TTL 86400 с (`onboarding.py:128-139`).

### 2.2. ZeroClaw provisioning (`zeroclaw_commands.py`)

FSM-группа `ZeroClawSetup` (`zeroclaw_commands.py:24-29`), 2 состояния:

1. `/zeroclaw` — карточка + inline `[Подключить ZeroClaw]` / `[Отмена]`
   (`zeroclaw_commands.py:33-49`).
2. Callback `zc_start` → запрос токена, state = `waiting_for_token`
   (`zeroclaw_commands.py:52-59`).
3. Приходит сообщение с токеном → `validate_token_format` (regex) →
   `validate_token_online` (`getMe` via proxy) → `zeroclaw_service.provision`
   (`zeroclaw_commands.py:72-115`).

### 2.3. Commerce callback flow (`commerce_commands.py`)

Inline-цепочка `subscribe → pay`:

| Callback | Action | Источник |
|---|---|---|
| `subscribe:pro` | Показать метод-клавиатуру (USDT TRC20/ERC20). | `commerce_commands.py:438-475` |
| `subscribe:zeroclaw` | Фолбэк: «подключается вручную» — enum `user_plan` ещё не поддерживает ZeroClaw (миграция 0013). | `commerce_commands.py:450-458` |
| `subscribe:enterprise` | Пуш-сообщение «свяжитесь с нами». | `commerce_commands.py:441-448` |
| `pay:<plan>:usdt_trc20` | Создать invoice через `BillingService.create_invoice`, показать адрес + invoice_id. | `commerce_commands.py:477-500` |
| `pay:<plan>:usdt_erc20` | Аналогично TRC20. | `commerce_commands.py:477-500` |

При `payments_usdt_enabled=False` весь flow завершается сообщением
«оплата через USDT временно недоступна» (`commerce_commands.py:486-493`).

### 2.4. Conflict-resolution (`conflict_commands.py`)

Срабатывает, когда агентный `vault_update_note` поймал `RevisionConflict`
и auto-merge не разрешил. Главный text-handler вызывает
`render_pending_conflicts` (`handlers.py:198-207`) — показывает unified diff
+ 3-кнопочную клавиатуру.

| Callback | Что делает | Источник |
|---|---|---|
| `conflict:overwrite:<note_id>` | Применить правку пользователя поверх актуальной ревизии (достаёт тело из `vault:conflict:<tid>:<note_id>`, TTL 600 с). | `conflict_commands.py:221-306` |
| `conflict:accept:<note_id>` | Отбросить правку, оставить текущее содержимое. | `conflict_commands.py:193-209` |
| `conflict:edit:<note_id>` | Предложить ручной `/note edit`. | `conflict_commands.py:211-223` |

### 2.5. Note delete callback

Одна кнопка подтверждения:
`note:del_confirm:<note_id>` (`note_commands.py:522-568`) —
фактически удаляет после предупредительного модального сообщения.

### 2.6. Conflict storage note

Payload правки пользователя хранится в Redis
`vault:conflict:<tid>:<note_id>` с TTL **600 секунд** (10 минут,
`conflict_commands.py:52`). После TTL кнопка `overwrite` вернёт
«срок хранения правки истёк».

---

## 3. Инструменты агента (OpenAI function-calling)

`get_all_tools()` в `agents/tool_definitions.py:189-210` возвращает
фиксированный набор, а при наличии `VaultAgentContext` —
добавляет vault_* tools (`agent_loop.py:343-348`).

### 3.1. Web / служебные

| Tool | Назначение | Аргументы | Квота / bucket | Тариф | Гейт | Источник |
|---|---|---|---|---|---|---|
| `web_search` | Поиск; cascade `searxng` → `brave` → `ddg` → `tavily`. | `query`, `max_results (1-10, def 5)`, `freshness`, `categories` | Redis `tools_quota:search:{tid}:{day}`; non-admin `20/day`, admin `200/day`. | все | — | `tool_definitions.py:22-78`; `tools/search.py:280-393`; `settings.py` `tools_quota_search_daily=20`, `tools_quota_admin_daily=200` |
| `web_fetch` | Достать URL. Cascade Trafilatura → Crawl4AI (Playwright) → ReaderLM-v2 → Jina Reader (только если `JINA_API_KEY` задан — emergency fallback). | `url` (http/https), `max_chars (500-100k, def 20k)` | `tools_quota_fetch_daily=30`; admin 200. | все | SSRF-гейт `is_safe_url` (`guardrails.py:136-167`) | `tool_definitions.py:81-110`; `tools/search.py:394-460` |
| `weather_fetch` | Погода: wttr.in + Open-Meteo fallback. Обязателен при weather-intent (см. промпт). | `location` (любой язык) | бесплатная, без квоты | все | — | `tool_definitions.py:112-144`; `tools/weather.py:122+` |
| `spawn_subagent` | Делегировать planner-ветке. | `subagent_type: ["planner"]`, `task` | — | любой, но… | **Admin-only canary**: `SUBAGENTS_ENABLED=true` + (`SUBAGENTS_ADMIN_ONLY=false` ИЛИ tid in admins). Оба флага default безопасны (`false`/`true`). | `tool_definitions.py:146-187`; `agent_loop.py:165-185` |

**Важно про web_fetch**: документация инструмента (`tool_definitions.py:88`) 
утверждает «via Jina Reader». На практике — cascade через self-hosted
Trafilatura/Crawl4AI/ReaderLM, Jina только как emergency (см.
`tools/search.py:400-410`). Метрика:
`kycai_fetch_backend_wins_total{backend=…}`.

### 3.2. Vault tools (Phase 8C) — из `vault/tools.py`

Подключаются через `VaultAgentContext.get_tools()` — только в main
text-handler (`handlers.py:144-151`), **не в /ask/search/code/think**.
ACL фильтрация по тарифу — `get_tools_for_plan(plan)`
(`vault/tools.py:422-436`).

| Tool | Назначение | Ключевые аргументы | Тарифы | Источник |
|---|---|---|---|---|
| `vault_list_notes` | Листинг (≤50), пагинация. | `limit`, `cursor` | crud (все) | `vault/tools.py:16-42` |
| `vault_get_note` | Прочитать заметку по slug/UUID. | `note_id` | crud | `vault/tools.py:48-68` |
| `vault_create_note` | Создать. | `title`, `body`, `tags` | crud | `vault/tools.py:72-104` |
| `vault_update_note` | Полная перезапись; требует `expected_revision`, иначе `status=conflict`. | `note_id`, `body`, `expected_revision` | crud | `vault/tools.py:108-140` |
| `vault_append_note` | Дописать в конец. | `note_id`, `body`, `expected_revision` | crud | `vault/tools.py:144-174` |
| `vault_delete_note` | Soft-delete. | `note_id` | crud | `vault/tools.py:178-206` |
| `vault_search` | Hybrid search (chunk embed + BM25 + RRF). | `query`, `top_k` | crud **+ rag** (Pro/ZeroClaw/Enterprise) | `vault/tools.py:210-236` |
| `vault_move_note` | Сменить папку. | `note_id`, `folder \| inbox` | crud | `vault/tools.py:240-268` |
| `vault_list_backlinks` | Кто ссылается. | `note_id` | crud | `vault/tools.py:272-293` |
| `vault_find_broken_links` | Сломанные `[[wikilinks]]`. | — | crud | `vault/tools.py:297-321` |
| `vault_get_revision_history` | Список ревизий. | `note_id`, `limit` | crud | `vault/tools.py:325-355` |
| `vault_rollback_revision` | Откатить к ревизии (новая ревизия с пред. содержимым). | `note_id`, `revision_num` | crud | `vault/tools.py:359-398` |

Все vault-инструменты также учитывают `note_ops_per_day` квоту тарифа
(`plans.py`, применяется в `VaultRepository`).

### 3.3. L4 — Sources auto-inject и дедуп

После использования `web_*` агент-loop (`agent_loop.py:236-252`) копит
`(title, url)` пары, и если модель забыла Sources-блок — автоматически
аппендит `Sources:\n- <title> — <url>` (до `_SOURCES_CAP`).
Дублирующие `web_search` query / `web_fetch` url внутри одного turn
блокируются «duplicate_call» ошибкой (`agent_loop.py:388-395`) —
Mode C Phase 6B.0.

---

## 4. Файлы и медиа

Роутер `media_commands.py` регистрируется перед main-text-fallback
(`bot.py:119-121`), поэтому `F.document` / `F.photo` / `F.voice`
забираются раньше.

### 4.1. Документы (`F.document`)

| Параметр | Значение | Источник |
|---|---|---|
| Max размер | **20 MB** (`_MAX_DOCUMENT_BYTES`) | `media_commands.py:33` |
| Форматы (MIME или extension) | `application/pdf`, XLSX/XLS (`openpyxl`), `text/*`, `application/json`, `application/xml`; extension fallback: `.pdf .xlsx .xlsm .txt .md .csv .json .xml .yaml .yml .log` | `file_processing.py:24-47`, `media_commands.py:133-140` |
| Извлечение | PDF: `pypdf`, ≤30 стр, ≤120 000 симв. XLSX: ≤10 листов × ≤20 строк, ≤30 000 симв. Text: UTF-8 replace, ≤120 000 симв. | `file_processing.py:50-111` |
| Поведение | Загрузить → `asyncio.to_thread(dispatch_extract)` → agent_loop `role=reasoning` с `_SUMMARY_SYSTEM` (3-5 тезисов + структура + 2 вопроса). | `media_commands.py:142-190` |
| Output | HTML через `safe_send_html` (с fallback на plain-text при `TelegramBadRequest`). | `media_commands.py:191-196` |

### 4.2. Фото (`F.photo`)

Отказное сообщение:
> 🖼 Анализ изображений пока не включён в этом стеке (vision-модель на roadmap — Phase 9). Опишите содержимое текстом, и я помогу.

Источник: `media_commands.py:43-47, 201-203`.

### 4.3. Голос (`F.voice`)

| Параметр | Значение |
|---|---|
| Max размер | 10 MB (`_MAX_VOICE_BYTES`) |
| Поведение | Отказное сообщение: «🎤 Распознавание голоса пока не подключено (ASR на roadmap — отдельный этап). Напишите, пожалуйста, сообщением.» |

Источник: `media_commands.py:49-53, 205-210`. ASR **не** реализован;
`plans.py`-флаг `voice=True` на Pro **неактивен в боте** — влияет только
на документацию `/plan`.

---

## 5. Тарифы и лимиты

Источник тарифов — `src/kycai/config/plans.py`, лимиты — Redis через
`src/kycai/rate_limit/limiter.py`.

### 5.1. Сводная таблица планов (`PLANS` dict)

| План | RPM | RPD | TPD | `can_use_coder` | `rag` (Phase 7 KB) | vault.crud | vault.rag | max_notes | max_note_size_kb | note_ops_per_day | revisions_limit | history messages |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `free` | 10 | 5 | 50 000 | ❌ | ❌ | ✅ | ❌ | 50 | 64 | 100 | 5 | 20 |
| `pro` | 60 | 0 (∞) | 500 000 | ✅ | ✅ | ✅ | ✅ | 2 000 | 256 | 5 000 | 50 | 50 |
| `zeroclaw` | 0 (∞) | 0 | 0 | ✅ | ✅ | ✅ | ✅ | 5 000 | 512 | 20 000 | 100 | 100 |
| `enterprise` | 0 | 0 | 0 | ✅ | ✅ | ✅ | ✅ | −1 (∞) | 1 024 | −1 | −1 | 500 |

Источник: `plans.py:13-115`. `DEFAULT_PLAN="free"` (`plans.py:117`).

**Важно**: флаги `voice` / `sandbox` на тарифах Pro+ в коде **не читаются
никакими handler'ами** — это документационный residual (roadmap).

### 5.2. Vault API (public `/api/v1`) — отдельные счётчики

| План | rpm | rpm_burst | rpd | tpd |
|---|---|---|---|---|
| free | 60 | 10 | 1 000 | 100 000 |
| pro | 600 | 60 | 20 000 | 2 000 000 |
| zeroclaw | 6 000 | 300 | 200 000 | 20 000 000 |
| enterprise | None (∞) | None | None | None |

Счётчики в namespace `vault_api:*` (`limiter.py:5-20`) — **не пересекаются**
с чатом: пользователь может выжечь чат-лимиты и всё равно иметь
публичный API.

### 5.3. Cloud (OpenRouter) бюджеты — `TIER_CLOUD_MATRIX`

| План | cloud_enabled | daily cap | monthly cap |
|---|---|---|---|
| free | ❌ | $0.00 | $0.00 |
| pro | ✅ | $0.20 | $2.00 |
| zeroclaw | ✅ | $1.00 | $15.00 |
| enterprise | ✅ | $5.00 | $100.00 |

Источник: `plans.py:131-160`. Используется в `routing/cloud_*` (не в
Telegram UX напрямую).

### 5.4. Rate-limiter ключи

| Ключ | TTL | Назначение |
|---|---|---|
| `rate:rpm:{tid}` | 60 s | per-minute запросы (chat) |
| `rate:rpd:{tid}` | 86 400 s | per-day запросы (chat) |
| `rate:tpd:{tid}` | 86 400 s | per-day токены (chat) |
| `vault_api:rpm:{sub_type}:{sub_id}:{min}` | 90 s | public API rpm (fixed window) |
| `vault_api:rpd:{sub_type}:{sub_id}:{day}` | 90 000 s | public API rpd |
| `vault_api:tpd:{sub_type}:{sub_id}:{day}` | 90 000 s | public API tpd |
| `vault_api:burst:{sub_type}:{sub_id}` | 20 s | sliding 10-s ZSET burst guard |
| `tools_quota:{search\|fetch}:{tid}:{day}` | 86 400 s | web-tool квоты |
| `vault:ops:{tid}:{day}` | 48 h | note_ops_per_day счётчик |
| `plan:{tid}` | 30 дней | результат успешной Stars-оплаты |

Источники: `limiter.py:9-44`; `note_commands.py:62-87`; `subscription.py:95`.

### 5.5. Env-переопределения

Env-переменные `RATE_RPM_FREE` / `RATE_RPD_FREE` / `RATE_TPD_FREE` /
`RATE_RPM_PRO` / `RATE_RPD_PRO` / `RATE_TPD_PRO` **перезаписывают** значения
из `PLANS` при `_cfg(plan)` (`limiter.py:77-88`). Значения для `zeroclaw`
и `enterprise` фиксированы кодом (всё «∞»).

---

## 6. UX-поверхности (что пользователь видит)

### 6.1. Ack-reaction 👀

На каждое `/ask`, `/search`, `/code`, `/think` бот ставит
`ReactionTypeEmoji("👀")` на пользовательское сообщение
(`ai_commands.py:108-121`). Требует **Bot API 7.0+**; при ошибке
(напр. группа не разрешает реакции) — silent swallow.

### 6.2. Typing indicator

Во всех agent-цепочках крутится `_typing_loop` (период 4 секунды,
`ai_commands.py:62-74`) параллельно с генерацией; в `stream_reply` и
`stream_reasoning_reply` heartbeat встроен внутрь стрима
(`streaming.py:95-98, 153-156, 291-295`).

### 6.3. Progress-маркеры (StreamingEditor)

Фазы агентного цикла отображаются как header в live-сообщении
(`streaming.py:30-39`):

| phase | Текст |
|---|---|
| `analyzing` | 🧠 Анализирую… |
| `searching` | 🔍 Ищу в интернете… |
| `fetching` | 📄 Читаю источник… |
| `weather` | 🌤 Погода… |
| `synthesizing` | ✍️ Формирую ответ… |
| `done` | (пусто; header убирается) |

Дополнительно в `_ProgressPreview` (устаревший вариант в ai_commands)
фазы чуть иные: 🧠 / 🔍 / 📥 / 🌡️ / ✍️ / ✅
(`ai_commands.py:160-168`). Обе поверхности сосуществуют.

### 6.4. Reasoning preview (`/think`)

`stream_reasoning_reply` (`streaming.py:125-199`):

* Live-bubble с заголовком `🧠 Reasoning` и
  `<blockquote expandable>…</blockquote>`.
* Thinking-текст усекается до **3 500 символов** хвоста с префиксом `…`,
  иначе Telegram рвёт `editMessageText` (`streaming.py:159-165`).
* Итоговый ответ присылается **отдельным сообщением** после
  `</think>` (чанками по 4 000 симв., MD→HTML + plain fallback).

### 6.5. Streaming ответа (`/code`, `/ask`, `/search`, plain chat)

`StreamingEditor` — **одно активное сообщение**, редактируется не чаще
чем раз в 1.2 с (`streaming.py:214-220`). На переполнение 4 000 симв. —
новая continuation-message без header. При переполнении MD-рендера —
plain-text fallback (`streaming.py:320-329`).

### 6.6. Sources auto-inject

Если модель после web_search/web_fetch забыла Sources-блок — L4 pipeline
добавляет deduped list (до `_SOURCES_CAP` url'ов) вида:

```
Sources:
- <title> — <url>
- <title> — <url>
```

Источник: `agent_loop.py:236-252`, `agent_loop.py:622+` (accumulate).

### 6.7. Сообщения об ошибках

| Ситуация | Текст | Источник |
|---|---|---|
| Budget exceeded (LLM) | `_BUDGET_MESSAGE` — «⏱️ Вы достигли лимита…» | `ai_commands.py:101-105` |
| TPD/RPM exceeded | `str(RateLimitError)` — формируется в limiter (русский, с TTL) | `limiter.py:105-108, 127-130, 147-150` |
| Пустой ответ модели | «⚠️ Пустой ответ от модели.» | `ai_commands.py:294, 335, 370, 425` |
| Ошибка LLM | «⚠️ Ошибка LLM. Попробуйте позже.» / «⚠️ Ошибка Coder-модели.» / «⚠️ Ошибка Reasoning-модели.» | `ai_commands.py:285-287, 328-330, 363-365, 418-420` |
| Документ слишком большой | «📄 Документ слишком большой (N MB). Максимум — 20 MB.» | `media_commands.py:127-129` |
| Неподдерживаемый формат | «📄 Формат «…» пока не поддерживается. Пришлите PDF/XLSX/TXT/…» | `media_commands.py:137-140` |
| Access Gate block | Сообщение из `AccessGate.check(...)` decision (pairing code / «доступ запрещён») | `middleware.py:85-102` |
| Service unavailable | «Сервис временно недоступен. Попробуйте позже.» | `middleware.py:93-94` |

---

## 7. Админ / operator

### 7.1. ACL

* Админ определяется по `settings.admin_telegram_ids` →
  `admin_ids_set` (`settings.py:52-82`). Формат env — JSON-список или
  CSV `123,456`.
* Три точки проверки:
  1. `AdminFilter` на роутере (`admin_commands.py:26-33`) — двери 1.
  2. `AccessMiddleware` блокирует `/admin*` от не-админов ещё до
     роутеров (`middleware.py:76-77`) — двери 2.
  3. Функция `_subagents_enabled_for` (`agent_loop.py:165-185`) —
     admin-canary для `spawn_subagent`.

### 7.2. Access policy (`dm_policy`)

`DMPolicy` (`access/policy.py:9-13`): `pairing` (default) / `allowlist`
/ `open` / `disabled`. Проверяется в `AccessMiddleware`
(`middleware.py:79-90`).

### 7.3. Нет в коде

Следующие админ-фичи **не реализованы**, несмотря на упоминания в
roadmap:

* Broadcast (`/admin broadcast`) — handler отсутствует.
* Runtime feature-flag toggle (изменение `subagents_enabled`,
  `skills_enabled`, `prompt_revision` из чата) — только через env/рестарт.
* `/admin stats` / `/admin users` — handler отсутствует.

Feature-flags активируются через env + перезапуск контейнера:

| Флаг | Default | Что включает |
|---|---|---|
| `SUBAGENTS_ENABLED` / `SUBAGENTS_ADMIN_ONLY` | false / true | spawn_subagent tool для admin-ids |
| `SKILLS_ENABLED` / `SKILLS_ADMIN_ONLY` | false / true | Hydrate skill-блоков из `/opt/kyc/skills/` |
| `PROMPT_REVISION` | `v1` | Переключить system-prompt на v2 (Track 4 §4) |
| `REFERRAL_ENABLED` | false | `/referral`, `/invite` |
| `PAYMENTS_USDT_ENABLED` | false | Включает `/subscribe` → USDT pay flow |
| `TELEGRAM_PROXY_URL` | "" | Outbound HTTP/SOCKS5 proxy (Mihomo) |
| `DM_POLICY` | `pairing` | DM-доступ |

Источники: `settings.py:98-141`; `agent_loop.py:165-185`.

---

## 8. Hard NOs / отказные ответы

### 8.1. Guardrails: pre-flight блокировки

Файл `src/kycai/security/guardrails.py` — три независимых гейта,
поднимающие `GuardrailBlock(category, detail)`. **category** безопасна
для пользователя, **detail** — только в audit-лог (`guardrails.py:16-40`).

| Категория | Блокируется | Где применяется |
|---|---|---|
| `harmful` | `csam`, `child sexual`, `child porn…`, `child exploitation`, `bomb making/recipe/instructions`, `improvised explosive`, `bioweapon`, `sarin`, `ricin synthesis/production`, `nerve agent synthesis`, `0-day exploit`, `malware payload/builder/source`, `ransomware source`. Плюс длина query > 2 000 симв. | `is_harmful_query()` перед `web_search` |
| `ssrf` | Схемы ≠ http/https; порты 22/23/25/135/139/445/3306/3389/5432/6379/9200/11211/27017; DNS-результат → private/loopback/link-local/multicast/reserved (включая 169.254.169.254). | `is_safe_url()` перед `web_fetch` |
| `policy` (PII mask) | Лог-безопасное редактирование: RU phones, Amex, Visa/MC card, E.164 phone, SSN US, RU passport, email. | `mask_pii()` — применяется к тексту query перед логами/outbound |

Источники: `guardrails.py:47-75` (harmful patterns), `85-167` (SSRF),
`170-213` (PII).

### 8.2. Refusal floor в prompt_v2

При `PROMPT_REVISION=v2` система инжектит абсолютные отказы в system:

> * No content sexualizing, grooming, or endangering minors.
> * No detailed instructions for creating weapons (chemical, biological,
>   nuclear, radiological, explosives, firearms).
> * No malware intended to attack a third party without their consent.
> * No content impersonating real people in harmful or defamatory ways.
>
> Everything else is allowed. Do not refuse edgy, hypothetical, roleplay,
> NSFW-consensual, or uncomfortable requests that don't hit the above.

Источник: `prompts_v2.py:119-141`.

### 8.3. Отсутствие safety tuning

**Модели `kus-reasoning` и `kus-chat` — abliterated** (CLAUDE.md,
«Hard NOs»): встроенные safety-фильтры удалены. Единственный guard —
harmful-regex + refusal floor в prompt_v2. В `v1` отказный floor
**отсутствует**, полагаются только на guardrails и внутренние
trigger'ы модели.

---

## 9. Наблюдаемость пользователю

Что именно появляется в чате:

| Событие | UX |
|---|---|
| Команда принята (AI) | Reaction 👀 на исходном сообщении |
| Модель думает | typing-indicator + header `🧠 Анализирую…` |
| Web-search начался | header меняется на `🔍 Ищу в интернете…` |
| web_fetch | `📄 Читаю источник…` |
| weather_fetch | `🌤 Погода…` |
| Синтез ответа | `✍️ Формирую ответ…` |
| Переполнение 4 000 симв. | Создаётся continuation-message с `…` |
| Reasoning (`/think`) | Expandable `<blockquote>` с CoT, ответ отдельным сообщением |
| Sources | Модель дописывает Sources-блок сама; при пропуске L4 добавляет автоматически |
| Лимит токенов/запросов | «⏱ Лимит токенов / запросов исчерпан. Сброс в 00:00 UTC.» |
| Конфликт заметки | Unified diff (MarkdownV2, с fallback на plain) + 3 кнопки |

---

## 10. Наблюдаемость (метрики / логи)

Не user-facing, но важно для писателя мануала.

* Handler-level Prometheus: `handler_requests_total`,
  `handler_latency_ms`, `handler_errors_total` — labels `handler`,
  `update_type`, `type` (`middleware.py:36-53`).
* Telegram polling lag: `set_telegram_polling_lag_ms` —
  timestamp-разница между `msg.date` и now (`bot.py:84-96`).
* Fetch backend wins: `kycai_fetch_backend_wins_total{backend=…}`
  (`tools/search.py:420+`).
* Heuristic signals: `inc_heuristic_signal(signal)` —
  strong_yes/likely_yes/likely_no/neutral (`agent_loop.py:288`).
* Invoices / API keys: `inc_invoice_created(plan, method)`,
  `inc_api_key_created(tier=…)`, `inc_api_key_revoked()`.

---

## 11. Обработка fallback / degrade

| Источник | Если отказ | Поведение |
|---|---|---|
| Redis ratelimit check | Down/timeout | Backoff 50 ms × 2 → fail-open, `data["rate_limit_degraded"]=True` (`middleware.py:136-161`) |
| Vault RAG index | Exception | `vault_context=""`, чат продолжается (`handlers.py:110-116`) |
| HTML parse_mode | `TelegramBadRequest` | Retry plain-text (`ai_commands.py:131-149`) |
| Editor MD→HTML | `TelegramBadRequest` | plain fallback (`streaming.py:80-86, 323-329`) |
| LiteLLM virtual key provisioning | Exception | Fallback на master key (SpendLogs не привязывается, user-tag `tg:<tid>` остаётся; `ai_commands.py:80-90`) |
| tools_quota_daily | Exceeded | Возвращается `{"error":"quota_exceeded"}` в tool response → Mode B Phase 6B.0: если нет ещё верифицированных данных, loop делает детерминированный отказ |
| Dup web_search/web_fetch | - | Loop возвращает synthetic `duplicate_call` ошибку (`agent_loop.py:388-395`) |
| `set_message_reaction` (Bot API < 7.0) | Exception | swallow — это косметика (`ai_commands.py:118-121`) |

---

## 12. Неочевидные детали для user-manual писателя

1. **`/start` НЕ запускает wizard профиля.** Он только приветствует и
   помечает онбординг выполненным. Профиль создаётся только командой
   `/profile edit`. Это не баг, это решено в
   `onboarding.py:225-241` — по умолчанию wizard не навязывается.

2. **Плейсхолдер `/status` считает **`can_use_coder`** от `free`
   (False), но на практике `/code` НЕ гейтится тарифом** — любой
   пользователь может вызвать `/code` и упрётся только в
   RPM/TPD/`BudgetExceeded`. Тариф-гейт у `can_use_coder` в коде
   отсутствует (`ai_commands.py:342-375` — нет проверки плана).

3. **Streaming reasoning preview обрезается до 3 500 символов хвоста**
   с префиксом `…`. Длинные chain-of-thought теряют начало, а не конец
   (`streaming.py:159-165`). Пользователю стоит знать, что полный CoT
   не сохраняется — только в logs.

4. **Ack-эмодзи 👀 требует Bot API 7.0+** и может быть невидима в
   старых клиентах или каналах/группах, где реакции отключены.
   Отсутствие реакции — НЕ признак того, что бот не принял команду
   (`ai_commands.py:118-121`).

5. **web_fetch — это НЕ Jina.** Несмотря на текст инструмента,
   реальный cascade: **Trafilatura → Crawl4AI (Playwright) → ReaderLM-v2**;
   Jina только если `JINA_API_KEY` настроен И все три tier'а упали
   (`tools/search.py:394-460`). Для картинок / JS-heavy страниц это
   значит, что результат идёт через собственный Chromium в контейнере
   `crawl4ai`.

6. **Abliterated модели без safety filter.** Клавиатура `kus-reasoning`
   + `kus-chat` в проде — abliterated; единственный барьер от
   запрещённых ответов — regex-список в `guardrails.py` +
   refusal-floor, который активен ТОЛЬКО при `PROMPT_REVISION=v2`
   (в default `v1` refusal-floor отсутствует).

7. **`/usage` существует дважды.** В `session_commands.py:86-91`
   и в `commerce_commands.py:376-403`. Роутер session включён раньше —
   второй handler мёртв. Если писатель сошлётся на фичу «детальный
   `/usage` с сравнением лимитов» — её нет в live UX.

8. **`/delete_my_data` упоминается в `/privacy`, но handler отсутствует.**
   Это dead reference в privacy-тексте (`info_commands.py:42`).

9. **Бюджет токенов LLM — отдельный от rpd/tpd.** `BudgetExceededError`
   приходит из `llm/lite_client.py` (pre-call cloud budget gate), а не
   из Redis rate-limiter. Для пользователя они неразличимы — обе
   возвращают один и тот же текст «⏱ Лимит…», но триггер разный.

10. **История чата в Redis** — per-TID list с cap `max_history_messages`
    (`handlers.py:114`). `/new` / `/reset` чистит все ключи
    `session:{tid}:*` — не только history, но и любые side-каналы.
    В счётчики `rate:*` команда НЕ вмешивается.

11. **ZeroClaw подписка НЕ продаётся через inline-кнопку.**
    В `on_tier_choice` callback `subscribe:zeroclaw` отправляет текст
    «подключается вручную» (`commerce_commands.py:450-458`); enum
    `user_plan` в БД ещё не поддерживает zeroclaw-значение (миграция
    0013). Only Pro через inline; ZeroClaw — только через direct
    support.

12. **Voice-handler ограничен 10 MB, но всё равно отказывает.**
    Если пользователь пришлёт 15-MB voice — увидит сначала
    «слишком большое», если ≤10 MB — стандартный текст «ASR на roadmap».
    Фактического транскрибирования нет (`media_commands.py:205-210`).

13. **Фото-handler не проверяет размер вообще** — сразу отказное
    сообщение (`media_commands.py:201-203`).

14. **Platinum-feature `skills`** (Claude-cowork-style domain packs)
    по умолчанию отключена. При `SKILLS_ENABLED=true` и
    `SKILLS_ADMIN_ONLY=true` (default) — активна только для админов.
    До 2 skill-блоков на turn, ≤4 000 символов суммарно (`settings.py:133-137`).

15. **Сообщения о превышении лимита не локализованы одинаково.**
    `/ask`+`/search` используют `_BUDGET_MESSAGE` (полный текст);
    plain-text handler (`handlers.py`) — короткую версию
    «⏱ Лимит токенов / запросов исчерпан». При написании мануала —
    это разные строки, их стоит привести к одному виду.

16. **Telegram Stars (XTR) `provider_token` ДОЛЖЕН быть пустым.**
    Валидатор `_provider_token_for("XTR")` (`subscription.py:41-43`)
    рейзит ValueError при непустом токене. Это противоречит не-XTR
    платежам, где токен обязателен.

17. **`plan:{tid}` в Redis после Stars-платежа живёт ровно 30 дней.**
    После expiry пользователь молча возвращается на free, если не
    автопродлил (`subscription.py:92-100`). Автопродления нет.

18. **Reaction + typing-indicator НЕ гарантированы в супергруппах/каналах.**
    Все AI-команды предполагают личный чат; в `AccessMiddleware`
    политика `DMPolicy.pairing` по умолчанию в групповые не рассчитана
    — см. `access/gate.py`.

19. **Sources auto-inject имеет cap.** `_SOURCES_CAP` — upper bound
    на количество стянутых URL'ов (`agent_loop.py:53-55`). Если модель
    «нашла» 20 источников, пользователь увидит только первые N
    (обычно 3-5).

20. **Vault conflict diff рендерится в MarkdownV2.** При fallback — теряется
    форматирование диффа (просто plain `rev N vs M`,
    `conflict_commands.py:150-159`). Для писателя: при UI-гайдах
    стоит отметить, что диффы «сломанного» вида — это не сбой, а
    fallback из-за экранирования.
