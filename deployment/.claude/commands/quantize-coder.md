---
name: quantize-coder
description: Квантизовать Coder BF16 → FP8 через llm-compressor (Phase 3, ~1-2 часа GPU)
---

Квантизация Coder модели. ВАЖНО: не запускать параллельно с prefetch!

## Pre-check
```bash
# Модель скачана?
ls -lah /data/models/hf-cache/models--huihui-ai--Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated/snapshots/*/

# Prefetch завершён?
tmux ls | grep prefetch || echo "No prefetch session — OK"

# GPU свободна?
nvidia-smi | grep MiB
# Если что-то использует — подожди или останови
```

## Setup (один раз)
```bash
# Отдельный venv для квантизации (чтобы не конфликтовать)
python3 -m venv /data/models/envs/quantize
source /data/models/envs/quantize/bin/activate

# Тяжёлая установка ~15-20 мин
pip install torch==2.9.0 --index-url https://download.pytorch.org/whl/cu128
pip install llmcompressor compressed-tensors transformers==4.57.0 datasets accelerate

# Проверка
python -c "import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0))"
python /data/projects/kyc/deployment/scripts/quantize_coder_fp8.py --dry-run
```

## Запуск (в tmux)
```bash
tmux new -d -s quantize
tmux send -t quantize 'cd /data/projects/kyc/deployment' Enter
tmux send -t quantize 'source /data/models/envs/quantize/bin/activate' Enter
tmux send -t quantize 'export HF_HOME=/data/models/hf-cache' Enter
tmux send -t quantize 'export HUGGING_FACE_HUB_TOKEN=$(grep HF_TOKEN .env | cut -d= -f2)' Enter
tmux send -t quantize 'python scripts/quantize_coder_fp8.py 2>&1 | tee /data/models/logs/quantize-$(date +%Y%m%d-%H%M%S).log' Enter
```

## Мониторинг (каждые 10-15 мин)
```bash
# Прогресс
tmux capture-pane -t quantize -p -S -30

# GPU (во время квантизации должно быть 80-100%)
nvidia-smi

# Время: обычно 45-90 мин на RTX PRO 6000
```

## Критерий приёмки
```bash
ls -lah /data/models/hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8/
# Должно быть:
# - config.json
# - *.safetensors (общий размер ~32 GB)
# - tokenizer.json
# - chat_template.jinja

du -sh /data/models/hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8/
# ~32 GB
```

## Troubleshooting
| Error | Fix |
|-------|-----|
| OOM при загрузке BF16 | Модель 60 GB + overhead, нужна 96 GB GPU. Уменьши num_calibration_samples |
| "dataset not found" OpenCodeInstruct | Fallback на ultrachat сработает автоматически |
| "no kernel for fp8" | Обнови torch: `pip install torch==2.11.0 --index-url https://download.pytorch.org/whl/cu130` |
