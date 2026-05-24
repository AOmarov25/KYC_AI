#!/usr/bin/env bash
# =============================================================================
# Alex1 · Монтирование 20TB HDD для моделей
# =============================================================================
# Назначение: подготовить /data/models (20 TB HDD) как хранилище для:
#   - HF cache (~102 GB для 3 моделей)
#   - vLLM compiled kernels cache (~5 GB)
#   - Логи, бэкапы
#
# Требования:
#   - sudo доступ
#   - 20 TB диск физически подключён (обычно /dev/sdb или /dev/sdc)
#
# ВАЖНО: Скрипт форматирует диск. Выполнить проверку lsblk ДО!
# =============================================================================

set -euo pipefail

MOUNT_POINT="/data/models"
FS_TYPE="ext4"
LABEL="kycai-models"

log()  { printf '\033[1;34m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
err()  { printf '\033[1;31m[ERROR]\033[0m %s\n' "$*" >&2; exit 1; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*"; }

# ---- 1. Показать все диски ----
log "Текущие диски:"
lsblk -d -o NAME,SIZE,TYPE,MODEL,TRAN,MOUNTPOINTS

# ---- 2. Автодетект 20TB ----
log "Ищу 20TB диск (между 17-22 TB)..."
CANDIDATES=$(lsblk -b -d -o NAME,SIZE,TYPE --noheadings 2>/dev/null | \
    awk '$3=="disk" && $2 > 17000000000000 && $2 < 22000000000000 {print "/dev/"$1}')

if [[ -z "${CANDIDATES}" ]]; then
    err "20TB диск не найден автоматически.
Варианты:
  1. Проверь: lsblk (должен быть диск ~18-20 TB в колонке SIZE)
  2. Если не подключён: dmesg | tail -50 | grep -i disk
  3. Укажи явно: DEVICE=/dev/sdX bash $0"
fi

# Если указано явно через env
if [[ -n "${DEVICE:-}" ]]; then
    CANDIDATE="${DEVICE}"
    log "Использую DEVICE=${CANDIDATE}"
else
    COUNT=$(echo "${CANDIDATES}" | wc -l)
    if [[ $COUNT -gt 1 ]]; then
        warn "Найдено несколько кандидатов:"
        echo "${CANDIDATES}"
        err "Выбери один: DEVICE=/dev/sdX bash $0"
    fi
    CANDIDATE=$(echo "${CANDIDATES}" | head -n1)
fi

log "Выбран: ${CANDIDATE}"
lsblk "${CANDIDATE}"

# ---- 3. Не перезатирать используемый диск ----
if mount | grep -q "${CANDIDATE}"; then
    warn "${CANDIDATE} уже смонтирован! Проверь mount | grep ${CANDIDATE}"
    warn "Пропускаю форматирование, только обновлю структуру."
    SKIP_FORMAT=1
else
    SKIP_FORMAT=0
fi

# Также не трогать если есть уже ext4/xfs
if [[ $SKIP_FORMAT -eq 0 ]]; then
    EXISTING_FS=$(sudo blkid -s TYPE -o value "${CANDIDATE}" 2>/dev/null || echo "")
    if [[ -n "${EXISTING_FS}" ]]; then
        warn "На ${CANDIDATE} уже есть файловая система: ${EXISTING_FS}"
        read -rp "Переформатировать? Данные БУДУТ ПОТЕРЯНЫ. (type 'FORMAT' to confirm): " CONFIRM
        if [[ "${CONFIRM}" != "FORMAT" ]]; then
            log "Пропускаю форматирование, буду просто использовать существующий FS"
            SKIP_FORMAT=1
        fi
    fi
fi

# ---- 4. Форматирование (если нужно) ----
if [[ $SKIP_FORMAT -eq 0 ]]; then
    read -rp "⚠️  Форматировать ${CANDIDATE} как ext4 (label=${LABEL})? Всё будет потеряно. (yes/no): " CONFIRM
    if [[ "${CONFIRM}" != "yes" ]]; then
        err "Отмена"
    fi

    log "Форматирую ${CANDIDATE} ..."
    # Оптимизация под большие файлы (LLM safetensors 5-10 GB):
    #   -m 1     — зарезервировать 1% для root (вместо 5%, экономим ~200 GB)
    #   -T largefile4 — блоки 4MB для больших файлов
    sudo mkfs.ext4 -L "${LABEL}" -m 1 -T largefile4 -F "${CANDIDATE}"
fi

# ---- 5. Mount point ----
if [[ ! -d "${MOUNT_POINT}" ]]; then
    log "Создаю ${MOUNT_POINT}"
    sudo mkdir -p "${MOUNT_POINT}"
fi

# ---- 6. UUID для fstab ----
UUID=$(sudo blkid -s UUID -o value "${CANDIDATE}")
log "UUID: ${UUID}"

# ---- 7. Обновить /etc/fstab (идемпотентно) ----
FSTAB_ENTRY="UUID=${UUID}  ${MOUNT_POINT}  ${FS_TYPE}  defaults,noatime,nodiratime,lazytime  0  2"
if ! grep -q "${UUID}" /etc/fstab; then
    log "Добавляю в /etc/fstab"
    echo "${FSTAB_ENTRY}" | sudo tee -a /etc/fstab
else
    log "UUID уже в /etc/fstab"
fi

# ---- 8. Монтирование ----
if ! mountpoint -q "${MOUNT_POINT}"; then
    log "Монтирую ${MOUNT_POINT}"
    sudo mount "${MOUNT_POINT}"
fi
mountpoint "${MOUNT_POINT}" || err "Mount не удался"

# ---- 9. Структура каталогов ----
log "Создаю структуру..."
sudo mkdir -p \
    "${MOUNT_POINT}/hf-cache" \
    "${MOUNT_POINT}/vllm-cache" \
    "${MOUNT_POINT}/gguf" \
    "${MOUNT_POINT}/backups" \
    "${MOUNT_POINT}/logs"

# ---- 10. Permissions ----
# Determine docker/claude user
USER_TO_OWN=$(logname 2>/dev/null || echo "${SUDO_USER:-root}")
USER_UID=$(id -u "${USER_TO_OWN}")
USER_GID=$(id -g "${USER_TO_OWN}")
log "Ownership → ${USER_TO_OWN} (${USER_UID}:${USER_GID})"
sudo chown -R "${USER_UID}:${USER_GID}" "${MOUNT_POINT}"
sudo chmod -R 775 "${MOUNT_POINT}"

# ---- 11. Symlink для совместимости со старым путём ----
if [[ -d /data/projects/kyc ]]; then
    if [[ ! -e /data/projects/kyc/models ]]; then
        log "Symlink: /data/projects/kyc/models → ${MOUNT_POINT}"
        sudo ln -sf "${MOUNT_POINT}" /data/projects/kyc/models
    fi
fi

# ---- 12. Финальная проверка ----
log ""
log "✅ Готово!"
df -h "${MOUNT_POINT}"
log ""
log "Следующие шаги:"
log "  1. cd /data/projects/kyc/deployment  # (или где лежит bundle)"
log "  2. cp .env.example .env && nano .env  # вписать HF_TOKEN"
log "  3. export HF_HOME=${MOUNT_POINT}/hf-cache"
log "  4. python scripts/prefetch_models.py  # скачать все 3 модели (~102 GB)"
