# Phase G.1 — minimal OpenAI-compatible faster-whisper ASR server.
# Based on nvidia/cuda:12.6.0 runtime + Python 3.12 + faster-whisper 1.1.1
# (Systran fork) + a tiny FastAPI shim that exposes
# /v1/audio/transcriptions matching the OpenAI Whisper API shape so the
# bot can call it via the existing AsyncOpenAI client.
FROM nvidia/cuda:12.6.0-runtime-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip ffmpeg curl ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Pin versions so build is reproducible. faster-whisper 1.1.1 is the
# stable release that supports large-v3-turbo at INT8.
# Ubuntu 22.04 ships pip 22.x — no PEP 668 marker, plain `pip install`
# works without --break-system-packages (which is a 24.04+ pip 23+ flag).
RUN pip3 install \
    "faster-whisper==1.1.1" \
    "fastapi==0.115.5" \
    "uvicorn[standard]==0.32.0" \
    "python-multipart==0.0.17" \
    "huggingface_hub[hf_xet]==0.34.4"

WORKDIR /app
COPY server.py /app/server.py

EXPOSE 8000
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
