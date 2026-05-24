# Chaos / Failure-Injection Tests

Pure-mock tests that exercise the graceful-degradation paths that already exist
in production but had patchy automated coverage.

## Running

```bash
# All chaos tests:
source .venv/bin/activate && python -m pytest tests/chaos/ -v

# One file:
source .venv/bin/activate && python -m pytest tests/chaos/test_chaos_llm_outage.py -v

# Including xfail details:
source .venv/bin/activate && python -m pytest tests/chaos/ -v --tb=short
```

No real network, Redis, LiteLLM proxy, or Telegram token needed.

## What is covered

| File | Scenario | Target production code |
|---|---|---|
| `test_chaos_llm_outage.py` | LLM 500 / timeout / malformed JSON | `agent_loop._GENERIC_LLM_FAILURE` path (line ~476, ~490) |
| `test_chaos_search_all_providers_fail.py` | All 4 search providers throw `httpx.HTTPError` | `search.SearchUnavailable`; `tool_executor.execute_web_search` quota accounting |
| `test_chaos_web_fetch_cascade_fails.py` | trafilatura + crawl4ai + readerlm all fail; agent dedup | `search.FetchUnavailable`; `agent_loop.seen_fetch_urls` dedup |
| `test_chaos_budget_exceeded_midloop.py` | Budget error raised on iteration 3 | `lite_client.BudgetExceededError`; `ai_commands._BUDGET_MESSAGE` |
| `test_chaos_empty_content_triggers_synthesis.py` | Tools ran, LLM returns empty; synthesis retry | `agent_loop.synthesis_retry` block (line ~690); `empty_content_with_tools` fallback |
| `test_chaos_telegram_badrequest_fallback.py` | `TelegramBadRequest` on HTML parse | `streaming.StreamingEditor._edit_current`; `stream_reply._safe_edit` |
| `test_chaos_redis_disconnect.py` | Redis `ConnectionError` on all I/O | `chat.history.load_history`; quota functions; xfail: `handlers.py` gap |

## Known production gaps (xfail tests)

`test_chaos_redis_disconnect.py` marks two tests `xfail`:

- `load_history` in `chat/history.py` has no `try/except` around `redis.get()`. A
  `ConnectionError` propagates to `handlers.py` and the user gets no response.
  **Fix:** wrap the call in `try/except ConnectionError: return []`.

- `append_message` similarly propagates errors rather than silently dropping them.

These xfail tests act as regression guards: if the production code is fixed,
the tests automatically become expected-passes and pytest will report them as
`xpass` (which is fine with `strict=False`).

## Adding a new scenario

1. Create `tests/chaos/test_chaos_<scenario>.py`.
2. Add a module docstring explaining what production path is covered.
3. Use only `unittest.mock` + `tests.fake_redis.FakeRedis` — no real network.
4. Each test function verifies exactly one behaviour.
5. If the production code currently crashes, use:
   ```python
   @pytest.mark.xfail(reason="...", strict=False)
   ```
   and add a `# TODO(gap):` comment at the top of the file.
6. Run `python -m pytest tests/chaos/ -v` and confirm the new test appears.
