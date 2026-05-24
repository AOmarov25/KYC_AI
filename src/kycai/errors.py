"""Application error taxonomy."""

from __future__ import annotations


class KycAIError(Exception):
    """Base application error."""


class ConfigurationError(KycAIError):
    """Raised when required runtime configuration is invalid or missing."""


class ExternalServiceError(KycAIError):
    """Raised when an upstream dependency call fails."""


class SandboxExecutionError(KycAIError):
    """Raised when sandbox execution fails."""
