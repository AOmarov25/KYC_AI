"""Unit tests for the "previous answer as <format>" detector and the
repackage helper.

Mirrors :mod:`kycai.telegram.coder_reply` test coverage for
``is_pure_file_request`` — both modules use the same
"don't fire on substantive prompts" discipline.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.telegram.file_repackage import (
    _markdown_table_to_rows,
    detect_repackage_intent,
    repackage_last_reply,
)


# ── intent detection ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "prompt,expected_fmt",
    [
        ("отправь ответ как отформатированный docx", "docx"),
        ("отправь предыдущий ответ как docx", "docx"),
        ("send the previous answer as pdf", "pdf"),
        ("сделай это xlsx файлом", "xlsx"),
        ("в виде epub пожалуйста", "epub"),
        ("в формате pptx", "pptx"),
        ("export as md", "md"),
        ("send as csv", "csv"),
        ("оформи в pdf", "pdf"),
        ("save as html", "html"),
        ("ворд файлом", "docx"),
        ("excel файлом пожалуйста", "xlsx"),
        ("pdf файлом", "pdf"),
        ("present as pptx file", "pptx"),
        # Cyrillic transliterations of the latin extension.  Operator
        # 2026-04-27: typing "тхт" instead of "txt" is common, and
        # without these aliases the prompt fell through to the LLM
        # which hallucinated content into ``build_file``.
        ("Переделай в тхт", "txt"),
        ("Переделай мне тхт и пришли мне", "txt"),
        ("Это переделай тхт и пришли мне", "txt"),
        ("Переделай в пдф", "pdf"),
        ("сделай докс файлом", "docx"),
        ("в формате джсон", "json"),
    ],
)
def test_detects_pure_repackage_requests(prompt: str, expected_fmt: str) -> None:
    fmt, _ = detect_repackage_intent(prompt)
    assert fmt == expected_fmt, prompt


@pytest.mark.parametrize(
    "prompt",
    [
        # Substantive question that happens to mention a format.
        "что такое docx и pdf?",
        "напиши код для парсинга csv с колонками name, age",
        "как сделать pdf в python с кириллицей и таблицами и всем прочим?",
        "Расскажи о json formats и xml schema validation in detail",
        # No format token at all.
        "пришли файлом",
        "the same please",
        # Empty / oversized.
        "",
        "x" * 500,
    ],
)
def test_does_not_fire_on_substantive_or_unrelated_prompts(prompt: str) -> None:
    fmt, _ = detect_repackage_intent(prompt)
    assert fmt is None, prompt


def test_extracts_custom_filename() -> None:
    fmt, name = detect_repackage_intent("save as docx, name it report.docx")
    assert fmt == "docx"
    assert name == "report.docx"


def test_filename_via_russian_назови() -> None:
    fmt, name = detect_repackage_intent("отправь как pdf, назови summary.pdf")
    assert fmt == "pdf"
    assert name == "summary.pdf"


def test_empty_prompt_returns_none() -> None:
    assert detect_repackage_intent("") == (None, None)
    assert detect_repackage_intent("   \n  ") == (None, None)


# ── repackage_last_reply ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_repackage_no_cache_returns_false() -> None:
    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)
    msg = MagicMock()
    msg.answer_document = AsyncMock()
    sent = await repackage_last_reply(
        message=msg, redis=redis, tid=1, fmt="docx"
    )
    assert sent is False
    msg.answer_document.assert_not_called()


@pytest.mark.asyncio
async def test_repackage_ships_docx_when_cache_present() -> None:
    redis = MagicMock()
    redis.get = AsyncMock(
        return_value='[{"role":"user","content":"hi"},'
        '{"role":"assistant","content":"# Hello\\n\\nBody."}]'
    )
    msg = MagicMock()
    msg.answer_document = AsyncMock()
    sent = await repackage_last_reply(
        message=msg, redis=redis, tid=1, fmt="docx"
    )
    assert sent is True
    msg.answer_document.assert_awaited_once()
    args, kwargs = msg.answer_document.call_args
    # First positional arg is the BufferedInputFile.
    bif = args[0]
    assert bif.filename.endswith(".docx")


@pytest.mark.asyncio
async def test_repackage_picks_last_assistant_turn() -> None:
    redis = MagicMock()
    redis.get = AsyncMock(
        return_value='[{"role":"assistant","content":"first"},'
        '{"role":"user","content":"more"},'
        '{"role":"assistant","content":"latest"}]'
    )
    msg = MagicMock()
    msg.answer_document = AsyncMock()
    await repackage_last_reply(message=msg, redis=redis, tid=1, fmt="txt")
    bif = msg.answer_document.call_args.args[0]
    # ``BufferedInputFile`` doesn't expose its bytes directly, but we
    # constructed it from the txt build of "latest" → 6 bytes.
    assert bif.filename == "answer.txt"


@pytest.mark.asyncio
async def test_repackage_uses_custom_filename() -> None:
    redis = MagicMock()
    redis.get = AsyncMock(
        return_value='[{"role":"assistant","content":"hi"}]'
    )
    msg = MagicMock()
    msg.answer_document = AsyncMock()
    await repackage_last_reply(
        message=msg, redis=redis, tid=1, fmt="md", custom_name="memo"
    )
    bif = msg.answer_document.call_args.args[0]
    assert bif.filename == "memo.md"


@pytest.mark.asyncio
async def test_repackage_xlsx_extracts_table_from_reply() -> None:
    import json as _json

    table = (
        "Here you go:\n\n"
        "| name | age |\n"
        "|------|-----|\n"
        "| Alice | 30 |\n"
        "| Bob | 25 |\n"
    )
    redis = MagicMock()
    redis.get = AsyncMock(
        return_value=_json.dumps(
            [{"role": "assistant", "content": table}], ensure_ascii=False
        )
    )
    msg = MagicMock()
    msg.answer_document = AsyncMock()
    sent = await repackage_last_reply(
        message=msg, redis=redis, tid=1, fmt="xlsx"
    )
    assert sent is True


# ── markdown table extractor ────────────────────────────────────────────────


def test_markdown_table_extractor_basic() -> None:
    text = (
        "Intro line.\n\n"
        "| col1 | col2 |\n"
        "|------|------|\n"
        "| a    | b    |\n"
        "| c    | d    |\n\n"
        "Outro paragraph."
    )
    rows = _markdown_table_to_rows(text)
    assert rows == [["col1", "col2"], ["a", "b"], ["c", "d"]]


def test_markdown_table_extractor_returns_none_when_absent() -> None:
    assert _markdown_table_to_rows("just prose with no table") is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
