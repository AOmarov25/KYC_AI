"""Unit tests for the Phase 22 follow-ups:
* merge_projects (signature, exports)
* move_chat (signature, exports)
* set_chat_type (signature, exports)
* /chat help mentions move + type
* /project help mentions merge

Schema-touching paths (cascade, FK validation) live in the
post-deploy live smoke.
"""

from __future__ import annotations

import inspect

import pytest


def test_merge_projects_signature() -> None:
    from kycai.chats.projects import merge_projects

    sig = inspect.signature(merge_projects)
    # session, tid + keyword-only source_id, target_id
    assert "session" in sig.parameters
    assert "tid" in sig.parameters
    assert "source_id" in sig.parameters
    assert "target_id" in sig.parameters


def test_move_chat_signature() -> None:
    from kycai.chats.repository import move_chat

    sig = inspect.signature(move_chat)
    assert "session" in sig.parameters
    assert "tid" in sig.parameters
    assert "chat_id" in sig.parameters
    assert "target_project_id" in sig.parameters


def test_set_chat_type_signature() -> None:
    from kycai.chats.repository import set_chat_type

    sig = inspect.signature(set_chat_type)
    assert "session" in sig.parameters
    assert "tid" in sig.parameters
    assert "chat_id" in sig.parameters
    assert "is_temporary" in sig.parameters
    assert "is_isolated" in sig.parameters


def test_chat_help_mentions_move_and_type() -> None:
    from kycai.telegram.chat_commands import _HELP

    assert "/chat move" in _HELP
    assert "/chat type" in _HELP
    assert "следующего сообщения" in _HELP.lower()


def test_project_help_mentions_merge() -> None:
    from kycai.telegram.project_commands import _HELP

    assert "/project merge" in _HELP


def test_chat_type_handler_recognises_all_4_kinds() -> None:
    """Handler must accept normal / temp / iso / tempiso plus
    aliases (isolated, isotemp)."""
    import kycai.telegram.chat_commands as cc

    src = inspect.getsource(cc)
    # The type_map keys.
    for kind in ("normal", "temp", "iso", "isolated", "tempiso", "isotemp"):
        assert f'"{kind}"' in src, f"missing type alias: {kind}"


def test_chat_move_target_supports_root_and_index() -> None:
    """The move handler must accept ``root``/``0``/``none`` for
    no-project AND a numeric project index."""
    import kycai.telegram.chat_commands as cc

    src = inspect.getsource(cc)
    for tok in ("root", "0", "none"):
        assert f'"{tok}"' in src, f"missing target token: {tok}"


def test_merge_projects_exported() -> None:
    from kycai.chats.projects import __all__ as proj_all

    assert "merge_projects" in proj_all


def test_move_chat_and_set_type_exported() -> None:
    from kycai.chats.repository import __all__ as repo_all

    assert "move_chat" in repo_all
    assert "set_chat_type" in repo_all


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
