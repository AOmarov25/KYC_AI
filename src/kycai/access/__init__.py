"""Access-control public API."""

from kycai.access.allowlist import (
    approve,
    deny,
    ensure_record,
    is_approved,
    list_approved,
    list_pending,
)
from kycai.access.gate import AccessGate
from kycai.access.pairing import (
    ALPHABET,
    CODE_LEN,
    PairingInfo,
    PairingLimitError,
    PairingNotFoundError,
    delete_pairing,
    generate_code,
    get_or_create_pairing,
    get_pairing_by_code,
    list_pending_pairings,
)
from kycai.access.policy import DMPolicy, DMScope, GateDecision

__all__ = [
    # pairing helpers
    "ALPHABET",
    "CODE_LEN",
    # gate
    "AccessGate",
    # policy types
    "DMPolicy",
    "DMScope",
    "GateDecision",
    "PairingInfo",
    "PairingLimitError",
    "PairingNotFoundError",
    # allowlist helpers
    "approve",
    "delete_pairing",
    "deny",
    "ensure_record",
    "generate_code",
    "get_or_create_pairing",
    "get_pairing_by_code",
    "is_approved",
    "list_approved",
    "list_pending",
    "list_pending_pairings",
]
