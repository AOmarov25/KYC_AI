"""Access-control enums and the GateDecision result dataclass."""

from __future__ import annotations

import enum
from dataclasses import dataclass


class DMPolicy(enum.StrEnum):
    pairing = "pairing"
    allowlist = "allowlist"
    open = "open"
    disabled = "disabled"


class DMScope(enum.StrEnum):
    per_channel_peer = "per-channel-peer"
    global_ = "global"


@dataclass
class GateDecision:
    """Result returned by AccessGate.check().

    decision: "allow" | "block" | "ignore"
    message:  human-readable text to send to the user (block/ignore only)
    code:     pairing code to display (pairing policy only)
    """

    decision: str
    message: str | None = None
    code: str | None = None
