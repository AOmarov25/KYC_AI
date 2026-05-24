from kycai.api.auth import require_api_auth
from kycai.config.settings import get_settings


def test_static_auth_includes_billing_scopes(monkeypatch) -> None:
    monkeypatch.setenv("API_AUTH_MODE", "static")
    monkeypatch.setenv("API_AUTH_TOKEN", "secret-token")
    get_settings.cache_clear()

    ctx = require_api_auth("Bearer secret-token", required_scopes={"billing:write"})
    assert "billing:write" in ctx.scopes


def test_static_auth_includes_ops_scope(monkeypatch) -> None:
    monkeypatch.setenv("API_AUTH_MODE", "static")
    monkeypatch.setenv("API_AUTH_TOKEN", "secret-token")
    get_settings.cache_clear()

    ctx = require_api_auth("Bearer secret-token", required_scopes={"ops:read"})
    assert "ops:read" in ctx.scopes
