# KycAI Infrastructure Design

**Date:** 2026-02-23
**Status:** Approved
**Approach:** A — Minimal

## Context

KycAI is a Telegram bot with FastAPI backend, vLLM-based LLM (Dolphin-Mistral + Qwen3-Coder), PostgreSQL + pgvector, Redis. 157 tests, 51% coverage. Deployment target: VPS with Docker Compose.

## Decisions

### 1. GitHub Repository
- Name: `kycai`, private
- Created via `gh repo create`
- Default branch: `master`

### 2. CI — GitHub Actions
- Single workflow `.github/workflows/ci.yml`
- Triggers: push, pull_request
- Single job: lint (ruff check + format --check) + test (pytest --cov)
- Python 3.12, no service containers (tests use mocks)
- Estimated runtime: ~2 minutes

### 3. Pre-commit
- `.pre-commit-config.yaml` with ruff-pre-commit
- Two hooks: `ruff` (check+fix) and `ruff-format`
- No secrets scanner (private repo)

### 4. Dependabot
- `.github/dependabot.yml`
- pip ecosystem, weekly schedule

### 5. Dockerfile
- Already exists as `backend.Dockerfile` — no changes needed
- Multi-stage build, python:3.12-slim base

## Out of Scope (for now)
- CD (auto-deploy to VPS)
- GHCR image publishing
- CodeQL security scanning
- Codecov integration
- Release tagging / conventional commits
- Staging/production environments
