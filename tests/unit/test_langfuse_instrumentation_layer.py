"""
Unit Tests for Phase 4: Shared Langfuse Instrumentation Layer
=============================================================
Tests:
1. Langfuse disabled when credentials are missing or placeholder.
2. Existing application behavior preserved when Langfuse ingestion fails.
3. Correct model and token extraction from completion.
4. Cached-token partitioning without double counting.
5. Existing cost-calculation reuse with exact Decimal precision.
6. Unknown-model and missing-usage handling without fabricated costs.
7. Correct handling of retries without double counting.
8. Session/meeting identifier association in metadata.
"""

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.copilot.src.core.pricing import (
    UnknownModelPricingError,
    get_model_pricing,
    is_deepseek_peak,
)
from services.copilot.src.engine.copilot import AICopilotEngine
from services.copilot.src.services.langfuse_service import (
    GenerationObservationContext,
    LangfuseService,
    langfuse_service,
)
from services.copilot.src.services.usage_service import CopilotUsageService


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_01_langfuse_disabled_when_credentials_missing(monkeypatch):
    """Langfuse is safely disabled when credentials are unset, empty, or placeholder."""
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)

    svc = LangfuseService()
    assert svc.is_configured is False
    assert svc.get_client() is None

    # Context manager yields safely with span=None
    with svc.observe_generation(name="test_call", model="deepseek-flash") as ctx:
        assert isinstance(ctx, GenerationObservationContext)
        assert ctx.span is None
        # Recording completion on unconfigured context is a silent no-op
        res = ctx.record_completion(completion=MagicMock())
        assert res is None


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_01b_langfuse_disabled_on_placeholder_credentials():
    """Langfuse is disabled when credentials are placeholder values."""
    svc = LangfuseService(
        public_key="pk-lf-placeholder-key",
        secret_key="sk-lf-placeholder-key",
    )
    assert svc.is_configured is False
    assert svc.get_client() is None


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
@pytest.mark.asyncio
async def test_02_existing_application_behavior_preserved_when_langfuse_fails(monkeypatch):
    """If Langfuse observation fails or throws an exception, normal LLM execution continues."""
    test_session_id = uuid.uuid4()
    mock_engine = AICopilotEngine(api_key="mock_key", model="deepseek-flash")

    # Mock provider completion
    mock_completion = MagicMock()
    mock_completion.model = "deepseek-flash"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"suggested_follow_up_questions": ["What is Redis?"]}'))
    ]
    mock_completion.usage = SimpleNamespace(
        prompt_tokens=50,
        completion_tokens=20,
        total_tokens=70,
        prompt_tokens_details=None,
    )
    mock_engine.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    # Force langfuse_service.observe_generation to fail
    def faulty_observe(*args, **kwargs):
        raise RuntimeError("Simulated Langfuse network drop")

    monkeypatch.setattr(langfuse_service, "observe_generation", faulty_observe)

    # Mock usage_service to verify DB recording is NOT broken
    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.engine.copilot.usage_service.record_llm_usage", mock_record_usage)

    transcript = [{"speaker": "Candidate", "text": "I used Redis for caching."}]
    result = await mock_engine.generate_assistance(
        transcript=transcript,
        session_id=test_session_id,
    )

    # Copilot engine must still successfully return recommendations
    assert isinstance(result, dict)
    assert result.get("suggested_follow_up_questions") == ["What is Redis?"]

    # Usage service was still called for PostgreSQL persistence
    mock_record_usage.assert_awaited_once()
    assert mock_record_usage.await_args.kwargs["session_id"] == test_session_id
    assert mock_record_usage.await_args.kwargs["stage"] == "assistance"


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_03_correct_model_and_token_extraction():
    """Verify that provider model and token usage are extracted accurately."""
    mock_span = MagicMock()
    ctx = GenerationObservationContext(span=mock_span, model="deepseek-v4-flash")

    mock_completion = SimpleNamespace(
        model="deepseek-flash",
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=40,
            total_tokens=140,
            prompt_tokens_details=SimpleNamespace(cached_tokens=25),
        ),
    )

    result = ctx.record_completion(completion=mock_completion)
    assert result is not None
    assert result["model"] == "deepseek-flash"
    assert result["tokens"]["input"] == 100
    assert result["tokens"]["output"] == 40
    assert result["tokens"]["total"] == 140
    assert result["tokens"]["input_cache_hit"] == 25
    assert result["tokens"]["input_cache_miss"] == 75

    mock_span.update.assert_called_once()
    call_kwargs = mock_span.update.call_args.kwargs
    assert call_kwargs["model"] == "deepseek-flash"
    assert call_kwargs["usage_details"]["input"] == 100
    assert call_kwargs["usage_details"]["output"] == 40
    assert call_kwargs["usage_details"]["total"] == 140


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_04_cached_token_partitioning():
    """Verify cached tokens strictly partition prompt tokens without double-counting."""
    mock_span = MagicMock()
    ctx = GenerationObservationContext(span=mock_span, model="deepseek-flash")

    # 200 total prompt tokens, 150 of which were cached
    mock_completion = SimpleNamespace(
        model="deepseek-flash",
        usage=SimpleNamespace(
            prompt_tokens=200,
            completion_tokens=60,
            total_tokens=260,
            prompt_tokens_details=SimpleNamespace(cached_tokens=150),
        ),
    )

    result = ctx.record_completion(completion=mock_completion)
    tokens = result["tokens"]
    assert tokens["input"] == 200
    assert tokens["input_cache_hit"] == 150
    assert tokens["input_cache_miss"] == 50
    assert tokens["input_cache_hit"] + tokens["input_cache_miss"] == tokens["input"]


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_05_existing_cost_calculation_reuse():
    """Verify that Langfuse cost details identically match pricing.py calculation."""
    mock_span = MagicMock()
    fixed_time = datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc)  # Off-peak
    ctx = GenerationObservationContext(span=mock_span, model="deepseek-flash")

    mock_completion = SimpleNamespace(
        model="deepseek-flash",
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            prompt_tokens_details=SimpleNamespace(cached_tokens=20),
        ),
    )

    result = ctx.record_completion(completion=mock_completion, request_time=fixed_time)
    cost = result["cost"]
    calculated_dec = result["calculated_cost_dec"]

    # Verify matching application formula
    pricing = get_model_pricing("deepseek-flash", request_time=fixed_time)
    expected_dec = CopilotUsageService.calculate_cost(
        model="deepseek-flash",
        prompt_tokens=100,
        completion_tokens=50,
        cache_hit_tokens=20,
        cache_miss_tokens=80,
        request_time=fixed_time,
    )

    assert calculated_dec == expected_dec
    assert abs(Decimal(str(cost["total"])) - expected_dec) < Decimal("0.0000001")


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_06_unknown_model_or_missing_usage_handling():
    """Verify that unknown models and missing usage don't fabricate costs."""
    mock_span = MagicMock()

    # Case A: Missing usage
    ctx_missing_usage = GenerationObservationContext(span=mock_span, model="deepseek-flash")
    comp_missing_usage = SimpleNamespace(model="deepseek-flash", usage=None)
    res_a = ctx_missing_usage.record_completion(comp_missing_usage)
    assert res_a is None

    # Case B: Unknown model
    ctx_unknown = GenerationObservationContext(span=mock_span, model="nonexistent-xyz")
    comp_unknown = SimpleNamespace(
        model="nonexistent-xyz",
        usage=SimpleNamespace(prompt_tokens=50, completion_tokens=20, total_tokens=70, prompt_tokens_details=None),
    )
    res_b = ctx_unknown.record_completion(comp_unknown)
    assert res_b is not None
    # Cost was not fabricated
    assert res_b["cost"] is None
    assert res_b["calculated_cost_dec"] is None


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_07_correct_handling_of_retries_without_double_counting():
    """Verify that multiple retry calls in their own observation contexts record independently."""
    mock_client = MagicMock()
    svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    svc._client = mock_client

    spans = []

    def mock_start_obs(*args, **kwargs):
        s = MagicMock()
        spans.append(s)
        cm = MagicMock()
        cm.__enter__.return_value = s
        cm.__exit__.return_value = None
        return cm

    mock_client.start_as_current_observation.side_effect = mock_start_obs

    # Attempt 1: Fails with API error
    try:
        with svc.observe_generation(name="attempt_1", model="deepseek-flash") as ctx1:
            ctx1.record_error(Exception("Connection timeout"))
            raise ConnectionError("Timeout")
    except ConnectionError:
        pass

    # Attempt 2: Succeeds on retry
    with svc.observe_generation(name="attempt_2", model="deepseek-flash") as ctx2:
        comp2 = SimpleNamespace(
            model="deepseek-flash",
            usage=SimpleNamespace(prompt_tokens=60, completion_tokens=25, total_tokens=85, prompt_tokens_details=None),
        )
        ctx2.record_completion(comp2)

    assert len(spans) == 2
    # Span 1 recorded ERROR status
    spans[0].update.assert_called_with(
        level="ERROR",
        status_message="Connection timeout",
        cost_details={"input": 0.0, "output": 0.0, "total": 0.0},
    )
    # Span 2 recorded success with usage and cost
    spans[1].update.assert_called_once()
    assert spans[1].update.call_args.kwargs["usage_details"]["total"] == 85


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.unit
def test_08_session_meeting_association():
    """Verify that session_id and call metadata are attached to generation span."""
    test_sid = uuid.uuid4()
    mock_client = MagicMock()
    svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    svc._client = mock_client

    mock_span = MagicMock()
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_span
    mock_cm.__exit__.return_value = None
    mock_client.start_as_current_observation.return_value = mock_cm

    with svc.observe_generation(
        name="copilot_assistance",
        session_id=test_sid,
        stage="assistance",
        model="deepseek-flash",
        call_identifier="test_call_01",
    ) as ctx:
        assert ctx.session_id == str(test_sid)
        assert ctx.stage == "assistance"
        assert ctx.call_identifier == "test_call_01"

    mock_client.start_as_current_observation.assert_called_once()
    call_kwargs = mock_client.start_as_current_observation.call_args.kwargs
    assert call_kwargs["metadata"]["session_id"] == str(test_sid)
    assert call_kwargs["metadata"]["stage"] == "assistance"
    assert call_kwargs["metadata"]["call_identifier"] == "test_call_01"
