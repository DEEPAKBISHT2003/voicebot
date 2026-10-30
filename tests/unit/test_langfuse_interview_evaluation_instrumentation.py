"""
Unit Tests for Phase 8: Interview Evaluation Service Langfuse Instrumentation
=============================================================================
Tests the instrumentation of CandidateEvaluationService in services/interview/src/services/evaluation.py:
- Observation name: 'interview_candidate_eval'
- Stage: 'candidate_evaluation' (or custom passed stage)
- Call identifier: 'candidate_evaluation' (or custom passed identifier)
- Model: requested model and actual provider-reported model

Requirements tested:
1. Successful interview evaluation creates the expected observation.
2. Token usage is extracted correctly.
3. Cached input tokens are partitioned correctly without double counting.
4. Cost calculation uses the existing pricing service.
5. Missing usage does not create fabricated token counts or cost.
6. Provider exceptions and timeouts are handled safely via record_error.
7. Existing PostgreSQL usage recording is preserved and not duplicated.
8. Langfuse disabled or unavailable does not break evaluation.
9. Multiple calls are represented independently with separate observations.
10. Evaluation output and scoring behavior remain unchanged.
"""

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.interview.src.services.evaluation import (
    CandidateEvaluationService,
    CandidateResponseEvaluator,
)
from services.copilot.src.services.langfuse_service import (
    GenerationObservationContext,
    LangfuseService,
    langfuse_service,
)


@pytest.fixture
def mock_usage():
    """Generates a standard usage object with cache partitioning."""
    return SimpleNamespace(
        prompt_tokens=250,
        completion_tokens=75,
        total_tokens=325,
        prompt_cache_hit_tokens=50,
        prompt_cache_miss_tokens=200,
        prompt_tokens_details=SimpleNamespace(cached_tokens=50),
    )


@pytest.fixture
def sample_evaluation_payload():
    """Sample valid structured JSON report from candidate evaluation."""
    return {
        "question_asker": "Interviewer",
        "answerer": "Candidate",
        "is_complete": True,
        "follow_up_required": False,
        "follow_up_reason": "",
        "technical_accuracy": {"rating": 92, "comment": "Precise explanation of indexing."},
        "confidence": {"rating": 88, "comment": "Fluent explanation."},
        "completeness": {"rating": 90, "comment": "Covered key concepts."},
        "practical_knowledge": {"rating": 85, "comment": "Hands-on experience evident."},
        "communication": {"rating": 90, "comment": "Structured and concise."},
        "production_experience": {"rating": 85, "comment": "Good real-world context."},
        "missing_concepts": [],
        "knowledge_gaps": [],
    }


# =============================================================================
# Unit Tests
# =============================================================================

@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_01_successful_interview_evaluation_creates_observation(
    mock_usage, sample_evaluation_payload, monkeypatch
):
    """Successful evaluation creates an observation with name 'interview_candidate_eval'."""
    session_id = uuid.uuid4()
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.usage_service.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            observed_calls.append({
                "args": args,
                "kwargs": kwargs,
                "ctx": ctx,
            })
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    res = await service.evaluate_response(
        candidate_response="We used Redis cache-aside with a 10-minute TTL to reduce database query load.",
        jd="Senior Backend Engineer",
        resume="4 years Python backend engineering",
        question="How do you handle database caching?",
        session_id=session_id,
        stage="candidate_evaluation",
    )

    assert res["technical_accuracy"]["rating"] == 92
    assert res["is_complete"] is True
    assert len(observed_calls) == 1

    call = observed_calls[0]["kwargs"]
    assert call["name"] == "interview_candidate_eval"
    assert call["stage"] == "candidate_evaluation"
    assert call["model"] == "deepseek-chat"
    assert call["call_identifier"] == "candidate_evaluation"
    assert call["session_id"] == session_id
    assert call["metadata"]["operation"] == "interview_candidate_eval"


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_02_token_usage_extracted_correctly(
    mock_usage, sample_evaluation_payload, monkeypatch
):
    """Usage details are properly extracted and ingested into the active observation."""
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    span_updates = []

    class MockSpan:
        def update(self, **kwargs):
            span_updates.append(kwargs)

    @contextmanager
    def mock_observe(*args, **kwargs):
        ctx = GenerationObservationContext(
            span=MockSpan(),
            model=kwargs.get("model"),
            stage=kwargs.get("stage"),
            session_id=kwargs.get("session_id"),
            call_identifier=kwargs.get("call_identifier"),
        )
        yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", mock_observe)

    await service.evaluate_response(
        candidate_response="Sample answer",
        session_id="token-test-session",
    )

    assert len(span_updates) == 1
    update = span_updates[0]
    assert update["usage_details"]["input"] == 250
    assert update["usage_details"]["output"] == 75
    assert update["usage_details"]["total"] == 325


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_03_cached_tokens_partitioning_without_double_counting(
    mock_usage, sample_evaluation_payload, monkeypatch
):
    """Input tokens are partitioned into input_cache_hit and input_cache_miss."""
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    span_updates = []

    class MockSpan:
        def update(self, **kwargs):
            span_updates.append(kwargs)

    @contextmanager
    def mock_observe(*args, **kwargs):
        ctx = GenerationObservationContext(
            span=MockSpan(),
            model=kwargs.get("model"),
            stage=kwargs.get("stage"),
            session_id=kwargs.get("session_id"),
            call_identifier=kwargs.get("call_identifier"),
        )
        yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", mock_observe)

    await service.evaluate_response(
        candidate_response="Sample answer",
        session_id="cache-partition-session",
    )

    assert len(span_updates) == 1
    update = span_updates[0]
    assert update["usage_details"]["input_cache_hit"] == 50
    assert update["usage_details"]["input_cache_miss"] == 200
    # Sum of hit + miss equals total input tokens
    assert (
        update["usage_details"]["input_cache_hit"] + update["usage_details"]["input_cache_miss"]
        == update["usage_details"]["input"]
    )


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_04_cost_calculation_uses_existing_pricing_service(
    mock_usage, sample_evaluation_payload, monkeypatch
):
    """Cost is calculated through CopilotUsageService and get_model_pricing with Decimal precision."""
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    span_updates = []

    class MockSpan:
        def update(self, **kwargs):
            span_updates.append(kwargs)

    @contextmanager
    def mock_observe(*args, **kwargs):
        ctx = GenerationObservationContext(
            span=MockSpan(),
            model=kwargs.get("model"),
            stage=kwargs.get("stage"),
            session_id=kwargs.get("session_id"),
            call_identifier=kwargs.get("call_identifier"),
        )
        yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", mock_observe)

    await service.evaluate_response(
        candidate_response="Sample answer",
        session_id="pricing-test-session",
    )

    assert len(span_updates) == 1
    update = span_updates[0]
    assert "cost_details" in update
    cost_details = update["cost_details"]
    assert cost_details["input"] > 0.0
    assert cost_details["output"] > 0.0
    assert cost_details["total"] > 0.0
    assert "application_calculated_cost" in update["metadata"]


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_05_missing_usage_does_not_fabricate_tokens_or_cost(
    sample_evaluation_payload, monkeypatch
):
    """When provider supplies no usage metadata, span is updated with notice and cost is not fabricated."""
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = None
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    span_updates = []

    class MockSpan:
        def update(self, **kwargs):
            span_updates.append(kwargs)

    @contextmanager
    def mock_observe(*args, **kwargs):
        ctx = GenerationObservationContext(
            span=MockSpan(),
            model=kwargs.get("model"),
            stage=kwargs.get("stage"),
            session_id=kwargs.get("session_id"),
            call_identifier=kwargs.get("call_identifier"),
        )
        yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", mock_observe)

    res = await service.evaluate_response(
        candidate_response="Sample answer",
        session_id="missing-usage-session",
    )

    assert res["is_complete"] is True
    assert len(span_updates) == 1
    assert "cost_details" not in span_updates[0]
    assert span_updates[0]["metadata"]["notice"] == "No usage object reported by provider"


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_06_provider_exceptions_and_timeouts_handled_safely(monkeypatch):
    """Provider timeout or error records error status on observation and returns empty evaluation report."""
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")
    service.client.chat.completions.create = AsyncMock(side_effect=TimeoutError("Request timed out after 30s"))

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.usage_service.usage_service.record_llm_usage", mock_record_usage)

    error_recorded = []

    class MockSpan:
        def update(self, **kwargs):
            if kwargs.get("level") == "ERROR":
                error_recorded.append(kwargs)

    @contextmanager
    def mock_observe(*args, **kwargs):
        ctx = GenerationObservationContext(
            span=MockSpan(),
            model=kwargs.get("model"),
            stage=kwargs.get("stage"),
            session_id=kwargs.get("session_id"),
            call_identifier=kwargs.get("call_identifier"),
        )
        yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", mock_observe)

    res = await service.evaluate_response(
        candidate_response="Sample answer",
        session_id="timeout-test-session",
    )

    assert res is not None
    assert res["is_complete"] is False
    assert "Evaluation failed" in res["technical_accuracy"]["comment"]
    assert len(error_recorded) == 1
    assert "Request timed out" in error_recorded[0]["status_message"]
    mock_record_usage.assert_not_awaited()


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_07_postgresql_usage_recording_preserved_and_not_duplicated(
    mock_usage, sample_evaluation_payload, monkeypatch
):
    """Existing PostgreSQL usage recording is called exactly once with exact metrics."""
    session_id = uuid.uuid4()
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.usage_service.usage_service.record_llm_usage", mock_record_usage)

    await service.evaluate_response(
        candidate_response="Sample answer",
        session_id=session_id,
        stage="candidate_evaluation",
        call_identifier="candidate_eval_custom",
    )

    assert mock_record_usage.await_count == 1
    call_args = mock_record_usage.await_args[1]
    assert call_args["session_id"] == session_id
    assert call_args["stage"] == "candidate_evaluation"
    assert call_args["model"] == "deepseek-chat"
    assert call_args["call_identifier"] == "candidate_eval_custom"


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_08_langfuse_disabled_or_unavailable_does_not_break_evaluation(
    mock_usage, sample_evaluation_payload, monkeypatch
):
    """When Langfuse credentials are unset or client throws, evaluation executes cleanly."""
    monkeypatch.setattr(LangfuseService, "is_configured", property(lambda self: False))
    monkeypatch.setattr(langfuse_service, "get_client", lambda: None)

    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")
    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    res = await service.evaluate_response(
        candidate_response="Sample answer",
        session_id="disabled-langfuse-sess",
    )

    assert res["technical_accuracy"]["rating"] == 92
    assert res["is_complete"] is True


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_09_multiple_calls_represented_independently(
    mock_usage, sample_evaluation_payload, monkeypatch
):
    """Consecutive evaluation requests generate independent generation observations without cross-talk."""
    session_id = uuid.uuid4()
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.usage_service.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            observed_calls.append(kwargs)
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    # Call 1
    await service.evaluate_response(
        candidate_response="First candidate answer",
        session_id=session_id,
        call_identifier="candidate_eval_turn_1",
    )

    # Call 2
    await service.evaluate_response(
        candidate_response="Second candidate answer",
        session_id=session_id,
        call_identifier="candidate_eval_turn_2",
    )

    assert len(observed_calls) == 2
    assert observed_calls[0]["call_identifier"] == "candidate_eval_turn_1"
    assert observed_calls[1]["call_identifier"] == "candidate_eval_turn_2"
    assert mock_record_usage.await_count == 2


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.unit
@pytest.mark.asyncio
async def test_10_empty_response_does_not_create_observation(monkeypatch):
    """Empty candidate response returns empty evaluation without invoking LLM or creating telemetry observations."""
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")
    service.client.chat.completions.create = AsyncMock()

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            observed_calls.append(kwargs)
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    res = await service.evaluate_response(
        candidate_response="",
        session_id="empty-response-sess",
    )

    assert res["is_complete"] is False
    assert "No response text provided." in res["technical_accuracy"]["comment"]
    service.client.chat.completions.create.assert_not_awaited()
    assert len(observed_calls) == 0
