"""LiteLLM model configuration and routing policies."""

from __future__ import annotations

from typing import Literal

from kycai.config import get_settings

# Model names in litellm format for hosted vLLM
CHAT_MODEL = "hosted_vllm/dphn/Dolphin-Mistral-24B-Venice-Edition"
CODER_MODEL = "hosted_vllm/bknyaz/Qwen3-Coder-Next-REAM"
EMBEDDING_MODEL = "hosted_vllm/BAAI/bge-m3"
VISION_MODEL = "hosted_vllm/Qwen/Qwen2.5-VL-7B-Instruct"

_ROLE_MAP: dict[str, str] = {
    "chat": CHAT_MODEL,
    "coder": CODER_MODEL,
}

_TASK_PRIMARY: dict[str, str] = {
    "simple_qa": "kus-ai-8b",
    "code_analysis": "kus-ai-24b",
    "multimodal_vision": "kus-ai-vision",
}

_TASK_FALLBACKS: dict[str, list[str]] = {
    "simple_qa": ["kus-ai-24b"],
    "code_analysis": ["kus-ai-8b"],
    # secure-by-default: fallback from multimodal to stronger text model when vision is unavailable
    "multimodal_vision": ["kus-ai-24b", "kus-ai-8b"],
}


def get_model_for_role(role: str) -> str:
    """Return the litellm model name for the given role."""
    return _ROLE_MAP.get(role, CHAT_MODEL)


def get_litellm_base_url() -> str:
    """Return vLLM base URL from settings."""
    return get_settings().vllm_base_url


# ── 3-tier model names (LiteLLM Proxy model_name) ───────────────────────────

MODEL_8B = "kus-ai-8b"
MODEL_24B = "kus-ai-24b"
MODEL_70B = "kus-ai-70b"
MODEL_VISION = "kus-ai-vision"
_TIER_MAP: dict[str, str] = {
    "8b": MODEL_8B,
    "24b": MODEL_24B,
}


def _remote_70b_configured() -> bool:
    settings = get_settings()
    model = settings.remote_70b_model.strip()
    api_base = settings.remote_70b_api_base.strip()
    return (
        bool(model)
        and bool(api_base)
        and "REMOTE_70B_PLACEHOLDER" not in model
        and "REMOTE_70B_PLACEHOLDER" not in api_base
    )


def get_model_for_tier(tier: str) -> str:
    """Return LiteLLM model name for a complexity tier."""
    if tier == "70b":
        settings = get_settings()
        if settings.remote_70b_enabled and _remote_70b_configured():
            return MODEL_70B
        # safe fallback when remote 70B is disabled or not configured
        return MODEL_24B
    return _TIER_MAP.get(tier, MODEL_8B)


def get_task_model(task_type: Literal["simple_qa", "code_analysis", "multimodal_vision"]) -> str:
    """Primary model by task type."""
    return _TASK_PRIMARY.get(task_type, MODEL_8B)


def get_task_fallback_models(
    task_type: Literal["simple_qa", "code_analysis", "multimodal_vision"],
) -> list[str]:
    """Fallback chain by task type."""
    return list(_TASK_FALLBACKS.get(task_type, [MODEL_24B]))
