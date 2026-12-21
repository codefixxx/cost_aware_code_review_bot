from app.core.config import ExecutionMode, ModelsConfig, Settings
from app.domain.models import LLMResponse
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.groq import GroqProvider
from app.integrations.llm.mock import MockLLMProvider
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

    if not settings.allows_live_inference or settings.groq_api_key is None:
        raise RuntimeError("Live GroqProvider requires EXECUTION_MODE=LIVE and GROQ_API_KEY.")

    settings.validate_against_models_config(models_cfg)
    return GroqProvider(
        api_key=settings.groq_api_key.get_secret_value(),
        base_url=settings.groq_base_url,
        allowed_model_ids=set(models_cfg.allowed_model_ids),
    )
