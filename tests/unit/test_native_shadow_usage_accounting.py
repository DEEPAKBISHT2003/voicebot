"""
Unit Tests for Native Shadow Evaluation LLM Usage Accounting (Phase 1 Fix).
=============================================================================
Verifies:
1. NativeShadowEvaluationAdapter._run_evaluation_pipeline passes the session_id
   to CandidateEvaluationService.evaluate_response().
2. NativeShadowEvaluationAdapter._run_evaluation_pipeline passes the session_id
   to AICopilotEngine.generate_assistance().
3. NativeShadowEvaluator alias functions identically to NativeShadowEvaluationAdapter.
4. _evaluate_and_assist_async alias executes _run_evaluation_pipeline with session_id.
5. End-to-end usage recording: Successful provider responses result in usage_service.record_llm_usage
   being called with exact token counts, stages, models, and session_id.
6. Missing usage metadata in provider responses does not create fabricated zero-cost records.
"""

import uuid
import pytest
import datetime
from datetime import timezone
from unittest.mock import AsyncMock, MagicMock, patch

from services.copilot.src.pipeline.native_turn_finalizer import FinalizedTurn
from services.copilot.src.pipeline.native_shadow_evaluator import (
    NativeShadowEvaluationAdapter,
    NativeShadowEvaluator,
)
from services.copilot.src.services.evaluation import CandidateEvaluationService
from services.copilot.src.engine.copilot import AICopilotEngine
from services.copilot.src.services.usage_service import usage_service


def make_turn(turn_id: int, seq: int, speaker: str, text: str) -> FinalizedTurn:
    now = datetime.datetime.now(timezone.utc)
    return FinalizedTurn(
        turn_id=turn_id,
        sequence_id=seq,
        speaker_name=speaker,
        text=text,
        text_versions=[text],
        first_seen_at=now,
        last_update_at=now,
        finalized_at=now,
        finalization_strategy="strategy_c_quiescence_1500ms",
        update_count=1
    )


@pytest.mark.asyncio
async def test_native_shadow_passes_session_id_to_both_downstream_services():
    """Verify that both evaluation and assistance receive the exact session_id."""
    test_session_id = "test-session-uuid-1234"

    mock_eval = MagicMock(spec=CandidateEvaluationService)
    mock_eval.evaluate_response = AsyncMock(return_value={"technical_accuracy": {"rating": 88}})

    mock_assist = MagicMock(spec=AICopilotEngine)
    mock_assist.generate_assistance = AsyncMock(return_value={"recommended_next_topic": "Architecture"})

    adapter = NativeShadowEvaluationAdapter(
        session_id=test_session_id,
        jd="Senior Python Engineer",
        resume="10 years backend experience",
        custom_prompt="Focus on concurrency",
        evaluation_service=mock_eval,
        copilot_assistant=mock_assist
    )

    turn = make_turn(1, 101, "Candidate", "We used asyncio for concurrency.")
    result = await adapter.evaluate_turn(turn)

    assert result["status"] == "success"

    # Verify evaluate_response received session_id
    mock_eval.evaluate_response.assert_awaited_once_with(
        candidate_response="We used asyncio for concurrency.",
        jd="Senior Python Engineer",
        resume="10 years backend experience",
        question="",
        session_id=test_session_id
    )

    # Verify generate_assistance received session_id
    mock_assist.generate_assistance.assert_awaited_once()
    assist_kwargs = mock_assist.generate_assistance.call_args.kwargs
    assert assist_kwargs["session_id"] == test_session_id
    assert assist_kwargs["jd"] == "Senior Python Engineer"
    assert assist_kwargs["resume"] == "10 years backend experience"
    assert assist_kwargs["custom_prompt"] == "Focus on concurrency"


@pytest.mark.asyncio
async def test_native_shadow_evaluator_aliases():
    """Verify class and method aliases work seamlessly."""
    test_session_id = str(uuid.uuid4())

    mock_eval = MagicMock(spec=CandidateEvaluationService)
    mock_eval.evaluate_response = AsyncMock(return_value={"technical_accuracy": {"rating": 92}})

    mock_assist = MagicMock(spec=AICopilotEngine)
    mock_assist.generate_assistance = AsyncMock(return_value={"recommended_next_topic": "Databases"})

    # Test NativeShadowEvaluator class alias
    evaluator = NativeShadowEvaluator(
        session_id=test_session_id,
        evaluation_service=mock_eval,
        copilot_assistant=mock_assist
    )

    # Test _evaluate_and_assist_async method alias
    results = await evaluator._evaluate_and_assist_async("Some response", "Some question")
    assert len(results) == 2

    mock_eval.evaluate_response.assert_awaited_once_with(
        candidate_response="Some response",
        jd="",
        resume="",
        question="Some question",
        session_id=test_session_id
    )
    mock_assist.generate_assistance.assert_awaited_once()
    assert mock_assist.generate_assistance.call_args.kwargs["session_id"] == test_session_id


@pytest.mark.asyncio
async def test_native_shadow_triggers_usage_recorder_for_provider_calls():
    """Verify end-to-end integration: real downstream classes invoke usage_service when session_id is provided."""
    session_id = uuid.uuid4()

    mock_usage = MagicMock()
    mock_usage.prompt_tokens = 350
    mock_usage.completion_tokens = 150
    mock_usage.total_tokens = 500
    mock_usage.prompt_cache_hit_tokens = 100
    mock_usage.prompt_cache_miss_tokens = 250

    mock_choice_eval = MagicMock()
    mock_choice_eval.message.content = '{"technical_accuracy": {"rating": 80, "comment": "Solid"}}'

    mock_choice_assist = MagicMock()
    mock_choice_assist.message.content = '{"recommended_next_topic": "Kafka", "suggested_follow_up_questions": ["What is partition key?"]}'

    mock_resp_eval = MagicMock()
    mock_resp_eval.choices = [mock_choice_eval]
    mock_resp_eval.usage = mock_usage

    mock_resp_assist = MagicMock()
    mock_resp_assist.choices = [mock_choice_assist]
    mock_resp_assist.usage = mock_usage

    eval_service = CandidateEvaluationService()
    eval_service.client.chat.completions.create = AsyncMock(return_value=mock_resp_eval)

    assist_engine = AICopilotEngine()
    assist_engine.client.chat.completions.create = AsyncMock(return_value=mock_resp_assist)

    adapter = NativeShadowEvaluationAdapter(
        session_id=str(session_id),
        evaluation_service=eval_service,
        copilot_assistant=assist_engine
    )

    with patch.object(usage_service, "record_llm_usage", new_callable=AsyncMock) as mock_record:
        mock_record.return_value = MagicMock()

        turn = make_turn(1, 1, "Candidate", "Kafka partitions allow high throughput parallel processing.")
        res = await adapter.evaluate_turn(turn)

        assert res["status"] == "success"
        assert res["evaluation"]["percentage"] == 80
        assert res["evaluation"]["topic"] == "Kafka"

        # Verify usage_service was called for both operations
        assert mock_record.call_count == 2

        # 1. Check evaluation usage call
        eval_record_call = [c for c in mock_record.call_args_list if c.kwargs.get("stage") == "qa_accuracy_legacy"][0]
        assert eval_record_call.kwargs["session_id"] == str(session_id)
        assert eval_record_call.kwargs["usage"] == mock_usage
        assert eval_record_call.kwargs["duration_ms"] >= 0

        # 2. Check assistance usage call
        assist_record_call = [c for c in mock_record.call_args_list if c.kwargs.get("stage") == "assistance"][0]
        assert assist_record_call.kwargs["session_id"] == str(session_id)
        assert assist_record_call.kwargs["call_identifier"] == "copilot_assistance"
        assert assist_record_call.kwargs["usage"] == mock_usage
        assert assist_record_call.kwargs["duration_ms"] >= 0


@pytest.mark.asyncio
async def test_native_shadow_missing_usage_metadata_does_not_fabricate_zero_cost():
    """Verify that when provider returns no usage object, record_llm_usage skips recording."""
    session_id = uuid.uuid4()

    mock_choice_eval = MagicMock()
    mock_choice_eval.message.content = '{"technical_accuracy": {"rating": 75, "comment": "OK"}}'

    mock_resp_no_usage = MagicMock()
    mock_resp_no_usage.choices = [mock_choice_eval]
    mock_resp_no_usage.usage = None  # Missing usage

    eval_service = CandidateEvaluationService()
    eval_service.client.chat.completions.create = AsyncMock(return_value=mock_resp_no_usage)

    assist_engine = AICopilotEngine()
    assist_engine.client.chat.completions.create = AsyncMock(return_value=mock_resp_no_usage)

    adapter = NativeShadowEvaluationAdapter(
        session_id=str(session_id),
        evaluation_service=eval_service,
        copilot_assistant=assist_engine
    )

    with patch.object(usage_service, "record_llm_usage", new_callable=AsyncMock) as mock_record:
        turn = make_turn(1, 1, "Candidate", "Some text")
        res = await adapter.evaluate_turn(turn)

        assert res["status"] == "success"
        # Since usage is None, downstream methods guard with `hasattr(chat_completion, "usage") and chat_completion.usage`
        assert mock_record.call_count == 0
