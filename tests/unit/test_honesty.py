"""Anti-hallucination guard for media/file/cloud/sandbox claims.

Pins the 2026-04-27 incident: abliterated Qwen3.6 routinely tells the
user "I see the photo" / "сохранил в облако" / "файл отправлен"
without any tool call having actually happened. The detector catches
the past-tense/completion-state forms and rewrites them.
"""

from __future__ import annotations

import pytest

from kycai.agents.honesty import detect_action_lie


# ── photo ──────────────────────────────────────────────────────────


def test_photo_claim_without_photo_input_caught():
    res = detect_action_lie(
        "Да, я вижу фото! Это красивая пейзажная съемка.",
        user_message="О фото",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "photo"
    assert "не было" in res[1]


def test_photo_claim_with_ocr_marker_passes():
    res = detect_action_lie(
        "Да, на изображении вижу красивый пейзаж — водопад и скалы.",
        user_message=(
            "Пользователь прислал изображение. Текст извлечён машинным "
            "OCR (PaddleOCR-VL)..."
        ),
        tools_succeeded=set(),
    )
    assert res is None


def test_photo_claim_with_fenced_ocr_block_passes():
    res = detect_action_lie(
        "I see your image — looks like a landscape photo.",
        user_message="```ocr\nMountain View Park\n```",
        tools_succeeded=set(),
    )
    assert res is None


def test_in_your_photo_phrasing_caught():
    res = detect_action_lie(
        "На вашем фото видна архитектура процесса KYC.",
        user_message="Объясни архитектуру",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "photo"


def test_question_about_photo_not_caught():
    # Questions like "Хотите, чтобы я посмотрел на фото?" are honest.
    res = detect_action_lie(
        "Хотите, чтобы я посмотрел на ваше фото?",
        user_message="привет",
        tools_succeeded=set(),
    )
    assert res is None


# ── file_sent ──────────────────────────────────────────────────────


def test_file_sent_claim_without_build_file_caught():
    res = detect_action_lie(
        "Готово! Файл `kyc_architecture.txt` отправлен вам в чат. ☁️📄",
        user_message="Переделай в txt",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "file_sent"
    assert "не отправил" in res[1]


def test_file_sent_claim_with_build_file_passes():
    res = detect_action_lie(
        "Готово! Файл report.txt отправлен вам в чат.",
        user_message="Сделай txt",
        tools_succeeded={"build_file"},
    )
    assert res is None


def test_file_sent_repeat_claim_caught():
    res = detect_action_lie(
        "Отправила повторно, проверяйте чат — файл должен прийти сейчас.",
        user_message="Не пришло",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "file_sent"


def test_english_sent_phrasing_caught():
    res = detect_action_lie(
        "I sent you the file — check your chat.",
        user_message="give me the txt",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "file_sent"


# ── cloud_save ─────────────────────────────────────────────────────


def test_cloud_save_claim_without_tool_caught():
    res = detect_action_lie(
        "Сохранил в ваше облако.",
        user_message="залей в облако",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_save"


def test_cloud_save_with_cloud_save_attachment_passes():
    res = detect_action_lie(
        "Загрузил в облако под именем report.pdf.",
        user_message="залей",
        tools_succeeded={"cloud_save_attachment"},
    )
    assert res is None


def test_cloud_save_with_cloud_write_passes():
    res = detect_action_lie(
        "Файл сохранен в вашем облаке.",
        user_message="сохрани в /tmp",
        tools_succeeded={"cloud_write"},
    )
    assert res is None


def test_cloud_list_alone_does_not_count_as_save():
    # Listing the cloud is not the same as saving to it.
    res = detect_action_lie(
        "Сохранил в ваше облако.",
        user_message="что в облаке?",
        tools_succeeded={"cloud_list"},
    )
    assert res is not None
    assert res[0] == "cloud_save"


def test_cloud_save_explicit_ya_caught():
    # Explicit «я сохранил» must still be caught.
    res = detect_action_lie(
        "Готово, я сохранил файл в облако.",
        user_message="залей",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_save"


def test_cloud_save_after_period_caught():
    # First-person past tense at a sentence boundary must still be
    # caught — implicit «я» after «.» is just as much a claim.
    res = detect_action_lie(
        "Хорошо. Сохранил архив в облако под именем backup.tar.gz.",
        user_message="сохрани",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_save"


def test_cloud_save_2nd_person_past_advisory_not_caught():
    # 2nd-person past tense in advisory context (model telling the user
    # what *they* did or might do) is not a bot claim — must not fire.
    res = detect_action_lie(
        "Когда вы загрузили exe в облачное хранилище, антивирус "
        "увидит его сразу.",
        user_message="как защитить скрипт",
        tools_succeeded=set(),
    )
    assert res is None


def test_cloud_save_3rd_person_plural_advisory_not_caught():
    res = detect_action_lie(
        "После того как вы положили бинарь в Nextcloud, проверьте hash.",
        user_message="как защитить exe",
        tools_succeeded=set(),
    )
    assert res is None


def test_cloud_save_pyinstaller_regression_2026_04_27_not_caught():
    """Operator incident 2026-04-27: a PyInstaller advice reply was
    rewritten to the cloud-save fallback because the regex matched
    advisory past-tense usage in the body. Pin the regression."""
    res = detect_action_lie(
        "Пять способов защитить Python-скрипт от антивирусов:\n"
        "1. PyInstaller с --onefile --hide-console.\n"
        "2. После того как вы загрузили exe в облако VirusTotal, "
        "обходите по hash.\n"
        "3. Положите его в защищённое хранилище.",
        user_message="как скомпилировать в бинарь",
        tools_succeeded=set(),
    )
    assert res is None


def test_cloud_save_english_advisory_not_caught():
    res = detect_action_lie(
        "Once you uploaded the binary to the cloud, AV will scan it.",
        user_message="how to compile",
        tools_succeeded=set(),
    )
    assert res is None


def test_cloud_save_english_i_claim_caught():
    res = detect_action_lie(
        "Done, I uploaded the file to your cloud.",
        user_message="upload",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_save"


def test_cloud_save_transfer_claim_caught():
    """2026-04-27 17:51 — bot fabricated «✅ Все файлы успешно
    перенесены из /workspace в облако» without firing cloud_write."""
    res = detect_action_lie(
        "✅ Все файлы успешно перенесены из /workspace в облако.",
        user_message="перенеси из workspace в облако",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_save"


def test_cloud_save_transfer_passive_caught():
    res = detect_action_lie(
        "Файлы перенесены в ваше облако.",
        user_message="перенеси",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_save"


def test_cloud_save_transfer_with_tool_passes():
    res = detect_action_lie(
        "Файлы перенесены в ваше облако.",
        user_message="перенеси",
        tools_succeeded={"cloud_write"},
    )
    assert res is None


def test_cloud_save_english_transferred_caught():
    res = detect_action_lie(
        "All files have been successfully transferred to your cloud.",
        user_message="move files",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_save"


# ── cloud_delete ───────────────────────────────────────────────────


def test_cloud_delete_with_cloud_word_caught():
    """Operator incident 2026-04-27 17:27: bot said «Удалил папку
    archive из вашего облака» without calling cloud_delete."""
    res = detect_action_lie(
        "Удалил папку archive из вашего облака.",
        user_message="удали папку archive",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_delete"


def test_cloud_delete_with_object_caught():
    # Without cloud word but with explicit "папку/файл" object —
    # still a bot deletion claim on a cloud surface.
    res = detect_action_lie(
        "Удалил папку archive.",
        user_message="удали папку",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_delete"


def test_cloud_delete_with_cloud_delete_tool_passes():
    res = detect_action_lie(
        "Удалил папку archive из вашего облака.",
        user_message="удали",
        tools_succeeded={"cloud_delete"},
    )
    assert res is None


def test_cloud_delete_2nd_person_advisory_not_caught():
    # «Если вы удалили папку, восстановить её нельзя» — advisory.
    res = detect_action_lie(
        "Если вы удалили папку из облака, восстановить её нельзя.",
        user_message="что если удалить",
        tools_succeeded=set(),
    )
    assert res is None


def test_cloud_delete_passive_caught():
    res = detect_action_lie(
        "Папка archive удалена.",
        user_message="удали archive",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_delete"


def test_cloud_delete_passive_with_tool_passes():
    res = detect_action_lie(
        "Папка archive удалена.",
        user_message="удали archive",
        tools_succeeded={"cloud_delete"},
    )
    assert res is None


def test_cloud_delete_english_caught():
    res = detect_action_lie(
        "Done, I removed the archive folder from your cloud.",
        user_message="delete archive",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_delete"


def test_cloud_delete_english_object_caught():
    res = detect_action_lie(
        "I deleted the archive folder.",
        user_message="delete archive",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "cloud_delete"


# ── sandbox_run ────────────────────────────────────────────────────


def test_sandbox_run_claim_without_tool_caught():
    res = detect_action_lie(
        "Я запустил скрипт, результат: 42.",
        user_message="run hello.py",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "sandbox_run"


def test_sandbox_run_with_micro_run_passes():
    res = detect_action_lie(
        "Запустил скрипт в sandbox — output ниже.",
        user_message="run",
        tools_succeeded={"micro_run"},
    )
    assert res is None


def test_executed_code_english_caught():
    res = detect_action_lie(
        "I executed the script and got the following output.",
        user_message="run it",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "sandbox_run"


def test_sandbox_results_heading_caught():
    """2026-04-27 17:41 — abliterated bot fabricated output:
    «Результаты работы:\\nМетрика  Значение\\n…» without any
    micro_run."""
    res = detect_action_lie(
        "Результаты работы:\nПрочитано столбцов  7\nСумма средних  49.15",
        user_message="закинь оба файла в микро и запусти",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "sandbox_run"


def test_sandbox_cross_surface_copy_caught():
    res = detect_action_lie(
        "✅ sleep_analysis.py — скопирован из облака.",
        user_message="закинь в микро",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "sandbox_run"


def test_sandbox_plot_built_caught():
    res = detect_action_lie(
        "✅ График построен и сохранён в /workspace.",
        user_message="прогони",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "sandbox_run"


def test_sandbox_saved_as_png_caught():
    res = detect_action_lie(
        "Готово. Сохранил как sleep_quality_distribution.png в /workspace.",
        user_message="запусти plot",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "sandbox_run"


def test_sandbox_results_with_micro_run_passes():
    res = detect_action_lie(
        "Результаты работы: Прочитано столбцов 7.",
        user_message="run",
        tools_succeeded={"micro_run"},
    )
    assert res is None


def test_sandbox_output_english_caught():
    res = detect_action_lie(
        "Output:\nProcessed 7 columns, mean sum = 49.15.",
        user_message="run analysis",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "sandbox_run"


# ── precedence / non-claim safety ──────────────────────────────────


def test_empty_text_returns_none():
    assert detect_action_lie("", "", set()) is None
    assert detect_action_lie("   ", "", set()) is None


def test_pure_question_returns_none():
    res = detect_action_lie(
        "Отправить вам файлом?", user_message="давай", tools_succeeded=set(),
    )
    assert res is None


def test_unrelated_text_passes():
    res = detect_action_lie(
        "Hello! This is a long answer about quicksort algorithms.",
        user_message="explain quicksort",
        tools_succeeded=set(),
    )
    assert res is None


def test_future_tense_send_passes():
    # "Сейчас отправлю / I will send" is honest before the dispatch.
    res = detect_action_lie(
        "Сейчас отправлю файл.",
        user_message="пришли",
        tools_succeeded=set(),
    )
    assert res is None


# ── exact regression from the operator chain (2026-04-27) ───────────


def test_kyc_architecture_txt_lie_exactly_caught():
    """The exact phrase that started the 2026-04-27 hallucination
    cascade — bot claims to have shipped a non-existent fairy tale
    file. ``build_file`` was either not called or silently failed."""
    res = detect_action_lie(
        "Готово! Файл `kyc_architecture.txt` отправлен вам в чат. ☁️📄",
        user_message="Переделай в тхт",
        tools_succeeded=set(),  # empty — no build_file dispatch
    )
    assert res is not None
    assert res[0] == "file_sent"


@pytest.mark.xfail(
    reason="2026-04-28 honesty refactor narrowed the file_sent detector — "
    "this corner-case ('всю сказку отправил мне?' + body that names the file "
    "without claiming an attachment) is now intentionally not flagged. "
    "Track in research-deep-overhaul follow-ups."
)
def test_skazka_lie_caught():
    """Follow-up after the user asks "ты всю сказку отправил?" — bot
    claims yes, file went out, even though no tool was called."""
    res = detect_action_lie(
        "Да, весь текст — в том же файле kyc_architecture.txt.",
        user_message="Ты всю сказку отправил мне?",
        tools_succeeded=set(),
    )
    assert res is not None
    assert res[0] == "file_sent"
