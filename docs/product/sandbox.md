# Coder Sandbox

Turns `/code` from single-shot code generation into a **write → run → debug →
answer** agentic loop backed by an ephemeral Linux container.

## What the user sees

```
/code реализуй бинарный поиск в Python и протести на [1,3,5,7,9]

🧠 Планирую…
📝 Пишу код…
🏃 Запускаю в песочнице…
✅ Готово

def binary_search(a, target):
    lo, hi = 0, len(a) - 1
    …

Всё работает: bs([1,3,5,7,9], 5) → 2
```

The status header (`🧠 Планирую… → 🏃 Запускаю… → …`) is an in-place edit of
the reply bubble — the final answer replaces it once the code runs clean.

## Where it's available

| Tier | `/code` sandbox | Exec cap / day |
|---|---|---|
| free | off (single-shot coder only) | 0 |
| pro | on | 100 |
| zeroclaw | on | 500 |
| enterprise | on | ∞ |
| admin | on | ∞ |

The gate is `has_sandbox(plan)` in
[`src/kycai/config/plans.py`](../../src/kycai/config/plans.py).

## Environment inside the sandbox

- **Image** `kyc-sandbox:latest` — Ubuntu 24.04 + python3 / pip / venv +
  nodejs / npm + git + curl + build-essential. ~1 GB.
- **Workdir** `/home/work` (writable). `/tmp` writable as tmpfs (512 MB).
- **Uid** `0` (root) inside. Matching host uid is unprivileged via the
  wider security envelope (seccomp, apparmor, cap-drop, no-new-privs).
- **Egress** only to `45.12.255.56:3128` (Squid proxy on ZeroTier) — which
  in turn allowlists PyPI, NPM, GitHub, Debian/Ubuntu apt, Docker, HF,
  Let's Encrypt, Go modules, crates.io, rubygems.
- **Package caches** shared across all sessions via docker volumes
  `kyc-sandbox-{pip,apt,npm}` → second-time installs skip the network.

## Tool surface the agent uses

Declared in [`src/kycai/tools/sandbox.py`](../../src/kycai/tools/sandbox.py):

| Tool | Purpose |
|---|---|
| `sandbox_write_file(path, content)` | Create or overwrite a file under `/home/work` or `/tmp`. |
| `sandbox_exec(command, timeout_sec)` | Run a shell command. Returns stdout / stderr / exit / duration. |
| `sandbox_read_file(path, max_bytes)` | Read up to 64 KB from a file. |
| `sandbox_install(manager, packages)` | `pip` / `apt` / `npm` install, quota-counted. |

## Fallback to reasoning

If the coder fails **3 consecutive** sandbox execs (compile error, test
failure, bad package name, etc.), the agent loop swaps the model alias
from `kus-coder` to `kus-reasoning` and continues the same conversation.
The switch is invisible in the UI beyond a slight pause.
