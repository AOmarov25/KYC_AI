"""Phase 8C — tool schemas + per-plan ACL."""
from __future__ import annotations

from kycai.vault.tools import (
    ALL_VAULT_TOOLS,
    TOOL_ACL,
    get_tools_for_plan,
)


def test_all_tools_have_valid_openai_schema() -> None:
    for tool in ALL_VAULT_TOOLS:
        assert tool["type"] == "function", tool
        fn = tool["function"]
        assert "name" in fn
        assert fn["name"].startswith("vault_"), fn["name"]
        assert "description" in fn
        assert len(fn["description"]) > 30
        assert "parameters" in fn
        params = fn["parameters"]
        assert params["type"] == "object"
        assert "properties" in params
        assert isinstance(params.get("required", []), list)


def test_all_ten_tools_present() -> None:
    names = {tool["function"]["name"] for tool in ALL_VAULT_TOOLS}
    assert names == {
        "vault_list_notes",
        "vault_get_note",
        "vault_create_note",
        "vault_update_note",
        "vault_append_note",
        "vault_delete_note",
        "vault_search",
        "vault_move_note",
        # Phase 10B additions
        "vault_list_backlinks",
        "vault_find_broken_links",
        # Phase 10C additions
        "vault_get_revision_history",
        "vault_rollback_revision",
        # Phase 26 — Karpathy-style URL ingestion
        "vault_ingest_url",
    }


def test_all_tools_have_acl_entry() -> None:
    for tool in ALL_VAULT_TOOLS:
        name = tool["function"]["name"]
        assert name in TOOL_ACL, name
        assert "crud" in TOOL_ACL[name]


def test_free_plan_gets_crud_tools_but_not_search() -> None:
    tools = get_tools_for_plan("free")
    names = {t["function"]["name"] for t in tools}
    assert "vault_create_note" in names
    assert "vault_list_notes" in names
    assert "vault_update_note" in names
    assert "vault_delete_note" in names
    assert "vault_search" not in names


def test_pro_plan_gets_everything_including_search() -> None:
    tools = get_tools_for_plan("pro")
    names = {t["function"]["name"] for t in tools}
    assert "vault_search" in names
    assert "vault_create_note" in names
    assert len(tools) == len(ALL_VAULT_TOOLS)


def test_enterprise_plan_gets_everything() -> None:
    tools = get_tools_for_plan("enterprise")
    assert len(tools) == len(ALL_VAULT_TOOLS)


def test_zeroclaw_plan_gets_everything() -> None:
    tools = get_tools_for_plan("zeroclaw")
    names = {t["function"]["name"] for t in tools}
    assert "vault_search" in names


def test_unknown_plan_falls_back_to_free() -> None:
    tools = get_tools_for_plan("nonexistent-plan-xyz")
    names = {t["function"]["name"] for t in tools}
    assert "vault_search" not in names
    assert "vault_create_note" in names


def test_expected_revision_required_on_update() -> None:
    update = next(
        t for t in ALL_VAULT_TOOLS
        if t["function"]["name"] == "vault_update_note"
    )
    required = update["function"]["parameters"].get("required", [])
    assert "expected_revision" in required
    assert "note_id" in required
    assert "body" in required


def test_expected_revision_required_on_append() -> None:
    append = next(
        t for t in ALL_VAULT_TOOLS
        if t["function"]["name"] == "vault_append_note"
    )
    required = append["function"]["parameters"].get("required", [])
    assert "expected_revision" in required


def test_delete_requires_only_note_id_by_schema() -> None:
    delete = next(
        t for t in ALL_VAULT_TOOLS
        if t["function"]["name"] == "vault_delete_note"
    )
    required = delete["function"]["parameters"].get("required", [])
    assert required == ["note_id"]
    props = delete["function"]["parameters"]["properties"]
    assert "confirm_token" in props


def test_search_accepts_top_k_bounds() -> None:
    search = next(
        t for t in ALL_VAULT_TOOLS
        if t["function"]["name"] == "vault_search"
    )
    top_k = search["function"]["parameters"]["properties"]["top_k"]
    assert top_k["minimum"] == 1
    assert top_k["maximum"] == 10
