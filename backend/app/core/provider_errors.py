"""Stable, sanitized provider errors. Never include credentials or raw URLs."""
from enum import StrEnum


class ProviderErrorCode(StrEnum):
    CANCELLED = "CANCELLED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    SOURCE_UNSUPPORTED = "SOURCE_UNSUPPORTED"
    SOURCE_DISABLED = "SOURCE_DISABLED"
    ACCESS_DENIED = "ACCESS_DENIED"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    ASSET_NOT_READY = "ASSET_NOT_READY"
    INVALID_MEDIA = "INVALID_MEDIA"
    NO_SPEECH = "NO_SPEECH"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"
    TEMPORARY_FAILURE = "TEMPORARY_FAILURE"
    INVALID_RESULT = "INVALID_RESULT"
    BUDGET_PAUSED = "BUDGET_PAUSED"


class ProviderError(Exception):
    def __init__(self, code: ProviderErrorCode, *, retryable: bool = False) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(code.value)
