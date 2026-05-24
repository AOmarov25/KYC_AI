"""Default enterprise event contracts for Kafka event-driven communication."""

from __future__ import annotations

TOPICS: dict[str, str] = {
    "task_requested": "tasks.requested.v1",
    "task_started": "tasks.started.v1",
    "task_completed": "tasks.completed.v1",
    "task_failed": "tasks.failed.v1",
    "model_fallback": "models.fallback.v1",
    "code_job_requested": "code.jobs.requested.v1",
    "code_job_completed": "code.jobs.completed.v1",
    "code_job_failed": "code.jobs.failed.v1",
}

# Documentation-only schemas (runtime validation can be added with pydantic/avro later)
SCHEMAS: dict[str, dict[str, str]] = {
    "tasks.requested.v1": {
        "event_id": "uuid",
        "trace_id": "string",
        "task_type": "simple_qa|code_analysis|multimodal_vision",
        "user_id": "string",
        "payload": "object",
        "created_at": "iso8601",
    },
    "tasks.completed.v1": {
        "event_id": "uuid",
        "trace_id": "string",
        "task_type": "string",
        "status": "ok",
        "latency_ms": "int",
        "result": "object",
    },
    "tasks.failed.v1": {
        "event_id": "uuid",
        "trace_id": "string",
        "task_type": "string",
        "status": "error",
        "error_type": "string",
        "error_message": "string",
    },
}
