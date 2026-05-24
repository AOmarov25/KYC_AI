#!/usr/bin/env bash
# Alex1 · Очистка диска / (при 99% full)
# Выполняет только безопасные операции. Для радикальной очистки — alex1_move_docker_root.sh
set -euo pipefail

log() { printf '\033[1;32m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }

log "=== BEFORE ==="
df -h /

log ""
log "1. Docker system prune (unused containers, dangling images, unused volumes)"
log "   Контейнеры которые будут сохранены:"
docker ps --format "  {{.Names}}"
read -rp "Продолжить? (yes/no): " CONFIRM
[[ "${CONFIRM}" == "yes" ]] || exit 0
docker system prune -af --volumes

log ""
log "2. APT cache"
sudo apt-get clean
sudo apt-get autoremove -y --purge

log ""
log "3. Journal logs > 7 days"
sudo journalctl --vacuum-time=7d

log ""
log "4. Old kernels"
sudo apt-get autoremove --purge -y

log ""
log "5. Поиск больших файлов на /"
sudo du -h --max-depth=2 /var 2>/dev/null | sort -rh | head -10
echo ""
sudo du -h --max-depth=2 /root 2>/dev/null | sort -rh | head -10

log ""
log "=== AFTER ==="
df -h /

log ""
log "Если / всё ещё >85% — запусти scripts/alex1_move_docker_root.sh (переносит /var/lib/docker на 20TB)"
