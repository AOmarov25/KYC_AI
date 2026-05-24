"""LiteLLM pre-call hook: 'kycai' → kus-chat/kus-reasoning/kus-coder."""
from __future__ import annotations

import json
import logging
import sys
from typing import Any

try:
    from litellm.integrations.custom_logger import CustomLogger
except ImportError:
    class CustomLogger:  # type: ignore[no-redef]
        pass

from complexity_router import select_model


logger = logging.getLogger("kycai.router")
if not logger.handlers:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(h)
    logger.setLevel(logging.INFO)


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages or []):
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                p.get("text", "")
                for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            return " ".join(x for x in parts if x)
    return ""


class KycAIRouterHook(CustomLogger):
    async def async_pre_call_hook(
        self,
        user_api_key_dict: Any,
        cache: Any,
        data: dict[str, Any],
        call_type: str,
    ) -> dict[str, Any]:
        if data.get("model") != "kycai":
            return data

        text = _last_user_text(data.get("messages", []))
        if not text:
            data["model"] = "kus-chat"
            logger.info(json.dumps({
                "event": "route", "from": "kycai", "to": "kus-chat",
                "tier": "SIMPLE", "score": 0, "reason": "empty_text",
            }))
            return data

        decision = select_model(text)
        data["model"] = decision["target_model"]
        logger.info(json.dumps({
            "event": "route",
            "from": "kycai",
            "to": decision["target_model"],
            "tier": decision["tier"],
            "score": decision["score"],
            "signals": decision["signals"],
        }, ensure_ascii=False))
        return data


complexity_router_hook = KycAIRouterHook()
