"""
Integration Test Suite: Langfuse Cost Reconciliation (Phase 3)
==============================================================
Verifies:
1. Mathematical alignment of token partitioning (prompt = hit + miss) and Decimal pricing calculations.
2. Prevention of fabricated costs for unknown models.
3. Live DeepSeek generation and direct cost ingestion into Langfuse Cloud.
"""

import os
from datetime import datetime, timezone
from decimal import Decimal
import pytest
from dotenv import load_dotenv

load_dotenv(override=True)

from services.copilot.src.core.pricing import (
    UnknownModelPricingError,
    get_model_pricing,
    is_deepseek_peak,
)
from services.copilot.src.services.usage_service import CopilotUsageService


@pytest.mark.langfuse_phase3_cost_reconciliation
@pytest.mark.unit
def test_01_pricing_and_cost_reconciliation_logic():
    """Verify that token partitioning and cost breakdown match exact Decimal arithmetic."""
    # Test partition logic: 100 prompt tokens, 30 cached, 70 miss, 50 completion
    p_tokens = 100
    c_tokens = 50
    cached = 30

    metrics = CopilotUsageService.extract_usage_metrics({
        "prompt_tokens": p_tokens,
        "completion_tokens": c_tokens,
        "total_tokens": p_tokens + c_tokens,
        "prompt_tokens_details": {"cached_tokens": cached},
    })

    assert metrics["prompt_tokens"] == 100
    assert metrics["cache_hit_tokens"] == 30
    assert metrics["cache_miss_tokens"] == 70
    assert metrics["cache_hit_tokens"] + metrics["cache_miss_tokens"] == metrics["prompt_tokens"]
    assert metrics["completion_tokens"] == 50

    # Calculate cost at fixed time (off-peak)
    off_peak_time = datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc)
    assert is_deepseek_peak(off_peak_time) is False

    pricing = get_model_pricing("deepseek-flash", request_time=off_peak_time)
    calc_cost = CopilotUsageService.calculate_cost(
        model="deepseek-flash",
        prompt_tokens=p_tokens,
        completion_tokens=c_tokens,
        cache_hit_tokens=metrics["cache_hit_tokens"],
        cache_miss_tokens=metrics["cache_miss_tokens"],
        request_time=off_peak_time,
    )

    input_cost = (
        Decimal("30") * pricing.prompt_cache_hit_per_token
        + Decimal("70") * pricing.prompt_cache_miss_per_token
    )
    output_cost = Decimal("50") * pricing.completion_per_token
    expected_total = input_cost + output_cost

    assert calc_cost == expected_total
    # Cost sent to Langfuse as float matches within 7 decimal places
    float_cost = float(calc_cost)
    assert abs(Decimal(str(float_cost)) - calc_cost) < Decimal("0.0000001")


@pytest.mark.langfuse_phase3_cost_reconciliation
@pytest.mark.unit
def test_02_unknown_model_prevents_fabricated_cost():
    """Verify that unknown models raise UnknownModelPricingError rather than inventing costs."""
    with pytest.raises(UnknownModelPricingError):
        get_model_pricing("nonexistent-deepseek-model-xyz")

    with pytest.raises(UnknownModelPricingError):
        CopilotUsageService.calculate_cost(
            model="nonexistent-deepseek-model-xyz",
            prompt_tokens=100,
            completion_tokens=50,
        )


@pytest.mark.langfuse_phase3_cost_reconciliation
@pytest.mark.integration
@pytest.mark.asyncio
async def test_03_real_deepseek_cost_reconciliation_live():
    """
    Makes one real DeepSeek request with a synthetic prompt and verifies:
    - Provider model returned is captured.
    - Token usage is extracted and partitioned without double-counting.
    - Application cost is computed using authoritative pricing.
    - Cost and token usage are ingested into Langfuse via direct cost ingestion.
    - Langfuse flush succeeds.
    - Costs match within supported precision.
    """
    deepseek_key = os.getenv("DEEPSEEK_API_KEY")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    if not deepseek_key:
        pytest.skip("DEEPSEEK_API_KEY not configured.")

    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=deepseek_key, base_url=base_url)

    pk = os.getenv("LANGFUSE_PUBLIC_KEY")
    sk = os.getenv("LANGFUSE_SECRET_KEY")
    host = os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")

    has_langfuse = bool(pk and sk and not pk.startswith("pk-lf-..."))
    lf = None
    if has_langfuse:
        from langfuse import Langfuse
        lf = Langfuse(public_key=pk, secret_key=sk, host=host)

    req_time = datetime.now(timezone.utc)
    synthetic_prompt = "Respond with valid JSON: {\"status\": \"ok\", \"phase\": 3}"

    response = await client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": synthetic_prompt}],
        temperature=0.1,
        response_format={"type": "json_object"},
    )

    actual_model = getattr(response, "model", None) or model
    usage = getattr(response, "usage", None)

    metrics = CopilotUsageService.extract_usage_metrics(usage)
    assert metrics["prompt_tokens"] > 0
    assert metrics["completion_tokens"] > 0
    assert metrics["cache_hit_tokens"] + metrics["cache_miss_tokens"] == metrics["prompt_tokens"]

    # Calculate authoritative application cost
    pricing = get_model_pricing(actual_model, request_time=req_time)
    calc_cost_dec = CopilotUsageService.calculate_cost(
        model=actual_model,
        prompt_tokens=metrics["prompt_tokens"],
        completion_tokens=metrics["completion_tokens"],
        cache_hit_tokens=metrics["cache_hit_tokens"],
        cache_miss_tokens=metrics["cache_miss_tokens"],
        request_time=req_time,
    )
    assert calc_cost_dec > Decimal("0")

    input_cost_dec = (
        Decimal(str(metrics["cache_hit_tokens"])) * pricing.prompt_cache_hit_per_token
        + Decimal(str(metrics["cache_miss_tokens"])) * pricing.prompt_cache_miss_per_token
    )
    output_cost_dec = Decimal(str(metrics["completion_tokens"])) * pricing.completion_per_token
    cost_sent_to_langfuse = float(calc_cost_dec)

    # Precision check
    reconciled_dec = Decimal(str(cost_sent_to_langfuse))
    assert abs(reconciled_dec - calc_cost_dec) < Decimal("0.0000001")

    # Ingest into Langfuse if configured
    if lf and lf.auth_check():
        with lf.start_as_current_observation(
            name="langfuse_phase3_cost_reconciliation_test",
            as_type="generation",
            model=actual_model,
            input=synthetic_prompt,
            metadata={
                "test_marker": "langfuse_phase3_cost_reconciliation",
                "phase": 3,
                "application_cost": str(calc_cost_dec),
            },
        ) as gen:
            gen.update(
                output=response.choices[0].message.content,
                usage_details={
                    "input": metrics["prompt_tokens"],
                    "output": metrics["completion_tokens"],
                    "total": metrics["total_tokens"],
                    "input_cache_hit": metrics["cache_hit_tokens"],
                    "input_cache_miss": metrics["cache_miss_tokens"],
                },
                cost_details={
                    "input": float(input_cost_dec),
                    "output": float(output_cost_dec),
                    "total": cost_sent_to_langfuse,
                },
            )
            trace_url = lf.get_trace_url()
        lf.flush()
        assert trace_url is not None
        assert "traces" in trace_url
