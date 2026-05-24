from __future__ import annotations

import os

import pytest

from kycai.config.settings import get_settings
from kycai.telegram.subscription import _provider_token_for


def test_xtr_requires_empty_provider_token() -> None:
    os.environ["TELEGRAM_PROVIDER_TOKEN"] = ""
    get_settings.cache_clear()
    assert _provider_token_for("XTR") == ""


def test_xtr_rejects_non_empty_provider_token() -> None:
    os.environ["TELEGRAM_PROVIDER_TOKEN"] = "bad"
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="must be empty"):
        _provider_token_for("XTR")
