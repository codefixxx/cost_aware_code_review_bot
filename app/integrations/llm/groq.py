from app.integrations.llm.openai_compat import (
    OpenAICompatProvider,
    _extract_error_message,
    _is_daily_quota_error,
    _parse_retry_after,
)

__all__ = [
    "GroqProvider",
    "_extract_error_message",
    "_is_daily_quota_error",
    "_parse_retry_after",
]


class GroqProvider(OpenAICompatProvider):
    """OpenAI-compatible Groq HTTP adapter with strict allowlist and quota handling."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        allowed_model_ids: set[str],
        max_retries: int = 3,
        base_backoff_seconds: float = 2.0,
    ) -> None:
        super().__init__(
            provider_name="groq",
            api_key=api_key,
            base_url=base_url,
            allowed_model_ids=allowed_model_ids,
            max_retries=max_retries,
            base_backoff_seconds=base_backoff_seconds,
        )
