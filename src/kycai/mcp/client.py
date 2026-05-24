"""Minimal MCP adapter contracts for standardized tool access."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class MCPAdapter(Protocol):
    name: str

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]: ...


@dataclass
class MCPRegistry:
    adapters: dict[str, MCPAdapter]

    async def invoke(self, adapter: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if adapter not in self.adapters:
            raise ValueError(f"unknown mcp adapter: {adapter}")
        return await self.adapters[adapter].call(method, params)
