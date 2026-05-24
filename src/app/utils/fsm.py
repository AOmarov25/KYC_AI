"""Единая логика выхода/отмены из FSM-сценариев."""

CANCEL_PHRASES = ("отмена", "cancel", "назад", "back", "выход", "exit")


def is_cancel_phrase(text: str | None) -> bool:
    """Проверка, что пользователь ввёл фразу отмены (регистронезависимо)."""
    if not text or not text.strip():
        return False
    return text.strip().lower() in CANCEL_PHRASES
