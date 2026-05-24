"""Tests for the extended ``classify_code_route`` regex (coder lane).

The previous Apr 25 regex missed phrasings like «Напиши и отдебаж код,
который …» — the verb cascade («Напиши и отдебаж») put a non-noun
between «напиши» and «код», and the truncated «отдебаж» wasn't
matched without the trailing «ь/ьте». This test suite locks in the
2026-04-26 expansion so future tweaks don't silently regress.
"""
from __future__ import annotations

from kycai.agents.intent_router import classify_code_route


class TestExtendedCoderIntent:
    def test_napishi_i_otdebaj(self):
        assert classify_code_route(
            "Напиши и отдебаж код, который построит распределение"
        ) == "coder"

    def test_kod_kotoryj(self):
        assert classify_code_route("Напиши код, который читает CSV") == "coder"
        assert classify_code_route("Скрипт, который рисует график") == "coder"
        assert classify_code_route("Программа, чтобы посчитать X") == "coder"

    def test_otdebaj_truncated(self):
        assert classify_code_route("отдебажь это") == "coder"
        assert classify_code_route("отдебаж этот код") == "coder"
        assert classify_code_route("отдебажить функцию") == "coder"

    def test_napishi_with_intermediates(self):
        assert classify_code_route("Напиши на питоне скрипт") == "coder"
        assert classify_code_route("Напиши мне быстрый код") == "coder"

    def test_vault_intents_not_routed_as_coder(self):
        # Vault CRUD must NOT be misrouted to coder.
        assert classify_code_route("Покажи мои заметки") == "chat"
        assert classify_code_route("Создай заметку") == "chat"
        assert classify_code_route("Удали заметку Foo") == "chat"

    def test_english_extended(self):
        assert classify_code_route("debug this code please") == "coder"
        assert classify_code_route("write a function that calculates X") == "coder"
        assert classify_code_route("code that reads CSV") == "coder"

    def test_neutral_chat_stays_chat(self):
        assert classify_code_route("Какая сегодня погода?") == "chat"
        assert classify_code_route("Привет, как дела?") == "chat"
        assert classify_code_route("Расскажи про Java") == "chat"
