from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import (
    ExecutionMode,
    Settings,
    load_models_config,
    load_pricing_config,
    load_routing_config,
)


def test_test_mode_loads_without_groq_key_and_disallows_live_inference() -> None:
    settings = Settings(
        execution_mode=ExecutionMode.TEST,
        groq_api_key=None,
    )
    assert settings.execution_mode == ExecutionMode.TEST
    assert settings.allows_live_inference is False


def test_evaluation_mode_loads_without_groq_key_and_disallows_live_inference() -> None:
    settings = Settings(
        execution_mode=ExecutionMode.EVALUATION,
        groq_api_key=None,
    )
    assert settings.execution_mode == ExecutionMode.EVALUATION
    assert settings.allows_live_inference is False


@pytest.mark.parametrize("bad_key", [None, "", "   "])
def test_live_mode_requires_non_empty_groq_api_key(bad_key: str | None) -> None:
    with pytest.raises(ValidationError, match="GROQ_API_KEY"):
        Settings(
            execution_mode=ExecutionMode.LIVE,
            groq_api_key=bad_key,
        )


def test_live_mode_allows_live_inference_with_valid_key() -> None:
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        groq_api_key="gsk_test_valid_secret_value",
    )
    assert settings.allows_live_inference is True


def test_invalid_execution_mode_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(execution_mode="PROD")


def test_secrets_are_not_exposed_in_repr_or_str() -> None:
    secret_groq = "gsk_super_secret_12345"
    secret_webhook = "whsec_super_secret_67890"
    settings = Settings(
        execution_mode=ExecutionMode.LIVE,
        groq_api_key=secret_groq,
        github_webhook_secret=secret_webhook,
    )
    rendered = f"{settings!r} {settings!s}"
    assert secret_groq not in rendered
    assert secret_webhook not in rendered


def test_unallowlisted_model_id_rejected_against_models_config(tmp_path: Path) -> None:
    models_yaml = tmp_path / "models.yaml"
    models_yaml.write_text(
        """
version: "models-v1"
provider: "groq"
allowed_model_ids:
  - "openai/gpt-oss-20b"
  - "openai/gpt-oss-120b"
tiers:
  small:
    model_id: "gpt-4o"
    max_output_tokens: 2048
    timeout_seconds: 30.0
    limits:
      requests_per_minute: 10
      requests_per_day: 100
      tokens_per_minute: 8000
      tokens_per_day: 200000
      context_window: 131072
  large:
    model_id: "openai/gpt-oss-120b"
    max_output_tokens: 4096
    timeout_seconds: 45.0
    limits:
      requests_per_minute: 10
      requests_per_day: 100
      tokens_per_minute: 8000
      tokens_per_day: 200000
      context_window: 131072
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="allowlist"):
        load_models_config(models_yaml)


def test_settings_rejects_override_model_not_in_allowlist() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    settings = Settings(
        execution_mode=ExecutionMode.TEST,
        small_model_id="openai/gpt-4o-mini",
    )
    with pytest.raises(ValueError, match="allowlist"):
        settings.validate_against_models_config(models_cfg)


def test_load_project_configs_successfully() -> None:
    models_cfg = load_models_config(Path("configs/models.yaml"))
    routing_cfg = load_routing_config(Path("configs/routing.yaml"))
    pricing_cfg = load_pricing_config(Path("configs/pricing.yaml"))

    assert models_cfg.provider == "groq"
    assert models_cfg.tiers.small.model_id == "openai/gpt-oss-20b"
    assert models_cfg.tiers.large.model_id == "openai/gpt-oss-120b"
    assert routing_cfg.policy_version == "routing-v1"
    assert routing_cfg.thresholds.max_small_changed_lines == 100
    assert pricing_cfg.pricing_version == "pricing-v1"
    assert pricing_cfg.models["openai/gpt-oss-20b"].actual_tier == "free"


def test_routing_config_rejects_non_positive_thresholds(tmp_path: Path) -> None:
    routing_yaml = tmp_path / "routing.yaml"
    routing_yaml.write_text(
        """
policy_version: "routing-v1"
thresholds:
  max_small_changed_lines: 0
  max_small_files: 3
  max_pr_diff_lines: 1500
  max_pr_files: 25
high_risk_path_patterns: ["auth"]
low_risk_extensions: [".md"]
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_routing_config(routing_yaml)


def test_missing_config_file_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_models_config(tmp_path / "does_not_exist.yaml")
