#!/usr/bin/env bash
# =============================================================================
# Alex1 · Перенос /var/lib/docker на 20TB диск (решает проблему / 99%)
# =============================================================================
# ВНИМАНИЕ: требует stop всех контейнеров на время миграции!
# Время: 5-30 минут в зависимости от размера overlay2
#
# После этого скрипта / освободится от ~60-80 GB (занимает docker data)
# =============================================================================

set -euo pipefail

NEW_DOCKER_ROOT="/data/models/docker-data"
OLD_DOCKER_ROOT="/var/lib/docker"

log()  { printf '\033[1;34m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
err()  { printf '\033[1;31m[ERROR]\033[0m %s\n' "$*" >&2; exit 1; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*"; }

# ---- Проверки ----
if [[ ! -d /data/models ]]; then
    err "/data/models не смонтирован. Сначала: sudo bash scripts/alex1_mount_20tb.sh"
fi

log "Текущий размер /var/lib/docker:"
sudo du -sh /var/lib/docker 2>/dev/null || true

log "Свободно на /data/models:"
df -h /data/models

read -rp "⚠️  Это остановит ВСЕ Docker контейнеры. Продолжить? (yes/no): " CONFIRM
[[ "${CONFIRM}" == "yes" ]] || err "Отмена"

# ---- 1. Stop docker ----
log "Останавливаю Docker..."
sudo systemctl stop docker docker.socket containerd

# ---- 2. Создать новый каталог ----
sudo mkdir -p "${NEW_DOCKER_ROOT}"

# ---- 3. Перенос (rsync с прогрессом) ----
log "Копирую ${OLD_DOCKER_ROOT} → ${NEW_DOCKER_ROOT}"
sudo rsync -aP --info=progress2 "${OLD_DOCKER_ROOT}/" "${NEW_DOCKER_ROOT}/"

# ---- 4. Бэкап старых данных (не удаляем пока) ----
sudo mv "${OLD_DOCKER_ROOT}" "${OLD_DOCKER_ROOT}.backup-$(date +%Y%m%d-%H%M%S)"
log "Старая папка: ${OLD_DOCKER_ROOT}.backup-$(date +%Y%m%d-%H%M%S)"

# ---- 5. Обновить daemon.json ----
DAEMON_JSON="/etc/docker/daemon.json"
if [[ -f "${DAEMON_JSON}" ]]; then
    sudo cp "${DAEMON_JSON}" "${DAEMON_JSON}.bak-$(date +%Y%m%d)"
    # Merge с существующим
    TMP=$(mktemp)
    sudo cat "${DAEMON_JSON}" | \
      python3 -c "
import json, sys
d = json.load(sys.stdin) if sys.stdin.readable() else {}
d['data-root'] = '${NEW_DOCKER_ROOT}'
print(json.dumps(d, indent=2))
" | sudo tee "${TMP}" > /dev/null
    sudo mv "${TMP}" "${DAEMON_JSON}"
else
    sudo tee "${DAEMON_JSON}" <<EOF
{
  "data-root": "${NEW_DOCKER_ROOT}"
}
EOF
fi
log "daemon.json обновлён:"
sudo cat "${DAEMON_JSON}"

# ---- 6. Start docker ----
log "Запускаю Docker..."
sudo systemctl start docker docker.socket containerd

# ---- 7. Проверка ----
log "Проверка что Docker видит новый data-root:"
docker info | grep "Docker Root Dir"

log "Контейнеры:"
docker ps -a

log ""
log "✅ Миграция завершена!"
log ""
log "Проверь что всё работает:"
log "  docker ps"
log "  docker logs <один-из-контейнеров>"
log ""
log "Если всё ок — можешь удалить бэкап:"
log "  sudo rm -rf /var/lib/docker.backup-*"
log ""
df -h /
