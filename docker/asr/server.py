"""OpenAI-compatible /v1/audio/transcriptions endpoint backed by
faster-whisper-large-v3-turbo INT8 (CTranslate2). Phase G.1.

Loads the model once at process start. Rejects requests larger than
~50 MB to bound memory; trims audio at the ffmpeg layer (file-based
input). Returns OpenAI WhisperVerbose schema by default; supports
``response_format=text`` for the simpler text-only response.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from faster_whisper import WhisperModel

logger = logging.getLogger("asr")
logging.basicConfig(level=logging.INFO)

MODEL_NAME = os.environ.get("WHISPER_MODEL", "Systran/faster-whisper-large-v3-turbo")
COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE_TYPE", "int8_float16")
DEVICE = os.environ.get("WHISPER_DEVICE", "cuda")
DEVICE_INDEX = int(os.environ.get("WHISPER_DEVICE_INDEX", "0"))
MAX_AUDIO_BYTES = int(os.environ.get("WHISPER_MAX_AUDIO_BYTES", str(50 * 1024 * 1024)))

logger.info(
    "asr.boot model=%s compute=%s device=%s idx=%d",
    MODEL_NAME, COMPUTE_TYPE, DEVICE, DEVICE_INDEX,
)
model = WhisperModel(
    MODEL_NAME,
    device=DEVICE,
    device_index=DEVICE_INDEX,
    compute_type=COMPUTE_TYPE,
    download_root="/root/.cache/huggingface/hub",
)
logger.info("asr.ready")

app = FastAPI(title="kyc-asr", version="0.1")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "model": MODEL_NAME}


@app.post("/v1/audio/transcriptions")
async def transcriptions(
    file: UploadFile = File(...),
    model_name: Optional[str] = Form(None, alias="model"),
    language: Optional[str] = Form(None),
    prompt: Optional[str] = Form(None),
    response_format: Optional[str] = Form("json"),
    temperature: Optional[float] = Form(0.0),
):
    raw = await file.read()
    if len(raw) > MAX_AUDIO_BYTES:
        raise HTTPException(413, f"audio_too_large > {MAX_AUDIO_BYTES} bytes")

    suffix = os.path.splitext(file.filename or "")[1] or ".bin"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(raw)
        tmp_path = tmp.name

    try:
        loop = asyncio.get_running_loop()
        segments, info = await loop.run_in_executor(
            None,
            lambda: model.transcribe(
                tmp_path,
                language=language,
                initial_prompt=prompt or None,
                temperature=temperature or 0.0,
                vad_filter=True,
                beam_size=5,
            ),
        )
        # ``segments`` is a generator — materialise on the same thread.
        seg_list = await loop.run_in_executor(None, list, segments)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    text = " ".join(s.text.strip() for s in seg_list).strip()

    if response_format == "text":
        return PlainTextResponse(text)
    if response_format == "verbose_json":
        return JSONResponse({
            "task": "transcribe",
            "language": info.language,
            "duration": info.duration,
            "text": text,
            "segments": [
                {
                    "id": i,
                    "start": s.start,
                    "end": s.end,
                    "text": s.text.strip(),
                    "avg_logprob": s.avg_logprob,
                    "compression_ratio": s.compression_ratio,
                    "no_speech_prob": s.no_speech_prob,
                }
                for i, s in enumerate(seg_list)
            ],
        })
    # default: OpenAI-compatible "json" — just text
    return JSONResponse({"text": text})
