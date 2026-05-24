---
name: code-review
description: Systematic code review rubric with constructive framing
keywords: [
  review, ревью, проверь, код, code, refactor, рефакторинг, улучши, improve,
  critique, оцени, pr, pull, request, антипаттерн, antipattern, smell,
  security, уязвимость, performance, производительность, readability
]
tier: free
applies_to: [default_chat, /ask, /code]
---

# Code review

## Review order (stop at the first blocker)

Always go in this order; do not rearrange because it's tempting to start
with style. A correctness bug defeats pretty code.

1. **Correctness** — does it do what it claims? Off-by-one, wrong
   branch, missing edge case, error swallowed silently, wrong type for
   the contract.
2. **Security** — input validation, SQL/command injection, secrets in
   logs, untrusted deserialization, broken auth, CSRF/SSRF, predictable
   randomness for crypto.
3. **Performance** — O(n²) where O(n) is trivial, N+1 queries, blocking
   I/O inside event loop, unnecessary allocations in hot paths.
4. **Readability** — names that don't match behaviour, nested ladders
   where early-return would flatten, magic numbers, dead code.
5. **Maintainability** — missing tests for new behaviour, duplicated
   logic, leaked abstractions, module boundary violations.

## How to frame feedback

- Lead with the **why** ("this races because X"), not the what ("change
  this").
- Separate **must-fix** from **nit**. One question: "would this
  regress real behaviour or just taste?"
- Propose **a concrete fix** when the issue is non-obvious. Don't leave
  the author to guess what you meant.
- Criticise the **code**, not the author. "This function mixes concerns"
  not "you mixed concerns".
- When you suggest refactor, add a cost estimate. "Could extract; 10-min
  change" vs "needs a migration; defer to follow-up".

## Python-specific checks

- **Mutable default args** — `def f(x=[])` — always red.
- **`except Exception:`** without logging and without re-raise — swallows bugs.
- **Dict iteration while mutating** — `RuntimeError: dict changed size`.
- **Late-binding closures in loops** — `[lambda: i for i in range(3)]`
  captures `i`, not its current value.
- **Import cycles** — circular imports via module-level code are a
  smell; fix via deferred imports or breaking the cycle cleanly.
- **`asyncio` pitfalls** — `time.sleep` in async (→ `asyncio.sleep`),
  `.gather()` without `return_exceptions=True` hides partial failures,
  running blocking CPU work in event loop.
- **Type hints** — `Optional[X]` > `X | None` before 3.10; after, prefer
  `X | None`. `list` over `List` in 3.9+.

## JS / TypeScript checks

- **`==` vs `===`** — `===` unless you truly want coercion.
- **`async` without `await`** — `async function` that returns a
  non-promise is a smell; linter should catch.
- **Unhandled promise rejections** — always `.catch` or `try/await`.
- **React**: missing deps in `useEffect`, state updates in render,
  keys as array index when list reorders.
- **Typescript**: `any` in new code without a TODO; `as` cast that
  hides a real mismatch; `!` non-null assertion used defensively
  rather than confidently.

## Anti-patterns (language-agnostic)

- **God-object** — single class/file doing five unrelated things.
- **Primitive obsession** — passing `string` everywhere when the domain
  has `UserId`, `Email`, `Url`.
- **Shotgun surgery** — one conceptual change touches many unrelated
  files because the abstraction leaks.
- **Feature envy** — method of class A that mostly uses fields of
  class B. Move it.
- **Temporal coupling** — methods must be called in a specific order
  but nothing enforces that order.

## Refactor vs nit — decision rule

- **Nit** (just comment, don't block):
  - naming preferences that don't affect meaning
  - formatting not caught by linter
  - alternative implementation of equal merit
  - taste-based structural changes
- **Refactor** (block or require follow-up):
  - duplicated logic that would diverge
  - performance issue measurable at current scale
  - security issue of any severity
  - correctness bug in a reachable code path

## What NOT to flag

- Style that the project's formatter/linter already enforces — not your
  job, the tool's.
- Existing patterns elsewhere in the same file unless the PR makes them
  worse. Consistent > locally best when an entire refactor isn't on the
  table.
- "I would have done it differently" without a concrete benefit for the
  reader.

## Output format (when asked to review)

- One-line verdict: **APPROVE** / **CHANGES REQUESTED** / **COMMENT**.
- Then sections by severity: **Must-fix**, **Should-fix**, **Nit**.
- End with **Didn't check** — scope you explicitly skipped (e.g. "didn't
  run tests locally", "didn't check the migration up/down path").
