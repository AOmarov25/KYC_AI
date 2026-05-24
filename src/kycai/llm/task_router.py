"""Task-type router for model selection (simple/code/multimodal)."""

from __future__ import annotations

import re
from typing import Literal

TaskType = Literal["simple_qa", "code_analysis", "multimodal_vision"]

_CODE_HINTS = re.compile(
    r"```|\b(traceback|exception|bug|debug|refactor|pytest|docker|kubernetes|k8s|sql|fastapi)\b",
    re.IGNORECASE,
)
_VISION_HINTS = re.compile(
    r"\b(image|photo|screenshot|ocr|pdf|diagram|scan|table|extract text)\b",
    re.IGNORECASE,
)


def detect_task_type(text: str, *, has_file: bool = False) -> TaskType:
    """Classify request into task type for model routing."""
    if has_file or _VISION_HINTS.search(text):
        return "multimodal_vision"
    if _CODE_HINTS.search(text):
        return "code_analysis"
    return "simple_qa"
