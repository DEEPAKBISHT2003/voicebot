"""
Unit Tests for Phase 7: Final Evaluation and Shadow Evaluation Langfuse Instrumentation
=======================================================================================
Tests the instrumentation of:
1. FinalEvaluationService.evaluate_final_interview (name='final_evaluation', stage='final_evaluation')
2. FinalEvaluationComparator.evaluate_optimized_interview (name='final_eval_shadow', stage='final_eval_shadow')
3. FinalEvaluationComparator.run_shadow_comparison session_id and stage propagation

Requirements tested:
- Distinct, stable observation names: 'final_evaluation' vs 'final_eval_shadow'
- Retry separation: multiple provider attempts produce distinct generation observations
- Session ID propagation when present
- Safe operation when Langfuse is disabled or throws an exception
- Missing usage metadata handled safely without fake tokens or zero costs
- Provider error / timeout finalized via record_error without masking provider exceptions
- Preservation of business return values, JSON validation, and error handling
"""

import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.copilot.src.services.final_evaluation import FinalEvaluationService
from services.copilot.src.services.final_evaluation_comparator import (
    FinalEvaluationComparator,
    get_final_eval_shadow_metrics,
    reset_final_eval_shadow_metrics,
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
        prompt_tokens=350,
        completion_tokens=150,
        total_tokens=500,
        prompt_cache_hit_tokens=100,
        prompt_cache_miss_tokens=250,
        prompt_tokens_details=SimpleNamespace(cached_tokens=100),
    )


@pytest.fixture
def sample_valid_evaluation_payload():
    """A valid 8-key final evaluation payload matching the schema."""
    return {
        "holistic_competency": {
            "dimensions": {
                "technical_depth": {"score": 85, "summary": "Good technical depth"},
                "practical_experience": {"score": 80, "summary": "Solid practical engineering"},
                "problem_solving": {"score": 90, "summary": "Structured decomposition"},
                "communication_clarity": {"score": 88, "summary": "Clear and coherent"},
            }
        },
        "strengths": ["Clear communication", "Structured approach"],
        "development_areas": ["Could explore edge cases deeper"],
        "jd_analysis": {
            "covered_skills": ["Python", "PostgreSQL"],
            "remaining_skills": ["Docker"],
            "summary": "Meets core technical qualifications",
        },
        "resume_validation": {
            "verified_projects": ["High-throughput API"],
            "unverified_projects": [],
            "summary": "Claims verified",
        },
        "question_analysis": [
            {
                "pair_id": "QA_1",
                "observations": "Clear explanation of indexing tradeoffs",
            }
        ],
        "conversation_summary": "Overall solid candidate showing good fundamentals.",
        "observer_notes": ["Active participation"],
    }


# =============================================================================
# 1. FinalEvaluationService Tests
# =============================================================================

@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_01_final_evaluation_successful_primary_observation(
    mock_usage, sample_valid_evaluation_payload, monkeypatch
):
    """evaluate_final_interview records observation name 'final_evaluation' and call_identifier 'dossier_synthesis'."""
    session_id = uuid.uuid4()
    service = FinalEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_valid_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.final_evaluation.usage_service.record_llm_usage", mock_record_usage)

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

    transcript = [
        {"turn_id": 1, "speaker": "Interviewer", "text": "Tell me about your database experience."},
        {"turn_id": 2, "speaker": "Candidate", "text": "I used PostgreSQL with B-tree indices for search queries."},
    ]
    confirmed_qa = [
        {"pair_id": "QA_1", "question": "Tell me about your database experience.", "answer": "I used PostgreSQL with B-tree indices.", "accuracy_score": 85}
    ]

    res = await service.evaluate_final_interview(
        transcript=transcript,
        jd="Senior Backend Engineer",
        resume="Experienced in Python and PostgreSQL",
        confirmed_qa_pairs=confirmed_qa,
        session_id=session_id,
        stage="final_evaluation",
    )

    assert res is not None
    assert res["holistic_competency"]["score"] == 86  # round((85 + 80 + 90 + 88) / 4) = 86
    assert len(observed_calls) == 1
    call = observed_calls[0]
    assert call["kwargs"]["name"] == "final_evaluation"
    assert call["kwargs"]["stage"] == "final_evaluation"
    assert call["kwargs"]["model"] == "deepseek-chat"
    assert call["kwargs"]["call_identifier"] == "dossier_synthesis"
    assert call["kwargs"]["session_id"] == session_id
    assert call["kwargs"]["metadata"]["attempt"] == 1
    assert call["kwargs"]["metadata"]["is_retry"] is False

    mock_record_usage.assert_awaited_once()


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_02_final_evaluation_retry_creates_separate_observations(
    mock_usage, sample_valid_evaluation_payload, monkeypatch
):
    """When attempt 1 returns malformed JSON, attempt 2 executes and creates a separate observation."""
    session_id = uuid.uuid4()
    service = FinalEvaluationService(api_key="mock_key", model="deepseek-chat")

    # Attempt 1: Malformed JSON string
    bad_completion = MagicMock()
    bad_completion.model = "deepseek-chat"
    bad_completion.choices = [MagicMock(message=MagicMock(content="{malformed json text"))]
    bad_completion.usage = mock_usage

    # Attempt 2: Valid JSON
    good_completion = MagicMock()
    good_completion.model = "deepseek-chat"
    good_completion.choices = [MagicMock(message=MagicMock(content=json.dumps(sample_valid_evaluation_payload)))]
    good_completion.usage = mock_usage

    service.client.chat.completions.create = AsyncMock(side_effect=[bad_completion, good_completion])

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.final_evaluation.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            observed_calls.append({
                "kwargs": kwargs,
                "ctx": ctx,
            })
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    transcript = [{"turn_id": 1, "speaker": "Interviewer", "text": "Hello"}]
    res = await service.evaluate_final_interview(
        transcript=transcript,
        session_id=session_id,
        stage="final_evaluation",
    )

    assert res is not None
    # Must have 2 distinct generation observations
    assert len(observed_calls) == 2

    # Attempt 1
    obs1 = observed_calls[0]["kwargs"]
    assert obs1["name"] == "final_evaluation"
    assert obs1["call_identifier"] == "dossier_synthesis"
    assert obs1["metadata"]["attempt"] == 1
    assert obs1["metadata"]["is_retry"] is False

    # Attempt 2 (Retry)
    obs2 = observed_calls[1]["kwargs"]
    assert obs2["name"] == "final_evaluation"
    assert obs2["call_identifier"] == "dossier_synthesis_attempt_2"
    assert obs2["metadata"]["attempt"] == 2
    assert obs2["metadata"]["is_retry"] is True

    # Usage service should be called for each successful provider completion
    assert mock_record_usage.await_count == 2


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_03_final_evaluation_timeout_and_error_handling(monkeypatch):
    """Provider timeout or error records error status on observation and returns None gracefully."""
    session_id = uuid.uuid4()
    service = FinalEvaluationService(api_key="mock_key", model="deepseek-chat")

    service.client.chat.completions.create = AsyncMock(side_effect=TimeoutError("Request timed out after 45s"))

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.final_evaluation.usage_service.record_llm_usage", mock_record_usage)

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

    res = await service.evaluate_final_interview(
        transcript=[{"turn_id": 1, "speaker": "A", "text": "Question"}],
        session_id=session_id,
    )

    assert res is None
    assert len(error_recorded) == 1
    assert "Request timed out" in error_recorded[0]["status_message"]
    mock_record_usage.assert_not_awaited()


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_04_final_evaluation_langfuse_disabled_safe_operation(
    mock_usage, sample_valid_evaluation_payload, monkeypatch
):
    """When Langfuse credentials are missing or invalid, evaluation succeeds without errors."""
    monkeypatch.setattr(LangfuseService, "is_configured", property(lambda self: False))
    monkeypatch.setattr(langfuse_service, "get_client", lambda: None)

    service = FinalEvaluationService(api_key="mock_key", model="deepseek-chat")
    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_valid_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    res = await service.evaluate_final_interview(
        transcript=[{"turn_id": 1, "speaker": "A", "text": "Question"}],
        session_id="disabled-langfuse-sess",
    )

    assert res is not None
    assert res["holistic_competency"]["score"] == 86


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_05_final_evaluation_missing_usage_metadata(
    sample_valid_evaluation_payload, monkeypatch
):
    """When completion.usage is None, telemetry records model and notice without fabricating tokens or cost."""
    service = FinalEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_valid_evaluation_payload)))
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

    res = await service.evaluate_final_interview(
        transcript=[{"turn_id": 1, "speaker": "A", "text": "Question"}],
        session_id="missing-usage-sess",
    )

    assert res is not None
    assert len(span_updates) == 1
    assert "cost_details" not in span_updates[0]
    assert span_updates[0]["metadata"]["notice"] == "No usage object reported by provider"


# =============================================================================
# 2. FinalEvaluationComparator (Shadow Evaluation) Tests
# =============================================================================

@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_06_shadow_evaluation_successful_observation_distinct_from_primary(
    mock_usage, sample_valid_evaluation_payload, monkeypatch
):
    """FinalEvaluationComparator.evaluate_optimized_interview records observation name 'final_eval_shadow'."""
    session_id = uuid.uuid4()
    comparator = FinalEvaluationComparator(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_valid_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    comparator.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.final_evaluation_comparator.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            observed_calls.append({
                "kwargs": kwargs,
                "ctx": ctx,
            })
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    res = await comparator.evaluate_optimized_interview(
        compact_profile=None,
        confirmed_qa_pairs=[{"pair_id": "QA_1", "question": "Q", "answer": "A", "accuracy_score": 85}],
        intelligence={},
        assistance={},
        transcript=[{"turn_id": 1, "speaker": "Candidate", "text": "Answer"}],
        session_id=session_id,
        stage="final_eval_shadow",
    )

    assert res is not None
    assert "report" in res
    assert "meta" in res
    assert len(observed_calls) == 1

    call = observed_calls[0]["kwargs"]
    # Observation name must be distinctly 'final_eval_shadow'
    assert call["name"] == "final_eval_shadow"
    assert call["stage"] == "final_eval_shadow"
    assert call["model"] == "deepseek-chat"
    assert call["call_identifier"] == "dossier_synthesis_shadow"
    assert call["session_id"] == session_id
    assert call["metadata"]["shadow_evaluation"] is True

    mock_record_usage.assert_awaited_once()


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_07_run_shadow_comparison_propagates_session_id_and_shadow_stage(
    mock_usage, sample_valid_evaluation_payload, monkeypatch
):
    """run_shadow_comparison passes session_id and stage='final_eval_shadow' to evaluate_optimized_interview."""
    reset_final_eval_shadow_metrics()
    session_id = "test-shadow-session-456"
    comparator = FinalEvaluationComparator(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content=json.dumps(sample_valid_evaluation_payload)))
    ]
    mock_completion.usage = mock_usage
    comparator.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.final_evaluation_comparator.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            observed_calls.append({
                "kwargs": kwargs,
                "ctx": ctx,
            })
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    comparison = await comparator.run_shadow_comparison(
        legacy_report=sample_valid_evaluation_payload,
        legacy_meta={"duration_ms": 15000.0, "estimated_tokens": 12000},
        compact_profile=None,
        confirmed_qa_pairs=[{"pair_id": "QA_1", "question": "Q", "answer": "A", "accuracy_score": 85}],
        intelligence={},
        assistance={},
        transcript=[{"turn_id": 1, "speaker": "Candidate", "text": "Answer"}],
        session_id=session_id,
    )

    assert comparison is not None
    assert comparison["session_id"] == session_id
    assert comparison["score_delta"] == 0

    assert len(observed_calls) == 1
    call = observed_calls[0]["kwargs"]
    assert call["name"] == "final_eval_shadow"
    assert call["session_id"] == session_id
    assert call["stage"] == "final_eval_shadow"
    assert call["call_identifier"] == "dossier_synthesis_shadow"


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_08_shadow_failure_does_not_replace_successful_primary_result(monkeypatch):
    """If evaluate_optimized_interview fails, run_shadow_comparison returns None and increments error metric."""
    reset_final_eval_shadow_metrics()
    comparator = FinalEvaluationComparator(api_key="mock_key", model="deepseek-chat")
    comparator.client.chat.completions.create = AsyncMock(side_effect=Exception("Provider 500 downstream error"))

    comparison = await comparator.run_shadow_comparison(
        legacy_report={"holistic_competency": {"score": 85}},
        legacy_meta={"duration_ms": 1000.0, "estimated_tokens": 500},
        compact_profile=None,
        confirmed_qa_pairs=[],
        intelligence={},
        assistance={},
        transcript=[],
        session_id="err-sess",
    )

    assert comparison is None
    metrics = get_final_eval_shadow_metrics()
    assert metrics["final_eval_shadow_runs_total"] == 1
    assert metrics["final_eval_shadow_errors_total"] == 1
    assert metrics["final_eval_shadow_success_total"] == 0


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_09_shadow_evaluation_timeout_and_error_recording(monkeypatch):
    """Timeout in evaluate_optimized_interview records error status on Langfuse observation."""
    comparator = FinalEvaluationComparator(api_key="mock_key", model="deepseek-chat")
    comparator.client.chat.completions.create = AsyncMock(side_effect=TimeoutError("Shadow call timed out after 25s"))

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

    res = await comparator.evaluate_optimized_interview(
        compact_profile=None,
        confirmed_qa_pairs=[],
        intelligence={},
        assistance={},
        transcript=[],
        session_id="timeout-sess",
    )

    assert res is None
    assert len(error_recorded) == 1
    assert "Shadow call timed out" in error_recorded[0]["status_message"]


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.unit
@pytest.mark.asyncio
async def test_10_shadow_evaluation_cache_partitioning_and_pricing(mock_usage, sample_valid_evaluation_payload):
    """Observation captures prompt_cache_hit vs prompt_cache_miss and computes exact Decimal cost."""
    span_updates = []

    class MockSpan:
        def update(self, **kwargs):
            span_updates.append(kwargs)

    ctx = GenerationObservationContext(
        span=MockSpan(),
        model="deepseek-chat",
        stage="final_eval_shadow",
        session_id="test-cache-sess",
        call_identifier="dossier_synthesis_shadow",
    )

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.usage = mock_usage

    fixed_time = datetime(2026, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
    result = ctx.record_completion(mock_completion, request_time=fixed_time, duration_ms=2500)

    assert result is not None
    assert result["tokens"]["input"] == 350
    assert result["tokens"]["output"] == 150
    assert result["tokens"]["input_cache_hit"] == 100
    assert result["tokens"]["input_cache_miss"] == 250
    # Cost should be Decimal and strictly positive
    assert result["calculated_cost_dec"] > Decimal("0")
    assert result["cost"]["total"] > 0.0

    assert len(span_updates) == 1
    update = span_updates[0]
    assert update["usage_details"]["input_cache_hit"] == 100
    assert update["usage_details"]["input_cache_miss"] == 250
