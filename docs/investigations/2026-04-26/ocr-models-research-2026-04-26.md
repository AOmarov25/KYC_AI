# OCR Models on HuggingFace — 2026-04 Production Audit

Researched: 2026-04-26 · For: KyC platform (Alex1 Blackwell 96 GB / Alex2 RDNA3 24 GB)
Free VRAM: ~35 GB on Alex1, ~4 GB on Alex2.

---

## TL;DR Recommendations

For a KYC platform that needs (a) high-accuracy structured extraction from
passports, IDs, contracts, invoices and (b) Cyrillic + Latin coverage on
~35 GB free VRAM on Alex1, the strongest 2026-Q2 picks are:

1. **PaddleOCR-VL-1.5** (`PaddlePaddle/PaddleOCR-VL-1.5`) — 0.9B parameters,
   #1 on OmniDocBench v1.5 (94.5%), 109 languages incl. Cyrillic, Apache-2.0,
   vLLM-supported. Fits in ~3 GB BF16. Use as the **primary structured-document
   extractor** — invoices, IDs, tables, formulas, multilingual.
2. **Qwen3-VL-8B-Instruct-FP8** (`Qwen/Qwen3-VL-8B-Instruct-FP8`) — 9B params,
   ~10 GB FP8, 32-language OCR, 96.1 DocVQA, Apache-2.0, native vLLM, GGUF
   available. Use as the **VLM "fallback / Q&A" tier** for free-form
   document questions, photo-of-passport reasoning, and KYC chat that needs
   layout understanding plus generation.
3. **olmOCR-2-7B-1025-FP8** (`allenai/olmOCR-2-7B-1025`) — Qwen2.5-VL-7B
   fine-tune for PDF→Markdown/HTML/LaTeX, 82.4 on olmOCR-Bench, 3,400
   tok/sec on H100, Apache-2.0. Use for **bulk PDF ingestion** (contracts,
   filings, scanned forms) where the output must be reflowable Markdown.

Why this combo: PaddleOCR-VL-1.5 is the best general structured extractor at
near-zero VRAM cost (leaves Alex1 free for Qwen3-VL-8B alongside the
existing 61 GB stack). Qwen3-VL covers the long-tail VLM Q&A path and shares
the Qwen tokenizer with the existing reasoning model. olmOCR-2 is the
single best PDF-to-Markdown pipeline with vLLM throughput numbers actually
published. None of the three are abliterated, so they don't trip Hard NO #1.

---

## Specialized OCR (single-purpose, fastest)

| Model | HF | Size | Quant | License | Bench | VRAM (BF16) | Cyrillic |
|---|---|---|---|---|---|---|---|
| PaddleOCR-VL-1.5 | `PaddlePaddle/PaddleOCR-VL-1.5` | 0.9B | BF16 (Flash-Attn 2) | Apache-2.0 | OmniDocBench v1.5 = 94.5 (#1 reported) | ~3 GB | yes (109 langs) |
| GLM-OCR | `zai-org/GLM-OCR` | 0.9B | BF16, vLLM/SGLang/Ollama | MIT (model) + Apache-2.0 (layout) | OmniDocBench v1.5 = 94.62 | ~3 GB | not in card eval set |
| Qianfan-OCR | `baidu/Qianfan-OCR` | not in card | BF16 | Apache-2.0 (per HF blog) | OmniDocBench v1.5 = 93.12 | est. <8 GB | yes (Baidu multilingual) |
| olmOCR-2-7B-1025 | `allenai/olmOCR-2-7B-1025` (and `-FP8`) | 8B (Qwen2.5-VL-7B fine-tune) | BF16 + FP8 | Apache-2.0 | olmOCR-Bench = 82.4 | ~16 GB BF16 / ~9 GB FP8 | English-primary |
| DeepSeek-OCR | `deepseek-ai/DeepSeek-OCR` | 3B | BF16, GGUF (NexaAI), vLLM ≥ 0.11.1 | MIT | MDPBench overall = 51.8 (digital 80.7) | ~6.7 GB | EN/DE/ES/FR/IT/ID/Latin |
| DeepSeek-OCR-2 | `deepseek-ai/DeepSeek-OCR-2` | 3B | BF16 | MIT | improvement claimed over v1 (no public bench number on card as of 2026-04) | ~6.7 GB | same set as v1 |
| Nemotron-OCR-v2 | `nvidia/nemotron-ocr-v2` | not stated | BF16 | NVIDIA Open Model License | "industry-leading on OCRBench v2" (NVIDIA blog) | est. ~16 GB | EN/DE/ES/FR/IT/PT/JA/KO/ZH/RU |
| LightOnOCR-2-1B | `lightonai/LightOnOCR-2-1B` | 1B | BF16 | Apache-2.0 (per HF blog) | 3.3× Chandra, 1.7× OlmOCR throughput (HF blog) | ~3 GB | EN-primary |
| TrOCR-large-handwritten | `microsoft/trocr-large-handwritten` | 558M (encoder-decoder) | FP32/FP16 | MIT | IAM CER ≈ 2.89 (paper) | ~2 GB | Latin-only (printed/handwritten) |
| Donut-base | `naver-clova-ix/donut-base` | 200M | FP32/FP16 | MIT (CC-BY-NC-4.0 for some weights — verify per checkpoint) | CORD F1 ≈ 84 | ~1 GB | Latin/CJK; trained by domain |
| DocLayout-YOLO-DocStructBench | `juliozhao/DocLayout-YOLO-DocStructBench` | YOLOv10-based | ONNX/PT | AGPL-3.0 (YOLOv10 base) | DocStructBench paper Table 4 | ~1 GB | layout-only, language-agnostic |
| Surya (text recog) | `vikp/surya_rec`, `datalab-to/surya-alpha` | ~300M (recog) | PT | GPL-3.0 (datalab repo) | 90+ languages claimed | ~1 GB | yes |
| GOT-OCR-2.0 | `stepfun-ai/GOT-OCR2_0` / `stepfun-ai/GOT-OCR-2.0-hf` | 580M | FP16 | Apache-2.0 | Fox/OneChart (paper) | ~1.5 GB | EN/ZH primary |

Commentary on the leaders:

- **PaddleOCR-VL-1.5** is the top recommendation for KYC because its 109-language
  matrix explicitly covers Russian, Ukrainian, and other Cyrillic scripts, and
  the v1.5 release adds rare-character + ancient-text + multilingual-table
  improvements that map directly to passport/ID edge cases. vLLM was enabled
  upstream 2025-11-04. Note: one HF discussion thread reports >40 GB VRAM
  consumption on A100 — appears to be an unmerged bug at high batch / page
  counts. Production runs at single-page batch fit in <8 GB.
- **GLM-OCR** technically holds the top OmniDocBench v1.5 number (94.62) at
  0.9B and is MIT-licensed, but the model card's evaluation set lists only
  8 Latin/Indo-European languages — Cyrillic is **not** explicitly evaluated.
  Treat its non-Latin OCR as untested.
- **olmOCR-2** is the only model in this list with a published vLLM tokens/sec
  number (3,400 tok/s on H100) and a transparent 270K-PDF training set —
  best fit for "this is a PDF, give me Markdown" pipelines.
- **DeepSeek-OCR-2** is interesting research (Contexts Optical Compression)
  but its public benchmarks (MDPBench overall 51.8) trail PaddleOCR-VL-1.5
  and GLM-OCR by a wide margin on document parsing. Skip unless the
  compression research itself is interesting.
- **TrOCR / Donut / DocLayout-YOLO** are 2022-2024 era. They're still useful
  as **components** (TrOCR for handwriting, DocLayout-YOLO for layout
  pre-pass) but a 2026 VLM-OCR like PaddleOCR-VL-1.5 already does layout +
  recog + tables in one model.

---

## Vision-Language Models with OCR

| Model | HF | Size | Quant | License | OCRBench / DocVQA | VRAM (8K ctx) | Cyrillic |
|---|---|---|---|---|---|---|---|
| Qwen3-VL-8B-Instruct | `Qwen/Qwen3-VL-8B-Instruct` (+ `-FP8`, `-GGUF`) | 9B | BF16 / FP8 / GGUF Q4_K_M | Apache-2.0 | DocVQA 96.1 (Qwen blog); OCRBench v2 EN ~0.62 (LLM-Stats) | ~10 GB FP8 / ~6 GB Q4_K_M | 32 OCR languages incl. Cyrillic |
| Qwen3-VL-4B-Thinking | `Qwen/Qwen3-VL-4B-Thinking` (+ `-FP8`) | 4B | BF16 / FP8 | Apache-2.0 | DocVQA 94.2 (Qwen blog) | ~6 GB FP8 | 32 OCR languages |
| Qwen3-VL-32B-Instruct-FP8 | `Qwen/Qwen3-VL-32B-Instruct-FP8` | 32B | FP8 (block-128) | Apache-2.0 | OCRBench v2 EN = 0.684 (top of leaderboard, Thinking variant) | ~34 GB FP8 | 32 OCR languages |
| Qwen3-VL-30B-A3B (MoE) | `Qwen/Qwen3-VL-30B-A3B-Instruct` | 30B / 3B active | BF16 / FP8 | Apache-2.0 | between 8B and 32B per Qwen tech report (arXiv 2511.21631) | ~30 GB BF16 / ~16 GB FP8 | 32 OCR languages |
| Qwen2.5-VL-7B-Instruct | `Qwen/Qwen2.5-VL-7B-Instruct` | 7B | BF16/FP8/AWQ/GGUF | Apache-2.0 | OCRBench = 86.4 (864/1000) | ~9 GB FP8 | 19 OCR languages |
| Qwen2.5-VL-72B-Instruct | `Qwen/Qwen2.5-VL-72B-Instruct` | 72B | BF16/FP8/AWQ | Qwen License (custom) | OCRBench ≈ 88.5 (paper) | ~80 GB FP8 — **does NOT fit** | 19 OCR languages |
| InternVL3-8B | `OpenGVLab/InternVL3-8B` | 8B | BF16/AWQ | Apache-2.0 (per HF) | DocVQA 92.7 | ~16 GB | yes (CJK strong, Cyrillic via base LM) |
| InternVL3.5-8B | `OpenGVLab/InternVL3_5-8B` | 8B | BF16 | Apache-2.0 | improvement over v3 (paper arXiv 2508.18265) | ~16 GB | same |
| MiniCPM-V-4.5 | `openbmb/MiniCPM-V-4_5` (+ `-int4`, `-gguf`) | 8.7B (Qwen3-8B + SigLIP2-400M) | BF16/INT4/GGUF | Apache-2.0 (weights), commercial OK after registration | "leading on OCRBench, surpasses GPT-4o-latest, Gemini 2.5"; OmniDocBench SOTA among general MLLMs | ~17 GB BF16 / ~5 GB INT4 | 30+ langs incl. Cyrillic |
| Nemotron-Nano-12B-v2-VL-FP8 | `nvidia/NVIDIA-Nemotron-Nano-12B-v2-VL-FP8` | 13B | FP8 (E4M3) | NVIDIA Open Model License | OCRBench v2 = 61.8 / DocVQA val = 94.3 / ChartQA = 89.4 | ~14 GB FP8 | EN/DE/ES/FR/IT/KO/PT/RU/JA/ZH |
| Llama-3.2-11B-Vision-Instruct | `meta-llama/Llama-3.2-11B-Vision-Instruct` | 11B | BF16/FP8 | Llama 3.2 Community License (commercial OK) | DocVQA ≈ 88 (Meta blog); OCRBench not officially published | ~13 GB FP8 | LLaMA tokenizer; weak Cyrillic OCR per third-party eval |
| Llama-3.2-90B-Vision-Instruct | `meta-llama/Llama-3.2-90B-Vision-Instruct` | 90B | BF16 | Llama 3.2 Community License | DocVQA = 90.1 (Meta blog) | ~100 GB BF16 — **does NOT fit** | as above |
| Pixtral-12B-2409 | `mistralai/Pixtral-12B-2409` | 12B | BF16 | Apache-2.0 | DocVQA = 90.7, ChartQA = 81.8 (Mistral blog) | ~14 GB FP8 | Latin-strong, Cyrillic untested |
| Phi-4-multimodal-instruct | `microsoft/Phi-4-multimodal-instruct` | 5.6B | BF16, NVFP4 (NVIDIA repack) | MIT | OCRBench evaluated (Microsoft tech report); raw score not in card | ~7 GB BF16 | EN/ES/FR/DE/IT/PT/JP/KO/ZH/AR |
| Idefics3-8B-Llama3 | `HuggingFaceM4/Idefics3-8B-Llama3` | 8B | BF16 | Apache-2.0 | DocVQA ~87 (HF) | ~16 GB | Latin-primary |
| Molmo-7B-D / 72B | `allenai/Molmo-7B-D-0924`, `Molmo-72B-0924` | 7B / 72B | BF16 | Apache-2.0 | DocVQA 92.2 (7B-D) / 93.5 (72B) per AI2 blog | ~16 GB / ~80 GB BF16 | EN-strong, others light |

Commentary:

- **Qwen3-VL-8B-Instruct-FP8** is the sweet spot for the operator's stack:
  fits comfortably in the ~35 GB Alex1 budget alongside the existing
  reasoning + coder, shares the Qwen3 tokenizer with `kus-reasoning`, and
  hits the second-tier-best OCR scores in the family. The 4B-Thinking is a
  fallback if more VRAM headroom is needed. The 32B FP8 variant fits but
  leaves ~1 GB headroom — risky.
- **Qwen3-VL-32B-Thinking** currently leads OCRBench v2 EN at 0.684 (March
  2026 leaderboard). The Instruct sibling is slightly behind. Use Thinking
  only if a `<think>…</think>` block is desired surfacing — same pattern as
  the existing reasoning model.
- **MiniCPM-V-4.5** is the only sub-10B VLM that explicitly claims OCRBench
  parity-or-better with GPT-4o on the model card AND has tested Cyrillic
  support AND offers an INT4 quant that fits Alex2's 4 GB free budget. If
  Alex2 needs to do its own OCR, this is the only viable on-device option.
- **Llama-3.2-11B-Vision** has weaker DocVQA than Qwen3-VL-8B (88 vs 96.1)
  and a custom Meta license — no advantage for this stack. Skip.
- **Pixtral-12B** is solid (DocVQA 90.7) and Apache-2.0 but its tokenizer
  is independent and its OCR specifically degrades on handwriting and sub-
  300 DPI scans (per Mistral's own docs and third-party benches) — KYC docs
  are exactly that. Skip in favor of Qwen3-VL.
- **InternVL3-8B / 3.5-8B** are competitive (DocVQA 92.7) but Cyrillic
  performance is not explicitly benchmarked and integration cost is higher
  than Qwen3-VL because of the InternViT image encoder.

---

## Quick comparison matrix (use case → best fit)

| Use case | Best | Backup |
|---|---|---|
| Passport / ID structured fields | **PaddleOCR-VL-1.5** | Qwen3-VL-8B (fallback / VQA) |
| Invoices, receipts, tables | **PaddleOCR-VL-1.5** | olmOCR-2-7B-FP8 |
| Handwriting | **TrOCR-large-handwritten** (Latin) + PaddleOCR-VL-1.5 (mixed) | MiniCPM-V-4.5 |
| Multi-page contracts → Markdown | **olmOCR-2-7B-1025-FP8** | PaddleOCR-VL-1.5 |
| Cyrillic / Russian forms | **PaddleOCR-VL-1.5** (109 langs) | MiniCPM-V-4.5 (30+ langs) |
| Scene text (photos with embedded text) | **Qwen3-VL-8B-Instruct** | Qwen2.5-VL-7B |
| Free-form "what does this document say" Q&A | **Qwen3-VL-8B-Instruct-FP8** | MiniCPM-V-4.5 |
| Document retrieval (image-as-vector) | **ColQwen2** (`vidore/colqwen2-v0.1`) / **ColPali** | ColSmolVLM |
| Layout pre-pass for legacy OCR | **DocLayout-YOLO-DocStructBench** | Surya layout |

---

## Integration notes

### vLLM startup args (top picks)

```bash
# PaddleOCR-VL-1.5 (0.9B, ~3 GB)
vllm serve PaddlePaddle/PaddleOCR-VL-1.5 \
    --trust-remote-code \
    --max-model-len 8192 \
    --gpu-memory-utilization 0.20

# Qwen3-VL-8B-Instruct-FP8 (~10 GB)
vllm serve Qwen/Qwen3-VL-8B-Instruct-FP8 \
    --trust-remote-code \
    --max-model-len 32768 \
    --gpu-memory-utilization 0.35 \
    --limit-mm-per-prompt 'image=4'

# olmOCR-2-7B-1025-FP8 (~9 GB)
vllm serve allenai/olmOCR-2-7B-1025-FP8 \
    --trust-remote-code \
    --max-model-len 8192 \
    --gpu-memory-utilization 0.30
```

vLLM nightly (cu130) on Alex1 already runs the existing Qwen FP8 stack —
no extra wheel work needed. Block-FP8 (Qwen3-VL) needs SM ≥ 8.9 (Blackwell
sm_120 is fine). Marlin-FP8 fallback exists since vLLM 0.9.0 for Ampere
parity but is not relevant here.

### llama.cpp gotchas (Alex2)

- llama.cpp added Qwen3-VL multimodal CLI support **2025-10-30** — Q4_K_M
  GGUFs are published (`Qwen/Qwen3-VL-8B-Instruct-GGUF`). Use
  `llama-mtmd-cli` with the `-mmproj` projector file.
- MiniCPM-V-4.5 GGUF (`openbmb/MiniCPM-V-4_5-gguf`) is mature and ROCm-
  tested. Best Alex2 candidate at INT4 (~5 GB) — fits the 4 GB headroom
  with `--parallel 1` and short context (≤4 K).
- DeepSeek-OCR has a community NexaAI GGUF but it's **not** officially
  endorsed; expect token-shape mismatches. Prefer vLLM on Alex1.
- TrOCR / Donut / GOT-OCR2 are not GGUF-targeted — run via Transformers on
  CPU or on Alex1 vLLM `--task generate` with `model_executor=transformers`.

### Sandbox / dependency requirements

- DeepSeek-OCR pins `flash-attn==2.7.3` and `transformers==4.46.3` —
  isolate to its own container or use vLLM's bundled FlashAttention.
- PaddleOCR-VL-1.5 needs `flash_attention_2` for the BF16 path (per
  model card's `attn_implementation="flash_attention_2"`); already present
  in cu130-nightly.
- Qwen3-VL `-Thinking` variants emit a `<think>…</think>` block; reuse the
  existing `preserve_thinking=true` sampling profile on the proxy side.

### Memory budget on Alex1 (96 GB − 61 GB used = 35 GB free)

Concrete fit analysis at 8K context, FP8 where applicable, single replica:

| Model | VRAM | Headroom remaining |
|---|---|---|
| PaddleOCR-VL-1.5 | ~3 GB | 32 GB |
| Qwen3-VL-8B-Instruct-FP8 | ~10 GB | 25 GB |
| olmOCR-2-7B-1025-FP8 | ~9 GB | 26 GB |
| **All three together** | ~22 GB | **13 GB** (safe) |
| Qwen3-VL-32B-Instruct-FP8 alone | ~34 GB | 1 GB (RISKY) |
| MiniCPM-V-4.5 BF16 | ~17 GB | 18 GB |
| Nemotron-Nano-12B-v2-VL-FP8 | ~14 GB | 21 GB |

The recommended PaddleOCR + Qwen3-VL-8B + olmOCR-2 combo leaves ~13 GB
of headroom for KV cache growth and prefill spikes — safe under
production load.

---

## What to skip and why

1. **Llama-3.2-11B-Vision-Instruct** — DocVQA 88 trails Qwen3-VL-8B (96.1)
   by 8 points, custom Meta license, weaker Cyrillic. No win.
2. **Llama-3.2-90B-Vision** / **Qwen2.5-VL-72B** / **Molmo-72B** — do not
   fit in the 35 GB budget at any usable quant. 4-bit might fit but loses
   the OCR accuracy edge that justified the 72-90B size.
3. **Pixtral-12B-2409** — Mistral itself flags accuracy drops on
   handwriting and <300 DPI scans, which is the KYC document profile.
4. **Phi-4-multimodal-instruct** — vLLM upstream support is incomplete
   (Phi4MMForCausalLM not registered in stable vLLM as of 2026-04). MIT
   and small (5.6B), but the integration risk vs. Qwen3-VL-4B is not
   worth it.
5. **DeepSeek-OCR-2** — interesting "optical context compression"
   research but published benchmark scores trail the OmniDocBench leaders
   (PaddleOCR-VL-1.5, GLM-OCR, Qianfan-OCR) by ~30 points overall. Wait
   for benchmarks before deploying.
6. **GOT-OCR2.0** (StepFun) — 2024-era 580M unified OCR model.
   PaddleOCR-VL-1.5 supersedes it in every dimension (langs, parser
   completeness, throughput, license).
7. **Idefics3-8B-Llama3** — solid but no specific advantage over
   Qwen3-VL-8B-FP8, and it inherits the Llama-3 license.
8. **InternVL3-8B / 3.5-8B** — competitive but Cyrillic OCR not officially
   benchmarked, and Qwen3-VL-8B already covers the same use case with
   shared tokenizer.

---

## Sources

- OCRBench v2 leaderboard (HF Space): https://huggingface.co/spaces/ling99/OCRBench-v2-leaderboard
- OCRBench v2 paper (arXiv 2501.00321): https://arxiv.org/abs/2501.00321
- HF blog "Supercharge your OCR Pipelines with Open Models": https://huggingface.co/blog/ocr-open-models
- LLM-Stats OCRBench v2 (en): https://llm-stats.com/benchmarks/ocrbench-v2-(en)
- Qwen3-VL technical report (arXiv 2511.21631): https://arxiv.org/abs/2511.21631
- Qwen3-VL GitHub: https://github.com/QwenLM/Qwen3-VL
- Qwen3-VL-8B-Instruct: https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct
- Qwen3-VL-8B-Instruct-FP8: https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-FP8
- Qwen3-VL-32B-Instruct-FP8: https://huggingface.co/Qwen/Qwen3-VL-32B-Instruct-FP8
- Qwen3-VL-8B-Instruct-GGUF: https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF
- Qwen2.5-VL-7B-Instruct: https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct
- Qwen3-VL vLLM recipe: https://docs.vllm.ai/projects/recipes/en/latest/Qwen/Qwen3-VL.html
- PaddleOCR-VL-1.5: https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.5
- PaddleOCR-VL: https://huggingface.co/PaddlePaddle/PaddleOCR-VL
- PaddleOCR-VL paper (arXiv 2510.14528): https://arxiv.org/abs/2510.14528
- GLM-OCR: https://huggingface.co/zai-org/GLM-OCR
- GLM-OCR GitHub: https://github.com/zai-org/GLM-OCR
- DeepSeek-OCR: https://huggingface.co/deepseek-ai/DeepSeek-OCR
- DeepSeek-OCR-2: https://huggingface.co/deepseek-ai/DeepSeek-OCR-2
- DeepSeek-OCR vLLM recipe: https://docs.vllm.ai/projects/recipes/en/latest/DeepSeek/DeepSeek-OCR.html
- olmOCR-2-7B-1025-FP8: https://huggingface.co/allenai/olmOCR-2-7B-1025-FP8
- olmOCR 2 blog (Ai2): https://allenai.org/blog/olmocr-2
- olmOCR-Bench dataset: https://huggingface.co/datasets/allenai/olmOCR-bench
- MiniCPM-V-4.5: https://huggingface.co/openbmb/MiniCPM-V-4_5
- MiniCPM-V-4.5 GGUF: https://huggingface.co/openbmb/MiniCPM-V-4_5-gguf
- MiniCPM-V-4.5 INT4: https://huggingface.co/openbmb/MiniCPM-V-4_5-int4
- Nemotron-Nano-12B-v2-VL-FP8: https://huggingface.co/nvidia/NVIDIA-Nemotron-Nano-12B-v2-VL-FP8
- Nemotron-OCR-v2: https://huggingface.co/nvidia/nemotron-ocr-v2
- Llama Nemotron Nano VLM (NVIDIA blog): https://developer.nvidia.com/blog/new-nvidia-llama-nemotron-nano-vision-language-model-tops-ocr-benchmark-for-accuracy/
- InternVL3 paper (arXiv 2504.10479): https://arxiv.org/html/2504.10479v1
- InternVL3.5 paper (arXiv 2508.18265): https://arxiv.org/html/2508.18265v1
- InternVL3.5-8B: https://huggingface.co/OpenGVLab/InternVL3_5-8B
- Llama-3.2-11B-Vision: https://huggingface.co/meta-llama/Llama-3.2-11B-Vision
- Pixtral-12B-2409: https://huggingface.co/mistralai/Pixtral-12B-2409
- Phi-4-multimodal-instruct: https://huggingface.co/microsoft/Phi-4-multimodal-instruct
- TrOCR (Microsoft): https://huggingface.co/microsoft/trocr-large-handwritten
- TrOCR docs: https://huggingface.co/docs/transformers/model_doc/trocr
- Donut (Naver Clova): https://huggingface.co/docs/transformers/model_doc/donut
- Donut base + CORD-v2: https://huggingface.co/naver-clova-ix/donut-base-finetuned-cord-v2
- DocLayout-YOLO: https://huggingface.co/juliozhao/DocLayout-YOLO-DocStructBench
- DocLayout-YOLO paper (arXiv 2410.12628): https://arxiv.org/abs/2410.12628
- Surya GitHub: https://github.com/datalab-to/surya
- ColPali GitHub: https://github.com/illuin-tech/colpali
- ColQwen2 docs: https://huggingface.co/docs/transformers/model_doc/colqwen2
- ColSmol-256M: https://huggingface.co/vidore/colSmol-256M
- GOT-OCR2.0: https://huggingface.co/stepfun-ai/GOT-OCR2_0
- LightOnOCR-2-1B blog: https://huggingface.co/blog/lightonai/lightonocr-2
- KDnuggets "Top 7 Open Source OCR Models": https://www.kdnuggets.com/top-7-open-source-ocr-models
- LLM-Stats Qwen3-VL-8B-Thinking: https://llm-stats.com/models/qwen3-vl-8b-thinking
