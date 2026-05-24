FROM python:3.11-slim

WORKDIR /app

# Install CPU-only torch first (no CUDA/ROCm on this box for Python stack)
RUN pip install --no-cache-dir \
    --index-url https://download.pytorch.org/whl/cpu \
    torch==2.5.1

# Install remaining deps from PyPI
RUN pip install --no-cache-dir \
    fastapi==0.115.0 \
    uvicorn[standard]==0.32.0 \
    transformers==4.45.2 \
    prometheus-client==0.21.0

COPY router_service.py /app/

EXPOSE 8085

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8085/health', timeout=3).read()" || exit 1

CMD ["uvicorn", "router_service:app", "--host", "0.0.0.0", "--port", "8085", "--workers", "2"]
