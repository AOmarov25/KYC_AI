"""Unit tests for the LLM intent router (stage-1 regex only).

No network calls, no mocks — router is pure Python.
"""

from __future__ import annotations

from kycai.llm.router import IntentResult, route

# ── helpers ───────────────────────────────────────────────────────────────────


def assert_coder(result: IntentResult) -> None:
    assert result.model_role == "coder", f"expected coder, got {result!r}"
    assert result.confidence >= 0.4


def assert_chat(result: IntentResult) -> None:
    assert result.model_role == "chat", f"expected chat, got {result!r}"


# ── chat routing ──────────────────────────────────────────────────────────────


def test_plain_text_routes_to_chat() -> None:
    assert_chat(route("Привет, как дела?"))


def test_greeting_routes_to_chat() -> None:
    assert_chat(route("Hello, how are you today?"))


def test_recipe_question_routes_to_chat() -> None:
    assert_chat(route("Как приготовить борщ?"))


# ── coder routing ─────────────────────────────────────────────────────────────


def test_code_block_routes_to_coder() -> None:
    assert_coder(route("Посмотри на этот код:\n```python\ndef foo(): pass\n```"))


def test_traceback_routes_to_coder() -> None:
    assert_coder(
        route(
            "Traceback (most recent call last):\n"
            "  File 'app.py', line 10\n"
            "TypeError: unsupported operand"
        )
    )


def test_refactor_russian_routes_to_coder() -> None:
    assert_coder(route("Можешь рефакторнуть этот класс?"))


def test_docker_mention_routes_to_coder() -> None:
    assert_coder(route("Почему мой docker контейнер не стартует?"))


def test_fastapi_mention_routes_to_coder() -> None:
    assert_coder(route("Как настроить FastAPI middleware?"))


def test_pytest_mention_routes_to_coder() -> None:
    assert_coder(route("Напиши pytest фикстуру для этого"))


def test_sql_mention_routes_to_coder() -> None:
    assert_coder(route("Оптимизируй этот SQL запрос"))


def test_import_statement_routes_to_coder() -> None:
    assert_coder(route("import pandas as pd\ndf = pd.read_csv('data.csv')"))


def test_def_statement_routes_to_coder() -> None:
    assert_coder(route("def calculate_total(items): return sum(items)"))


def test_multiple_patterns_high_confidence() -> None:
    result = route("```python\nimport fastapi\nTraceback (most recent call last):\n```")
    assert result.model_role == "coder"
    assert result.confidence >= 0.75


# ── result shape ──────────────────────────────────────────────────────────────


def test_result_has_reason() -> None:
    result = route("Привет")
    assert isinstance(result.reason, str)
    assert len(result.reason) > 0


def test_result_confidence_in_range() -> None:
    for msg in ["Привет", "```python\ncode\n```", "docker error traceback"]:
        r = route(msg)
        assert 0.0 <= r.confidence <= 1.0, f"confidence out of range for {msg!r}"


def test_result_is_intent_result_instance() -> None:
    r = route("anything")
    assert isinstance(r, IntentResult)
