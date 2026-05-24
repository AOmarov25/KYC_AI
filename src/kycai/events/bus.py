"""Kafka event bus abstraction (secure-by-default, opt-in runtime)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from kycai.config.settings import get_settings


@dataclass
class Event:
    topic: str
    key: str
    payload: dict[str, Any]


class KafkaEventBus:
    def __init__(self) -> None:
        self._settings = get_settings()

    async def publish(self, event: Event) -> None:
        if not self._settings.kafka_enabled:
            return
        try:
            from aiokafka import AIOKafkaProducer  # type: ignore[import-not-found]
        except Exception as exc:  # pragma: no cover
            raise RuntimeError("kafka enabled but aiokafka is not installed") from exc

        producer = AIOKafkaProducer(
            bootstrap_servers=self._settings.kafka_bootstrap_servers,
            client_id=self._settings.kafka_client_id,
            acks="all",
            enable_idempotence=True,
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            key_serializer=lambda v: v.encode("utf-8"),
        )
        await producer.start()
        try:
            await producer.send_and_wait(event.topic, key=event.key, value=event.payload)
        finally:
            await producer.stop()
