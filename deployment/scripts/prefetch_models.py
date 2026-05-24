#!/usr/bin/env python3
"""
Prefetch моделей в HF cache
============================
Скачивает huihui-ai + sakamakismile + Youssofal модели на /data/models/hf-cache/

Время: 1-3 часа в зависимости от интернета.

Модели:
  1. Reasoning (NVFP4):    sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4  (~22 GB)
  2. Coder (BF16):         huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated (~60 GB)
                          → потом квантуем в FP8 через quantize_coder_fp8.py
  3. Chat (GGUF Q4):       Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF     (~20 GB)
                          (только Q4_K_M файл, не весь репо)

ИТОГО: ~102 GB на Alex1, ~20 GB на Alex2 (GGUF)

ENV:
    HF_TOKEN / HUGGING_FACE_HUB_TOKEN — обязательно
    HF_HUB_ENABLE_HF_TRANSFER=1       — rust-based скачивание (5-10x быстрее)
    HF_HOME                            — где кэш (на Alex1: /data/models/hf-cache)
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path


MODELS = {
    "reasoning": {
        "repo_id": "sakamakismile/Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4",
        "role": "Reasoning NVFP4 (Alex1)",
        "allow_patterns": [
            "*.safetensors", "*.json", "*.txt", "*.py",
            "tokenizer*", "chat_template*", "*.jinja",
        ],
        "approx_gb": 22,
    },
    "coder": {
        "repo_id": "huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated",
        "role": "Coder BF16 (Alex1, после квантуем в FP8)",
        "allow_patterns": [
            "*.safetensors", "*.json", "*.txt", "*.py",
            "tokenizer*", "chat_template*", "*.jinja",
        ],
        "approx_gb": 60,
    },
    "chat": {
        "repo_id": "Youssofal/Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF",
        "role": "Chat GGUF Q4_K_M (Alex2)",
        # Скачиваем только Q4_K_M + tokenizer
        "allow_patterns": [
            "*Q4_K_M*.gguf",
            "*.json",
            "tokenizer*",
            "README.md",
        ],
        "approx_gb": 20,
    },
}


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} PB"


def cache_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def download(role: str, repo_id: str, allow_patterns: list[str], approx_gb: int) -> float:
    from huggingface_hub import snapshot_download

    print(f"\n{'='*72}")
    print(f"⬇️  {role}")
    print(f"    repo: {repo_id}")
    print(f"    ~{approx_gb} GB")
    print(f"{'='*72}\n")
    t0 = time.time()
    snapshot_download(
        repo_id=repo_id,
        allow_patterns=allow_patterns,
        resume_download=True,
        max_workers=8,
    )
    return time.time() - t0


def main() -> int:
    parser = argparse.ArgumentParser(description="Prefetch моделей KycAI")
    parser.add_argument(
        "--only",
        choices=list(MODELS.keys()),
        help="Скачать только одну модель"
    )
    parser.add_argument(
        "--skip-space-check",
        action="store_true",
        help="Пропустить проверку свободного места",
    )
    args = parser.parse_args()

    # --- Проверка env ---
    if not os.environ.get("HF_TOKEN") and not os.environ.get("HUGGING_FACE_HUB_TOKEN"):
        print("❌ HF_TOKEN не установлен. Экспортируй перед запуском:")
        print("   export HF_TOKEN=hf_xxxxx")
        return 1

    if os.environ.get("HF_HUB_ENABLE_HF_TRANSFER") != "1":
        print("⚠️  HF_HUB_ENABLE_HF_TRANSFER не установлен — скачивание будет медленным.")
        print("   export HF_HUB_ENABLE_HF_TRANSFER=1")
        print("   pip install hf_transfer")

    hf_home = os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface"))
    hf_home_path = Path(hf_home)
    print(f"HF_HOME:   {hf_home_path}")
    print(f"Текущий размер: {human(cache_size(hf_home_path))}")

    # --- Проверка свободного места ---
    if not args.skip_space_check:
        import shutil
        free_gb = shutil.disk_usage(str(hf_home_path.parent if hf_home_path.parent.exists() else "/")).free / 1e9
        targets = [args.only] if args.only else list(MODELS.keys())
        needed_gb = sum(MODELS[k]["approx_gb"] for k in targets)
        print(f"Нужно:     ~{needed_gb} GB")
        print(f"Свободно:  {free_gb:.1f} GB")
        if free_gb < needed_gb * 1.2:
            print(f"❌ Мало места (запас 20% рекомендован). Нужно ≥{needed_gb * 1.2:.0f} GB")
            print("   Смонтируй 20TB диск: sudo bash scripts/alex1_mount_20tb.sh")
            return 1

    # --- Скачивание ---
    targets = [args.only] if args.only else list(MODELS.keys())
    total_time = 0.0
    for key in targets:
        cfg = MODELS[key]
        try:
            elapsed = download(
                role=cfg["role"],
                repo_id=cfg["repo_id"],
                allow_patterns=cfg["allow_patterns"],
                approx_gb=cfg["approx_gb"],
            )
            total_time += elapsed
            print(f"✅ {key}: {elapsed/60:.1f} min")
        except Exception as e:
            print(f"❌ {key}: {e}")
            return 1

    print(f"\n{'='*72}")
    print(f"✨ Всё скачано за {total_time/60:.1f} min")
    print(f"Размер: {human(cache_size(hf_home_path))}")
    print(f"{'='*72}")

    # --- Next steps hint ---
    if "coder" in targets:
        print("\n⚠️  Coder скачан в BF16. Для использования в vLLM нужен FP8.")
        print("   Запусти: python scripts/quantize_coder_fp8.py")
    if "chat" in targets:
        print("\n⚠️  Chat GGUF скачан на Alex1. Копия на Alex2:")
        print("   rsync -avP /data/models/hf-cache/models--Youssofal--Qwen3.6-35B-A3B-Abliterated-Heretic-GGUF/snapshots/*/Qwen3.6-35B-A3B-Abliterated-Heretic-Q4_K_M.gguf alex2:/data/kyc/models/gguf/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
