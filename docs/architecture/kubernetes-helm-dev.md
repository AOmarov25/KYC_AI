# Kubernetes (Helm) scaffold для dev + Traefik

Этот шаблон добавляет безопасный baseline для развёртывания KycAI в Kubernetes через Helm.

## Что включено

- Helm chart: `deploy/helm/kycai`
- Ingress class: `traefik`
- Dev values: `values-dev.yaml`
- API deployment / service / ingress
- Опциональный Open WebUI deployment / service / ingress
- Placeholder secrets для JWT / LiteLLM / remote-70B / Open WebUI

## Быстрый старт (dev)

```bash
helm upgrade --install kycai ./deploy/helm/kycai -f deploy/helm/kycai/values-dev.yaml -n kycai-dev --create-namespace
```

## Что обязательно заменить перед реальным деплоем

- `api.secrets.*`
- `openWebUI.secrets.WEBUI_SECRET_KEY`
- `api.env.REMOTE_70B_*`
- `payments.usdt.*`

## Принципы безопасности

- Open WebUI по умолчанию запускается с `ENABLE_SIGNUP=false`
- Секреты вынесены в шаблоны k8s Secret (placeholders)
- Ingress отделён от сервисов (ClusterIP)

## Авторазвёртка

```bash
# auto mode: сначала Helm, затем docker fallback
scripts/deploy/autodeploy.sh auto
```

Для явного выбора:

```bash
scripts/deploy/autodeploy.sh helm
scripts/deploy/autodeploy.sh docker
```

---

## Status as of Phase 6A (2026-04-20)

**Planning reference only.** The current deployment is
`docker compose` on Alex1 + Alex2. Helm chart / K8s manifests are
not wired to any CI path. If K8s becomes the target, start from the
chart scaffolds referenced here.
