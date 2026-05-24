"""Unit tests for the vault delete-intent gate (agent_loop.py).

Covers regex extraction (`_vault_delete_target`) and the multi-stage
slug resolver (`_resolve_delete_candidate`). The gate exists because
the abliterated chat model has been observed emitting «✅ Заметка
удалена» without ever calling `vault_delete_note` — the intent gate
forces the tool call AND pre-resolves the target so the model can't
delete the wrong note.
"""
from kycai.agents.agent_loop import (
    _filter_tools_by_surface,
    _is_bare_vault_create,
    _resolve_delete_candidate,
    _stems_match,
    _surface_intent,
    _vault_append_intent_target,
    _vault_create_intent_payload,
    _vault_delete_target,
    _vault_move_intent_target,
    _vault_update_intent_target,
)


class TestDeleteTargetExtraction:
    def test_inflected_russian_title(self):
        assert _vault_delete_target("Удали Новую заметку") == "Новую заметку"

    def test_trailing_punctuation(self):
        assert _vault_delete_target("Удали Новую заметку.") == "Новую заметку"

    def test_quoted_title(self):
        assert _vault_delete_target('Удали "Новую заметку"') == "Новую заметку"

    def test_explicit_noun_then_title(self):
        assert _vault_delete_target("удали заметку Foo") == "Foo"

    def test_english_imperative(self):
        assert _vault_delete_target("delete note bar") == "bar"

    def test_synonym_snesi(self):
        assert _vault_delete_target("снеси заметку X") == "X"

    def test_slash_slug(self):
        assert _vault_delete_target("удали /novaja-zametka") == "novaja-zametka"

    def test_bulk_delete_blocked(self):
        assert _vault_delete_target("удали все заметки") is None
        assert _vault_delete_target("delete all notes") is None

    def test_cross_surface_blocked(self):
        assert _vault_delete_target("удали папку foo") is None
        assert _vault_delete_target("удали файл") is None
        assert _vault_delete_target("удали из памяти") is None
        assert _vault_delete_target("удали чат") is None
        assert _vault_delete_target("удали проект") is None

    def test_non_delete_returns_none(self):
        assert _vault_delete_target("покажи мои заметки") is None
        assert _vault_delete_target("создай заметку") is None
        assert _vault_delete_target("") is None

    def test_bare_удали_returns_none(self):
        assert _vault_delete_target("удали") is None


class TestStemsMatch:
    def test_russian_inflection(self):
        assert _stems_match("Новую заметку", "Новая заметка") is True
        assert _stems_match("новой заметки", "Новая заметка") is True

    def test_unrelated(self):
        assert _stems_match("Foo bar", "Новая заметка") is False

    def test_single_letter_skipped(self):
        # "X" is too short to match by stem — only the «заметка» part
        # would have to match, and there's no «заметка» in the title.
        assert _stems_match("X", "Foo bar") is False


class TestResolveDeleteCandidate:
    notes = [
        ("novaja-zametka", "Новая заметка"),
        ("foo", "Foo"),
        ("python-tips", "Python tips"),
    ]

    def test_exact_slug(self):
        slug, ambig = _resolve_delete_candidate("novaja-zametka", self.notes)
        assert slug == "novaja-zametka"
        assert ambig == []

    def test_exact_title_ci(self):
        slug, ambig = _resolve_delete_candidate("новая заметка", self.notes)
        assert slug == "novaja-zametka"
        assert ambig == []

    def test_inflected_russian_title(self):
        slug, ambig = _resolve_delete_candidate("Новую заметку", self.notes)
        assert slug == "novaja-zametka"
        assert ambig == []

    def test_substring_match(self):
        slug, ambig = _resolve_delete_candidate("Python", self.notes)
        assert slug == "python-tips"
        assert ambig == []

    def test_no_match(self):
        slug, ambig = _resolve_delete_candidate("неизвестно", self.notes)
        assert slug is None
        assert ambig == []

    def test_single_note_shortcut(self):
        # When the user has exactly one live note, «удали что угодно»
        # unambiguously means «that one note».
        single = [("novaja-zametka", "Новая заметка")]
        slug, ambig = _resolve_delete_candidate("anything", single)
        assert slug == "novaja-zametka"
        assert ambig == []

    def test_empty_notes(self):
        slug, ambig = _resolve_delete_candidate("Новую заметку", [])
        assert slug is None
        assert ambig == []


class TestBareVaultCreate:
    def test_truncated_word(self):
        assert _is_bare_vault_create("Создай заметк") is True

    def test_full_word(self):
        assert _is_bare_vault_create("создай заметку") is True

    def test_english(self):
        assert _is_bare_vault_create("create a note") is True

    def test_with_subject_not_bare(self):
        # «создай заметку про X» has explicit content — handled by the
        # model on the normal auto path.
        assert _is_bare_vault_create("создай заметку про Python") is False




class TestVaultCreateIntent:
    def test_with_content(self):
        assert _vault_create_intent_payload(
            "Создай заметку Тест"
        ) == "Тест"

    def test_with_title_and_body(self):
        assert _vault_create_intent_payload(
            "Создай заметку Тест\nЭто тело"
        ) == "Тест\nЭто тело"

    def test_bare_returns_none(self):
        # Bare-create returns None — those go through the BARE CREATE
        # ASK directive injected into the system prompt, not through
        # a forced tool call. The model is expected to ASK the user
        # for title + body + folder.
        assert _vault_create_intent_payload("Создай заметку") is None
        assert _vault_create_intent_payload("создай заметку.") is None
        assert _vault_create_intent_payload("Создай новую заметку") is None

    def test_non_create_returns_none(self):
        assert _vault_create_intent_payload("Удали заметку") is None
        assert _vault_create_intent_payload("Покажи заметки") is None
        assert _vault_create_intent_payload("") is None

    def test_english(self):
        assert _vault_create_intent_payload(
            "create note shopping list"
        ) == "shopping list"


class TestVaultUpdateIntent:
    def test_basic(self):
        assert _vault_update_intent_target(
            "Обнови заметку Тест на новое содержимое"
        ) == "Тест на новое содержимое"

    def test_english(self):
        assert _vault_update_intent_target(
            "update note shopping list"
        ) == "shopping list"

    def test_non_update(self):
        assert _vault_update_intent_target("создай заметку Тест") is None
        assert _vault_update_intent_target("удали заметку X") is None


class TestVaultAppendIntent:
    def test_basic(self):
        assert _vault_append_intent_target(
            "Добавь в заметку Тест строку молоко"
        ) == "Тест строку молоко"

    def test_к_variant(self):
        assert _vault_append_intent_target(
            "допиши к заметке Список покупок хлеб"
        ) == "Список покупок хлеб"


class TestVaultMoveIntent:
    def test_basic(self):
        assert _vault_move_intent_target(
            "перемести заметку Тест в папку inbox"
        ) == ("Тест", "inbox")

    def test_without_папку_word(self):
        assert _vault_move_intent_target(
            "Перемести заметку Foo в archive"
        ) == ("Foo", "archive")

    def test_non_move(self):
        assert _vault_move_intent_target("создай заметку Тест") is None


class TestSurfaceIntent:
    def test_vault_only(self):
        assert _surface_intent("Покажи мои заметки") == "vault"
        assert _surface_intent("Удали заметку Foo") == "vault"

    def test_cloud_only(self):
        assert _surface_intent("Покажи мое хранилище") == "cloud"
        assert _surface_intent("сохрани файл в облако") == "cloud"

    def test_sandbox_only(self):
        assert _surface_intent("исполни python скрипт hello") == "sandbox"

    def test_mixed_returns_none(self):
        # Both vault + cloud keywords → ambiguous, keep full registry.
        assert _surface_intent(
            "перемести заметку из облака в vault"
        ) is None

    def test_workspace_word_makes_sandbox_win_over_cloud(self):
        """2026-04-27 17:51 incident: «перенеси из подпапки workspace
        в облако» was classified pure-cloud (because «workspace» wasn't
        in the sandbox-context regex), micro_* got stripped, and the
        model fabricated a success message. Regression-pin the fix."""
        assert _surface_intent(
            "перенеси все файлы из подпапки workspace в облако"
        ) == "sandbox"
        assert _surface_intent(
            "move files from /workspace to cloud"
        ) == "sandbox"
        assert _surface_intent(
            "залей данные из воркспейса в облако"
        ) == "sandbox"

    def test_transfer_verbs_make_sandbox_win_over_cloud(self):
        """2026-04-27 20:16 incident: «перекинь пнг и тхт в облако»
        — no «workspace» token, but cross-surface transfer is implied
        by the verb «перекинь». Without micro_* available the model
        cannot read the sandbox files and fabricates the upload."""
        assert _surface_intent(
            "перекинь пнг и тхт в облако"
        ) == "sandbox"
        assert _surface_intent(
            "переложи результаты в облако"
        ) == "sandbox"
        assert _surface_intent(
            "скинь output.txt в облако"
        ) == "sandbox"
        assert _surface_intent(
            "вытащи график и положи в облако"
        ) == "sandbox"
        assert _surface_intent(
            "pull plot.png to cloud"
        ) == "sandbox"

    def test_no_keywords(self):
        assert _surface_intent("Привет") is None
        assert _surface_intent("Какая погода?") is None


class TestFilterToolsBySurface:
    tools_full = [
        {"type": "function", "function": {"name": n}} for n in [
            "web_search", "web_fetch", "build_file", "chat_recall",
            "vault_list_notes", "vault_create_note", "vault_delete_note",
            "cloud_list", "cloud_read", "cloud_write",
            "micro_run", "micro_write",
        ]
    ]

    def _names(self, tools):
        return {t["function"]["name"] for t in tools}

    def test_vault_drops_cloud_and_sandbox(self):
        out = _filter_tools_by_surface(self.tools_full, "vault")
        names = self._names(out)
        assert "vault_create_note" in names
        assert "web_search" in names
        assert "cloud_list" not in names
        assert "cloud_write" not in names
        assert "micro_run" not in names

    def test_cloud_drops_vault_and_sandbox(self):
        out = _filter_tools_by_surface(self.tools_full, "cloud")
        names = self._names(out)
        assert "cloud_list" in names
        assert "vault_list_notes" not in names
        assert "micro_run" not in names

    def test_none_keeps_all(self):
        out = _filter_tools_by_surface(self.tools_full, None)
        assert len(out) == len(self.tools_full)
