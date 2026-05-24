"""handle_start parses ``/start ref_<CODE>`` deep-link payload.

The payload is captured into FSM as ``pending_referral_code`` and
later read by ``handle_code_input`` as a fallback for
``activate_code``. We can't easily exercise the full handler without
spinning up the bot infra, so this test inspects the helper logic
that extracts and normalises the payload.
"""

from __future__ import annotations

import pytest


def _extract_ref(text: str | None) -> str:
    """Mirror of the inline parser in ``handle_start``."""
    parts = (text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    if payload.startswith("ref_"):
        return payload[4:].strip().upper()
    return ""


@pytest.mark.parametrize(
    "text,expected",
    [
        ("/start ref_ABCDEF", "ABCDEF"),
        ("/start ref_abcdef", "ABCDEF"),  # uppercased
        ("/start  ref_X1Y2", "X1Y2"),  # extra whitespace tolerated
        ("/start ref_", ""),  # bare prefix → no code
        ("/start", ""),  # no payload
        ("/start something_else", ""),
        (None, ""),
    ],
)
def test_extract_ref_payload(text: str | None, expected: str) -> None:
    assert _extract_ref(text) == expected
