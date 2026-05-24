"""Phase F.1 — cloud intent detectors regression tests.

Bug 2026-04-27 (bad.bat report): the abliterated reasoning model
emitted phantom «☁️ Удалил X из облака» / «☁️ — пусто» plain-text
replies without firing ``cloud_delete`` / ``cloud_list`` tool_calls
when conversation history already contained a similar prior claim.

Phase E.20 / E.22 investigations established that this model
ignores soft prompt rules under conversation-history poisoning.
The fix is mechanical force on iteration 1 — when the user message
matches a cloud-list / cloud-delete intent regex, the agent loop
overrides ``tool_choice`` from ``"auto"`` to a specific tool name
that vLLM Qwen3-XML parser honours unconditionally.

These tests pin the detector contracts so future edits can't
silently regress activation.
"""

from __future__ import annotations

import pytest

from kycai.agents.agent_loop import (
    _is_cloud_delete_intent,
    _storage_intent,
)


# ── _storage_intent — cloud_list activation ──────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        # nominative «моё»
        "покажи моё облако",
        "Покажи мое облако",
        "покажи моё хранилище",
        # locative / instrumental «моём» — Phase F.1 extension to \w+
        "что в моём облаке",
        "что в моём хранилище",
        # bare noun phrase
        "облако",
        "моё облако",
        # «что у меня в …»
        "что у меня в облаке",
        "что у меня в файлах",
        # «что в …» (bare)
        "что в облаке",
        "что в хранилище",
        # English variants
        "show my cloud",
        "show me my cloud",
        "list files",
        "show storage",
    ],
)
def test_storage_intent_matches_cloud_phrasings(text: str) -> None:
    assert _storage_intent(text) == "cloud", (
        f"expected 'cloud' for {text!r}, got {_storage_intent(text)!r}"
    )


@pytest.mark.parametrize(
    "text",
    [
        # vault — not cloud
        "покажи мои заметки",
        "что в моих заметках",
        # generic — not storage
        "как дела",
        "напиши код",
        "переведи на русский",
        # cloud delete — not list
        "удали этот файл",
        "удали из облака plot.py",
        # cloud save — not list
        "залей это в облако",
        "сохрани в облако как plan.docx",
    ],
)
def test_storage_intent_does_not_misfire(text: str) -> None:
    assert _storage_intent(text) != "cloud", (
        f"unexpected cloud match for {text!r}: got {_storage_intent(text)!r}"
    )


# ── _is_cloud_delete_intent — cloud_delete activation ────────────────────


@pytest.mark.parametrize(
    "text",
    [
        # Russian — «удали X из облака»
        "удали sleep_analysis.py из облака",
        "удали Workout_Routine.csv из облака",
        "удали этот файл из облака",
        "снеси sleep_analysis.py из облака",
        "сотри файл из облака",
        "выкинь plot.py из облака",
        # Russian — reverse word order «удали из облака X»
        "удали из облака plot.py",
        "снеси из облака sleep_analysis.py",
        # Russian — bulk cloud ops
        "очисти облако",
        "очисти моё облако",
        "сотри всё из облака",
        # English — «delete X from cloud»
        "delete sleep_analysis.py from cloud",
        "remove plot.py from my cloud",
        "drop file from storage",
        # English — bulk
        "wipe cloud",
        "wipe my cloud",
        "clear my storage",
        # Russian — folder/file noun without «из облака» (bot already
        # listed the cloud surface, user implicitly references it).
        "удали папку archive",
        "Удали папку archive",
        "удали файл sleep_analysis.py",
        "снеси папку backups",
        "сотри директорию old",
        "удали архив all_files.zip",
        # English — same gap.
        "delete the folder archive",
        "remove file plot.py",
        "drop directory tmp",
    ],
)
def test_is_cloud_delete_intent_matches(text: str) -> None:
    assert _is_cloud_delete_intent(text) is True, (
        f"expected cloud_delete match for {text!r}"
    )


@pytest.mark.parametrize(
    "text",
    [
        # vault — must fall through to vault_delete_note
        "удали заметку",
        "удали Note about X",
        "удали мою заметку про погоду",
        # ambiguous «удали этот файл» — without explicit cloud anchor
        # the existing vault_delete path picks it up; tested here to
        # pin that we don't hijack it.
        "удали этот файл",
        # not delete at all
        "покажи моё облако",
        "залей это в облако",
        "как дела",
    ],
)
def test_is_cloud_delete_intent_does_not_misfire(text: str) -> None:
    assert _is_cloud_delete_intent(text) is False, (
        f"unexpected cloud_delete match for {text!r}"
    )
