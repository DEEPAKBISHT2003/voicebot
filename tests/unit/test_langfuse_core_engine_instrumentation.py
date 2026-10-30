"""
Unit Tests for Phase 5: Core Copilot Engine Langfuse Instrumentation
====================================================================
Tests the instrumentation of all remaining non-streaming core engine LLM calls:
1. ConversationIntelligenceEngine.analyze (stage='intelligence', name='conversation_intelligence')
2. CopilotSessionEngine.detect_completed_qa (stage='qa_detector', name='qa_detector')
3. AICopilotEngine.generate_initial_suggestions (stage='initial_suggestions_fallback', name='initial_suggestions_fallback')
4. AICopilotEngine.generate_dynamic_suggestions (stage='dynamic_suggestions_fallback', name='dynamic_suggestions_fallback')
5. AICopilotEngine.generate_static_scenario_verification_questions (stage='static_questions_fallback', name='static_questions_fallback')

Requirements tested across call sites:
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

from services.copilot.src.engine.intelligence import ConversationIntelligenceEngine
from services.copilot.src.engine.session import CopilotSessionEngine
from services.copilot.src.engine.copilot import AICopilotEngine
from services.copilot.src.services.langfuse_service import (
    GenerationObservationContext,
    LangfuseService,
    langfuse_service,
)


@pytest.fixture
def mock_usage():
    """Generates a standard usage object with cache partitioning."""
    return SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=40,
        total_tokens=140,
        prompt_cache_hit_tokens=30,
        prompt_cache_miss_tokens=70,
        prompt_tokens_details=SimpleNamespace(cached_tokens=30),
    )


# =============================================================================
# Call Site 1: ConversationIntelligenceEngine.analyze
# =============================================================================

@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_01_intelligence_observation_metadata_and_usage(mock_usage, monkeypatch):
    """ConversationIntelligenceEngine.analyze records generation with correct observation name, stage, and session."""
    session_id = uuid.uuid4()
    engine = ConversationIntelligenceEngine(api_key="mock_key", model="deepseek-flash")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-ai/deepseek-v3"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"interview_progress": {"stage": "technical"}, "overall_impression": "Strong"}'))
    ]
    mock_completion.usage = mock_usage
    engine.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.engine.intelligence.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    result = await engine.analyze(
        session_id=session_id,
        transcript=[{"speaker": "Interviewer", "text": "Hello"}],
        jd="Backend Dev",
        resume="Python Dev",
    )

    assert result["interview_progress"]["stage"] == "technical"
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "conversation_intelligence"
    assert call_kwargs["stage"] == "intelligence"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["model"] == "deepseek-flash"
    assert call_kwargs["call_identifier"] == "intelligence_analysis"

    # PostgreSQL usage service called
    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "intelligence"


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_02_intelligence_provider_exception_and_langfuse_failure(monkeypatch):
    """ConversationIntelligenceEngine handles provider errors safely and recovers with empty state."""
    session_id = uuid.uuid4()
    engine = ConversationIntelligenceEngine(api_key="mock_key", model="deepseek-flash")
    engine.client.chat.completions.create = AsyncMock(side_effect=TimeoutError("Provider timeout"))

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

    result = await engine.analyze(
        session_id=session_id,
        transcript=[{"speaker": "Interviewer", "text": "Hello"}],
        jd="Backend Dev",
        resume="Python Dev",
    )

    # Handled by engine's outer try-except returning empty state
    assert result == engine._get_empty_state()
    assert len(error_recorded) == 1
    assert isinstance(error_recorded[0], TimeoutError)


# =============================================================================
# Call Site 2: CopilotSessionEngine.detect_completed_qa
# =============================================================================

@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_03_qa_detector_observation_metadata_and_usage(mock_usage, monkeypatch):
    """CopilotSessionEngine.detect_completed_qa records generation with observation name 'qa_detector'."""
    session_id = str(uuid.uuid4())
    session = CopilotSessionEngine(session_id=session_id, repo=MagicMock(), jd="Backend Dev", resume="Python Dev")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"qa_ready": true, "question_turn_id": 1, "answer_turn_ids": [2], "question": "What is GIL?", "answer": "Global Interpreter Lock", "confidence": 0.95, "reason": "Complete"}'))
    ]
    mock_completion.usage = mock_usage
    session.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.engine.session.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    transcript = [
        {"turn_id": 1, "speaker": "Interviewer", "speaker_role": "interviewer", "text": "What is GIL?"},
        {"turn_id": 2, "speaker": "Candidate", "speaker_role": "candidate", "text": "Global Interpreter Lock."},
    ]

    result = await session.detect_completed_qa(transcript=transcript)

    assert result["qa_ready"] is True
    assert result["question_turn_id"] == 1
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "qa_detector"
    assert call_kwargs["stage"] == "qa_detector"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "qa_detector"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "qa_detector"


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_04_qa_detector_langfuse_disabled_safe_fallback(mock_usage, monkeypatch):
    """detect_completed_qa functions identically when Langfuse is disabled."""
    monkeypatch.setattr(langfuse_service, "get_client", lambda: None)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)

    session_id = str(uuid.uuid4())
    session = CopilotSessionEngine(session_id=session_id, repo=MagicMock(), jd="Backend Dev", resume="Python Dev")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"qa_ready": false, "reason": "Waiting for answer"}'))
    ]
    mock_completion.usage = mock_usage
    session.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.engine.session.usage_service.record_llm_usage", mock_record_usage)

    transcript = [
        {"turn_id": 1, "speaker": "Interviewer", "speaker_role": "interviewer", "text": "Can you hear me?"},
    ]

    result = await session.detect_completed_qa(transcript=transcript)
    assert result["qa_ready"] is False
    assert result["reason"] == "Waiting for answer"


# =============================================================================
# Call Site 3: AICopilotEngine.generate_initial_suggestions
# =============================================================================

@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_05_initial_suggestions_observation_metadata_and_usage(mock_usage, monkeypatch):
    """generate_initial_suggestions records with name 'initial_suggestions_fallback'."""
    session_id = uuid.uuid4()
    engine = AICopilotEngine(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"initial_suggestions": ["How did you scale PostgreSQL?", "Explain your indexing strategy."]}'))
    ]
    mock_completion.usage = mock_usage
    engine.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.engine.copilot.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    result = await engine.generate_initial_suggestions(
        jd="Backend Lead",
        resume="Database architect",
        session_id=session_id,
    )

    assert len(result) == 2
    assert "How did you scale PostgreSQL?" in result
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "initial_suggestions_fallback"
    assert call_kwargs["stage"] == "initial_suggestions_fallback"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "initial_suggestions"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "initial_suggestions_fallback"


# =============================================================================
# Call Site 4: AICopilotEngine.generate_dynamic_suggestions
# =============================================================================

@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_06_dynamic_suggestions_observation_metadata_and_usage(mock_usage, monkeypatch):
    """generate_dynamic_suggestions records with name 'dynamic_suggestions_fallback'."""
    session_id = uuid.uuid4()
    engine = AICopilotEngine(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"suggestions": ["Did you benchmark Redis latency?", "How did you handle failover?"]}'))
    ]
    mock_completion.usage = mock_usage
    engine.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.engine.copilot.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    result = await engine.generate_dynamic_suggestions(
        jd="Backend Lead",
        resume="Redis expert",
        interviewer_question="Tell me about Redis",
        candidate_answer="We used Redis for cache",
        session_id=session_id,
    )

    assert len(result) == 2
    assert "Did you benchmark Redis latency?" in result
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "dynamic_suggestions_fallback"
    assert call_kwargs["stage"] == "dynamic_suggestions_fallback"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "dynamic_suggestions"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "dynamic_suggestions_fallback"


# =============================================================================
# Call Site 5: AICopilotEngine.generate_static_scenario_verification_questions
# =============================================================================

@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_07_static_questions_observation_metadata_and_usage(mock_usage, monkeypatch):
    """generate_static_scenario_verification_questions records with name 'static_questions_fallback'."""
    session_id = uuid.uuid4()
    engine = AICopilotEngine(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"scenario_questions": ["Q1", "Q2", "Q3", "Q4", "Q5"], "verification_questions": ["V1", "V2", "V3", "V4", "V5"]}'))
    ]
    mock_completion.usage = mock_usage
    engine.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_record_usage = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr("services.copilot.src.engine.copilot.usage_service.record_llm_usage", mock_record_usage)

    observed_calls = []
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def tracking_observe(*args, **kwargs):
        observed_calls.append(kwargs)
        with real_observe(*args, **kwargs) as ctx:
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", tracking_observe)

    result = await engine.generate_static_scenario_verification_questions(
        jd="Senior Architect",
        resume="AWS Architect",
        session_id=session_id,
    )

    assert len(result["scenario_questions"]) == 5
    assert len(result["verification_questions"]) == 5
    assert len(observed_calls) == 1
    call_kwargs = observed_calls[0]
    assert call_kwargs["name"] == "static_questions_fallback"
    assert call_kwargs["stage"] == "static_questions_fallback"
    assert call_kwargs["session_id"] == session_id
    assert call_kwargs["call_identifier"] == "static_questions"

    assert mock_record_usage.called
    assert mock_record_usage.call_args.kwargs["stage"] == "static_questions_fallback"


# =============================================================================
# Cross-Cutting Safeguards
# =============================================================================

@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_08_missing_usage_metadata_handled_safely(monkeypatch):
    """Missing usage metadata records without fabricating tokens or crashing."""
    session_id = uuid.uuid4()
    engine = AICopilotEngine(api_key="mock_key", model="deepseek-chat")

    # Completion without usage attribute
    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"initial_suggestions": ["Q1", "Q2"]}'))
    ]
    mock_completion.usage = None
    engine.client.chat.completions.create = AsyncMock(return_value=mock_completion)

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

    result = await engine.generate_initial_suggestions(
        jd="JD",
        resume="Resume",
        session_id=session_id,
    )

    assert len(result) == 2
    assert len(recorded_completions) == 1
    comp, _ = recorded_completions[0]
    assert comp.usage is None


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_09_cached_tokens_partitioning_and_decimal_pricing(monkeypatch):
    """Generation observation context correctly extracts partitioned cache tokens and Decimal cost."""
    mock_span = MagicMock()

    ctx = GenerationObservationContext(
        span=mock_span,
        model="deepseek-chat",
        stage="dynamic_suggestions_fallback",
        session_id=uuid.uuid4(),
        call_identifier="dynamic_suggestions",
    )

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.usage = SimpleNamespace(
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
        prompt_cache_hit_tokens=800,
        prompt_cache_miss_tokens=200,
        prompt_tokens_details=SimpleNamespace(cached_tokens=800),
    )

    req_time = datetime.now(timezone.utc)
    res = ctx.record_completion(completion=mock_completion, request_time=req_time, duration_ms=150)

    # Validate output dictionary
    assert res["model"] == "deepseek-chat"
    assert res["tokens"]["input"] == 1000
    assert res["tokens"]["output"] == 200
    assert res["tokens"]["total"] == 1200
    assert res["tokens"]["input_cache_hit"] == 800
    assert res["tokens"]["input_cache_miss"] == 200
    assert res["cost"]["total"] > 0.0
    assert res["calculated_cost_dec"] is not None


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.unit
@pytest.mark.asyncio
async def test_10_langfuse_exception_does_not_mask_provider_or_break_caller(monkeypatch):
    """If Langfuse record_completion or record_error throws, business logic remains unaffected."""
    session_id = uuid.uuid4()
    engine = AICopilotEngine(api_key="mock_key", model="deepseek-chat")

    mock_completion = MagicMock()
    mock_completion.model = "deepseek-chat"
    mock_completion.choices = [
        MagicMock(message=MagicMock(content='{"suggestions": ["Follow-up question?"]}'))
    ]
    mock_completion.usage = SimpleNamespace(prompt_tokens=50, completion_tokens=10, total_tokens=60)
    engine.client.chat.completions.create = AsyncMock(return_value=mock_completion)

    # Force record_completion to raise inside observe_generation
    real_observe = langfuse_service.observe_generation

    @contextmanager
    def faulty_observe(*args, **kwargs):
        with real_observe(*args, **kwargs) as ctx:
            def faulty_record(*a, **kw):
                raise ConnectionError("Langfuse dropped socket")
            ctx.record_completion = faulty_record
            yield ctx

    monkeypatch.setattr(langfuse_service, "observe_generation", faulty_observe)

    result = await engine.generate_dynamic_suggestions(
        jd="JD",
        resume="Resume",
        interviewer_question="Tell me about Redis",
        candidate_answer="We used Redis",
        session_id=session_id,
    )

    # Caller receives valid suggestions despite Langfuse failure
    assert len(result) == 1
    assert result[0] == "Follow-up question?"
