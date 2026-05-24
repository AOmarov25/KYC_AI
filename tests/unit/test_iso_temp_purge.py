"""Unit tests for the Phase 21 follow-ups:
* ``/chat tempiso`` combo (both flags set)
* ``recall_search`` excludes isolated chats
* ``hard_delete_project`` exported

Schema-touching SQL bits (recall FTS, hard-delete cascade) live
in the post-deploy live smoke. Here we cover deterministic bits.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import datetime

import pytest

from kycai.chats.projects import hard_delete_project
from kycai.chats.repository import ChatSummary, recall_search


def test_hard_delete_project_signature() -> None:
    """``hard_delete_project(session, tid, project_id)`` exists and
    is callable. Used by ``/project purge``."""
    sig = inspect.signature(hard_delete_project)
    assert "session" in sig.parameters
    assert "tid" in sig.parameters
    assert "project_id" in sig.parameters


def test_chat_summary_can_carry_both_flags() -> None:
    """A combo ``tempiso`` chat is a normal ``ChatSummary`` with
    both flags True — they remain orthogonal."""
    s = ChatSummary(
        id=uuid.uuid4(), title="combo", summary=None,
        message_count=0, last_used_at=datetime.now(),
        is_active=True, is_temporary=True, is_isolated=True,
    )
    assert s.is_temporary is True
    assert s.is_isolated is True


def test_chat_help_lists_tempiso_and_purge() -> None:
    from kycai.telegram.chat_commands import _HELP

    assert "/chat tempiso" in _HELP
    assert "🔒⏱" in _HELP
    assert "/chat purge" in _HELP
    assert "безвозвратно" in _HELP.lower()


def test_project_help_lists_purge() -> None:
    from kycai.telegram.project_commands import _HELP

    assert "/project purge" in _HELP
    assert "безвозвратно" in _HELP.lower()


def test_recall_search_filters_isolated_in_sql() -> None:
    """The SQL FTS query must include the
    ``uc.is_isolated = FALSE`` filter so isolated chats never
    leak into recall results regardless of which scope kicked it
    off."""
    src = inspect.getsource(recall_search)
    # Both filters that enforce the guarantee must be present.
    assert "is_isolated.is_(False)" in src
    assert "uc.is_isolated = FALSE" in src


def test_chat_create_accepts_both_flags_kwarg() -> None:
    """The combo path passes ``is_temporary=True`` AND
    ``is_isolated=True`` to ``create_chat``. Verify both kwargs
    exist on the signature with their default of False."""
    from kycai.chats.repository import create_chat

    sig = inspect.signature(create_chat)
    assert sig.parameters["is_temporary"].default is False
    assert sig.parameters["is_isolated"].default is False


def test_tempiso_subcommand_aliases_in_handler() -> None:
    """Handler must accept both ``tempiso`` and ``isotemp``
    spellings."""
    import kycai.telegram.chat_commands as cc

    src = inspect.getsource(cc)
    assert '"tempiso"' in src
    assert '"isotemp"' in src


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
