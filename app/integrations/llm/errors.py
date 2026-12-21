class LLMProviderError(Exception):
    """Base error for LLM provider failures."""


class LLMRateLimitError(LLMProviderError):
    """Temporary capacity/RPM/TPM rate limit (retryable)."""

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class LLMQuotaExhaustedError(LLMProviderError):
    """Daily RPD/TPD quota exhausted (do not retry)."""


class LLMModelUnavailableError(LLMProviderError):
    """Requested model is unavailable or not in configured allowlist (do not retry)."""


class LLMTransientError(LLMProviderError):
    """Temporary 5xx or network timeout error (retryable)."""


class LLMMalformedResponseError(LLMProviderError):
    """Provider returned an unparseable or structurally invalid HTTP payload."""
