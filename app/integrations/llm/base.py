from typing import Protocol

from app.domain.models import LLMResponse


class LLMProvider(Protocol):
    """Provider-neutral interface for LLM code review generation."""

    async def generate(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> LLMResponse:
        """Generate a completion for the given prompts and model."""
        ...
