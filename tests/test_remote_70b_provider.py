from kycai.config.settings import get_settings
from kycai.llm.provider import MODEL_24B, MODEL_70B, get_model_for_tier


def test_70b_falls_back_to_24b_when_disabled(monkeypatch) -> None:
    monkeypatch.setenv("REMOTE_70B_ENABLED", "false")
    get_settings.cache_clear()
    assert get_model_for_tier("70b") == MODEL_24B


def test_70b_uses_remote_model_when_enabled(monkeypatch) -> None:
    monkeypatch.setenv("REMOTE_70B_ENABLED", "true")
    monkeypatch.setenv("REMOTE_70B_MODEL", "hosted_vllm/custom-70b")
    monkeypatch.setenv("REMOTE_70B_API_BASE", "https://remote-70b.example/v1")
    get_settings.cache_clear()
    assert get_model_for_tier("70b") == MODEL_70B


def test_70b_falls_back_when_only_placeholders_configured(monkeypatch) -> None:
    monkeypatch.setenv("REMOTE_70B_ENABLED", "true")
    monkeypatch.setenv("REMOTE_70B_MODEL", "hosted_vllm/REMOTE_70B_PLACEHOLDER")
    monkeypatch.setenv("REMOTE_70B_API_BASE", "https://REMOTE_70B_PLACEHOLDER/v1")
    get_settings.cache_clear()
    assert get_model_for_tier("70b") == MODEL_24B
