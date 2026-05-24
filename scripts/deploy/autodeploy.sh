#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-auto}" # auto|docker|helm
ENVIRONMENT="${ENVIRONMENT:-dev}"
NAMESPACE="${NAMESPACE:-kycai-${ENVIRONMENT}}"
RELEASE="${RELEASE:-kycai}"
CHART_PATH="${CHART_PATH:-deploy/helm/kycai}"
HELM_VALUES="${HELM_VALUES:-deploy/helm/kycai/values-dev.yaml}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"

log() { echo "[autodeploy] $*"; }

run_helm() {
  command -v helm >/dev/null 2>&1 || { log "helm is not installed"; return 1; }
  log "deploying via helm: release=${RELEASE} namespace=${NAMESPACE} values=${HELM_VALUES}"
  helm upgrade --install "${RELEASE}" "${CHART_PATH}" \
    -f "${HELM_VALUES}" \
    -n "${NAMESPACE}" \
    --create-namespace
}

run_docker() {
  command -v docker >/dev/null 2>&1 || { log "docker is not installed"; return 1; }
  log "deploying via docker compose: file=${COMPOSE_FILE}"
  docker compose -f "${COMPOSE_FILE}" up -d --build
}

case "${MODE}" in
  helm)
    run_helm
    ;;
  docker)
    run_docker
    ;;
  auto)
    if command -v helm >/dev/null 2>&1; then
      run_helm
    elif command -v docker >/dev/null 2>&1; then
      run_docker
    else
      log "neither helm nor docker found in PATH"
      exit 1
    fi
    ;;
  *)
    echo "Usage: $0 [auto|docker|helm]" >&2
    exit 2
    ;;
esac

log "done"
