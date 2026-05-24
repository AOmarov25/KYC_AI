"""Unit tests for kycai.agents.tool_definitions."""

from __future__ import annotations

from datetime import date

from kycai.agents.tool_definitions import (
    build_web_fetch_tool,
    build_web_search_tool,
    get_all_tools,
)


def test_web_search_schema_shape():
    t = build_web_search_tool(current_date=date(2026, 4, 20))
    assert t["type"] == "function"
    f = t["function"]
    assert f["name"] == "web_search"
    params = f["parameters"]
    assert params["required"] == ["query"]
    props = params["properties"]
    assert set(props) == {"query", "max_results", "freshness", "categories"}
    # No default on categories (operator requested null/absent default).
    assert "default" not in props["categories"]
    # But enum restricts values.
    assert set(props["categories"]["enum"]) == {"general", "news", "science", "it"}


def test_web_search_description_injects_current_date():
    t = build_web_search_tool(current_date=date(2026, 4, 20))
    desc = t["function"]["description"]
    assert "2026-04-20" in desc
    # Dynamic year threshold: current_year - 1 = 2025.
    assert "2025" in desc


def test_web_fetch_schema_shape():
    t = build_web_fetch_tool()
    assert t["function"]["name"] == "web_fetch"
    props = t["function"]["parameters"]["properties"]
    assert props["url"]["format"] == "uri"
    assert props["max_chars"]["default"] == 20_000
    assert props["max_chars"]["maximum"] == 100_000


def test_get_all_tools_returns_both():
    tools = get_all_tools(current_date=date(2026, 4, 20))
    names = {t["function"]["name"] for t in tools}
    assert names == {
        "web_search",
        "web_fetch",
        "weather_fetch",
        "build_file",
        "chat_recall",
        "cloud_list",
        "cloud_read",
        "cloud_write",
        "cloud_save_attachment",
        "cloud_delete",
        "cloud_search",
        "cloud_archive",
        "cloud_extract",
        "cloud_to_micro",
        "micro_run",
        "micro_write",
        "micro_read",
        "micro_ls",
        "micro_status",
        "micro_to_cloud",
    }
