"""Unit tests for the Phase 19 temporary-chat feature.

Schema-touching tests (hard-delete cascade, switch flow with the
real DB) live in the post-deploy live smoke. Here we cover:

* ChatSummary carries the new ``is_temporary`` field (default False).
* ``create_chat`` accepts the kwarg.
* ``hard_delete_chat`` exported from the repository.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import datetime

import pytest

from kycai.chats.repository import (
    ChatSummary,
    create_chat,
    hard_delete_chat,
)


def test_chat_summary_default_is_not_temporary() -> None:
    s = ChatSummary(
        id=uuid.uuid4(), title="x", summary=None,
        message_count=0, last_used_at=datetime.now(),
        is_active=False,
    )
    assert s.is_temporary is False


def test_chat_summary_can_be_flagged_temp() -> None:
    s = ChatSummary(
        id=uuid.uuid4(), title="x", summary=None,
        message_count=0, last_used_at=datetime.now(),
        is_active=True, is_temporary=True,
    )
    assert s.is_temporary is True
    assert s.is_active is True


def test_create_chat_accepts_is_temporary_kwarg() -> None:
    sig = inspect.signature(create_chat)
    assert "is_temporary" in sig.parameters
    assert sig.parameters["is_temporary"].default is False


def test_hard_delete_chat_is_exported() -> None:
    assert callable(hard_delete_chat)
    sig = inspect.signature(hard_delete_chat)
    # session, chat_id
    assert "session" in sig.parameters
    assert "chat_id" in sig.parameters


def test_chat_summary_is_frozen() -> None:
    s = ChatSummary(
        id=uuid.uuid4(), title="x", summary=None,
        message_count=0, last_used_at=datetime.now(),
        is_active=False,
    )
    with pytest.raises(Exception):
        s.is_temporary = True   # type: ignore[misc]


def test_temp_chat_help_mentions_no_auto_save() -> None:
    """The /chat help text must telegraph the no-auto-save
    semantics so users don't expect their temp-chat content to
    persist."""
    from kycai.telegram.chat_commands import _HELP

    assert "/chat temp" in _HELP
    assert "временный" in _HELP.lower() or "temp" in _HELP.lower()
    # Must mention the no-auto-save behaviour for /memory + vault + cloud.
    assert "memory" in _HELP.lower()
    assert "vault" in _HELP.lower()
    assert "cloud" in _HELP.lower()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
