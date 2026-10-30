"""
Unit Tests for Phase 6: Supporting Services Langfuse Instrumentation
====================================================================
Tests the instrumentation of all supporting non-streaming LLM operations:
1. CandidateEvaluationService.evaluate_response (stage='qa_accuracy_legacy', name='qa_accuracy_legacy')
2. CandidateEvaluationService.evaluate_accuracy (stage='final_evaluation_legacy', name='final_evaluation_legacy')
3. SessionPreCompiler.compile_session (stage='precompiler', name='precompiler')
4. ConversationalRoleIdentifier.identify_roles (stage='role_identifier', name='role_identifier')
5. UnifiedQAWorker.process_completed_qa (stage='unified_qa', name='unified_qa')

Requirements tested:
- Correct observation name, stage, and call_identifier
- Session ID propagation when present
- Safe operation when Langfuse is disabled or throws an exception
- Missing usage metadata handled safely without fake tokens or zero costs
- Provider error / timeout finalized via record_error without masking provider exceptions
- Preservation of business return values, JSON parsing, and fallbacks
"""

import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.copilot.src.services.evaluation import CandidateEvaluationService
from services.copilot.src.services.precompiler import SessionPreCompiler
from services.copilot.src.services.role_identifier import ConversationalRoleIdentifier
from services.copilot.src.services.unified_qa_worker import UnifiedQAWorker
from services.copilot.src.services.langfuse_service import (
    GenerationObservationContext,
    LangfuseService,
    langfuse_service,
)


@pytest.fixture
def mock_usage():
    """Generates a standard usage object with cache partitioning."""
    return SimpleNamespace(
        prompt_tokens=150,
        completion_tokens=50,
        total_tokens=200,
        prompt_cache_hit_tokens=40,
        prompt_cache_miss_tokens=110,
        prompt_tokens_details=SimpleNamespace(cached_tokens=40),
    )


# =============================================================================
# 1. CandidateEvaluationService.evaluate_response
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_01_evaluate_response_observation_metadata(mock_usage, monkeypatch):
    """evaluate_response records observation name 'qa_accuracy_legacy' and stage 'qa_accuracy_legacy'."""
    session_id = uuid.uuid4()
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"technical_accuracy": {"rating": 85, "comment": "Good"}, "is_complete": true}'))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.evaluation.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    result = await service.evaluate_response(
        candidate_response="We used Redis cache-aside with TTL.",
        jd="Backend Lead",
        resume="Python Expert",
        question="How do you cache?",
        session_id=session_id,
    )

    assert result["is_complete"] is True
    assert result["technical_accuracy"]["rating"] == 85
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "qa_accuracy_legacy"
    assert call_kwargs["stage"] == "qa_accuracy_legacy"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "evaluate_response"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "qa_accuracy_legacy"


# =============================================================================
# 2. CandidateEvaluationService.evaluate_accuracy
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_02_evaluate_accuracy_observation_metadata(mock_usage, monkeypatch):
    """evaluate_accuracy records observation name 'final_evaluation_legacy' and stage."""
    session_id = uuid.uuid4()
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"question_relevance": 90, "technical_correctness": 85, "resume_match": 80, "completeness": 90}'))
    ]
    mock_completion.usage = mock_usage
    service.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.evaluation.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    result = await service.evaluate_accuracy(
        question="What is an index?",
        answer="A B-tree structure speeding up lookups.",
        resume="Database dev",
        session_id=session_id,
        call_identifier="qa_123",
        stage="final_evaluation_legacy",
    )

    assert result is not None
    assert "accuracy_score" in result
    assert result["accuracy_score"] > 0
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "final_evaluation_legacy"
    assert call_kwargs["stage"] == "final_evaluation_legacy"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "qa_123"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "final_evaluation_legacy"


# =============================================================================
# 3. SessionPreCompiler.compile_session
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_03_precompiler_observation_metadata(mock_usage, monkeypatch, tmp_path):
    """compile_session records observation name 'precompiler' and stage 'precompiler'."""
    session_id = str(uuid.uuid4())
    client = MagicMock()
    precompiler = SessionPreCompiler(client=client, model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content="""{
            "candidate_name": "Alice Smith",
            "target_role": "Backend Engineer",
            "core_skills": ["Python", "PostgreSQL"],
            "project_claims": ["Built microservices"],
            "initial_questions": ["Q1", "Q2"],
            "scenario_questions": ["S1", "S2", "S3", "S4", "S5"],
            "verification_questions": ["V1", "V2", "V3", "V4", "V5"]
        }"""))
    ]
    mock_completion.usage = mock_usage
    client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.precompiler.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    profile = await precompiler.compile_session(
        session_id=session_id,
        jd="Backend Lead",
        resume="Alice Smith, Python Developer",
        storage_dir=str(tmp_path),
    )

    assert profile.candidate_name == "Alice Smith"
    assert len(profile.initial_questions) == 2
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "precompiler"
    assert call_kwargs["stage"] == "precompiler"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "precompiler"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "precompiler"


# =============================================================================
# 4. ConversationalRoleIdentifier.identify_roles
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_04_role_identifier_observation_metadata(mock_usage, monkeypatch):
    """identify_roles records observation name 'role_identifier' and stage 'role_identifier'."""
    session_id = uuid.uuid4()
    identifier = ConversationalRoleIdentifier(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content="""{
            "speakers": {
                "Alice": {"role": "candidate", "confidence": 0.95, "reasoning": "Answers technical questions"},
                "Bob": {"role": "interviewer", "confidence": 0.95, "reasoning": "Asks questions"}
            }
        }"""))
    ]
    mock_completion.usage = mock_usage
    identifier.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.role_identifier.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    res = await identifier.identify_roles(
        transcript=[{"speaker": "Bob", "text": "Can you code?"}, {"speaker": "Alice", "text": "Yes."}],
        participants=["Alice", "Bob"],
        session_id=session_id,
    )

    assert "speakers" in res
    assert res["speakers"]["Alice"]["role"] == "candidate"
    assert res["speakers"]["Bob"]["role"] == "interviewer"
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "role_identifier"
    assert call_kwargs["stage"] == "role_identifier"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "role_identifier"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "role_identifier"


# =============================================================================
# 5. UnifiedQAWorker.process_completed_qa
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_05_unified_qa_observation_metadata(mock_usage, monkeypatch):
    """process_completed_qa records observation name 'unified_qa' and stage 'unified_qa'."""
    session_id = uuid.uuid4()
    client = MagicMock()
    worker = UnifiedQAWorker(client=client, model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content="""{
            "accuracy_evaluation": {
                "question_relevance": 90,
                "technical_correctness": 85,
                "resume_match": 80,
                "completeness": 90
            },
            "intelligence": {
                "covered_skills": ["Python"],
                "remaining_skills": ["PostgreSQL"],
                "overall_candidate_understanding": "Solid"
            },
            "assistance": {
                "current_topic": "Databases",
                "recommended_next_topic": "Concurrency",
                "missing_concepts": [],
                "interview_notes": ["Good answer"]
            },
            "suggestions": {
                "dynamic_suggestions": ["How do you handle deadlocks?"]
            }
        }"""))
    ]
    mock_completion.usage = mock_usage
    client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.unified_qa_worker.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    res = await worker.process_completed_qa(
        question="How do you handle indexing in PostgreSQL?",
        answer="Using B-tree indexes for equality and range queries.",
        resume="Database Specialist",
        jd="Senior Backend Engineer",
        session_id=session_id,
        call_identifier="qa_pair_1",
    )

    assert res is not None
    assert "accuracy_evaluation" in res
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "unified_qa"
    assert call_kwargs["stage"] == "unified_qa"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "qa_pair_1"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "unified_qa"


# =============================================================================
# 6. Provider Error and Timeout Finalization
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_06_provider_error_and_timeout_finalization(monkeypatch):
    """When a provider throws a timeout, record_error is finalized and original exception is re-raised/handled."""
    session_id = uuid.uuid4()
    service = CandidateEvaluationService(api_key="mock_key", model="deepseek-chat")
    service.client.chat.completions.create = AsyncMock(side_effect=TimeoutError("Provider call timed out"))

    error_recorded = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            orig_record_error = ctx.record_error
            def track_error(err):
                error_recorded.append(err)
                return orig_record_error(err)
            ctx.record_error = track_error
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    res = await service.evaluate_response(
        candidate_response="Some response",
        jd="JD",
        resume="Resume",
        session_id=session_id,
    )

    # Handled safely by evaluate_response returning empty evaluation with failure comment
    assert res["technical_accuracy"]["rating"] == 0
    assert "Evaluation failed" in res["technical_accuracy"]["comment"]
    assert len(error_recorded) == 1
    assert isinstance(error_recorded[0], TimeoutError)


# =============================================================================
# 7. Langfuse Disabled Mode Safe Operation
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_07_langfuse_disabled_safe_operation(mock_usage, monkeypatch):
    """When Langfuse credentials are not configured, calls execute without interruption."""
    monkeypatch.setattr(langfuse_service, "get_client", lambda: None)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)

    session_id = uuid.uuid4()
    identifier = ConversationalRoleIdentifier(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"speakers": {"Alice": {"role": "candidate", "confidence": 0.9}}}'))
    ]
    mock_completion.usage = mock_usage
    identifier.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.services.role_identifier.usage_service.record_llm_usage", mock_record_usage)

    res = await identifier.identify_roles(
        transcript=[{"speaker": "Alice", "text": "Hi"}],
        participants=["Alice"],
        session_id=session_id,
    )

    assert "speakers" in res
    assert res["speakers"]["Alice"]["role"] == "candidate"


# =============================================================================
# 8. Missing Usage Metadata Handling
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_08_missing_usage_metadata_handling(monkeypatch):
    """Missing usage metadata records completion without inventing fake token counts or crashing."""
    session_id = uuid.uuid4()
    client = MagicMock()
    worker = UnifiedQAWorker(client=client, model="deepseek-chat")

    # Completion without usage object
    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content="""{
            "accuracy_evaluation": {"question_relevance": 80, "technical_correctness": 80, "resume_match": null, "completeness": 80},
            "intelligence": {"covered_skills": [], "remaining_skills": []},
            "assistance": {"current_topic": "Intro", "recommended_next_topic": "Coding"},
            "suggestions": {"dynamic_suggestions": []}
        }"""))
    ]
    mock_completion.usage = None
    client.chat.completions.create = AsyncMock(return_value=mock_completion)

    recorded_completions = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            orig_record = ctx.record_completion
            def track_record(completion, **rec_kwargs):
                recorded_completions.append((completion, rec_kwargs))
                return orig_record(completion, **rec_kwargs)
            ctx.record_completion = track_record
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    res = await worker.process_completed_qa(
        question="What is Python?",
        answer="A high-level interpreted programming language.",
        session_id=session_id,
    )

    assert res is not None
    assert len(recorded_completions) == 1
    comp, _ = recorded_completions[0]
    assert comp.usage is None


# =============================================================================
# 9. Langfuse Ingestion Failure Does Not Disrupt Business Logic
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_09_langfuse_failure_does_not_break_caller(mock_usage, monkeypatch, tmp_path):
    """If Langfuse record_completion raises an exception, the business response is preserved."""
    session_id = str(uuid.uuid4())
    client = MagicMock()
    precompiler = SessionPreCompiler(client=client, model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content="""{
            "candidate_name": "Bob",
            "target_role": "Architect",
            "core_skills": ["AWS"],
            "project_claims": [],
            "initial_questions": ["Q1", "Q2"],
            "scenario_questions": ["S1", "S2", "S3", "S4", "S5"],
            "verification_questions": ["V1", "V2", "V3", "V4", "V5"]
        }"""))
    ]
    mock_completion.usage = mock_usage
    client.chat.completions.create = AsyncMock(return_value=mock_completion)

    real_observe = langfuse_service.observe_generation

    @contextmanager
    def faulty_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            def faulty_record(*a, **kw):
                raise ConnectionResetError("Langfuse socket dropped")
            ctx.record_completion = faulty_record
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", faulty_observe)

    profile = await precompiler.compile_session(
        session_id=session_id,
        jd="Architect",
        resume="Bob",
        storage_dir=str(tmp_path),
    )

    assert profile.candidate_name == "Bob"
    assert len(profile.initial_questions) == 2


# =============================================================================
# 10. Cache Partitioning and Decimal Precision
# =============================================================================

@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.unit
@pytest.mark.asyncio
async def test_10_cache_partitioning_and_pricing_calculation():
    """Generation observation context correctly extracts partitioned cache tokens and Decimal cost."""
    mock_span = MagicMock()

    ctx = GenerationObservationContext(
        span=mock_span,
        model="deepseek-chat",
        stage="unified_qa",
        session_id=uuid.uuid4(),
        call_identifier="qa_partition_test",
    )

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.usage = SimpleNamespace(
        prompt_tokens=2000,
        completion_tokens=500,
        total_tokens=2500,
        prompt_cache_hit_tokens=1500,
        prompt_cache_miss_tokens=500,
        prompt_tokens_details=SimpleNamespace(cached_tokens=1500),
    )

    req_time = datetime.now(timezone.utc)
    res = ctx.record_completion(completion=mock_completion, request_time=req_time, duration_ms=250)

    assert res["model"] == "deepseek-chat"
    assert res["tokens"]["input"] == 2000
    assert res["tokens"]["output"] == 500
    assert res["tokens"]["total"] == 2500
    assert res["tokens"]["input_cache_hit"] == 1500
    assert res["tokens"]["input_cache_miss"] == 500
    assert res["cost"]["total"] > 0.0
    assert res["calculated_cost_dec"] is not None
    assert isinstance(res["calculated_cost_dec"], Decimal)
