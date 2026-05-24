---
name: prefetch-models
description: Скачать 3 модели в /data/models/hf-cache (Phase 2)
---

Скачай 3 модели (~102 GB) на 20TB диск через tmux (переживёт разрыв SSH).

## Pre-check
```bash
df -h /data/models          # должно быть >= 150 GB free
grep HF_TOKEN /data/projects/kyc/.env | cut -d= -f2 | head -c 5 && echo "..."
                            # HF_TOKEN должен начинаться с hf_
```

## Выполнение
```bash
# Убедись что .venv создан
cd /data/projects/kyc/deployment
[[ -d .venv ]] || python3 -m venv .venv
source .venv/bin/activate
pip install -q "huggingface_hub[hf_transfer]==0.28.1" hf_transfer==0.1.9

# Запуск в tmux
tmux new -d -s prefetch
tmux send -t prefetch 'cd /data/projects/kyc/deployment && source .venv/bin/activate' Enter
tmux send -t prefetch 'export $(grep -v "^#" .env | xargs)' Enter
tmux send -t prefetch 'export HF_HUB_ENABLE_HF_TRANSFER=1 HF_HOME=/data/models/hf-cache' Enter
tmux send -t prefetch 'python scripts/prefetch_models.py 2>&1 | tee /data/models/logs/prefetch-$(date +%Y%m%d-%H%M%S).log' Enter

# Контроль (покажи мне output):
tmux capture-pane -t prefetch -p -S -40
du -sh /data/models/hf-cache
```

## Ожидаемый размер после завершения
- `models--sakamakismile--Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4/` ≈ 22 GB
- `models--huihui-ai--Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated/` ≈ 60 GB
- `models--Youssofal--Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF/` ≈ 20 GB (только Q4_K_M файл)

## Следующий шаг
После завершения → `/quantize-coder` (FP8 для vLLM) + scp GGUF на Alex2.
