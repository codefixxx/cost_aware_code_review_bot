from app.core.config import ExecutionMode, ModelsConfig, Settings
from app.domain.models import LLMResponse
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.groq import GroqProvider
from app.integrations.llm.mock import MockLLMProvider
from app.integrations.llm.openai_compat import OpenAICompatProvider
from app.integrations.llm.replay import ReplayLLMProvider


def build_llm_provider(
    settings: Settings,
    models_cfg: ModelsConfig,
    *,
    fixtures: dict[str, LLMResponse] | None = None,
) -> LLMProvider:
    """Construct the execution-mode-appropriate LLMProvider."""
    if settings.execution_mode == ExecutionMode.TEST:
        return MockLLMProvider()

    if settings.execution_mode == ExecutionMode.EVALUATION:
        return ReplayLLMProvider(fixtures=fixtures)

    if not settings.allows_live_inference:
        raise RuntimeError("Live inference requires EXECUTION_MODE=LIVE.")

    settings.validate_against_models_config(models_cfg)
    provider_name = (settings.llm_provider or models_cfg.provider).lower()
    allowed = set(models_cfg.allowed_model_ids)

    if provider_name == "groq":
        if settings.groq_api_key is None:
            raise RuntimeError("Live GroqProvider requires GROQ_API_KEY.")
        return GroqProvider(
            api_key=settings.groq_api_key.get_secret_value(),
            base_url=settings.groq_base_url,
            allowed_model_ids=allowed,
        )

    if provider_name == "gemini":
        if settings.gemini_api_key is None:
            raise RuntimeError("Live Gemini provider requires GEMINI_API_KEY.")
        return OpenAICompatProvider(
            provider_name="gemini",
            api_key=settings.gemini_api_key.get_secret_value(),
            base_url=settings.gemini_base_url,
            allowed_model_ids=allowed,
        )

    raise RuntimeError(f"Unsupported live LLM provider: '{provider_name}'.")
