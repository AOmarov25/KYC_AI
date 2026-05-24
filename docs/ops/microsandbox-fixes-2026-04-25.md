# Microsandbox + cloud-tool fixes — 2026-04-25

Session notes for the cluster of fixes landed on **2026-04-25** in
response to a string of user-visible bugs around `/code` → `/cloud` →
`/micro`. Compiled at the end of the session for the next person to
read cold.

The high-level user-visible symptoms were:

1. Bot claimed it saved code "to your cloud" but nothing landed there
   (the file was either in the ephemeral coder sandbox or in the user's
   `/workspace` tmpfs — never in Nextcloud).
2. Asking the bot to "перенеси этот код в облако" produced a confident
   "Готово!" reply with **zero tool calls**.
3. `pip install pandas` inside the user's micro returned a network
   error (microsandbox had `network=none`).
4. After fixing network: pip downloaded fine, but `import numpy` blew
   up with `failed to map segment from shared object`.
5. `Запусти plot_sleep_quality.py` produced "У меня нет прямого доступа
   к запуску micro_run / выполнению Python-скриптов".
6. Bot returned "Не удалось завершить поиск за несколько итераций"
   (`agent_loop.max_iterations_reached`).

Each was a different bug. Below is what was actually wrong, where it
was fixed, and how to verify.

---

## 1. Cloud-save hallucination

**Symptom.** "Сохрани этот код в cloud" → bot replies `Готово!` →
`/cloud ls` shows the file is not there.

**Root cause.** Two stacked issues:

- The `/code` agentic lane (auto-routed when the user says "напиши
  скрипт") only has `sandbox_*` tools. It writes to its private
  ephemeral `/home/work` and has no `cloud_*`/`micro_*` tools at all.
  The model still said "saved to your cloud" — pure hallucination.
- The chat lane's `_CLOUD_NUDGE` prompt didn't list the move-to-cloud
  verbs ("перенеси / залей / move / upload") and had no anti-
  hallucination guard, so even when `cloud_write` was available the
  LLM acknowledged the move and skipped the tool call.

**Fix.**

- `src/kycai/agents/coder_loop.py` — added `PERSISTENCE — DO NOT
  LIE` block to `_CODER_SYSTEM_PROMPT`. Forbids "saved to cloud / в
  облаке / в /workspace / залил" claims; tells the model to direct
  the user to a separate message if they want persistence.
- `src/kycai/agents/system_prompts.py` `_CLOUD_NUDGE` — added the
  move-verbs (перенеси / залей / upload / move to cloud), an
  `ANTI-HALLUCINATION (CRITICAL)` block with concrete CORRECT vs
  WRONG examples ("you : `<tool_call cloud_write …>`" vs "you :
  «Готово! сохранил…»"), and an explicit two-actions-one-turn rule
  for "напиши код И сохрани в облако".

The CORRECT/WRONG examples were necessary because earlier prompt-only
phrasings were not enough — Claude Sonnet 4.6 (the cloud target)
ignored the rule until the example landed.

**Verify.**

```
"сохрани этот код в облако как foo.py"
→ assistant must emit a tool_call with name=cloud_write
→ /cloud ls shows foo.py
```

---

## 2. Microsandbox: package-mirror egress

**Symptom.** `micro_run pip install pandas` failed —
`Could not connect to pypi.org`.

**Root cause.** `NETWORK_MODE = "none"`. The micro had no eth, no DNS,
no proxy.

**Fix.** Re-use the same Docker bridge the `/code` lane already uses:

`src/kycai/microsandbox/profile.py`

- `NETWORK_MODE`: `"none"` → `"sandbox-egress"`.
- New `PROXY_URL = "http://10.42.53.184:3128"` (the squid that the
  /code lane already routes through).

`src/kycai/microsandbox/runtime.py` — container `environment` now
sets `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` (`localhost,127.0.0.1`).

**Trust posture.** Identical to the existing /code lane:
- Squid ACL only allows package mirrors (pypi / files.pythonhosted /
  npm / github / debian apt). Arbitrary hosts return 403 — verified
  with `curl -x …:3128 https://example.com` → 403, `https://pypi.org`
  → 200.
- `deployment/sandbox/bootstrap_host.sh` iptables on `sandbox-egress`
  drops everything except destination = squid IP. Containers on the
  bridge cannot reach each other or the bot's internal services.

**Verify.**

```
$ docker run --rm --network sandbox-egress curlimages/curl -sS \
    -x http://10.42.53.184:3128 -o /dev/null -w '%{http_code}\n' \
    https://pypi.org
200
$ docker run --rm --network sandbox-egress curlimages/curl -sS \
    -x http://10.42.53.184:3128 -o /dev/null -w '%{http_code}\n' \
    https://example.com
000   # 403 from squid
```

---

## 3. Microsandbox: storage and memory bumps

`src/kycai/microsandbox/profile.py`

| Constant            | Before     | After  | Why                                |
|---------------------|-----------:|-------:|------------------------------------|
| `WORKSPACE_BYTES`   | 512 MB     | **2 GB** | per user request                 |
| `MEMORY_BYTES`      | 128 MB     | **2 GB** | per user request                 |
| `MEMORY_SWAP_BYTES` | 128 MB     | 2 GB   | swap stays disabled (`==mem_limit`) |

**Caveat documented in profile.py.** Tmpfs page-cache writes are
charged to the cgroup, so a 2 GB cap shared with a 2 GB tmpfs means
the user can effectively write **~1.5–1.8 GB** of files before the
runtime + workspace pressure trigger OOM-kill. If users hit OOM on
file-heavy workflows, two options:

1. Raise `MEMORY_BYTES` back to ~2.5 GB (the value used during the
   smoke test of pandas+matplotlib install).
2. Switch `/workspace` from tmpfs to a disk-backed named docker
   volume so storage no longer consumes RAM (the
   `WORKSPACE_VOLUME_PREFIX` constant exists for this; just plumb it
   through the `volumes=` kwarg of `_container_kwargs`).

**Tests.** `tests/unit/test_microsandbox.py` updated — assertions for
`MEMORY_BYTES`, `mem_limit`, `memswap_limit`, `tmpfs[/workspace]
size=`, `network_mode`, and the `HTTP_PROXY` env var. 24/24 pass.

---

## 4. Pip install: read-only root + tmpfs noexec

Two stacked bugs, fixed in sequence.

### 4a. read-only `/root/.local`

**Symptom.** Squid + ACL was confirmed working — `pip install pandas
matplotlib` downloaded all 50 MB of wheels successfully — then died
at the install step:

```
ERROR: Could not install packages due to an OSError:
  [Errno 30] Read-only file system: '/root/.local'
```

**Root cause.** `read_only=True` (correct security default) freezes
the entire root FS. Pip's user-install fallback target `/root/.local`
is unwritable.

**Fix.** Redirect `HOME` to the writable tmpfs in
`src/kycai/microsandbox/runtime.py`:

```python
"HOME": P.WORKDIR,                       # /workspace
"PIP_CACHE_DIR": f"{P.WORKDIR}/.pip-cache",
"PIP_NO_INPUT": "1",
"PIP_DISABLE_PIP_VERSION_CHECK": "1",
```

Pip's `Defaulting to user installation` fallback now lands at
`/workspace/.local/lib/python3.12/site-packages/`, which Python's
`site.py` adds to `sys.path` automatically — so installed packages
import correctly inside the same container session.

### 4b. tmpfs `noexec`

**Symptom.** Even after pip succeeded, `import numpy` failed:

```
/workspace/.local/lib/python3.12/site-packages/numpy/_core/
  _multiarray_umath.cpython-312-x86_64-linux-gnu.so:
  failed to map segment from shared object
```

**Root cause.** `findmnt /workspace` showed:

```
TARGET     OPTIONS
/workspace rw,nosuid,nodev,noexec,relatime,size=2097152k,…
```

`noexec` is there even though we never asked for it. Docker's
`--tmpfs` defaults to `rw,nosuid,nodev,noexec,relatime`, and any
user-supplied options are **added** to the defaults — they don't
replace them. To override `noexec` you must pass `exec` explicitly.

C-extension shared objects (`numpy/_core/_multiarray_umath…so` and
all of pandas's compiled bits) are mmap'd with `PROT_EXEC`; on a
`noexec` mount the kernel returns `EPERM` and the import dies.

**Fix.** `src/kycai/microsandbox/runtime.py`:

```python
P.WORKDIR: (
    f"rw,size={P.WORKSPACE_BYTES // (1024 * 1024)}m,"
    "nosuid,nodev,exec"          # ← explicit exec
),
```

`/tmp` keeps `noexec` (it's used only for ephemeral text).

**Verify (golden smoke).**

```bash
docker run --rm --network sandbox-egress \
  -e HTTP_PROXY=http://10.42.53.184:3128 -e HTTPS_PROXY=http://10.42.53.184:3128 \
  -e HOME=/workspace -e PIP_CACHE_DIR=/workspace/.pip-cache \
  --memory=2048m --memory-swap=2048m --pids-limit=64 --read-only \
  --tmpfs /workspace:rw,size=2048m,nosuid,nodev,exec \
  --tmpfs /tmp:rw,size=64m,nosuid,nodev,noexec \
  --cpu-period=100000 --cpu-quota=1000 \
  -w /workspace kyc-sandbox:latest sh -c '
    pip install --quiet numpy
    python3 -c "import numpy; print(numpy.__version__)"
  '
# expected: 2.4.4
```

---

## 5. Auto-routing: filename form, force-tool, more iterations

**Symptom.** `Запусти plot_sleep_quality.py` made the bot answer "У
меня нет прямого доступа к запуску micro_run". The auto-router sent
the message to the chat lane (which has `micro_*` tools), but the
LLM refused with text and 0 tool calls.

### 5a. Regex didn't match filename form

`src/kycai/agents/intent_router.py` `_AUTO_EXECUTE_RE` — added a
filename-form clause so naming the file directly routes to execute
mode (without it the regex demanded the literal word «скрипт»):

```
(?:запусти(?:те)?|выполни(?:те)?|прогони)\s+\S+\.(?:py|sh|js|ts|rb|pl|lua|R)\b
(?:run|execute)\s+\S+\.(?:py|sh|js|ts|rb|pl|lua|R)\b
```

### 5b. EXECUTE-ONLY override rewritten

`src/kycai/telegram/handlers.py` — the `extra_system` block injected
when `_route == "execute"` now:

- Whitelists `cloud_read` (was banning all `cloud_*` — too aggressive
  when running a file the user saved to cloud).
- Spells out the priority chain: paste-in-message → file-in-/workspace
  → cloud_read+micro_write → run.
- Tells the LLM to chain install+run in **one** `micro_run`:
  `pip install -q pandas matplotlib && python3 plot.py`. One slow
  tool call instead of 4–6 iterations.
- Lists the forbidden refusal phrases ("не могу запустить", "нет
  прямого доступа", "нет сети", "нет библиотек") as factually wrong
  in this lane.

### 5c. force_tool_use=True for execute route

The prompt-only fix wasn't enough — Stage-5 canary was sending these
to Claude Sonnet 4.6, which kept refusing despite the prompt. So
`src/kycai/telegram/handlers.py` now sets `force = True` whenever
`_route == "execute"`. That makes `agent_loop` send
`tool_choice="required"` on iteration 1, so the LLM **must** invoke
at least one tool — past the refusal reflex.

### 5d. max_iterations 10 → 15

`src/kycai/agents/agent_loop.py` — bumped from 10 to 15. With pip
install at 0.01 CPU taking minutes per package, the
write→run→ImportError→install→run→…  cycle was burning through 10
iterations and hitting `_TIMEOUT_MESSAGE` before converging. The
bigger fix here is the chained `pip install … && python3 …`
guidance in 5b; the iteration bump is belt-and-suspenders.

---

## 6. Stage 5 cloud canary disabled

**Symptom.** Even after every prompt rule + the `force_tool_use`
plumbing, Sonnet still refused. Local kus-reasoning would not.

**Root cause.** `.env` had `CLOUD_ROUTING_ENABLED=true` from the
Stage 5 admin canary (activated 2026-04-24). Combined with admin tid
in `ADMIN_TELEGRAM_IDS` (which `AutoRouterHook` falls back to when
`ROUTER_ADMIN_TIDS` is empty), every kus-reasoning request from
admins was escalated to `or-claude-sonnet-4-6` via OpenRouter.

**Fix.** `.env`: `CLOUD_ROUTING_ENABLED=false`. Recreate
`litellm-proxy` to pick up the env var.

```bash
docker compose up -d --force-recreate litellm-proxy
docker exec kyc-litellm-proxy-1 env | grep CLOUD_ROUTING_ENABLED
# CLOUD_ROUTING_ENABLED=false
```

All traffic now stays on local kus-reasoning (Qwen3.6-35B abliterated
NVFP4 on Alex1 vLLM), which follows the prompts without Sonnet's
"I can't run code" reflex.

**Re-enable when** we have either (a) a stricter cloud model, or (b)
a server-side `tool_choice=required` gate that survives provider
quirks (the bot-side `force_tool_use` lives in `agent_loop` only —
direct LiteLLM callers don't get it).

---

## Files touched

```
src/kycai/agents/system_prompts.py        # cloud nudge + micro nudge
src/kycai/agents/coder_loop.py            # PERSISTENCE — DO NOT LIE
src/kycai/agents/agent_loop.py            # max_iterations 10 → 15
src/kycai/agents/intent_router.py         # _AUTO_EXECUTE_RE filename form
src/kycai/agents/tool_definitions.py      # advertised limits 2.5 GB → 2 GB
src/kycai/microsandbox/profile.py         # network/memory/workspace
src/kycai/microsandbox/runtime.py         # HOME, PIP_*, exec tmpfs
src/kycai/telegram/handlers.py            # EXECUTE-ONLY rewrite + force_tool
tests/unit/test_microsandbox.py             # updated assertions (24/24 pass)
.env                                        # CLOUD_ROUTING_ENABLED=false
```

## How to redeploy from scratch

```bash
# bot picks up code via image rebuild (no bind mount of src/)
docker compose build telegram-bot
docker compose up -d --force-recreate telegram-bot

# litellm-proxy picks up env via .env reload — no rebuild needed
docker compose up -d --force-recreate litellm-proxy

# verify
docker compose ps telegram-bot litellm-proxy
docker exec kyc-telegram-bot-1 python3 -c "
from kycai.microsandbox.runtime import _container_kwargs
kw = _container_kwargs(tid=0)
print(kw['network_mode'], kw['mem_limit']//1024**2, 'MB',
      kw['tmpfs']['/workspace'], 'HOME=', kw['environment']['HOME'])
"
```

## Open follow-ups

- **Stage 5 cloud routing** — left disabled. Re-enabling requires a
  cloud model that respects `tool_choice=required` reliably, OR a
  proxy-level forcing gate.
- **/workspace tmpfs vs disk volume** — current 2 GB tmpfs shares
  the cgroup with the runtime. If users hit OOM, switch to a named
  volume on disk (the `WORKSPACE_VOLUME_PREFIX` constant exists for
  exactly this; runtime `_container_kwargs` would need a `volumes=`
  kwarg added).
- **0.01 CPU baseline** — at this CPU share, `pip install pandas` +
  `pip install matplotlib` together take ~10 minutes. The 30-min
  per-command cap covers it, but UX would jump if we bumped baseline
  to 0.05 CPU (`CPU_BURST_QUOTA` is already defined as 5000 in
  `profile.py` — never wired up).
- **Coder lane → cloud_write** — the `/code` agentic loop still has
  no `cloud_*` tools, so any "save the code to cloud" inside a coder
  turn is impossible. Today's fix forbids the coder from claiming
  it. Long-term: either expose `cloud_write` to the coder or have
  the coder return a sentinel that the next chat-lane turn picks up
  and persists.
