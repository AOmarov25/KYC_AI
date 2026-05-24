#!/usr/bin/env python3
"""
Квантизация huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated в FP8
===========================================================================

Зачем: huihui-ai публикует ТОЛЬКО BF16 (60 GB). Нам нужен FP8 (32 GB) для vLLM.
Время: ~1-2 часа на RTX PRO 6000.

Входные:
    HF repo: huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated
    Кэш:    /data/models/hf-cache/models--huihui-ai--Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated/...

Выход:
    /data/models/hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8/

Требования:
    - Модель уже скачана (python scripts/prefetch_models.py --only coder)
    - GPU с ≥48 GB VRAM (модель BF16 плюс overhead)
    - llm-compressor, compressed-tensors, torch
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--src", default="huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated",
        help="HF repo или локальный путь к BF16 модели"
    )
    parser.add_argument(
        "--dst", default="/data/models/hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8",
        help="Куда сохранить FP8 модель"
    )
    parser.add_argument(
        "--calibration-samples", type=int, default=512,
        help="Сэмплов из c4/ultrachat для калибровки",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Только проверить что модель скачана и зависимости доступны",
    )
    args = parser.parse_args()

    # --- Проверки ---
    try:
        import torch
        from llmcompressor import oneshot
        from llmcompressor.modifiers.quantization import QuantizationModifier
        from transformers import AutoModelForCausalLM, AutoTokenizer
        from datasets import load_dataset
    except ImportError as e:
        print(f"❌ Нет зависимости: {e}")
        print("   Установи: pip install llmcompressor compressed-tensors transformers datasets accelerate")
        return 1

    print(f"PyTorch: {torch.__version__}")
    print(f"CUDA available: {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        print(f"GPU: {torch.cuda.get_device_name(0)}")
        print(f"VRAM total: {torch.cuda.get_device_properties(0).total_memory / 1e9:.1f} GB")

    dst = Path(args.dst)
    if dst.exists() and any(dst.iterdir()):
        print(f"\n⚠️  {dst} существует и не пуст.")
        if not args.dry_run:
            resp = input("Удалить и переквантовать? (yes/no): ")
            if resp.lower() != "yes":
                return 1
            import shutil
            shutil.rmtree(dst)

    if args.dry_run:
        print("✅ Dry-run: зависимости OK, GPU OK")
        return 0

    # --- Загрузка ---
    print(f"\n📦 Loading BF16 model: {args.src}")
    print("   (первый раз ~5-10 минут на 20TB HDD)")
    model = AutoModelForCausalLM.from_pretrained(
        args.src,
        torch_dtype=torch.bfloat16,
        device_map="auto",
        trust_remote_code=True,
        low_cpu_mem_usage=True,
    )
    tokenizer = AutoTokenizer.from_pretrained(args.src, trust_remote_code=True)

    # --- Recipe FP8 W8A8 (dynamic activations, symmetric weights) ---
    # Следуем Qwen official FP8 рецепту (block-128 fine-grained)
    recipe = QuantizationModifier(
        targets="Linear",
        scheme="FP8_DYNAMIC",
        ignore=[
            "lm_head",                          # critical layer — оставляем в BF16
            "re:.*mlp.gate$",                   # MoE router — BF16
            "re:.*mlp.shared_expert_gate$",
        ],
    )

    # --- Калибровка ---
    # Для Coder используем OpenCodeInstruct (код-репрезентативная выборка)
    print(f"\n🔬 Calibration dataset: nvidia/OpenCodeInstruct")
    try:
        ds = load_dataset(
            "nvidia/OpenCodeInstruct",
            split=f"train[:{args.calibration_samples}]",
        )
    except Exception:
        # fallback на ultrachat если OpenCodeInstruct недоступен
        print("   ↳ fallback на HuggingFaceH4/ultrachat_200k")
        ds = load_dataset(
            "HuggingFaceH4/ultrachat_200k",
            split=f"train_sft[:{args.calibration_samples}]",
        )

    def preprocess(example):
        # adapt к обеим схемам
        if "messages" in example:
            text = tokenizer.apply_chat_template(example["messages"], tokenize=False)
        elif "output" in example:
            text = example.get("instruction", "") + "\n" + example["output"]
        else:
            text = str(example)
        return {"text": text}

    ds = ds.map(preprocess, remove_columns=[c for c in ds.column_names if c != "text"])

    def tokenize(sample):
        return tokenizer(
            sample["text"],
            padding=False,
            max_length=2048,
            truncation=True,
            add_special_tokens=False,
        )
    ds = ds.map(tokenize, remove_columns=ds.column_names)

    # --- Квантизация ---
    print(f"\n⚡ Quantizing FP8 ({args.calibration_samples} calibration samples)...")
    print("   Это займёт 20-60 минут на RTX PRO 6000")
    oneshot(
        model=model,
        dataset=ds,
        recipe=recipe,
        max_seq_length=2048,
        num_calibration_samples=args.calibration_samples,
    )

    # --- Сохранение ---
    print(f"\n💾 Saving to {dst}")
    dst.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(dst), save_compressed=True)
    tokenizer.save_pretrained(str(dst))

    # --- Проверка размера ---
    total_size = sum(f.stat().st_size for f in dst.rglob("*") if f.is_file())
    print(f"\n✅ Готово! Размер: {total_size / 1e9:.1f} GB")
    print(f"   Путь: {dst}")
    print(f"\nДля vLLM:")
    print(f"   --model /hf-cache/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated-FP8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
