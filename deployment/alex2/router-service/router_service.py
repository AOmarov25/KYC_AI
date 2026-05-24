"""KycAI Router Service — bge-m3-zeroshot classifier on Alex2:8085 (Phase 7C)."""
from __future__ import annotations

import logging
import time

import torch
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from transformers import pipeline

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="KycAI Router Service")

DEVICE = 0 if torch.cuda.is_available() else -1
logger.info("Loading bge-m3-zeroshot on device=%s", "cuda" if DEVICE == 0 else "cpu")
classifier = pipeline(
    "zero-shot-classification",
    model="MoritzLaurer/bge-m3-zeroshot-v2.0",
    device=DEVICE,
)

# Bilingual RU+EN descriptions → better multilingual accuracy on Russian queries.
CANDIDATE_LABELS = {
    "chat": "casual conversation, greeting, or simple everyday question",
    "reasoning": "deep analysis, reasoning, complex explanation, or multi-step problem solving",
    "code": "programming, code writing, debugging, refactoring, or software development",
}
LABELS_LIST = list(CANDIDATE_LABELS.values())
LABEL_TO_CATEGORY = {v: k for k, v in CANDIDATE_LABELS.items()}

route_requests_total = Counter(
    "kycai_router_requests_total",
    "Total routing requests",
    ["category", "confidence_bucket"],
)
route_latency = Histogram(
    "kycai_router_latency_seconds",
    "Routing classification latency",
    buckets=[0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0],
)
route_errors_total = Counter(
    "kycai_router_errors_total",
    "Router service errors",
    ["error_type"],
)


class RouteRequest(BaseModel):
    query: str
    max_length: int = 2000


class RouteResponse(BaseModel):
    category: str
    confidence: float
    all_scores: dict[str, float]
    latency_ms: float


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model": "MoritzLaurer/bge-m3-zeroshot-v2.0",
        "device": "cuda" if DEVICE == 0 else "cpu",
    }


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/route", response_model=RouteResponse)
def route(req: RouteRequest):
    start = time.time()
    try:
        query = req.query[: req.max_length] if len(req.query) > req.max_length else req.query

        if not query.strip():
            route_errors_total.labels(error_type="empty_query").inc()
            raise HTTPException(status_code=400, detail="Empty query")

        result = classifier(query, candidate_labels=LABELS_LIST)
        top_label = result["labels"][0]
        category = LABEL_TO_CATEGORY[top_label]
        confidence = float(result["scores"][0])

        all_scores = {
            LABEL_TO_CATEGORY[label]: float(score)
            for label, score in zip(result["labels"], result["scores"])
        }

        latency = time.time() - start
        route_latency.observe(latency)

        if confidence >= 0.7:
            bucket = "high"
        elif confidence >= 0.5:
            bucket = "medium"
        else:
            bucket = "low"
        route_requests_total.labels(category=category, confidence_bucket=bucket).inc()

        return RouteResponse(
            category=category,
            confidence=confidence,
            all_scores=all_scores,
            latency_ms=latency * 1000,
        )
    except HTTPException:
        raise
    except Exception as e:
        route_errors_total.labels(error_type="classification_error").inc()
        logger.exception("Route classification failed")
        raise HTTPException(status_code=500, detail=str(e))
