.PHONY: test-all test-unit test-planner-eval test-live smoke eval help

help:
	@echo "Make targets (Phase 6 INT-2 / Phase C.0):"
	@echo "  make test-all          — unit suite + planner eval gate (≥70%)"
	@echo "  make test-unit         — fast mock-only unit suite (no live LLM)"
	@echo "  make test-planner-eval — 20-case planner eval via live LLM (~60s)"
	@echo "  make test-live         — live-API tests (requires credentials)"
	@echo "  make smoke             — Phase 5.5 external ground-truth smoke"
	@echo "  make eval              — Phase 6A 40-query eval (~15 min)"

# Aggregate gate used before shipping: unit tests plus the Phase C.0
# planner-quality eval (20 synthetic cases, ≥70% pass rate required).
# The eval touches the live LiteLLM proxy + kus-chat; skip it with
# ``make test-unit`` if the LLM stack is down and only mock-path
# validation is needed.
test-all: test-unit test-planner-eval

test-unit:
	@echo "Running FULL unit test suite (no filters, excluding @live only)"
	uv run --python 3.14 --with-editable '.[dev]' \
	  --with structlog --with prometheus-client --with ddgs \
	  --with 'httpx[http2]' --with aiohttp_socks --with trafilatura \
	  pytest tests/unit/ -q -m "not live" --no-header

test-planner-eval:
	@echo "Running planner eval (20 cases, min pass rate 70%)"
	bash scripts/run_planner_eval.sh

test-live:
	@echo "Running live-API tests (requires network + credentials)"
	uv run --python 3.14 --with-editable '.[dev]' \
	  --with structlog --with prometheus-client --with ddgs \
	  --with 'httpx[http2]' --with aiohttp_socks --with trafilatura \
	  pytest tests/unit/ -q -m "live"

smoke:
	@echo "Running Phase 5.5 external ground-truth smoke"
	docker cp scripts kyc-telegram-bot-1:/app/scripts
	docker exec kyc-telegram-bot-1 python3 /app/scripts/phase_5_5_smoke.py

eval:
	@echo "Running Phase 6A eval (40 queries, ~15 min)"
	docker exec kyc-telegram-bot-1 python3 -m kycai.eval
