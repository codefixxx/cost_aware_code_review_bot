from pydantic import BaseModel

from app.core.config import PricingConfig
from app.domain.models import TokenUsage


class CostBreakdown(BaseModel):
    """Separated actual spend vs. estimated equivalent list-price cost."""

    actual_cost_usd: float | None
    estimated_equivalent_cost_usd: float | None
    pricing_version: str
    currency: str
    is_estimate_complete: bool


def calculate_cost(
    model_id: str,
    usage: TokenUsage,
    pricing_cfg: PricingConfig,
    *,
    provider_cost_usd: float | None = None,
) -> CostBreakdown:
    """Calculate actual and estimated equivalent cost without fabricating missing data."""
    model_pricing = pricing_cfg.models.get(model_id)

    actual_cost: float | None = provider_cost_usd
    if actual_cost is None and model_pricing is not None and model_pricing.actual_tier == "free":
        actual_cost = 0.0

    estimated_equivalent: float | None = None
    is_complete = False

    if (
        model_pricing is not None
        and usage.input_tokens is not None
        and usage.output_tokens is not None
        and model_pricing.equivalent_input_per_million_usd is not None
        and model_pricing.equivalent_output_per_million_usd is not None
    ):
        estimated_equivalent = round(
            (usage.input_tokens / 1_000_000) * model_pricing.equivalent_input_per_million_usd
            + (usage.output_tokens / 1_000_000) * model_pricing.equivalent_output_per_million_usd,
            8,
        )
        is_complete = True

    return CostBreakdown(
        actual_cost_usd=actual_cost,
        estimated_equivalent_cost_usd=estimated_equivalent,
        pricing_version=pricing_cfg.pricing_version,
        currency=pricing_cfg.currency,
        is_estimate_complete=is_complete,
    )
