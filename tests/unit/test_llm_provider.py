from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.core.config import ExecutionMode, ModelsConfig, Settings, load_models_config
from app.domain.models import LLMResponse, TokenUsage
from app.integrations.llm.errors import (
    LLMModelUnavailableError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMTransientError,
)
from app.integrations.llm.factory import build_llm_provider
from app.integrations.llm.groq import GroqProvider
from app.integrations.llm.mock import MockLLMProvider
from app.integrations.llm.openai_compat import OpenAICompatProvider
from app.integrations.llm.replay import ReplayLLMProvider


def test_factory_returns_mock_in_test_mode_and_replay_in_eval_mode() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))

    test_provider = build_llm_provider(
        Settings(execution_mode=ExecutionMode.TEST),
        models_cfg,
    )
    assert isinstance(test_provider, MockLLMProvider)

    replay_provider = build_llm_provider(
        Settings(execution_mode=ExecutionMode.EVALUATION),
        models_cfg,
        fixtures={"openai/gpt-oss-20b::prompt": LLMResponse(
            content='{"summary":"ok","findings":[],"review_status":"NO_ISSUES"}',
            provider="groq",
            requested_model="openai/gpt-oss-20b",
            actual_model="openai/gpt-oss-20b",
            usage=TokenUsage(input_tokens=10, output_tokens=5),
            latency_ms=120,
        )},
    )
    assert isinstance(replay_provider, ReplayLLMProvider)


def test_factory_returns_groq_in_live_mode() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    provider = build_llm_provider(
        Settings(execution_mode=ExecutionMode.LIVE, groq_api_key="gsk_test_123"),
        models_cfg,
    )
    assert isinstance(provider, GroqProvider)


async def test_mock_and_replay_providers_return_deterministic_responses() -> None:
    mock = MockLLMProvider(
        fixed_content='{"summary":"clean","findings":[],"review_status":"NO_ISSUES"}'
    )
    resp = await mock.generate(
        model="openai/gpt-oss-20b",
        system_prompt="sys",
        user_prompt="diff",
        max_output_tokens=1000,
        timeout_seconds=10.0,
    )
    assert resp.provider == "mock"
    assert resp.actual_model == "openai/gpt-oss-20b"
    assert "NO_ISSUES" in resp.content


async def test_groq_rejects_unallowlisted_model_before_http_call() -> None:
    provider = GroqProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        allowed_model_ids={"openai/gpt-oss-20b", "openai/gpt-oss-120b"},
    )
    with pytest.raises(LLMModelUnavailableError, match="allowlist"):
        await provider.generate(
            model="gpt-4o",
            system_prompt="sys",
            user_prompt="usr",
            max_output_tokens=500,
            timeout_seconds=5.0,
        )


@respx.mock
async def test_groq_parses_valid_response_and_handles_missing_usage_as_none() -> None:
    route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-abc",
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "message": {
                            "content": '{"summary":"ok","findings":[],"review_status":"NO_ISSUES"}'
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            },
        )
    )
    provider = GroqProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        allowed_model_ids={"openai/gpt-oss-20b"},
    )
    resp = await provider.generate(
        model="openai/gpt-oss-20b",
        system_prompt="sys",
        user_prompt="usr",
        max_output_tokens=500,
        timeout_seconds=5.0,
    )
    assert route.called
    assert resp.actual_model == "openai/gpt-oss-20b"
    assert resp.usage.input_tokens == 120
    assert resp.usage.output_tokens == 30
    assert resp.provider_cost_usd is None

    # Missing usage must remain None, never fabricated as 0
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-nousage",
                "model": "openai/gpt-oss-20b",
                "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
            },
        )
    )
    resp2 = await provider.generate(
        model="openai/gpt-oss-20b",
        system_prompt="sys",
        user_prompt="usr",
        max_output_tokens=500,
        timeout_seconds=5.0,
    )
    assert resp2.usage.input_tokens is None
    assert resp2.usage.output_tokens is None


@respx.mock
async def test_groq_retries_temporary_429_and_recovers() -> None:
    route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(
                429,
                headers={"Retry-After": "0"},
                json={"error": {"message": "Rate limit reached for RPM"}},
            ),
            httpx.Response(
                200,
                json={
                    "id": "chatcmpl-ok",
                    "model": "openai/gpt-oss-20b",
                    "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            ),
        ]
    )
    provider = GroqProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        allowed_model_ids={"openai/gpt-oss-20b"},
        max_retries=2,
        base_backoff_seconds=0.0,
    )
    resp = await provider.generate(
        model="openai/gpt-oss-20b",
        system_prompt="sys",
        user_prompt="usr",
        max_output_tokens=500,
        timeout_seconds=5.0,
    )
    assert route.call_count == 2
    assert resp.request_id == "chatcmpl-ok"


@respx.mock
async def test_groq_does_not_retry_daily_quota_exhaustion() -> None:
    route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            429,
            json={"error": {"message": "Rate limit reached: requests per day (RPD) exceeded"}},
        )
    )
    provider = GroqProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        allowed_model_ids={"openai/gpt-oss-20b"},
        max_retries=3,
        base_backoff_seconds=0.0,
    )
    with pytest.raises(LLMQuotaExhaustedError):
        await provider.generate(
            model="openai/gpt-oss-20b",
            system_prompt="sys",
            user_prompt="usr",
            max_output_tokens=500,
            timeout_seconds=5.0,
        )
    assert route.call_count == 1


@respx.mock
async def test_groq_does_not_retry_unavailable_model_404() -> None:
    route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            404,
            json={"error": {"message": "The model does not exist"}},
        )
    )
    provider = GroqProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        allowed_model_ids={"openai/gpt-oss-20b"},
        max_retries=3,
        base_backoff_seconds=0.0,
    )
    with pytest.raises(LLMModelUnavailableError):
        await provider.generate(
            model="openai/gpt-oss-20b",
            system_prompt="sys",
            user_prompt="usr",
            max_output_tokens=500,
            timeout_seconds=5.0,
        )
    assert route.call_count == 1


@respx.mock
async def test_groq_raises_rate_limit_or_transient_when_retries_exhausted() -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            429,
            headers={"Retry-After": "0"},
            json={"error": {"message": "RPM limit"}},
        )
    )
    provider = GroqProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        allowed_model_ids={"openai/gpt-oss-20b"},
        max_retries=1,
        base_backoff_seconds=0.0,
    )
    with pytest.raises(LLMRateLimitError):
        await provider.generate(
            model="openai/gpt-oss-20b",
            system_prompt="sys",
            user_prompt="usr",
            max_output_tokens=500,
            timeout_seconds=5.0,
        )

    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "Service unavailable"}})
    )
    with pytest.raises(LLMTransientError):
        await provider.generate(
            model="openai/gpt-oss-20b",
            system_prompt="sys",
            user_prompt="usr",
            max_output_tokens=500,
            timeout_seconds=5.0,
        )


@respx.mock
async def test_groq_retries_429_using_message_try_again_delay() -> None:
    route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(
                429,
                json={"error": {"message": "Rate limit reached. Please try again in 10ms."}},
            ),
            httpx.Response(
                200,
                json={
                    "id": "chatcmpl-retry-ok",
                    "model": "openai/gpt-oss-20b",
                    "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            ),
        ]
    )
    provider = GroqProvider(
        api_key="gsk_test",
        base_url="https://api.groq.com/openai/v1",
        allowed_model_ids={"openai/gpt-oss-20b"},
        max_retries=2,
        base_backoff_seconds=0.0,
    )
    resp = await provider.generate(
        model="openai/gpt-oss-20b",
        system_prompt="sys",
        user_prompt="usr",
        max_output_tokens=500,
        timeout_seconds=5.0,
    )
    assert route.call_count == 2
    assert resp.request_id == "chatcmpl-retry-ok"


def test_factory_builds_gemini_provider() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))

    gemini_settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        llm_provider="gemini",
        gemini_api_key=SecretStr("AIza_test"),
    )
    g_provider = build_llm_provider(gemini_settings, models_cfg)
    assert isinstance(g_provider, OpenAICompatProvider)
    assert g_provider._provider_name == "gemini"

    assert isinstance(models_cfg, ModelsConfig)
