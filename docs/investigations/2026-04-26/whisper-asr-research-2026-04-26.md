# Whisper / ASR Models on HuggingFace — 2026-04 Production Audit

Prepared for: KyC Telegram bot (Russian + English voice), Alex1 (96 GB Blackwell, ~35 GB free) + Alex2 (24 GB RX 7900 XTX, ROCm 7.2). Audio inputs are .ogg / .mp3 / .m4a, 5 s – 5 min, ~50–200/day.

---

## TL;DR Recommendations

1. **`openai/whisper-large-v3-turbo` via `faster-whisper` (CTranslate2 INT8) — Alex1.** 809 M params, MIT, multilingual (99 languages incl. Russian), short audio finishes in <0.5 s on Blackwell, ~1.5 GB VRAM at INT8, ~3 GB at FP16. This is the best general-purpose pick for Telegram voice notes today: native multilingual, well-supported tooling, robust to .ogg/.m4a, and the WER cost vs full v3 is in the ~1 pp range on most languages while inference is ~5–8× faster.
2. **`antony66/whisper-large-v3-russian` (or Sber `GigaAM-v3-rnnt`) for high-quality Russian fallback.** antony66 reports CV17 RU WER 6.39 vs 9.84 for stock v3 — a meaningful drop for users dictating in Russian. GigaAM-v3 (Sber, MIT, 220–240 M params) claims SOTA Russian and an LLM-judge win-rate of 70:30 against Whisper-large-v3, but is Russian-only so it cannot replace v3-turbo as the default.
3. **`distil-whisper/distil-large-v3.5` — only if/when load grows or if you serve English-only paths.** 756 M, MIT, English-only, ~1.5× faster than large-v3-turbo on long-form, OOD WER 7.08% short-form. Skip unless you split the route by language.

NVIDIA Parakeet/Canary-flash and Mistral Voxtral are stronger on English benchmarks, but none of them solve the Russian + English problem in one model on this stack better than Whisper-turbo: Parakeet-TDT-0.6B-v2 and Canary-1b-flash are English/EU-only (no Russian); Voxtral-Small-24B is 24 B params and explicitly does **not** list Russian among its 8 supported languages, plus needs ~55 GB VRAM. Canary-1B-v2 *does* support Russian but no Russian WER is published — it goes in the "candidates to A/B" bucket, not the default.

---

## OpenAI Whisper original family

| Model | Params | License | LSpeech-clean | LSpeech-other | CV RU WER | RTFx (HF leaderboard) | VRAM FP16 | Notes |
|---|---|---|---|---|---|---|---|---|
| whisper-tiny | 39 M | Apache-2.0 | ~7.5 (est.) | ~17 (est.) | high | n/a | ~0.2 GB | toy quality on RU |
| whisper-base | 74 M | Apache-2.0 | ~5.0 (est.) | ~12 (est.) | high | n/a | ~0.3 GB | useful only as fallback |
| whisper-small | 244 M | Apache-2.0 | ~3.4 (est.) | ~7.6 (est.) | est. ~20 | n/a | ~1.0 GB | RU still rough |
| whisper-medium | 769 M | Apache-2.0 | ~2.9 | ~5.9 | est. ~14 | n/a | ~3 GB | last "small enough" multilingual baseline |
| whisper-large-v1 | 1.55 B | Apache-2.0 | 2.7 | 5.2 | est. ~12 | n/a | ~6 GB | superseded |
| whisper-large-v2 | 1.55 B | Apache-2.0 | 2.5 | 4.8 | est. ~11 | n/a | ~6 GB | superseded |
| whisper-large-v3 | 1.55 B | Apache-2.0 | **2.01** | **3.91** | **9.84** (CV17 RU) | ~32 | ~6 GB | reference baseline |
| whisper-large-v3-turbo | **809 M** | MIT | **2.10** | **4.24** | est. ~10–11 | **200.19** | ~3 GB / ~1.5 GB INT8 | 4 decoder layers, multilingual kept |

CV RU and FLEURS RU per-language values for Whisper sit in OpenAI's release figure (PR #1762 plot) but the discussion thread does not publish a numeric table. The 9.84 RU number is from the antony66 fine-tune card, evaluated on Common Voice 17.0 — it is the most widely cited RU baseline for stock large-v3 today.

---

## Whisper-large-v3-turbo (Oct 2024)

- HF: `openai/whisper-large-v3-turbo`. Architecture: same encoder as large-v3, decoder pruned **32 → 4 layers**. 809 M total params. Multilingual is preserved (all 99 languages).
- Speed: official RTFx 200.19 on Open ASR Leaderboard. Community reports 8× speed-up over large-v3 on short audio; on a 4090 with FA2, 70–100× real-time end-to-end via insanely-fast-whisper.
- WER cost vs large-v3: LibriSpeech-clean 2.10 vs 2.01, LibriSpeech-other 4.24 vs 3.91, VoxPopuli 11.87 vs 9.54 — i.e. tiny on read speech, more visible on parliament/long-form. Open ASR mean WER 7.30 vs 7.44, basically a wash.
- License: MIT (vs Apache-2.0 for stock Whisper).
- For Russian: there is no published per-language v3-turbo number, but the published deltas on LSpeech/VoxPopuli suggest RU CV17 lands around 10–11 WER (estimate). antony66 RU fine-tune of full v3 brings this to 6.39 — see the Russian section below.
- **Pick over v3 when:** latency matters and you don't need every last 0.5 pp of WER.
- **Don't pick over v3 when:** long-form (10+ min) accuracy is the priority, or input is heavy parliamentary / accented English.

---

## Distil-Whisper

| Model | Params | License | LSpeech-clean | LSpeech-other | OOD short avg | RTFx vs v3 | English-only? |
|---|---|---|---|---|---|---|---|
| distil-large-v2 | 756 M | MIT | ~3 | ~7 | ~10 | ~5.8× | yes |
| distil-large-v3 | 756 M | MIT | 2.54 | 5.19 | 9.7 | **6.3×** | yes |
| distil-large-v3.5 | 756 M | MIT | **2.37** | **5.04** | **7.08** | 1.46× vs v3-turbo (~9× vs v3) | yes |
| distil-medium.en | 394 M | MIT | ~3.6 | ~8.3 | ~12 | ~6× | yes |
| distil-small.en | 166 M | MIT | ~4.2 | ~10 | ~14 | ~6× | yes |

Notes:
- Distil-Whisper teacher-distillation, trained on pseudo-labels filtered at <10% teacher-WER. v3.5 expanded the corpus 4× to 98 k hours and added aggressive SpecAugment.
- v3.5 runs ~1.5× faster than `large-v3-turbo` on long-form and is competitive in short-form WER (7.08 vs 7.30 OOD). On *long-form* OOD distil-v3.5 falls ~1 pp behind turbo (11.39 vs 10.25).
- v3.5 ships GGML, CT2, OpenAI-Whisper, Candle, Transformers — but **no** ONNX in the official org as of 2026-04. (`distil-whisper/distil-large-v3.5-ONNX` exists as a community fork.)
- **All distil variants are English-only.** Do not use for Russian.

---

## Quantized variants (whisper.cpp / faster-whisper / ONNX)

| Runtime | Format | RU support | Typical VRAM (large-v3) | Typical RTFx 4090 (large-v3) | Notes |
|---|---|---|---|---|---|
| **faster-whisper (CT2)** | INT8 / FP16 / FP32 / INT8_FP16 / INT8_BF16 | yes (via Whisper) | INT8 ~3 GB, FP16 ~4.5 GB | 30–100× depending on batch | NVIDIA-only stock; ROCm fork: `Beinsezii/CTranslate2-rocm` |
| **whisper.cpp (GGML/GGUF)** | F16 / Q8_0 / Q5_K / Q5_0 / Q4_K / Q4_0 | yes | F16 ~3 GB, Q5_0 ~1.1 GB, Q4_0 ~0.9 GB | CPU usable; HIPBLAS/Metal/Vulkan/CUDA | best Alex2 fit |
| **insanely-fast-whisper** | FP16 + FA2 | yes | ~6 GB | 70–100× | Transformers + Flash Attention 2 |
| **WhisperX** | CT2 backend + diarization | yes | ~5 GB | similar to faster-whisper | adds wav2vec2 forced-align |
| **Whisper-ONNX** | INT8 / FP16 ONNX | yes | ~3 GB | weaker than CT2 in practice | Use for cross-platform / DirectML |
| **WhisperKit (Apple)** | CoreML | yes | n/a | Apple Silicon only | irrelevant on this stack |

Quality cliff for whisper.cpp quantization (community-reported, large-v2 baseline):
- F16 = baseline
- Q8_0 ≈ +0.0–0.5 WER (effectively lossless)
- Q5_K / Q5_1 ≈ +0.5–1.5 WER (recommended sweet spot)
- Q5_0 ≈ +1.0–2.0 WER
- Q4_K_M ≈ +2–3 WER
- Q4_0 ≈ +3–5 WER (visible degradation)

For Telegram-voice-grade audio (lossy, often noisy), Q5_K is the practical lower bound; Q4_0 can produce hallucinated Russian. **For Alex1, prefer faster-whisper INT8 (CT2) over whisper.cpp.** For Alex2 (ROCm) the choice is whisper.cpp HIPBLAS Q5_K *or* `CTranslate2-rocm` faster-whisper INT8 — both work on gfx1100 with ROCm 7.x but require the AMD-built PyTorch wheel (the PyPI wheel targets ROCm 6.2.4).

---

## Russian-specialized fine-tunes & Russian-native ASR

| Model | Base / arch | License | Russian WER | RTFx | Notes |
|---|---|---|---|---|---|
| antony66/whisper-large-v3-russian | Whisper-large-v3 | not declared (assume Apache-2.0 inherited; verify) | **CV17 RU 6.39** vs 9.84 stock | similar to v3 | trained on CV17 RU, 200 k+ rows; phone-call focus; runs anywhere stock Whisper runs |
| **GigaAM-v3 (e2e_rnnt / e2e_ctc)** | Conformer 220–240 M, Sber pretrain 700 k h RU | MIT | 30% WER drop vs GigaAM-v2 on new domains; LLM-judge 70:30 win vs Whisper-large-v3 | very high (220 M params) | InterSpeech 2025 paper; ONNX + Triton supported; **no public per-benchmark WER table** as of 2026-04 |
| GigaAM-v2 (e2e_rnnt) | same arch, 50 k h pretrain | MIT | reported SOTA on Russian Golos / OpenSTT / RuLibriSpeech / SOVA Farfield in v1/v2 papers | very high | predecessor of v3, still solid |
| Vosk-model-ru (Big) | Kaldi → Zipformer2 (k2 icefall) | Apache-2.0 | CV RU ~6.1 WER (Vosk-team self-report) | streaming-native | the streaming/on-prem incumbent for Russian |
| Vosk-model-small-ru | Zipformer2 small | Apache-2.0 | CV RU ~10–14 (est.) | very fast, CPU-only | mobile/edge |

Recommendation for the Russian path:
- If users predominantly dictate in Russian → run `GigaAM-v3-rnnt` as a parallel route, autodetect language with the Whisper feature extractor's first-frame language token. Win: ~30% relative WER drop on RU + 10× speed. Cost: ONNX/Triton bring-up, separate code path, no English support.
- If users mix RU and EN per message → keep `whisper-large-v3-turbo` as default; Russian quality is acceptable (est. 10–11 WER) and code is one path.
- For paying-tier Russian users, A/B route to `antony66/whisper-large-v3-russian`: same Whisper plumbing, ~3 pp WER win on CV17 RU, no infra change.

Sber/GigaChat ecosystem note: the Sber Nov 2025 release announcement mentions GigaAM family alongside GigaChat models, but the GigaAM repo (`salute-developers/GigaAM`) is the canonical artifact. License is MIT.

---

## SOTA non-Whisper alternatives (2025–2026)

| Model | Params | License | Languages | LSpeech-clean / -other | Open-ASR mean | Russian? | RTFx | VRAM | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| **NVIDIA Parakeet-TDT-0.6B-v2** | 600 M | CC-BY-4.0 | EN only | **1.69 / 3.19** | **6.05** | **no** | **3,386** (B=128) | 2 GB+ | #1 on Open ASR but **EN-only** |
| NVIDIA Parakeet-TDT-0.6B-v3 | 600 M | CC-BY-4.0 | 25 EU langs incl RU | (similar to v2 EN) | est. ~6.5 | yes (RU listed) | high | 2 GB+ | strong RU candidate, NeMo dependency |
| **NVIDIA Canary-1B-v2** | 978 M | CC-BY-4.0 | 25 EU incl RU + UK | 2.18 / 3.56 | est. ~6.5 | **yes** but no published RU WER | 749 | 6 GB | best multilingual non-Whisper, NeMo only, no streaming |
| NVIDIA Canary-1B-flash | 883 M | CC-BY-4.0 | EN/DE/FR/ES only | **1.48 / 2.87** | est. ~6.0 | **no** | 1,045 (A100), 1,669 (H100) | ~6 GB | excludes RU, skip for this stack |
| Canary-Qwen-2.5B | 2.5 B | CC-BY-4.0 | EN only + Qwen LLM | strong | est. ~5.5 | no | high | ~10 GB | hybrid ASR+LLM, English-only |
| **Mistral Voxtral-Small-24B-2507** | 24 B | Apache-2.0 | EN/ES/FR/PT/HI/DE/NL/IT (8) | 1.59 / 3.26 | 6.62 | **no** | 54 | **~55 GB BF16** | RU not listed; too big for ~35 GB free; SOTA for the 8 covered langs |
| Voxtral-Mini-3B-2507 | 3 B | Apache-2.0 | same 8 langs | strong | est. ~7 | no | high | ~7 GB BF16 | RU still not listed |
| Meta SeamlessM4T-v2-large | ~2.3 B | CC-BY-NC-4.0 | ~100 langs incl RU | n/a | n/a | **yes** but **WER 9.83 RU** ≈ Whisper-large-v3 | low | ~10 GB | **non-commercial license** kills it for production; matches Whisper RU but no win |
| Moonshine-base | 61 M | MIT | EN only | **3.38 / 8.15** | est. ~10 | no | **565.97** | ~0.3 GB | edge/realtime; not useful here |
| Moonshine-tiny | 27 M | MIT | EN only | ~5 / ~12 | est. ~12 | no | very high | ~0.2 GB | edge only |
| Moonshine-streaming-medium | ~300 M | MIT | EN only | strong | competitive with Whisper-large | no | streaming | ~1.5 GB | streaming win for EN, no RU |

Nothing in the non-Whisper bucket simultaneously: (a) supports Russian, (b) has Apache/MIT-class commercial license, (c) has a published RU WER, (d) fits comfortably on the box. Canary-1B-v2 comes closest (RU listed, CC-BY-4.0, ~6 GB) but published evaluation skipped the RU number — needs an internal A/B before adoption.

---

## Latency benchmarks (consolidated)

RTFx = seconds of audio processed per wall-clock second. Higher = faster. Numbers below are HF Open ASR Leaderboard public values where available, otherwise community/4090-class estimates.

| Model | Runtime | RTFx | Source |
|---|---|---|---|
| Parakeet-TDT-0.6B-v2 | NeMo, B=128 | **3,386** | HF leaderboard |
| Simplismart Whisper-v3-turbo | TRT-LLM | **~1,300** | vendor blog |
| Canary-1B-flash | NeMo, H100 | 1,669 | HF model card |
| Canary-1B-flash | NeMo, A100 | 1,045 | HF model card |
| Canary-1B-v2 | NeMo | 749 | HF leaderboard |
| Moonshine-base | Transformers | 566 | HF leaderboard |
| Whisper-large-v3-turbo | Transformers FP16 | 200.19 | HF leaderboard |
| insanely-fast-whisper large-v3 | Transformers + FA2 4090 | 70–100× | community |
| faster-whisper large-v3 INT8 | CT2 4090 | ~30–60× (varies w/ batch) | community |
| Distil-large-v3.5 | Transformers | ~290 (est., 1.46× turbo) | derived from card |
| Voxtral-Small-24B | vLLM | 54 | HF model card |

For 5–60 s Telegram clips, anything above RTFx 50 means transcription completes in <1 s — the bottleneck shifts to ffmpeg decode and Telegram's getFile latency, not the model.

---

## Recommended deployment

### Alex1 (96 GB Blackwell, ~35 GB free)

- **Default**: `openai/whisper-large-v3-turbo` via **`faster-whisper` 1.2+ (CTranslate2 INT8)**. ~1.5 GB VRAM, leaves the rest for vLLM. Headroom for ≥10 concurrent transcripts. Already-deployed `kyc_hf_cache` volume can host the CT2 conversion.
- **Russian premium route (optional, Phase X)**: `antony66/whisper-large-v3-russian` (same Whisper code path, just swap model id; ~6 GB FP16) *or* `salute-developers/GigaAM-v3-rnnt` via ONNX Runtime / Triton (~1 GB ONNX, sub-100 ms latency).
- **Streaming/realtime (future)**: not needed for Telegram voice notes. If introduced (live calls), Moonshine-streaming-medium for EN, GigaAM-v3 streaming for RU.
- Avoid: vLLM does **not** support encoder-decoder ASR yet (no Whisper kernels in vLLM 0.7.x). Don't try to colocate ASR inside vLLM — run a separate `faster-whisper` worker behind FastAPI.

### Alex2 (24 GB RX 7900 XTX, ROCm 7.2)

- **whisper.cpp + HIPBLAS** with `ggml-large-v3-turbo-q5_0.bin` (~600 MB on disk, ~1.5 GB VRAM at runtime). Compile with `WHISPER_HIPBLAS=1`. ROCm 7.2 + gfx1100 is supported per AMD ROCm blog and community guides.
- Alternative: `CTranslate2-rocm` fork + faster-whisper 1.2.1 + PyTorch 2.8 (AMD-built wheel, **not** PyPI). Validated by the WhisperX-on-ROCm-7.2 thread.
- Alex2 is currently saturated by llama.cpp Heretic chat (~20 GB / 21.4 GB). Putting ASR on Alex2 only makes sense if the chat model is paged in/out — better to leave ASR on Alex1.

### Russian quality vs English quality trade-off

| Strategy | RU quality | EN quality | Eng cost |
|---|---|---|---|
| Whisper-turbo only (default) | OK (est. WER 10–11) | strong (4.2/2.1) | none |
| Whisper-turbo + antony66 fallback on RU | strong (~6.4) | strong | trivial (model swap) |
| Whisper-turbo + GigaAM-v3 RU route | best (est. ~5) | strong | medium (ONNX/Triton) |
| Canary-1B-v2 only | unknown (untested RU) | strong (2.18/3.56) | medium (NeMo) |

### Streaming vs batch — when each matters for the Telegram bot

- Telegram voice notes are pre-recorded, downloaded as a complete file. **Batch is correct**; streaming buys nothing here.
- Streaming would matter if/when you add: real-time call dictation, live-transcribe-while-recording UI, or in-call interpretation. None are in the Phase 14–18 roadmap (`docs/onboarding/13-phase-history.md`).

---

## What to skip and why

1. **Voxtral-Small-24B-2507** — Russian not listed among 8 supported languages, ~55 GB VRAM in BF16 won't fit alongside vLLM-reasoning on the current 96 GB box.
2. **Canary-1B-flash** — supports only EN/DE/FR/ES. The "flash" speed advantage is wasted here because we need RU.
3. **SeamlessM4T-v2-large** — CC-BY-NC-4.0 is non-commercial, blocking any monetization. Russian WER at 9.83 ties Whisper-large-v3 anyway, so no quality argument.
4. **Whisper-tiny / -base / -small** — RU quality is too poor for Telegram dictation (estimate WER 15–25). Use only as last-resort fallback in CPU-only branches.
5. **Distil-Whisper distil-medium.en / distil-small.en** — English-only and worse than `large-v3-turbo` on a 4090; no Russian; no compelling niche on this stack.
6. **WhisperKit** — Apple Silicon only, irrelevant.
7. **Q4_0 GGUF Whisper quantizations** — visible Russian quality cliff (+3–5 WER) and prone to hallucinated text on noisy Telegram .ogg input. Stay at Q5_K or higher.

---

## Sources

- OpenAI Whisper original: https://github.com/openai/whisper
- whisper-large-v3 model card: https://huggingface.co/openai/whisper-large-v3
- whisper-large-v3-turbo card: https://huggingface.co/openai/whisper-large-v3-turbo
- Whisper large-v3 release discussion (per-language plot): https://github.com/openai/whisper/discussions/1762
- distil-large-v3 card: https://huggingface.co/distil-whisper/distil-large-v3
- distil-large-v3.5 card: https://huggingface.co/distil-whisper/distil-large-v3.5
- Distil-Whisper repo: https://github.com/huggingface/distil-whisper
- antony66/whisper-large-v3-russian: https://huggingface.co/antony66/whisper-large-v3-russian
- GigaAM repo (Sber): https://github.com/salute-developers/GigaAM
- GigaAM InterSpeech 2025 paper: https://arxiv.org/abs/2506.01192
- Sber GigaAM-v3 release news: https://www.gulftoday.ae/business/2025/11/23/europes-largest-open-source-release-sber-releases-a-line-of-cutting-edge-russian-neural-networks
- Vosk Russian models: https://huggingface.co/alphacep/vosk-model-ru and https://alphacephei.com/vosk/models
- NVIDIA Parakeet-TDT-0.6B-v2: https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2
- NVIDIA Parakeet-TDT-0.6B-v3: https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3
- NVIDIA Canary-1B-v2: https://huggingface.co/nvidia/canary-1b-v2
- NVIDIA Canary-1B-flash: https://huggingface.co/nvidia/canary-1b-flash
- Canary-1B-v2 / Parakeet-v3 paper: https://arxiv.org/abs/2509.14128
- Mistral Voxtral announcement: https://mistral.ai/news/voxtral
- Voxtral paper: https://arxiv.org/abs/2507.13264
- Voxtral-Small-24B card: https://huggingface.co/mistralai/Voxtral-Small-24B-2507
- Meta SeamlessM4T-v2-large: https://huggingface.co/facebook/seamless-m4t-v2-large
- SeamlessM4T vs Whisper Russian benchmark: https://medium.com/aimonks/seamlessm4t-vs-whisper-a-speech-to-text-benchmark-6dc873154825
- Moonshine: https://huggingface.co/UsefulSensors/moonshine and https://huggingface.co/UsefulSensors/moonshine-base
- Moonshine streaming: https://huggingface.co/UsefulSensors/moonshine-streaming-medium
- faster-whisper: https://github.com/SYSTRAN/faster-whisper
- whisper.cpp: https://github.com/ggml-org/whisper.cpp
- whisper.cpp quantization deepwiki: https://deepwiki.com/ggml-org/whisper.cpp/5.2-quantization
- whisper.cpp Q-variant quality discussion: https://github.com/ggml-org/whisper.cpp/discussions/859
- HF Open ASR Leaderboard: https://huggingface.co/spaces/hf-audio/open_asr_leaderboard
- ROCm Whisper blog (AMD): https://rocm.blogs.amd.com/artificial-intelligence/whisper/README.html
- WhisperX on ROCm 7.2 install guide: https://github.com/m-bain/whisperX/discussions/1364
- ROCm vs CUDA STT engines guide 2025: https://gist.github.com/danielrosehill/f7ae5e659a02e32d056eb7887203b7a4
- Modal blog on Whisper variants: https://modal.com/blog/choosing-whisper-variants
- Baseten "fastest cheapest Whisper" blog: https://www.baseten.co/blog/the-fastest-most-accurate-and-cost-efficient-whisper-transcription/
- Simplismart Whisper-v3-turbo throughput post: https://simplismart.ai/blog/fastest-whisper-v3-turbo-serving-millions-of-requests-at-1300-real-time-with-simplismart
- Tom's Hardware Whisper GPU benchmarks: https://www.tomshardware.com/news/whisper-audio-transcription-gpus-benchmarked
- llm-stats Whisper-Turbo overview: https://llm-stats.com/models/whisper-large-v3-turbo
- MLPerf Whisper inference benchmark v5.1: https://mlcommons.org/2025/09/whisper-inferencev5-1/

Numbers labelled "estimate" or "est." are derived from related benchmarks or community reports; treat with caution and validate via internal eval before production decisions.
