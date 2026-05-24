"""Phase 7+ scaffolding — Event-driven primitives (Kafka contracts + bus).

Currently zero external importers from kycai.* or tests. Retained as
a landing zone for planned event-driven flows. TODO(phase-7): wire into
production paths or delete during Phase 7 scope definition. Decision
pending in docs/ops/dormant-modules-TICKET.md.
"""

from .bus import Event, KafkaEventBus
from .contracts import SCHEMAS, TOPICS

__all__ = ["Event", "KafkaEventBus", "SCHEMAS", "TOPICS"]
