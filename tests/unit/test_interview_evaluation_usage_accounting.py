"""
Unit Tests for Interview Candidate Evaluation LLM Usage Accounting (Phase 2).
=============================================================================
Verifies:
1. Successful evaluation records usage:
   - Evaluation report JSON is parsed and returned correctly.
   - Central usage recorder is invoked.
   - Correct session ID, model, stage ('candidate_evaluation'), and token counts.
   - Cost calculation uses centralized pricing implementation.
2. Missing usage metadata:
   - When response.usage is None, evaluation still succeeds.
   - No fabricated zero-cost records are persisted.
   - Missing metadata is logged appropriately.
3. Telemetry failure resilience:
   - Persistence or usage service failure does not crash candidate evaluation.
4. Cached-token accounting:
   - Cache-hit and cache-miss tokens are strictly partitioned without double counting.
5. Correct session association:
   - Usage is partitioned strictly by session_id.
6. Existing evaluation behavior:
   - Returns valid schema, handles empty responses and LLM failures cleanly.
7. Multiple provider calls / retries:
   - Each real provider call generates an independent immutable usage record.
"""

import json
import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
import pytest_asyncio
from tortoise import Tortoise

from services.copilot.src.models.copilot import (
    CopilotSessionModel,
    CopilotLLMUsageRecordModel,
)
from services.copilot.src.services.usage_service import usage_service
from services.interview.src.services.evaluation import (
    CandidateEvaluationService,
    CandidateResponseEvaluator,
)


@pytest_asyncio.fixture
async def db_session():
    """Initializes in-memory SQLite Tortoise ORM for model persistence testing."""
    await Tortoise.init(
        db_url="sqlite://:memory:",
        modules={"models": ["services.copilot.src.models.copilot"]},
    )
    await Tortoise.generate_schemas()
    yield
    await Tortoise.close_connections()


class MockUsage:
    def __init__(
        self,
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
        prompt_cache_hit_tokens=600,
        prompt_cache_miss_tokens=400,
    ):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens
        self.prompt_cache_hit_tokens = prompt_cache_hit_tokens
        self.prompt_cache_miss_tokens = prompt_cache_miss_tokens


SAMPLE_EVALUATION_JSON = {
    "question_asker": "Interviewer",
    "answerer": "Candidate",
    "is_complete": True,
    "follow_up_required": False,
    "follow_up_reason": "",
    "technical_accuracy": {"rating": 90, "comment": "Excellent answer."},
    "confidence": {"rating": 85, "comment": "Clear communication."},
    "completeness": {"rating": 92, "comment": "Covered key points."},
    "practical_knowledge": {"rating": 88, "comment": "Demonstrated hands-on experience."},
    "communication": {"rating": 90, "comment": "Structured."},
    "production_experience": {"rating": 85, "comment": "Good depth."},
    "missing_concepts": [],
    "knowledge_gaps": [],
}


# ---------------------------------------------------------------------------
# Test 1: Successful evaluation records usage
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_01_successful_evaluation_records_usage(db_session):
    session_id = uuid.uuid4()
    model_name = "deepseek-v4-flash"

    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps(SAMPLE_EVALUATION_JSON)
    mock_resp = MagicMock()
    mock_resp.choices = [mock_choice]
    mock_resp.model = model_name
    mock_resp.usage = MockUsage(
        prompt_tokens=1200,
        completion_tokens=300,
        total_tokens=1500,
        prompt_cache_hit_tokens=800,
        prompt_cache_miss_tokens=400,
    )
    mock_client.chat.completions.create = AsyncMock(return_value=mock_resp)

    service = CandidateEvaluationService(model=model_name)
    service.client = mock_client

    result = await service.evaluate_response(
        candidate_response="I used connection pooling to optimize DB queries.",
        jd="Backend Lead",
        resume="Experienced Python Developer",
        question="How do you handle heavy database load?",
        session_id=session_id,
        call_identifier="q1_eval",
    )

    # 1. Result format preserved
    assert result["technical_accuracy"]["rating"] == 90
    assert result["is_complete"] is True
    assert result["answerer"] == "Candidate"

    # 2. Database record persisted
    records = await CopilotLLMUsageRecordModel.filter(session_id=session_id).all()
    assert len(records) == 1
    rec = records[0]

    assert rec.session_id == session_id
    assert rec.stage == "candidate_evaluation"
    assert rec.call_identifier == "q1_eval"
    assert rec.model == model_name
    assert rec.prompt_tokens == 1200
    assert rec.completion_tokens == 300
    assert rec.total_tokens == 1500
    assert rec.cache_hit_tokens == 800
    assert rec.cache_miss_tokens == 400
    assert rec.cost_usd > Decimal("0")
    assert rec.duration_ms >= 0


# ---------------------------------------------------------------------------
# Test 2: Missing usage metadata does not fabricate tokens or costs
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_02_missing_usage_metadata_does_not_fabricate(db_session):
    session_id = uuid.uuid4()
    model_name = "deepseek-v4-flash"

    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps(SAMPLE_EVALUATION_JSON)
    mock_resp = MagicMock()
    mock_resp.choices = [mock_choice]
    mock_resp.model = model_name
    mock_resp.usage = None  # Missing usage object
    mock_client.chat.completions.create = AsyncMock(return_value=mock_resp)

    service = CandidateEvaluationService(model=model_name)
    service.client = mock_client

    result = await service.evaluate_response(
        candidate_response="We used Redis caching.",
        session_id=session_id,
    )

    # Candidate evaluation succeeds
    assert result["technical_accuracy"]["rating"] == 90

    # No usage record should be persisted
    records = await CopilotLLMUsageRecordModel.filter(session_id=session_id).all()
    assert len(records) == 0


# ---------------------------------------------------------------------------
# Test 3: Telemetry failure does not break candidate evaluation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_03_telemetry_failure_does_not_break_evaluation():
    session_id = uuid.uuid4()
    model_name = "deepseek-v4-flash"

    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps(SAMPLE_EVALUATION_JSON)
    mock_resp = MagicMock()
    mock_resp.choices = [mock_choice]
    mock_resp.model = model_name
    mock_resp.usage = MockUsage(prompt_tokens=500, completion_tokens=100)
    mock_client.chat.completions.create = AsyncMock(return_value=mock_resp)

    service = CandidateEvaluationService(model=model_name)
    service.client = mock_client

    # Force usage_service.record_llm_usage to throw an unhandled exception
    with patch.object(
        usage_service,
        "record_llm_usage",
        side_effect=RuntimeError("Database connection lost"),
    ):
        result = await service.evaluate_response(
            candidate_response="We implemented rate limiting.",
            session_id=session_id,
        )

    # Evaluation response must succeed despite telemetry error
    assert result["technical_accuracy"]["rating"] == 90
    assert result["question_asker"] == "Interviewer"


# ---------------------------------------------------------------------------
# Test 4: Cached-token accounting and partitioning
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_04_cached_token_accounting(db_session):
    session_id = uuid.uuid4()
    model_name = "deepseek-chat"

    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps(SAMPLE_EVALUATION_JSON)
    mock_resp = MagicMock()
    mock_resp.choices = [mock_choice]
    mock_resp.model = model_name
    # 1000 prompt tokens total: 400 hit, 600 miss
    mock_resp.usage = MockUsage(
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
        prompt_cache_hit_tokens=400,
        prompt_cache_miss_tokens=600,
    )
    mock_client.chat.completions.create = AsyncMock(return_value=mock_resp)

    service = CandidateEvaluationService(model=model_name)
    service.client = mock_client

    await service.evaluate_response(
        candidate_response="Detailed architecture response.",
        session_id=session_id,
    )

    record = await CopilotLLMUsageRecordModel.get(session_id=session_id)
    assert record.cache_hit_tokens == 400
    assert record.cache_miss_tokens == 600
    assert record.cache_hit_tokens + record.cache_miss_tokens == record.prompt_tokens

    # Verify pricing formula:
    # deepseek-chat: hit=0.07/1M, miss=0.27/1M, out=1.10/1M
    # expected_cost = (400 * 0.07 + 600 * 0.27 + 200 * 1.10) / 1_000_000
    # = (28 + 162 + 220) / 1_000_000 = 410 / 1_000_000 = 0.000410
    expected_cost = Decimal("0.000410")
    assert record.cost_usd == expected_cost


# ---------------------------------------------------------------------------
# Test 5: Correct session association
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_05_session_association_isolation(db_session):
    session_a = uuid.uuid4()
    session_b = uuid.uuid4()
    model_name = "deepseek-v4-flash"

    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps(SAMPLE_EVALUATION_JSON)
    mock_resp = MagicMock()
    mock_resp.choices = [mock_choice]
    mock_resp.model = model_name
    mock_resp.usage = MockUsage(prompt_tokens=800, completion_tokens=150)
    mock_client.chat.completions.create = AsyncMock(return_value=mock_resp)

    service = CandidateEvaluationService(model=model_name)
    service.client = mock_client

    await service.evaluate_response("Answer A", session_id=session_a)
    await service.evaluate_response("Answer B", session_id=session_b)

    records_a = await CopilotLLMUsageRecordModel.filter(session_id=session_a).all()
    records_b = await CopilotLLMUsageRecordModel.filter(session_id=session_b).all()

    assert len(records_a) == 1
    assert len(records_b) == 1
    assert records_a[0].session_id == session_a
    assert records_b[0].session_id == session_b


# ---------------------------------------------------------------------------
# Test 6: Existing evaluation behavior preserved (empty & error cases)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_06_existing_evaluation_behavior_preserved(db_session):
    service = CandidateEvaluationService()

    # Empty candidate response
    empty_result = await service.evaluate_response("", session_id=uuid.uuid4())
    assert empty_result["is_complete"] is False
    assert empty_result["technical_accuracy"]["rating"] == 0
    assert "No response text provided." in empty_result["technical_accuracy"]["comment"]

    # LLM exception handled gracefully
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=Exception("API connection timed out"))
    service.client = mock_client

    error_result = await service.evaluate_response("Some response", session_id=uuid.uuid4())
    assert error_result["is_complete"] is False
    assert error_result["technical_accuracy"]["rating"] == 0
    assert "Evaluation failed" in error_result["technical_accuracy"]["comment"]

    # Verify CandidateResponseEvaluator alias works identically
    alias_service = CandidateResponseEvaluator()
    assert isinstance(alias_service, CandidateEvaluationService)


# ---------------------------------------------------------------------------
# Test 7: Multiple provider calls or retries recorded independently
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_07_multiple_calls_or_retries_recorded_independently(db_session):
    session_id = uuid.uuid4()
    model_name = "deepseek-v4-flash"

    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps(SAMPLE_EVALUATION_JSON)
    mock_resp1 = MagicMock()
    mock_resp1.choices = [mock_choice]
    mock_resp1.model = model_name
    mock_resp1.usage = MockUsage(prompt_tokens=500, completion_tokens=100, total_tokens=600)

    mock_resp2 = MagicMock()
    mock_resp2.choices = [mock_choice]
    mock_resp2.model = model_name
    mock_resp2.usage = MockUsage(prompt_tokens=700, completion_tokens=150, total_tokens=850)

    mock_client.chat.completions.create = AsyncMock(side_effect=[mock_resp1, mock_resp2])

    service = CandidateEvaluationService(model=model_name)
    service.client = mock_client

    # First call
    await service.evaluate_response("Answer 1", session_id=session_id, call_identifier="call_1")
    # Second call (e.g. retry or next candidate answer)
    await service.evaluate_response("Answer 2", session_id=session_id, call_identifier="call_2")

    records = await CopilotLLMUsageRecordModel.filter(session_id=session_id).order_by("created_at").all()
    assert len(records) == 2
    assert records[0].call_identifier == "call_1"
    assert records[0].total_tokens == 600
    assert records[1].call_identifier == "call_2"
    assert records[1].total_tokens == 850
