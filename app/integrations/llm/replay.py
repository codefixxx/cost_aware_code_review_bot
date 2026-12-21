import hashlib

from app.domain.models import LLMResponse
from app.integrations.llm.errors import LLMModelUnavailableError


class ReplayLLMProvider:
    """Replays immutable recorded provider responses for EVALUATION mode."""

    def __init__(self, fixtures: dict[str, LLMResponse] | None = None) -> None:
        self._fixtures = fixtures or {}

    @staticmethod
    def build_key(model: str, user_prompt: str) -> str:
        """Build a deterministic lookup key from model ID and user prompt."""
        prompt_hash = hashlib.sha256(user_prompt.encode("utf-8")).hexdigest()
        return f"{model}::{prompt_hash}"

    async def generate(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> LLMResponse:
        """Return a recorded response without calling any external API."""
        key = self.build_key(model, user_prompt)
        if key in self._fixtures:
            return self._fixtures[key]
        fallback_key = f"{model}::prompt"
        if fallback_key in self._fixtures:
            return self._fixtures[fallback_key]
        raise LLMModelUnavailableError(
            f"No recorded evaluation fixture found for model='{model}' (key={key})."
        )
