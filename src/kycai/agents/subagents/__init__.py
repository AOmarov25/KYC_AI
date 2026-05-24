"""Sub-agent specialists — import-time registration into SUBAGENT_REGISTRY.

Importing this package registers every specialist listed below. Phase C.0
shipped ``planner``; Phase C.1 adds ``cloud_consultant``.
"""

from kycai.agents.subagents import planner  # noqa: F401 — registers "planner"
from kycai.agents.subagents import cloud_consultant  # noqa: F401 — registers "cloud_consultant"

__all__ = ["planner", "cloud_consultant"]
