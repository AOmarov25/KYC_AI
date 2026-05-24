"""Multimodal adapter request normalizer (vision + OCR-ready)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def build_vision_payload(*, prompt: str, file_path: str) -> dict[str, Any]:
    """Prepare generic payload for vision/OCR model endpoints.

    secure-by-default: path is normalized and must exist.
    """
    p = Path(file_path).expanduser().resolve()
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(file_path)
    return {
        "task": "multimodal_vision",
        "prompt": prompt,
        "file_path": str(p),
        "filename": p.name,
    }
