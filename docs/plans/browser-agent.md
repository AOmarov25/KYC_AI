# Browser Agent — anonymous crawling + self-registered shared accounts + captcha bypass (Phases B0–B8)

Status: **DRAFT — awaiting greenlight on B0**
Author: kyc-admin
Created: 2026-05-11
Branch: `feat/browser-agent` (will be cut from `feat/cloud-integrations` HEAD = `ad3f892`)
Rollback tag: `pre-browser-agent-2026-05-11`

---

## 1. Goal & non-goals

### Goal — V1 scope

Build an internal browser-automation service (`kyc-browser-pool`) and expose it
to the agent loop as LLM tools, so KycAI can:

- **Crawl JS-heavy sites** that block plain HTTP scrapers (Cloudflare,
  fingerprint walls, infinite scroll, SPA).
- **Solve captchas** (reCAPTCHA v2/v3, hCaptcha, Cloudflare Turnstile, image)
  via paid solver APIs.
- **Self-register and reuse shared bot accounts** on sites that gate content
  behind login. Pool is **per-site, not per-user** — one set of accounts amortized
  across all KycAI users.
- **Emulate human behaviour** (mouse curves, typing jitter, scroll inertia,
  log-normal delays) so accounts survive longer than a few minutes.
- **Survive bans** — sticky residential IP per account, account health probes
  every 6 h, auto-rotate to next slot when banned, auto-register replacement.

V1 success = on a curated allowlist of ~15 sites, agent loop can:

1. read public Cloudflare-protected page → text + screenshot,
2. log in with a pool account → fetch authed page,
3. fill+submit a form (search, filter, etc.) and capture result,
4. crawl a section ≤ 20 pages with dedup, return extracted text bundle.

### Non-goals (V1, explicit)

- **No per-user accounts.** All KycAI users share the bot's account pool per
  site. Per-user OAuth lives in `cloud_*` track; this track is anonymous.
- **No payment automation.** No card-on-file flows, no e-commerce checkout, no
  banking, no government services. Hard-coded denylist + manual allowlist gate.
- **No targeting of individuals.** No follow/DM/comment/like at scale, no
  spam, no harassment vectors. Tool surface intentionally excludes "post"
  primitives in V1.
- **No CAPTCHA model training.** We pay solvers, we don't try to break captcha
  with ML — that arms-races us out of the market in a quarter.
- **No bypass of paywalls that violate copyright law in obvious ways**
  (academic journals, paid news with hard DRM). Allowlist gates this.
- **No headful display on host.** Pool always headless; remote debug port
  exposed only on internal docker network.

---

## 2. Locked decisions (from Q&A 2026-05-11)

| # | Decision | Rationale |
|---|---|---|
| D1 | **Captcha**: 2captcha **and** CapMonster Cloud, failover chain. | Different captcha types have different cost/latency winners; one is fallback for the other's downtime. |
| D2 | **Residential proxies**: paid (BrightData or IPRoyal — chosen at B2 PoC). | Sticky IP per-account ≥ 30 days is mandatory for shared-account model; DC IPs are detected and banned within hours. |
| D3 | **SMS verification**: integrated in B5 from the start (sms-activate.org + 5sim.net failover). | Many high-value sites enforce phone, deferring it means re-doing B5 later. |
| D4 | **Tier gating**: enterprise + admin only on V1. | Matches `cloud_*` precedent; cost-controllable; revisit for pro+ after B8 cost telemetry. |
| D5 | **Account model**: shared pool per site, 1 slot default, auto-grow to 3 on demand or after ban. | User decision, lowers cost ~100× vs per-user. |
| D6 | **Concurrency**: per-account serial (Redis lock on `(site, slot)`). | Parallel sessions on one account = instant detection. |
| D7 | **Session reuse**: cookies + localStorage persisted Fernet-encrypted in PG; re-login only on health-check fail. | Cuts captcha cost ~90% after first login. |
| D8 | **IP affinity**: one account → one residential IP forever (sticky session). | Login-from-new-location is the #1 ban trigger. |
| D9 | **Warm-up**: new account = `status=warming_up` for 5 days, background worker does 1–2 human-like actions/day; promoted to `active` after warm-up clean. | Survival rate of fresh accounts without warm-up is ~30% on Cloudflare-tier sites. |
| D10 | **Allowlist not denylist**: empty by default, admin adds domains via `/browser allow <domain>` before pool will touch them. | Prevents agent loop from auto-registering on banks/healthcare/gov sites due to user prompt injection. |
| D11 | **Kill switch**: `BROWSER_AGENT_ENABLED=false` env var; everything no-ops at this flag. | Same pattern as `SAFETY_GUARD_ENABLED`, `HUMANIZE_ENABLED`. |
| D12 | **Container**: separate `kyc-browser-pool` service in new `docker-compose.browser.yml` overlay; not in canonical compose file. | Heavy image (~1.5 GB Playwright base), heavy RAM (~300 MB/session), keep optional. |

---

## 3. Current state inventory

What exists in repo that this track will integrate with:

- `src/kycai/agent/loop.py` — main agent loop, registers LLM tools. New `browser_*`
  tools register here.
- `src/kycai/llm/tools/` — tool implementations directory. New `browser_tools.py`.
- `src/kycai/telegram/commands/` — slash command handlers. New `browser.py` for
  admin `/browser` command.
- `src/kycai/storage/` — SQLAlchemy models. New `BotAccount`, `BrowserAction`,
  `CaptchaSolve` models.
- `alembic/versions/` — migrations directory (last applied: 0041 chat/project
  overrides per OPS Closure). New migration `0042_browser_agent.py`.
- `src/kycai/integrations/` — adapter pattern from `cloud_*` (factory + per-provider
  module). Mirror this pattern for captcha/proxy/sms adapters.
- `deployment/` — Docker compose overlays. New `docker-compose.browser.yml`.
- `kyc-redis-1` — used for per-account concurrency lock.
- `gate VPS (10.42.53.184)` — Squid tenants. New tenant `:3132/scrape` reserved
  as fallback (B2 stretch).

What this track does **not** touch:

- `litellm-config.yaml`, `complexity_router.py`, sampling — orthogonal.
- `cloud_*` integrations — separate per-user OAuth track.
- `/research`, `/note`, `humanizer`, `safety_guard` — orthogonal, will use the
  new `browser_*` tools as consumers in later work, not in V1.

---

## 4. Schema (Phase B1 + B5)

Migration `0042_browser_agent.py`:

```sql
CREATE TABLE site_allowlist (
    domain          text PRIMARY KEY,         -- normalized, e.g. 'reddit.com' (no scheme/path)
    added_by        bigint,                   -- admin telegram_id
    added_at        timestamptz NOT NULL DEFAULT now(),
    notes           text,
    max_slots       int NOT NULL DEFAULT 1,
    requires_login  boolean NOT NULL DEFAULT false,
    requires_sms    boolean NOT NULL DEFAULT false,
    rate_limit_rps  real NOT NULL DEFAULT 0.5  -- max req/sec for ALL slots combined
);

CREATE TABLE bot_accounts (
    id                  bigserial PRIMARY KEY,
    site_domain         text NOT NULL REFERENCES site_allowlist(domain) ON DELETE CASCADE,
    account_slot        int NOT NULL,                       -- 1..max_slots
    login               text NOT NULL,
    password_enc        bytea NOT NULL,                     -- Fernet
    email_used          text,
    phone_used          text,
    cookies_enc         bytea,                              -- Fernet-encrypted JSON jar
    localstorage_enc    bytea,                              -- Fernet-encrypted JSON
    sticky_proxy_id     text NOT NULL,                      -- provider session-id token
    sticky_proxy_geo    text,                               -- 'US-NY', 'DE-BE', ...
    status              text NOT NULL DEFAULT 'warming_up', -- warming_up|active|banned|locked|needs_2fa|retired
    warmup_until        timestamptz,
    ban_count           int NOT NULL DEFAULT 0,
    last_used_at        timestamptz,
    last_health_check   timestamptz,
    last_health_ok      boolean,
    created_at          timestamptz NOT NULL DEFAULT now(),
    retired_at          timestamptz,
    UNIQUE (site_domain, account_slot)
);
CREATE INDEX bot_accounts_site_status_idx ON bot_accounts (site_domain, status);

CREATE TABLE browser_actions (              -- audit log
    id              bigserial PRIMARY KEY,
    ts              timestamptz NOT NULL DEFAULT now(),
    telegram_id     bigint,                 -- which user's session triggered this
    chat_id         bigint,
    site_domain     text,
    account_slot    int,
    action          text NOT NULL,          -- 'navigate'|'login'|'register'|'fill_form'|'crawl'|'extract'
    url             text,
    success         boolean,
    error           text,
    duration_ms     int,
    captcha_solved  int NOT NULL DEFAULT 0,
    cost_usd_milli  int NOT NULL DEFAULT 0  -- millis of USD (1000 = $1)
);
CREATE INDEX browser_actions_ts_idx ON browser_actions (ts DESC);
CREATE INDEX browser_actions_user_idx ON browser_actions (telegram_id, ts DESC);

CREATE TABLE captcha_solves (
    id              bigserial PRIMARY KEY,
    ts              timestamptz NOT NULL DEFAULT now(),
    provider        text NOT NULL,          -- '2captcha'|'capmonster'
    captcha_type    text NOT NULL,          -- 'recaptcha_v2'|'recaptcha_v3'|'hcaptcha'|'turnstile'|'image'
    site_domain     text,
    success         boolean NOT NULL,
    latency_ms      int,
    cost_usd_milli  int NOT NULL DEFAULT 0,
    error           text
);

CREATE TABLE proxy_pool (                   -- internal cache of provider-returned session tokens
    id              text PRIMARY KEY,       -- provider session-id
    provider        text NOT NULL,          -- 'brightdata'|'iproyal'
    geo             text,
    assigned_to     bigint REFERENCES bot_accounts(id) ON DELETE SET NULL,
    last_seen_ip    inet,
    healthy         boolean NOT NULL DEFAULT true,
    created_at      timestamptz NOT NULL DEFAULT now(),
    last_used_at    timestamptz
);
```

Downgrade: drops in reverse order.

---

## 5. Phases

### Phase B0 — Backup + branch + plan-doc commit

**Deliverables**
- Tag `pre-browser-agent-2026-05-11` on current HEAD.
- Branch `feat/browser-agent` cut from `feat/cloud-integrations` HEAD.
- This plan committed.
- `ROLLBACK.md` section appended to `docs/runbooks/` describing how to undo B1–B8.

**DOD**: tag pushed, branch checked out, plan visible on branch.

---

### Phase B1 — Container + browser pool + internal API

**Deliverables**
- New `docker-compose.browser.yml` overlay with one service `kyc-browser-pool`.
- Image: `mcr.microsoft.com/playwright/python:v1.49.0-noble` + custom layer
  with `playwright-stealth`, `trafilatura`, `redis`, `fastapi`, `uvicorn`,
  `cryptography`, `psycopg[binary]`.
- FastAPI server `src/kycai/browser_pool/server.py` on `:8090` (internal docker
  net only) with endpoints:
  - `POST /session/open  {site_domain, account_slot?}` → `{session_id}`
  - `POST /session/{sid}/exec  {script_name, args}` → `{result}`  — script_name is whitelisted (`navigate`, `login`, `fill_form`, `extract`, `screenshot`)
  - `POST /session/{sid}/close` → `{ok}`
  - `GET  /health`
  - `GET  /metrics` (Prometheus)
- Pool manager:
  - max concurrent browsers `BROWSER_POOL_MAX_SESSIONS` (default 4),
  - idle reap after `BROWSER_POOL_IDLE_SECONDS` (default 600),
  - per-account Redis lock (`SETNX browser:lock:{domain}:{slot}` TTL 120 s) so two sessions cannot share one account.
- Stealth layer (`src/kycai/browser_pool/stealth.py`):
  - patches `navigator.webdriver`, `chrome.runtime`, `navigator.plugins`,
    `navigator.languages`,
  - randomizes WebGL renderer / canvas / audio fingerprint per session,
  - sets timezone + locale from proxy geo (so US-NY proxy serves America/New_York).
- Health check + Prometheus metrics: `browser_sessions_active`,
  `browser_requests_total{result}`, `browser_session_open_seconds_bucket`,
  `browser_captcha_solves_total{type,provider,result}`.

**Tests**: smoke — open headless Chromium, navigate to `https://bot.sannysoft.com/`, screenshot, assert no `WebDriver: present` line.

**DOD**: `docker compose -f docker-compose.yml -f docker-compose.browser.yml up -d kyc-browser-pool` healthy; `curl :8090/health` 200; smoke test green; metrics endpoint scraped by existing Prometheus.

---

### Phase B2 — Residential proxy integration

**Deliverables**
- `src/kycai/browser_pool/proxy/` package, adapter-factory pattern (mirroring
  `cloud_*` integrations). Two adapters: `brightdata.py`, `iproyal.py`.
- Each adapter implements `acquire_sticky_session(geo: str, duration_days: int) -> ProxySession` returning `{session_id, host, port, user, password}`.
- Wired into B1 pool: on `session/open`, if `account_slot` has `sticky_proxy_id`,
  resume it; if not, acquire new sticky and persist to `bot_accounts`.
- Ban detection: response classifier examines HTTP status + body for Cloudflare
  challenge / `Access Denied` / `Just a moment...`. On 3 consecutive bans:
  mark slot `status='banned'`, increment `ban_count`, release proxy session.
- `BROWSER_PROXY_PROVIDER=brightdata|iproyal` env var; provider creds in
  `BROWSER_PROXY_USER`, `BROWSER_PROXY_PASS`.

**PoC**: register a test account at BrightData and IPRoyal trial tiers, run
20-request burst against `https://httpbin.org/ip` proving sticky session
returns same IP for ≥ 30 min; pick winner; document choice in this file under
§2 D2.

**DOD**: B1 smoke test passes through chosen provider's proxy; tools log shows
sticky IP across 20 calls.

---

### Phase B3 — Captcha solver chain

**Deliverables**
- `src/kycai/browser_pool/captcha/` adapter-factory: `twocaptcha.py`,
  `capmonster.py`.
- Each implements `solve(captcha_type, site_url, site_key, **kwargs) -> token`.
- Chain orchestrator `solver.py`:
  - try primary (env `BROWSER_CAPTCHA_PRIMARY=2captcha`),
  - on fail or > 60 s latency: fall back to secondary.
- Page-side injection helper: detects reCAPTCHA/hCaptcha/Turnstile widget,
  extracts `sitekey` + `pageurl`, asks solver, injects token via
  `document.getElementById('g-recaptcha-response').innerHTML = token` (or
  equivalent for hCap/Turnstile), triggers form callback.
- Each solve logged to `captcha_solves` with cost (using provider rate cards
  hardcoded in adapter).
- Daily budget: `BROWSER_CAPTCHA_DAILY_BUDGET_USD` (default $20). On exceed:
  pool refuses new captcha-requiring tasks, raises `CaptchaBudgetExceeded`.

**Tests**: integration against
`https://2captcha.com/demo/recaptcha-v2`, `https://accounts.hcaptcha.com/demo`,
`https://nopecha.com/demo/turnstile`. Asserts token returned, page accepts it.

**DOD**: 5/5 demo captcha pages solved end-to-end; cost tracked; budget gate enforced.

---

### Phase B4 — Human-emulation layer

**Deliverables**
- `src/kycai/browser_pool/human/` with:
  - `mouse.py` — `human_move(page, target_selector)` traces Bézier curve from
    current pointer to target with 3 random control points, 20–60 steps,
    log-normal step delay.
  - `typing.py` — `human_type(page, selector, text)` types char-by-char with
    per-char delay drawn from log-normal(μ=80ms, σ=40ms), 2% chance to type
    wrong neighbour key then backspace.
  - `scroll.py` — `human_scroll(page, distance)` momentum-based, ease-out.
  - `delays.py` — `pause(scale='short'|'medium'|'long')` returns log-normal
    delay (0.3–1s, 1–4s, 5–15s) with jitter.
- `human_click(page, selector)` = `human_move` + `pause('short')` + native click.
- All B1 `/session/{sid}/exec` scripts use these wrappers, never raw
  `page.click()` / `page.fill()`.

**Tests**: against `https://bot.sannysoft.com/`, `https://abrahamjuliot.github.io/creepjs/`,
score ≥ 70/100 on creepjs (basic stealth ceiling) and zero "FAIL" rows on sannysoft.

**DOD**: stealth + human layer combined survive 100 sequential page loads of
Cloudflare-protected test site (`https://www.cloudflare.com/`) without any
challenge.

---

### Phase B5 — Self-registration with email + SMS

**Deliverables**
- `src/kycai/browser_pool/registration/` package:
  - `identity.py` — uses `faker` to generate consistent identity (name, DOB,
    address, username, password). Seed derived from `(site_domain, slot)`
    so re-runs are deterministic.
  - `email/` adapters: `mail_tm.py`, `guerrilla.py`. Interface: `acquire() -> InboxHandle`, `wait_for_email(subject_regex, timeout) -> EmailBody`.
  - `sms/` adapters: `sms_activate.py`, `fivesim.py`. Interface: `acquire(country, service) -> PhoneHandle`, `wait_for_code(timeout) -> str`.
  - `registration_flow.py` — orchestrator. Per-site script declares form-field
    map + verification steps; orchestrator runs them through the human layer.
- New table content: `bot_accounts` rows inserted with `status='warming_up'`.
- Warm-up worker `src/kycai/browser_pool/warmup.py`:
  - cron every 4 h scans `bot_accounts WHERE status='warming_up'`,
  - performs 1–2 random "human" actions (home page visit, scroll, profile view) per warming account,
  - after `warmup_until < now()` AND no ban detected → `status='active'`.
- Per-site script registry: `src/kycai/browser_pool/sites/` — one file per
  allowlisted site. V1 ships scripts for 5 reference sites (TBD at B8 eval).
- Cost accounting: registration cost (captcha + SMS + proxy traffic estimate)
  recorded in `browser_actions` with `action='register'`.

**Tests**: e2e against 3 of 5 reference sites — register, warm up 5 days
(simulated time), use account for 1 authed request, log out, log back in,
assert cookies still valid.

**DOD**: 3/3 reference sites complete full register→warm→use cycle; PG state
correct; cost telemetry present.

---

### Phase B6 — Crawler primitive

**Deliverables**
- `src/kycai/browser_pool/crawl.py` — `crawl(start_url, depth=1, max_pages=20, same_domain=True) -> CrawlResult`.
- URL frontier: `collections.deque`, dedup via SimHash on canonicalized URL.
- Per-page extraction: `trafilatura` for main text + metadata; fallback
  `readability-lxml`; always capture screenshot to ephemeral volume
  (auto-pruned after 24 h).
- Respects `site_allowlist.rate_limit_rps` for the start domain.
- Optional `robots_txt=True` flag (default true) — fetches and respects
  `User-agent: *` rules. Admin can override per call.
- Result schema: `{pages: [{url, title, text, links, content_hash, screenshot_path}], stats}`.

**Tests**: crawl `https://en.wikipedia.org/wiki/Web_scraping` depth=1, expect 10–20
clean text payloads; assert dedup catches 2x redirects.

**DOD**: crawler returns ≥ 95 % parseable text on test set; screenshots present;
rate-limit observed (timing check).

---

### Phase B7 — LLM tools + Telegram surface

**Deliverables**
- 6 LLM tools in `src/kycai/llm/tools/browser_tools.py`:
  - `browser_navigate(url, wait_for_selector?) -> {text, title, screenshot_b64}`
  - `browser_login_site(domain) -> {ok}` (uses pool account, transparent)
  - `browser_register_site(domain) -> {ok, slot}` (admin-tier only, even at tool level)
  - `browser_fill_form(url, fields: dict, submit_selector) -> {result_text}`
  - `browser_crawl(start_url, depth=1, max_pages=10) -> {pages: [...]}`
  - `browser_extract(url, selector_or_xpath) -> {value}`
- Tools registered in `src/kycai/agent/loop.py` behind `BROWSER_AGENT_ENABLED` flag.
- Tier gate at tool-call boundary: ent + admin only. Other tiers get a friendly
  refusal message.
- Telegram command `src/kycai/telegram/commands/browser.py`, admin-only
  (`/browser allow <domain> [--sms] [--login] [--max-slots N]`,
  `/browser disallow <domain>`,
  `/browser status` — shows pool sessions + recent ban count,
  `/browser accounts <domain>` — list slots + status,
  `/browser quota` — captcha/proxy spend today,
  `/browser kill <session_id>` — force-close a hung session).
- Per-user daily call quota `BROWSER_USER_DAILY_CALLS` (default 200), enforced
  in `browser_actions` count.

**DOD**: agent loop test invokes each of 6 tools in mock mode; live integration
test invokes `browser_navigate` on one allowlisted site through pool.

---

### Phase B8 — Eval + closure

**Deliverables**
- Eval harness `tests/eval/browser_agent.py` with 15 reference sites grouped:
  - 5 open / JS-heavy (Reddit, HN, GitHub trending, Twitter/Nitter, Mastodon),
  - 4 Cloudflare-protected (TBD — pick from medium-traffic public sites),
  - 3 captcha-protected (Stack Overflow, Quora, Pinterest-like),
  - 3 login-required (TBD from allowlist).
- Metrics output:
  - registration success rate per site,
  - per-request success rate,
  - mean cost per successful crawl,
  - ban rate per proxy class (residential vs. DC fallback),
  - p50/p95 latency per tool.
- Grafana dashboard `browser-agent.json` provisioned at
  `deployment/grafana/dashboards/`. Panels: sessions, captcha cost trend, ban
  rate trend, per-site success rate heatmap.
- Alert rules `deployment/prometheus/rules/browser_agent.yml`:
  - `BrowserCaptchaCostHigh` — > $30/day for 1 h,
  - `BrowserSitesBannedHigh` — > 30 % of slots banned in last 24 h,
  - `BrowserPoolSaturated` — sessions_active == max for > 5 min.
- Runbook `docs/runbooks/browser-agent.md`:
  - how to re-register a banned site,
  - how to rotate captcha provider on outage,
  - how to swap proxy provider,
  - how to disable the whole track via env flag,
  - how to manually clear cookies for a slot.
- Closure observation in claude-mem + summary commit on branch.

**DOD**: 15/15 eval sites have measured numbers; dashboard + alerts live; runbook
written; merge candidate to `main` (after owner review).

---

## 6. Risks & explicit non-protections

### Risks (mitigation in plan)

| # | Risk | Likelihood | Mitigation |
|---|---|---|---|
| R1 | A target site updates anti-bot, all slots banned in one day. | Medium | Auto-replace + alert; multi-provider proxy; manual re-register via `/browser`. |
| R2 | Captcha provider downtime → can't log in anywhere. | Low-med | Dual-provider failover (D1). |
| R3 | Captcha cost runaway (e.g. loop that always fails). | Medium | Daily budget gate (B3); per-user quota (B7); alert (B8). |
| R4 | Residential proxy provider terminates account for prohibited target. | Low | Allowlist gate (D10); start with mainstream OSINT-type sites only. |
| R5 | Account credentials leak via logs. | Low | Fernet-encrypted at rest; never logged plain; audit log has no password fields. |
| R6 | Container compromise → attacker uses our proxies. | Low | Internal-only network; no public ports; `BROWSER_AGENT_ENABLED=false` kill switch; container runs non-root. |
| R7 | User prompt injection causes registration on disallowed site. | Medium | Allowlist gate is strict (D10); register-tool is admin-tier only at tool level (not just slash command). |
| R8 | Session-cookie reuse from compromised PG → attacker hijacks bot's account. | Low | Fernet at rest; restrict PG row reads to app role; no exposure beyond pool. |
| R9 | Site sees same IP across "different" KycAI users using shared account → links them. | High | This is by design with shared accounts; documented in §1 non-goals. Users that need privacy → use per-user `cloud_*` track. |
| R10 | Robots.txt-respecting default is forgotten and we crawl `/wp-admin` and look like an attacker. | Medium | Default-on; admin must explicitly pass `robots_txt=False` per call; allowlist requires intent. |

### Explicit non-protections

- **No protection against the target site's lawyer.** Allowlist + ToS review is
  the owner's responsibility before adding a domain.
- **No protection against jurisdictional risk.** Operating residential proxies +
  account creation is grey-zone in some countries; runbook will list the legal
  posture but owner must accept it.
- **No protection against the captcha provider being deplatformed.** Both 2captcha
  and CapMonster are non-trivially legal-grey; if both go down, this track is
  offline.
- **No protection against KycAI being identified as a scraper.** We minimize, we
  don't eliminate. Some sites will figure it out anyway.

---

## 7. File ownership matrix

### Owned by this branch (exclusive write)

```
docker-compose.browser.yml
src/kycai/browser_pool/                    (new package)
src/kycai/llm/tools/browser_tools.py       (new file)
src/kycai/telegram/commands/browser.py     (new file)
src/kycai/storage/models/browser.py        (new file: BotAccount, BrowserAction, CaptchaSolve, ProxyPool, SiteAllowlist)
alembic/versions/0042_browser_agent.py
deployment/grafana/dashboards/browser-agent.json
deployment/prometheus/rules/browser_agent.yml
docs/runbooks/browser-agent.md
tests/browser_pool/                        (new dir)
tests/eval/browser_agent.py
.env.example                               (additive env vars only)
```

### Shared (coordinate — never touch concurrently with other tracks)

```
src/kycai/agent/loop.py                    (add tool registrations behind flag, additive)
src/kycai/settings.py                      (add browser_* settings group, additive)
src/kycai/telegram/bot.py                  (router registration, additive)
main.py                                    (no changes expected; flag if needed)
docker-compose.yml                         (do NOT add browser service here — overlay only)
```

### Must NOT touch

```
litellm-config.yaml
deployment/litellm/                        (router, hooks)
src/kycai/llm/sampling.py
src/kycai/llm/lite_client.py
deployment/alex2/                          (chat model is unrelated)
docs/plans/cloud-integrations.md
src/kycai/integrations/cloud/              (per-user OAuth; orthogonal)
```

---

## 8. Closure (filled in as phases land)

- [ ] **B0** — branch + plan + rollback tag
- [ ] **B1** — pool service + stealth + internal API
- [ ] **B2** — residential proxy adapter chosen (BrightData vs IPRoyal PoC)
- [ ] **B3** — captcha solver chain green on 5 demo pages
- [ ] **B4** — human emulation green on bot.sannysoft + creepjs
- [ ] **B5** — 3/3 reference sites register+warm+use
- [ ] **B6** — crawler returns ≥ 95 % parseable text on test set
- [ ] **B7** — 6 LLM tools + `/browser` admin surface
- [ ] **B8** — 15/15 eval sites measured + dashboard + runbook + closure obs

---

## 9. Out-of-band tasks for owner (you, not Claude)

Before B0 starts:

1. **Register 2captcha account** — fund with $20 initial; share API key via secret channel; we'll put it in vault as `BROWSER_2CAPTCHA_API_KEY`.
2. **Register CapMonster Cloud account** — fund with $20; same flow → `BROWSER_CAPMONSTER_API_KEY`.
3. **Choose residential proxy provider trial**: BrightData (15 GB free trial) **or** IPRoyal ($1/GB pay-as-you-go from start). B2 PoC will pick winner; reserve both trial accounts to A/B.
4. **Register sms-activate.org + 5sim.net** accounts; fund each with $5; share API keys.
5. **Register temp-mail-api accounts** if mail.tm rate-limits us (mail.tm needs no auth; this is fallback only).
6. **Pick 15 V1 eval sites** — I'll propose a list at start of B8; you approve.
7. **Confirm tier-gate decision**: ent/admin only (current plan), or pro+ with quota?
8. **Confirm budget caps**: `BROWSER_CAPTCHA_DAILY_BUDGET_USD=20` ok, or lower?

Greenlight for B0 = ready to start = your "go" once items 1–3 are at least reserved (4–8 can be filled in alongside).
