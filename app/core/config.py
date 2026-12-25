from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ExecutionMode(StrEnum):
    """Execution mode controlling whether live external inference is permitted."""

    TEST = "TEST"
    LIVE = "LIVE"
    EVALUATION = "EVALUATION"


class ModelLimits(BaseModel):
    """Provisional or configured provider rate/token limits for a model profile."""

    requests_per_minute: int = Field(gt=0)
    requests_per_day: int = Field(gt=0)
    tokens_per_minute: int = Field(gt=0)
    tokens_per_day: int = Field(gt=0)
    context_window: int = Field(gt=0)


class ModelProfile(BaseModel):
    """Configuration for a single logical model tier."""

    model_id: str = Field(min_length=1)
    max_output_tokens: int = Field(gt=0)
    timeout_seconds: float = Field(gt=0.0)
    limits: ModelLimits


class ModelTiers(BaseModel):
    """Logical model tiers used by the router."""

    small: ModelProfile
    large: ModelProfile


class ModelsConfig(BaseModel):
    """Versioned model allowlist and tier configuration."""

    version: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    allowed_model_ids: list[str] = Field(min_length=1)
    tiers: ModelTiers

    @model_validator(mode="after")
    def _validate_tiers_in_allowlist(self) -> "ModelsConfig":
        allowed = set(self.allowed_model_ids)
        for tier_name, profile in (("small", self.tiers.small), ("large", self.tiers.large)):
            if profile.model_id not in allowed:
                raise ValueError(
                    f"Tier '{tier_name}' model_id '{profile.model_id}' is not in allowlist."
                )
        return self


class RoutingThresholds(BaseModel):
    """Numeric thresholds for deterministic PR routing."""

    max_small_changed_lines: int = Field(gt=0)
    max_small_files: int = Field(gt=0)
    max_pr_diff_lines: int = Field(gt=0)
    max_pr_files: int = Field(gt=0)


class RoutingConfig(BaseModel):
    """Versioned deterministic routing policy configuration."""

    policy_version: str = Field(min_length=1)
    thresholds: RoutingThresholds
    high_risk_path_patterns: list[str] = Field(default_factory=list)
    high_risk_content_patterns: list[str] = Field(default_factory=list)
    low_risk_extensions: list[str] = Field(default_factory=list)


class ModelPricing(BaseModel):
    """Versioned pricing metadata for a model."""

    actual_tier: str = Field(min_length=1)
    input_per_million_usd: float = Field(ge=0.0)
    output_per_million_usd: float = Field(ge=0.0)
    equivalent_input_per_million_usd: float | None = Field(default=None, ge=0.0)
    equivalent_output_per_million_usd: float | None = Field(default=None, ge=0.0)


class PricingConfig(BaseModel):
    """Versioned pricing configuration with source and checked date."""

    pricing_version: str = Field(min_length=1)
    checked_date: str = Field(min_length=1)
    source_url: str = Field(min_length=1)
    currency: str = Field(min_length=1)
    models: dict[str, ModelPricing]


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    execution_mode: ExecutionMode = ExecutionMode.TEST
    llm_provider: str | None = None
    groq_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    gemini_api_key: SecretStr | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"

    small_model_id: str = "openai/gpt-oss-20b"
    large_model_id: str = "openai/gpt-oss-120b"

    models_config_path: Path = Path("configs/models.yaml")
    routing_config_path: Path = Path("configs/routing.yaml")
    pricing_config_path: Path = Path("configs/pricing.yaml")

    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/code_review_bot"
    redis_url: str = "redis://localhost:6379/0"

    github_webhook_secret: SecretStr | None = None
    github_app_id: str | None = None
    github_private_key_path: Path | None = None
    github_pat: SecretStr | None = None
    github_dry_run: bool = True

    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    @model_validator(mode="after")
    def _validate_live_credentials(self) -> "Settings":
        if self.execution_mode == ExecutionMode.LIVE:
            provider = (self.llm_provider or "groq").lower()
            key_map = {
                "groq": ("GROQ_API_KEY", self.groq_api_key),
                "gemini": ("GEMINI_API_KEY", self.gemini_api_key),
            }
            if provider not in key_map:
                raise ValueError(f"Unsupported LLM_PROVIDER '{provider}'.")
            env_name, secret = key_map[provider]
            raw_key = secret.get_secret_value() if secret else ""
            if not raw_key.strip():
                raise ValueError(f"{env_name} is required when EXECUTION_MODE=LIVE.")
        return self

    @property
    def allows_live_inference(self) -> bool:
        """Return True only when live inference is explicitly enabled."""
        return self.execution_mode == ExecutionMode.LIVE

    def validate_against_models_config(self, models_cfg: ModelsConfig) -> None:
        """Ensure environment model overrides are explicitly allowlisted."""
        allowed = set(models_cfg.allowed_model_ids)
        for label, model_id in (
            ("small_model_id", self.small_model_id),
            ("large_model_id", self.large_model_id),
        ):
            if model_id not in allowed:
                raise ValueError(
                    f"{label} '{model_id}' is not in configured allowlist: {sorted(allowed)}"
                )


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in configuration file: {path}")
    return data


def load_models_config(path: Path) -> ModelsConfig:
    """Load and validate models configuration from YAML."""
    return ModelsConfig.model_validate(_load_yaml_dict(path))


def load_routing_config(path: Path) -> RoutingConfig:
    """Load and validate routing policy configuration from YAML."""
    return RoutingConfig.model_validate(_load_yaml_dict(path))


def load_pricing_config(path: Path) -> PricingConfig:
    """Load and validate pricing configuration from YAML."""
    return PricingConfig.model_validate(_load_yaml_dict(path))
