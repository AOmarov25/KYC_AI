from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_env_example_contains_platform_placeholders() -> None:
    env = _read(".env.example")
    required = [
        "ALERTMANAGER_TELEGRAM_BOT_TOKEN=",
        "ALERTMANAGER_TELEGRAM_CHAT_ID=",
        "REMOTE_70B_ENABLED=",
        "REMOTE_70B_API_BASE=",
        "REMOTE_70B_MODEL=",
        "REMOTE_70B_API_KEY=",
        "OPEN_WEBUI_ENABLED=",
        "OPEN_WEBUI_SECRET_KEY=",
        "PAYMENTS_USDT_ENABLED=",
        "PAYMENTS_USDT_TRC20_WALLET=",
        "PAYMENTS_USDT_ERC20_WALLET=",
        "PAYMENTS_USDT_WEBHOOK_SECRET=",
    ]
    for key in required:
        assert key in env


def test_compose_contains_openwebui_profile_service() -> None:
    compose = _read("docker-compose.yml")
    assert "open-webui:" in compose
    assert 'profiles: ["webui"]' in compose
    assert 'ENABLE_SIGNUP: "false"' in compose


def test_litellm_proxy_has_remote_70b_env_wiring() -> None:
    compose = _read("docker-compose.yml")
    assert "litellm-proxy:" in compose
    assert "env_file: .env" in compose
    assert 'REMOTE_70B_MODEL: "${REMOTE_70B_MODEL:-hosted_vllm/REMOTE_70B_PLACEHOLDER}"' in compose
    assert (
        'REMOTE_70B_API_BASE: "${REMOTE_70B_API_BASE:-https://REMOTE_70B_PLACEHOLDER/v1}"'
        in compose
    )
    assert 'REMOTE_70B_API_KEY: "${REMOTE_70B_API_KEY:-}"' in compose


def test_helm_scaffold_files_exist() -> None:
    files = [
        "deploy/helm/kycai/Chart.yaml",
        "deploy/helm/kycai/values.yaml",
        "deploy/helm/kycai/values-dev.yaml",
        "deploy/helm/kycai/templates/api-deployment.yaml",
        "deploy/helm/kycai/templates/api-service.yaml",
        "deploy/helm/kycai/templates/api-ingress.yaml",
        "deploy/helm/kycai/templates/api-secret.yaml",
        "deploy/helm/kycai/templates/openwebui-deployment.yaml",
        "deploy/helm/kycai/templates/openwebui-service.yaml",
        "deploy/helm/kycai/templates/openwebui-ingress.yaml",
        "deploy/helm/kycai/templates/openwebui-secret.yaml",
    ]
    for rel in files:
        assert (ROOT / rel).exists(), rel


def test_capacity_dashboard_json_is_valid() -> None:
    dashboard = json.loads(_read("grafana/dashboards/kycai-capacity-planning.json"))
    assert dashboard["title"] == "KycAI Capacity Planning"
    assert dashboard["schemaVersion"] >= 1
    assert len(dashboard["panels"]) >= 4


def test_autodeploy_script_has_modes_and_defaults() -> None:
    script = _read("scripts/deploy/autodeploy.sh")
    assert 'MODE="${1:-auto}"' in script
    assert "Usage: $0 [auto|docker|helm]" in script
    assert "helm upgrade --install" in script
    assert "docker compose -f" in script


def test_deploy_script_supports_remote_70b_and_main_modes() -> None:
    script = _read("deploy.sh")
    assert "Usage: $0 [70b|main|--vllm-only|--app-only|--all] [--prod]" in script
    assert "SECRETS_FILE" in script
    assert "deploy_remote_70b_only" in script
    assert "deploy_main" in script
