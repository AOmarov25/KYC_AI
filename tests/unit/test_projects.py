"""Unit tests for the Phase 17 projects layer.

Schema-touching tests live in the live smoke (need Postgres + the
new ``projects`` table). Here we cover the deterministic bits:

* Plan flag — ``get_projects_max`` per tier.
* Cap-rejection arithmetic / exception shape.
* Imports + router wiring sanity.
"""

from __future__ import annotations

import pytest

from kycai.chats.projects import (
    ProjectNotFound,
    ProjectQuotaExceeded,
    ProjectSummary,
)
from kycai.config.plans import get_projects_max


# ── plan flag ──────────────────────────────────────────────────────────────


def test_projects_max_per_tier_matches_spec() -> None:
    assert get_projects_max("free") == 3
    assert get_projects_max("pro") == 20
    assert get_projects_max("enterprise") == 50
    assert get_projects_max("admin") == -1


def test_projects_max_unknown_falls_back_to_free() -> None:
    assert get_projects_max("totally-not-a-plan") == 3


# ── exception shape ────────────────────────────────────────────────────────


def test_project_quota_exceeded_carries_used_and_cap() -> None:
    exc = ProjectQuotaExceeded(used=3, cap=3)
    assert exc.used == 3
    assert exc.cap == 3
    # Subclass of Exception — handlers should be able to catch.
    assert isinstance(exc, Exception)


def test_project_not_found_is_exception() -> None:
    exc = ProjectNotFound("abc-123")
    assert isinstance(exc, Exception)
    assert "abc-123" in str(exc)


# ── ProjectSummary dataclass ──────────────────────────────────────────────


def test_project_summary_is_frozen() -> None:
    import uuid
    from datetime import datetime

    s = ProjectSummary(
        id=uuid.uuid4(), name="X", chat_count=2,
        is_active=True, created_at=datetime.now(),
    )
    with pytest.raises(Exception):
        s.name = "Y"   # type: ignore[misc]


# ── imports + router wiring ────────────────────────────────────────────────


def test_project_router_creates_cleanly() -> None:
    from kycai.telegram.project_commands import create_project_router

    router = create_project_router()
    assert router.name == "project"


def test_chat_repository_imports_after_phase17() -> None:
    """Smoke: the chat repo should still import after the
    Phase 17 edits (project_filter logic in list_chats /
    recall_search, ``project_id`` kwarg on create_chat)."""
    from kycai.chats.repository import (
        ChatNotFound,
        ChatQuotaExceeded,
        ChatSummary,
        create_chat,
        list_chats,
        recall_search,
    )

    # Sentinels we expect to remain stable.
    assert ChatNotFound is not None
    assert ChatQuotaExceeded is not None
    assert ChatSummary is not None
    assert callable(create_chat)
    assert callable(list_chats)
    assert callable(recall_search)


def test_create_chat_accepts_project_id_kwarg() -> None:
    """Phase 17: signature gained an optional project_id kwarg with
    a sentinel default (``...``) meaning "inherit active project"."""
    import inspect

    from kycai.chats.repository import create_chat

    sig = inspect.signature(create_chat)
    assert "project_id" in sig.parameters
    # Default is the Ellipsis sentinel → "inherit".
    default = sig.parameters["project_id"].default
    assert default is ...


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
