"""Unit tests for the Phase 20 isolated-chat feature.

Schema-touching tests (real DB JOIN in get_active_chat_flags,
agent_loop tool stripping) live in the post-deploy live smoke.
Here we cover the deterministic bits:

* ``ChatSummary`` carries ``is_isolated`` (default False).
* ``create_chat`` accepts the kwarg.
* ``get_active_chat_flags`` exported from the repository.
* ``/chat isolated`` routes through the same handler as
  ``/chat new`` / ``/chat temp``.
* The /chat help text mentions isolated semantics.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import datetime

import pytest

from kycai.chats.repository import (
    ChatSummary,
    create_chat,
    get_active_chat_flags,
)


def test_chat_summary_default_not_isolated() -> None:
    s = ChatSummary(
        id=uuid.uuid4(), title=None, summary=None,
        message_count=0, last_used_at=datetime.now(),
        is_active=False,
    )
    assert s.is_isolated is False


def test_chat_summary_can_be_isolated() -> None:
    s = ChatSummary(
        id=uuid.uuid4(), title=None, summary=None,
        message_count=0, last_used_at=datetime.now(),
        is_active=True, is_isolated=True,
    )
    assert s.is_isolated is True


def test_chat_summary_can_be_temp_and_isolated() -> None:
    """The two flags are independent."""
    s = ChatSummary(
        id=uuid.uuid4(), title=None, summary=None,
        message_count=0, last_used_at=datetime.now(),
        is_active=False,
        is_temporary=True, is_isolated=True,
    )
    assert s.is_temporary is True
    assert s.is_isolated is True


def test_create_chat_accepts_is_isolated_kwarg() -> None:
    sig = inspect.signature(create_chat)
    assert "is_isolated" in sig.parameters
    assert sig.parameters["is_isolated"].default is False


def test_get_active_chat_flags_signature() -> None:
    """Returns ``(is_temporary, is_isolated)`` for the user's
    active chat — the agent loop's hot-path read."""
    sig = inspect.signature(get_active_chat_flags)
    assert "session" in sig.parameters
    assert "tid" in sig.parameters
    # Return type annotation should be a tuple of two bools.
    assert "tuple" in str(sig.return_annotation).lower()


def test_chat_help_mentions_isolated_semantics() -> None:
    from kycai.telegram.chat_commands import _HELP

    assert "/chat isolated" in _HELP
    assert "🔒" in _HELP
    # Must telegraph that none of the personal contexts apply.
    for kw in ("memory", "vault", "cloud", "контекст"):
        assert kw.lower() in _HELP.lower(), f"missing kw: {kw}"


def test_isolated_subcommand_aliases_recognised() -> None:
    """``/chat iso`` is accepted as a shorthand for
    ``/chat isolated`` in the handler."""
    # We don't call the handler here (it needs aiogram context);
    # just verify the chat_commands module mentions both forms.
    import kycai.telegram.chat_commands as cc

    src = inspect.getsource(cc)
    # The branch should explicitly accept either token.
    assert '"isolated"' in src
    assert '"iso"' in src


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
