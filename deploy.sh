#!/usr/bin/env bash
set -euo pipefail

# KuS AI Platform — deployment script
# New shortcuts:
#   ./deploy.sh 70b    -> deploy only remote 70B contour (this host is 70B machine)
#   ./deploy.sh 24b    -> deploy only remote 24B contour (this host is 24B machine)
#   ./deploy.sh main   -> deploy main stack and ask for remote 70B endpoint if missing
#   ./deploy.sh main96 -> deploy topology: LiteLLM+8B+70B on this 96GB node, 24B remote
# Backward compatibility:
#   ./deploy.sh [--vllm-only | --app-only | --all] [--prod]

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

# ── Colors ────────────────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log()  { echo -e "${GREEN}[+]${NC} $*"; }
warn() { echo -e "${YELLOW}[!]${NC} $*"; }
err()  { echo -e "${RED}[x]${NC} $*" >&2; }

sanitize_docker_client_env() {
    # Force Docker client API auto-negotiation.
    # Stale DOCKER_API_VERSION in shell/.env can break docker compose calls.
    if [[ -n "${DOCKER_API_VERSION:-}" ]]; then
        warn "DOCKER_API_VERSION=${DOCKER_API_VERSION} detected; unsetting to use daemon-compatible API"
        unset DOCKER_API_VERSION
    fi
}

MODE="${1:---all}"
PROD_FLAG=""
if [[ "${2:-}" == "--prod" ]] || [[ "${1:-}" == "--prod" ]]; then
    PROD_FLAG="--prod"
    if [[ "${1:-}" == "--prod" ]]; then
        MODE="${2:---all}"
    fi
fi

PRIMARY_VLLM_BACKEND="${PRIMARY_VLLM_BACKEND:-rocm}"
SECRETS_FILE="${SECRETS_FILE:-.secrets.env}"

generate_secret() {
    local n="${1:-48}"
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex "$n"
        return
    fi
    python3 - <<'PY'
import secrets
print(secrets.token_hex(48))
PY
}

set_env_key() {
    local key="$1"
    local value="$2"
    local file="${3:-.env}"
    touch "$file"
    if grep -qE "^${key}=" "$file"; then
        sed -i "s#^${key}=.*#${key}=${value}#g" "$file"
    else
        echo "${key}=${value}" >> "$file"
    fi
}

merge_secrets_file() {
    local file="${1:-$SECRETS_FILE}"
    [[ -f "$file" ]] || return 0
    log "Merging secrets from $file into .env"
    while IFS= read -r line; do
        [[ -z "$line" || "$line" =~ ^[[:space:]]*# ]] && continue
        if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
            set_env_key "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" ".env"
        fi
    done < "$file"
}

autogen_missing_secrets() {
    set -a
    source .env 2>/dev/null || true
    set +a

    if [[ -z "${TOKEN_ENCRYPTION_KEY:-}" || "${TOKEN_ENCRYPTION_KEY}" == "REPLACE_ME" ]]; then
        if python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" >/tmp/.token_key 2>/dev/null; then
            set_env_key TOKEN_ENCRYPTION_KEY "$(cat /tmp/.token_key)"
            log "Generated TOKEN_ENCRYPTION_KEY"
        else
            warn "Could not auto-generate TOKEN_ENCRYPTION_KEY (install python cryptography)"
        fi
    fi

    if [[ -z "${LITELLM_MASTER_KEY:-}" || "${LITELLM_MASTER_KEY}" == "REPLACE_ME_STRONG_KEY" ]]; then
        set_env_key LITELLM_MASTER_KEY "$(generate_secret 32)"
        log "Generated LITELLM_MASTER_KEY"
    fi

    if [[ -z "${API_JWT_SECRET:-}" || "${API_JWT_SECRET}" == "REPLACE_ME_STRONG_JWT_SECRET" ]]; then
        set_env_key API_JWT_SECRET "$(generate_secret 32)"
        log "Generated API_JWT_SECRET"
    fi

    set -a
    source .env 2>/dev/null || true
    set +a
    if [[ "${TELEGRAM_MODE:-polling}" == "webhook" ]] && [[ -z "${TELEGRAM_WEBHOOK_SECRET:-}" || "${TELEGRAM_WEBHOOK_SECRET}" == REPLACE_ME* ]]; then
        set_env_key TELEGRAM_WEBHOOK_SECRET "$(generate_secret 24)"
        log "Generated TELEGRAM_WEBHOOK_SECRET (webhook mode)"
    fi
}

ensure_env_file() {
    if [[ ! -f .env ]]; then
        log "Creating .env from .env.example"
        cp .env.example .env
    fi
    merge_secrets_file "$SECRETS_FILE"
    autogen_missing_secrets
    sanitize_docker_client_env
}

validate_common_env() {
    set -a
    source .env 2>/dev/null || true
    set +a
    for var in TELEGRAM_BOT_TOKEN ADMIN_TELEGRAM_IDS DATABASE_URL REDIS_URL TOKEN_ENCRYPTION_KEY LITELLM_MASTER_KEY; do
        if [[ -z "${!var:-}" ]] || [[ "${!var}" == "REPLACE_ME" ]]; then
            err "$var is not set in .env"
            exit 1
        fi
    done
}

ensure_remote_70b_for_main() {
    set -a
    source .env 2>/dev/null || true
    set +a

    local base="${REMOTE_70B_API_BASE:-}"
    local model="${REMOTE_70B_MODEL:-}"

    if [[ -z "$base" || "$base" == *"REMOTE_70B_PLACEHOLDER"* ]]; then
        if [[ -t 0 ]]; then
            read -r -p "Enter remote 70B API base (example: https://70b.example.com/v1): " base
            set_env_key REMOTE_70B_API_BASE "$base"
        else
            err "REMOTE_70B_API_BASE is missing; set it in .env or ${SECRETS_FILE}"
            exit 1
        fi
    fi
    if [[ -z "$model" || "$model" == *"REMOTE_70B_PLACEHOLDER"* ]]; then
        if [[ -t 0 ]]; then
            read -r -p "Enter remote 70B model id (as returned by /v1/models): " model
            set_env_key REMOTE_70B_MODEL "$model"
        else
            err "REMOTE_70B_MODEL is missing; set it in .env or ${SECRETS_FILE}"
            exit 1
        fi
    fi

    set_env_key REMOTE_70B_ENABLED "true"
}

check_prerequisites_common() {
    sanitize_docker_client_env
    if ! command -v docker &>/dev/null; then
        err "Docker not found. Install: https://docs.docker.com/engine/install/"
        exit 1
    fi
    if ! docker compose version &>/dev/null; then
        err "Docker Compose v2 not found. Install: https://docs.docker.com/compose/install/"
        exit 1
    fi
}

check_gpu_for_cuda() {
    if ! command -v nvidia-smi &>/dev/null; then
        err "nvidia-smi not found. Install NVIDIA drivers >= 535"
        exit 1
    fi
    if ! docker run --rm --gpus all nvidia/cuda:12.0.0-base-ubuntu22.04 nvidia-smi &>/dev/null; then
        err "NVIDIA Container Toolkit not working. Install: https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html"
        exit 1
    fi
}

compose_vllm_files() {
    case "$PRIMARY_VLLM_BACKEND" in
        rocm) echo "docker-compose.vllm.rocm.yml" ;;
        cuda) echo "docker-compose.vllm.cuda.yml" ;;
        *)
            err "Unsupported PRIMARY_VLLM_BACKEND=$PRIMARY_VLLM_BACKEND (expected rocm|cuda)"
            exit 1
            ;;
    esac
}

webhook_override_enabled() {
    set -a
    source .env 2>/dev/null || true
    set +a
    [[ "${TELEGRAM_MODE:-polling}" == "webhook" ]]
}

setup_network() {
    if ! docker network inspect kus-internal &>/dev/null; then
        docker network create kus-internal
    fi
}

git_autopull_if_enabled() {
    if [[ "${GIT_AUTO_PULL:-1}" != "1" ]]; then
        return 0
    fi
    if command -v git >/dev/null 2>&1 && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        log "Auto-pulling latest changes from git (disable: GIT_AUTO_PULL=0)"
        git pull --ff-only || warn "git pull failed (continuing with local state)"
    fi
}

start_vllm_base() {
    local vllm_override
    vllm_override="$(compose_vllm_files)"
    log "Starting local vLLM backends (8B,24B) using $vllm_override"
    local compose_args=(-f docker-compose.yml)
    if [[ -n "$PROD_FLAG" ]]; then
        compose_args+=(-f docker-compose.prod.yml)
    fi
    # Keep backend-specific overrides last so ROCm/CUDA service settings win.
    compose_args+=(-f "$vllm_override")
    docker compose "${compose_args[@]}" up -d vllm-8b vllm-24b
}

start_main_stack() {
    local vllm_override
    vllm_override="$(compose_vllm_files)"
    local compose_args=(-f docker-compose.yml)
    if [[ -n "$PROD_FLAG" ]]; then
        compose_args+=(-f docker-compose.prod.yml)
    fi
    # Keep backend-specific overrides last so ROCm/CUDA service settings win.
    compose_args+=(-f "$vllm_override")
    if webhook_override_enabled; then
        compose_args+=(-f docker-compose.telegram.webhook.yml)
    fi

    if [[ -n "$PROD_FLAG" ]]; then
        mapfile -t services < <(docker compose "${compose_args[@]}" config --services | grep -vx 'telegram-bot')
        docker compose "${compose_args[@]}" up -d --build "${services[@]}"
    else
        docker compose "${compose_args[@]}" up -d --build
    fi
}

deploy_remote_70b_only() {
    check_prerequisites_common
    check_gpu_for_cuda
    ensure_env_file
    sanitize_docker_client_env
    git_autopull_if_enabled
    log "Deploying remote 70B contour from docker-compose.70b.yml"
    docker compose -f docker-compose.70b.yml up -d --build
    local host="${PUBLIC_HOSTNAME:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
    echo ""
    log "Remote 70B endpoint:"
    echo "  http://${host}:8003/v1"
}

deploy_remote_24b_only() {
    check_prerequisites_common
    ensure_env_file
    sanitize_docker_client_env
    setup_network
    git_autopull_if_enabled

    local vllm_override
    vllm_override="$(compose_vllm_files)"
    log "Deploying remote 24B contour using $vllm_override"
    docker compose -f docker-compose.yml -f "$vllm_override" up -d vllm-24b
    local host="${PUBLIC_HOSTNAME:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
    echo ""
    log "Remote 24B endpoint:"
    echo "  http://${host}:8002/v1"
}

ensure_remote_24b_for_main96() {
    set -a
    source .env 2>/dev/null || true
    set +a

    local base="${REMOTE_24B_API_BASE:-}"
    local model="${REMOTE_24B_MODEL:-}"

    if [[ -z "$base" || "$base" == "http://vllm-24b:8002/v1" ]]; then
        err "REMOTE_24B_API_BASE must point to the 24GB host (example: http://10.0.0.24:8002/v1)"
        exit 1
    fi
    if [[ -z "$model" ]]; then
        err "REMOTE_24B_MODEL is missing; set it in .env or ${SECRETS_FILE}"
        exit 1
    fi
}

start_main_stack_96_topology() {
    local vllm_override
    vllm_override="$(compose_vllm_files)"
    local compose_args=(-f docker-compose.yml -f docker-compose.main96.yml)
    if [[ -n "$PROD_FLAG" ]]; then
        compose_args+=(-f docker-compose.prod.yml)
    fi
    compose_args+=(-f "$vllm_override")
    if webhook_override_enabled; then
        compose_args+=(-f docker-compose.telegram.webhook.yml)
    fi

    mapfile -t services < <(docker compose "${compose_args[@]}" config --services | grep -vx 'vllm-24b')
    if [[ -n "$PROD_FLAG" ]]; then
        services=($(printf '%s\n' "${services[@]}" | grep -vx 'telegram-bot'))
    fi
    docker compose "${compose_args[@]}" up -d --build "${services[@]}"
}

deploy_main96() {
    check_prerequisites_common
    ensure_env_file
    sanitize_docker_client_env
    validate_common_env
    ensure_remote_24b_for_main96
    setup_network
    git_autopull_if_enabled

    # Force local endpoints for models that live on this 96GB node.
    set_env_key REMOTE_8B_API_BASE "http://vllm-8b:8001/v1"
    set_env_key REMOTE_70B_API_BASE "http://vllm-70b:8003/v1"

    log "Starting local 70B on the same kus-internal network"
    docker compose -f docker-compose.70b.yml up -d vllm-70b

    log "Starting main stack on 96GB topology (without local vllm-24b)"
    start_main_stack_96_topology
    echo ""
    log "96GB topology deployed:"
    set -a
    source .env 2>/dev/null || true
    set +a
    echo "  REMOTE_8B_API_BASE=${REMOTE_8B_API_BASE:-<unset>}"
    echo "  REMOTE_24B_API_BASE=${REMOTE_24B_API_BASE:-<unset>}"
    echo "  REMOTE_70B_API_BASE=${REMOTE_70B_API_BASE:-<unset>}"
}

deploy_main() {
    check_prerequisites_common
    ensure_env_file
    sanitize_docker_client_env
    validate_common_env
    ensure_remote_70b_for_main
    setup_network
    git_autopull_if_enabled
    start_vllm_base
    start_main_stack
    echo ""
    log "Main stack deployed. 70B target from .env:"
    set -a
    source .env 2>/dev/null || true
    set +a
    echo "  REMOTE_70B_API_BASE=${REMOTE_70B_API_BASE:-<unset>}"
    echo "  REMOTE_70B_MODEL=${REMOTE_70B_MODEL:-<unset>}"
}

legacy_mode() {
    # keeps previous behavior
    check_prerequisites_common
    ensure_env_file
    sanitize_docker_client_env
    validate_common_env
    setup_network
    case "$MODE" in
        --vllm-only) start_vllm_base ;;
        --app-only) start_main_stack ;;
        --all)
            start_vllm_base
            start_main_stack
            ;;
        *)
            err "Unknown mode: $MODE"
            echo "Usage: $0 [24b|70b|main|main96|--vllm-only|--app-only|--all] [--prod]"
            exit 1
            ;;
    esac
}

echo "╔══════════════════════════════════════════════════╗"
echo "║ KuS AI Platform — Auto deploy                   ║"
echo "╚══════════════════════════════════════════════════╝"

case "$MODE" in
    24b)
        deploy_remote_24b_only
        ;;
    70b)
        deploy_remote_70b_only
        ;;
    main96)
        deploy_main96
        ;;
    main)
        deploy_main
        ;;
    *)
        legacy_mode
        ;;
esac
