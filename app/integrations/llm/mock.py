from app.domain.models import LLMResponse, TokenUsage


class MockLLMProvider:
    """Deterministic mock LLM provider for TEST mode."""

    def __init__(
        self,
        *,
        fixed_content: str = '{"summary":"ok","findings":[],"review_status":"NO_ISSUES"}',
        input_tokens: int = 100,
        output_tokens: int = 25,
        latency_ms: int = 15,
    ) -> None:
        self._fixed_content = fixed_content
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._latency_ms = latency_ms

    async def generate(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> LLMResponse:
        """Return a deterministic fixture response without any network call."""
        return LLMResponse(
            content=self._fixed_content,
            provider="mock",
            requested_model=model,
            actual_model=model,
            usage=TokenUsage(
                input_tokens=self._input_tokens,
                output_tokens=self._output_tokens,
            ),
            provider_cost_usd=None,
            request_id="mock-req-1",
            finish_reason="stop",
            latency_ms=self._latency_ms,
        )
