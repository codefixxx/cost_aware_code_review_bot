import asyncio
import random
import re
import time
from typing import Any

import httpx

from app.domain.models import LLMResponse, TokenUsage
from app.integrations.llm.errors import (
    LLMMalformedResponseError,
    LLMModelUnavailableError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMTransientError,
)

_RETRY_AFTER_MSG_RE = re.compile(
    r"try again in\s+(\d+(?:\.\d+)?)\s*(ms|s)\b",
    re.IGNORECASE,
)


def _is_daily_quota_error(message: str) -> bool:
    lowered = message.lower()
    return any(
        token in lowered
        for token in ("requests per day", "tokens per day", "daily", "rpd", "tpd")
    )


def _parse_retry_after(headers: httpx.Headers, message: str = "") -> float | None:
    raw = headers.get("retry-after")
    if raw is not None:
        try:
            return min(60.0, max(0.0, float(raw)))
        except ValueError:
            pass
    match = _RETRY_AFTER_MSG_RE.search(message)
    if match:
        val = float(match.group(1))
        unit = match.group(2).lower()
        seconds = val / 1000.0 if unit == "ms" else val
        return min(60.0, max(0.0, seconds + 0.5))
    return None


def _extract_error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text or f"HTTP {response.status_code}"
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
            if isinstance(msg, str):
                return msg
    return str(data)


class OpenAICompatProvider:
    """OpenAI-compatible chat-completions adapter (Groq, Gemini OpenAI-compat)."""

    def __init__(
        self,
        *,
        provider_name: str,
        api_key: str,
        base_url: str,
        allowed_model_ids: set[str],
        max_retries: int = 3,
        base_backoff_seconds: float = 2.0,
    ) -> None:
        self._provider_name = provider_name
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._allowed_model_ids = allowed_model_ids
        self._max_retries = max_retries
        self._base_backoff_seconds = base_backoff_seconds

    def _compute_sleep(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return retry_after
        if self._base_backoff_seconds <= 0:
            return 0.0
        jitter = random.uniform(0.0, 0.25 * self._base_backoff_seconds)
        return float(self._base_backoff_seconds * (2**attempt) + jitter)

    def _parse_success(
        self,
        *,
        requested_model: str,
        payload: Any,
        latency_ms: int,
    ) -> LLMResponse:
        if not isinstance(payload, dict):
            raise LLMMalformedResponseError(
                f"{self._provider_name} response JSON must be an object."
            )
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMMalformedResponseError(
                f"{self._provider_name} response missing non-empty 'choices'."
            )
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMMalformedResponseError(
                f"{self._provider_name} response missing string message content."
            )

        usage_raw = payload.get("usage")
        if isinstance(usage_raw, dict):
            usage = TokenUsage(
                input_tokens=usage_raw.get("prompt_tokens"),
                output_tokens=usage_raw.get("completion_tokens"),
            )
        else:
            usage = TokenUsage()

        actual_model = payload.get("model")
        return LLMResponse(
            content=content,
            provider=self._provider_name,
            requested_model=requested_model,
            actual_model=actual_model if isinstance(actual_model, str) else requested_model,
            usage=usage,
            provider_cost_usd=None,
            request_id=payload.get("id") if isinstance(payload.get("id"), str) else None,
            finish_reason=(
                first.get("finish_reason") if isinstance(first.get("finish_reason"), str) else None
            ),
            latency_ms=latency_ms,
        )

    async def generate(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> LLMResponse:
        """Invoke OpenAI-compatible chat completions with bounded retries."""
        if model not in self._allowed_model_ids:
            raise LLMModelUnavailableError(
                f"Model '{model}' is not in configured allowlist."
            )

        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": max_output_tokens,
            "temperature": 0.0,
        }

        for attempt in range(self._max_retries + 1):
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout_seconds) as client:
                    response = await client.post(url, headers=headers, json=body)
            except httpx.TimeoutException as exc:
                if attempt < self._max_retries:
                    await asyncio.sleep(self._compute_sleep(attempt, None))
                    continue
                raise LLMTransientError(
                    f"{self._provider_name} request timed out: {exc}"
                ) from exc
            except httpx.HTTPError as exc:
                if attempt < self._max_retries:
                    await asyncio.sleep(self._compute_sleep(attempt, None))
                    continue
                raise LLMTransientError(
                    f"{self._provider_name} HTTP transport error: {exc}"
                ) from exc

            latency_ms = int((time.perf_counter() - start) * 1000)

            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise LLMMalformedResponseError(
                        f"{self._provider_name} returned invalid JSON."
                    ) from exc
                return self._parse_success(
                    requested_model=model,
                    payload=payload,
                    latency_ms=latency_ms,
                )

            err_msg = _extract_error_message(response)
            if response.status_code == 404:
                raise LLMModelUnavailableError(
                    f"{self._provider_name} model '{model}' unavailable: {err_msg}"
                )

            if response.status_code == 429:
                if _is_daily_quota_error(err_msg):
                    raise LLMQuotaExhaustedError(
                        f"{self._provider_name} daily quota exhausted: {err_msg}"
                    )
                retry_after = _parse_retry_after(response.headers, err_msg)
                if attempt < self._max_retries:
                    await asyncio.sleep(self._compute_sleep(attempt, retry_after))
                    continue
                raise LLMRateLimitError(
                    f"{self._provider_name} rate limit exceeded: {err_msg}",
                    retry_after_seconds=retry_after,
                )

            if response.status_code >= 500:
                if attempt < self._max_retries:
                    await asyncio.sleep(self._compute_sleep(attempt, None))
                    continue
                raise LLMTransientError(
                    f"{self._provider_name} server error {response.status_code}: {err_msg}"
                )

            raise LLMModelUnavailableError(
                f"{self._provider_name} rejected request ({response.status_code}): {err_msg}"
            )

        raise LLMTransientError(f"{self._provider_name} retry loop exited unexpectedly.")
