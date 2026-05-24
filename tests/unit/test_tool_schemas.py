"""Tool-schema strict-mode invariants.

Strict cloud providers (Azure OpenAI, OR routes pinning to Azure) reject
tool definitions whose ``array`` parameters omit ``items``. This caused
``or-gpt5`` to 400 every call from enterprise users after Phase E.17
landed and exposed cloud routing for the broader user base. The bug was
silent on local Qwen3 (lax validation) and on relaxed cloud aliases that
happen to route to OpenAI direct.

Pin the invariant going forward: every ``type: array`` in any tool's
parameters tree has its ``items`` populated.
"""

from __future__ import annotations

import datetime

from kycai.agents.tool_definitions import get_all_tools


def _walk_arrays(node, path: str) -> list[str]:
    """Return paths of ``type: array`` sub-schemas missing ``items``."""
    bad: list[str] = []
    if isinstance(node, dict):
        if node.get("type") == "array" and "items" not in node:
            bad.append(path)
        for k, v in node.items():
            bad.extend(_walk_arrays(v, f"{path}.{k}"))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            bad.extend(_walk_arrays(v, f"{path}[{i}]"))
    return bad


def test_every_tool_array_has_items() -> None:
    """No ``type: array`` in any tool schema may omit ``items`` — Azure
    rejects these, breaking every cloud cascade that lands on it."""
    tools = get_all_tools(datetime.date.today(), enable_subagents=True)
    offending: list[str] = []
    for t in tools:
        name = t["function"]["name"]
        offending.extend(
            _walk_arrays(t["function"].get("parameters", {}), name)
        )
    assert not offending, (
        "Tools with array schema missing 'items' (Azure strict mode "
        "rejects these): " + ", ".join(offending)
    )
