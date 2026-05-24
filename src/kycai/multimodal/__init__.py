"""Phase 7+ scaffolding — multimodal (voice / vision) payload builders.

Currently zero external importers. TODO(phase-7): wire into handlers
(voice command in /ask, image in /ask) or delete. See
docs/ops/dormant-modules-TICKET.md.
"""

from .adapter import build_vision_payload

__all__ = ["build_vision_payload"]
