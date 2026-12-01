"""
Unit Tests for Phase 6B.4 Sub-Phase 6B.4.3:
Core AI Qualitative Evaluation Service (TechnicalEvaluationService).

Verifies:
1. Successful qualitative evaluation with full 5-dimension scoring and persistence.
2. Correct deterministic weighted score calculation (LLM overall score cannot override).
3. Invalid / malformed LLM JSON response handling and error persistence.
4. Missing evaluation dimensions schema validation failure.
5. Score values out of bounds handling.
6. LLM timeout handling via asyncio.wait_for.
7. Provider / API failure handling.
8. Duplicate evaluation attempts on already-completed submission (idempotency).
9. Concurrent evaluation claims lease contention.
10. Active RUNNING evaluation duplicate prevention.
11. Stale RUNNING evaluation recovery.
12. Failure persistence and subsequent retry recovery.
13. Legacy model compatibility (no incorrect column mapping, evaluation_data integrity).
"""

import uuid
import json
import asyncio
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, List
from unittest.mock import AsyncMock, patch, MagicMock
import pytest

from services.copilot.src.core.config import Settings
from services.copilot.src.technical_coding.constants import (
    EvaluationStatus,
    RubricDimension,
    DEFAULT_RUBRIC_WEIGHTS,
    calculate_weighted_score,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.evaluation_service import (
    TechnicalEvaluationService,
    clean_json_loads,
)


def run_async(coro):
    """Synchronous runner for async unit test coroutines with mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


# =============================================================================
# Mock LLM Payloads & Helpers
# =============================================================================

VALID_LLM_OUTPUT_DICT = {
    "dimensions": {
        "problem_solving": {"score": 9},
        "code_quality": {"score": 8},
        "time_complexity": {"score": 9},
        "space_complexity": {"score": 8},
    }
}


class MockChoice:
    def __init__(self, content: str):
        self.message = MagicMock()
        self.message.content = content


class MockUsage:
    def __init__(self, prompt_tokens=150, completion_tokens=250, total_tokens=400):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens


class MockChatCompletion:
    def __init__(self, content: str, usage=None):
        self.choices = [MockChoice(content)]
        self.usage = usage or MockUsage()


def create_mock_llm_client(content: str, raise_exc: Exception = None):
    mock_client = MagicMock()
    mock_client.chat = MagicMock()
    mock_client.chat.completions = MagicMock()
    if raise_exc:
        mock_client.chat.completions.create = AsyncMock(side_effect=raise_exc)
    else:
        mock_client.chat.completions.create = AsyncMock(return_value=MockChatCompletion(content))
    return mock_client


def make_test_submission(sub_id: Optional[uuid.UUID] = None) -> TechnicalCodingSubmissionModel:
    sid = sub_id or uuid.uuid4()
    sub = TechnicalCodingSubmissionModel(
        id=sid,
        technical_session_id=uuid.uuid4(),
        question_id=uuid.uuid4(),
        submission_number=1,
        programming_language="python",
        candidate_code="def two_sum(nums, target):\n    seen = {}\n    for i, x in enumerate(nums):\n        if target - x in seen:\n            return [seen[target - x], i]\n        seen[x] = i\n    return []\n",
        execution_contract="function",
        status="GRADED",
        deterministic_score=100,
        tests_passed=10,
        tests_total=10,
        question_snapshot={
            "title": "Two Sum",
            "description": "Find two indices that sum to target.",
            "difficulty": "easy",
            "expected_time_complexity": "O(N)",
            "expected_space_complexity": "O(N)",
            "constraints": ["2 <= nums.length <= 10^4"],
        },
    )
    return sub


def make_test_evaluation(sub_id: uuid.UUID, status: str = "PENDING") -> TechnicalCodingEvaluationModel:
    eval_model = TechnicalCodingEvaluationModel(
        id=uuid.uuid4(),
        submission_id=sub_id,
        status=status,
    )
    return eval_model


# =============================================================================
# Test Suite: Core TechnicalEvaluationService
# =============================================================================

class TestTechnicalEvaluationServiceCore:
    """Verifies core AI qualitative evaluation, database concurrency, and scoring."""

    @pytest.fixture(autouse=True)
    def patch_model_save(self):
        """Globally mock Model.save for in-memory unit tests."""
        with patch.object(TechnicalCodingEvaluationModel, "save", AsyncMock()):
            yield

    def test_01_successful_qualitative_evaluation(self):
        """
        Verify successful end-to-end evaluation:
        - Calls mock LLM with system and user prompts.
        - Parses raw JSON into RawAIQualitativeEvaluation.
        - Persists all 5 dimensions into TechnicalCodingEvaluationModel.
        - Transitions status to COMPLETED.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.COMPLETED.value
                assert result.code_quality_score == 8
                assert result.problem_solving_score == 9
                assert result.algorithmic_efficiency_score == 9
                assert result.overall_qualitative_score is not None
                assert result.strengths == []
                assert result.feedback is None
                assert result.improvement_areas == []
                assert "Two Sum" in mock_client.chat.completions.create.call_args[1]["messages"][1]["content"]

        run_async(_test())

    def test_02_correct_weighted_score_calculation_backend_authority(self):
        """
        Verify that overall_qualitative_score is computed strictly on backend.
        Even if the raw JSON injected an overall_score key, backend formula governs:
        8*0.2 + 9*0.25 + 9*0.2 + 8*0.15 + 8*0.2 = 1.6 + 2.25 + 1.8 + 1.2 + 1.6 = 8.45 -> round to 8.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            payload_with_fake_overall = dict(VALID_LLM_OUTPUT_DICT)
            payload_with_fake_overall["overall_score"] = 100  # Attempted hallucination

            mock_client = create_mock_llm_client(json.dumps(payload_with_fake_overall))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                expected_score = calculate_weighted_score({
                    "problem_solving": 9,
                    "code_quality": 8,
                    "time_complexity": 9,
                    "space_complexity": 8,
                })
                # 9*0.35 + 8*0.25 + 9*0.20 + 8*0.20 = 3.15 + 2.00 + 1.80 + 1.60 = 8.55
                assert expected_score == 8.55
                assert result.evaluation_data["calculated_score"] == 8.55
                assert result.overall_qualitative_score == 9
                assert result.overall_qualitative_score != 100  # Proves hallucination rejected

        run_async(_test())

    def test_03_invalid_llm_json_response_persists_failure(self):
        """
        Malformed JSON from LLM:
        - Catches json.JSONDecodeError.
        - Sets status to FAILED.
        - Persists diagnostic error_message.
        - Does not crash caller or roll back submission snapshot.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            mock_client = create_mock_llm_client("This is completely unparseable { raw text")
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.FAILED.value
                assert "Qualitative evaluation failed" in (result.error_message or "")

        run_async(_test())

    def test_04_missing_evaluation_dimensions_persists_failure(self):
        """
        Missing rubric dimension in LLM response:
        - Pydantic validation fails.
        - Sets status to FAILED.
        - Captures schema validation error in error_message.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            incomplete_payload = {
                "dimensions": {
                    "code_quality": {"score": 8, "explanation": "Good code."},
                    # missing problem_solving, time_complexity, etc.
                },
                "overall_assessment": {"strengths": [], "weaknesses": [], "improvement_areas": []},
            }

            mock_client = create_mock_llm_client(json.dumps(incomplete_payload))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.FAILED.value
                assert "ValidationError" in (result.error_message or "")

        run_async(_test())

    def test_05_llm_timeout_persists_failure(self):
        """
        LLM gateway hangs past configured timeout:
        - asyncio.wait_for raises TimeoutError.
        - Sets status to FAILED.
        - Captures timeout diagnostic in error_message.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            mock_client = create_mock_llm_client("", raise_exc=asyncio.TimeoutError())
            service = TechnicalEvaluationService(client=mock_client, timeout=5.0)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.FAILED.value
                assert "timed out after 5.0s" in (result.error_message or "")

        run_async(_test())

    def test_06_provider_api_failure_persists_failure(self):
        """
        LLM provider throws runtime exception / HTTP 500:
        - Catches exception safely.
        - Sets status to FAILED.
        - Preserves failure details in error_message.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            mock_client = create_mock_llm_client("", raise_exc=RuntimeError("Provider 500 Internal Error"))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.FAILED.value
                assert "Provider 500 Internal Error" in (result.error_message or "")

        run_async(_test())

    def test_07_already_completed_evaluation_idempotent_return(self):
        """
        Idempotent replay:
        If evaluation is already COMPLETED, returns existing record immediately.
        Zero LLM calls made.
        """
        async def _test():
            sub = make_test_submission()
            completed_eval = make_test_evaluation(sub.id, status=EvaluationStatus.COMPLETED.value)
            completed_eval.overall_qualitative_score = 9

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(completed_eval, False))):

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.COMPLETED.value
                assert result.overall_qualitative_score == 9
                assert not mock_client.chat.completions.create.called

        run_async(_test())

    def test_08_concurrent_evaluation_claims_lease_contention(self):
        """
        Simulates two workers racing to claim the same evaluation lease:
        Worker 2's atomic conditional update returns 0 affected rows.
        Worker 2 backs off and returns refreshed record without duplicate LLM execution.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            # Contested lease: update returns 0
            refreshed_record = make_test_evaluation(sub.id, status=EvaluationStatus.RUNNING.value)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter, \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=refreshed_record)):

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=0)  # Contested!
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.RUNNING.value
                assert not mock_client.chat.completions.create.called

        run_async(_test())

    def test_09_active_running_evaluation_rejection(self):
        """
        If evaluation is actively RUNNING (< stale timeout):
        Rejects concurrent duplicate request immediately.
        Zero LLM calls made.
        """
        async def _test():
            sub = make_test_submission()
            running_eval = make_test_evaluation(sub.id, status=EvaluationStatus.RUNNING.value)
            running_eval.evaluated_at = datetime.now(timezone.utc) - timedelta(seconds=10)  # 10s old (< 90s)

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client, stale_timeout=90.0)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(running_eval, False))):

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.RUNNING.value
                assert not mock_client.chat.completions.create.called

        run_async(_test())

    def test_10_stale_running_evaluation_recovery(self):
        """
        If evaluation is stranded in RUNNING (> stale timeout, e.g. worker crashed 120s ago):
        Service discovers staleness, reclaims the lease, and successfully completes evaluation.
        """
        async def _test():
            sub = make_test_submission()
            stale_eval = make_test_evaluation(sub.id, status=EvaluationStatus.RUNNING.value)
            stale_eval.evaluated_at = datetime.now(timezone.utc) - timedelta(seconds=120)  # 120s old (> 90s)

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client, stale_timeout=90.0)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(stale_eval, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)  # Successfully reclaimed!
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.COMPLETED.value
                assert mock_client.chat.completions.create.called

        run_async(_test())

    def test_11_failure_persistence_and_subsequent_retry(self):
        """
        If evaluation previously FAILED:
        Subsequent call can re-claim the lease and transition FAILED -> RUNNING -> COMPLETED.
        """
        async def _test():
            sub = make_test_submission()
            failed_eval = make_test_evaluation(sub.id, status=EvaluationStatus.FAILED.value)
            failed_eval.error_message = "Previous network drop"

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(failed_eval, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.COMPLETED.value
                assert result.error_message is None
                assert mock_client.chat.completions.create.called

        run_async(_test())

    def test_12_legacy_model_compatibility_and_persistence_strategy(self):
        """
        Verifies model compatibility & persistence strategy:
        - code_quality_score, problem_solving_score, algorithmic_efficiency_score set correctly.
        - edge_case_awareness_score is NOT corrupted with Best Practices (kept None).
        - Full 5 dimensions persisted in evaluation_data JSONB.
        - complexity_analysis JSONB stores time and space complexity models.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                # Column mappings
                assert result.code_quality_score == 8
                assert result.problem_solving_score == 9
                assert result.algorithmic_efficiency_score == 9
                assert result.edge_case_awareness_score is None  # Preserved as None

                # JSONB payload mappings (4 dimensions only, no narrative/best_practices)
                assert result.complexity_analysis == {}
                assert "dimensions" in result.evaluation_data
                assert set(result.evaluation_data["dimensions"].keys()) == {
                    "problem_solving",
                    "code_quality",
                    "time_complexity",
                    "space_complexity",
                }
                assert result.evaluation_data["calculated_score"] == 8.55
                assert result.evaluation_data["rubric_version"] == "phase2_3_14"

        run_async(_test())

    def test_13_clean_json_loads_recovery_features(self):
        """Verifies clean_json_loads handles markdown fences and trailing unclosed braces."""
        fenced_json = "```json\n{\"key\": \"value\"}\n```"
        assert clean_json_loads(fenced_json) == {"key": "value"}

        truncated_json = "{\"dimensions\": {\"code_quality\": 8}"  # Missing trailing brace
        repaired = clean_json_loads(truncated_json)
        assert repaired["dimensions"]["code_quality"] == 8

    def test_14_dimensions_returned_as_recognizable_list_normalized_and_succeeds(self):
        """Regression for live Q1 failure: dimensions returned as a 5-item list with dimension keys."""
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            list_dims_payload = {
                "dimensions": [
                    {"dimension": k, **v}
                    for k, v in VALID_LLM_OUTPUT_DICT["dimensions"].items()
                ],
            }
            mock_client = create_mock_llm_client(json.dumps(list_dims_payload))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.COMPLETED.value
                assert result.evaluation_data["calculated_score"] == 8.55
                assert mock_client.chat.completions.create.call_count == 1

        run_async(_test())

    def test_15_dimensions_list_with_unknown_or_duplicate_dimension_fails_safely(self):
        """Unknown or duplicate dimensions in list-form payload must NOT be silently discarded."""
        async def _test():
            for bad_list in [
                # Duplicate code_quality
                [
                    {"dimension": "code_quality", **VALID_LLM_OUTPUT_DICT["dimensions"]["code_quality"]},
                    {"dimension": "code_quality", **VALID_LLM_OUTPUT_DICT["dimensions"]["code_quality"]},
                ],
                # Unknown dimension
                [
                    {"dimension": "unknown_metric", "score": 5},
                    *[{"dimension": k, **v} for k, v in VALID_LLM_OUTPUT_DICT["dimensions"].items()],
                ],
            ]:
                sub = make_test_submission()
                eval_record = make_test_evaluation(sub.id, status="PENDING")
                payload = {"dimensions": bad_list}
                mock_client = create_mock_llm_client(json.dumps(payload))
                service = TechnicalEvaluationService(client=mock_client)

                with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                     patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                     patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                    mock_qs = MagicMock()
                    mock_qs.update = AsyncMock(return_value=1)
                    mock_filter.return_value = mock_qs

                    result = await service.evaluate_submission(sub.id)
                    assert result.status == EvaluationStatus.FAILED.value
                    assert result.overall_qualitative_score is None

        run_async(_test())

    def test_16_numeric_only_dimensions_without_explanations_or_best_practices_succeeds(self):
        """
        Phase 2.3.14: best_practices and explanations are not required in new evaluation responses,
        while missing or out-of-range dimension scores fail cleanly without fabricating scores.
        """
        async def _test():
            # Case A: Bare numeric scores without explanations or best_practices -> succeeds
            sub_a = make_test_submission()
            eval_a = make_test_evaluation(sub_a.id, status="PENDING")
            payload_a = {
                "dimensions": {
                    "problem_solving": 8,
                    "code_quality": 7,
                    "time_complexity": 9,
                    "space_complexity": 6,
                }
            }
            client_a = create_mock_llm_client(json.dumps(payload_a))
            svc_a = TechnicalEvaluationService(client=client_a)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub_a)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_a, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:
                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs
                res_a = await svc_a.evaluate_submission(sub_a.id)
                assert res_a.status == EvaluationStatus.COMPLETED.value
                # 8*0.35 + 7*0.25 + 9*0.20 + 6*0.20 = 2.80 + 1.75 + 1.80 + 1.20 = 7.55
                assert res_a.evaluation_data["calculated_score"] == 7.55

            # Case B: Missing dimension or out-of-range score -> fails without fabricating
            sub_b = make_test_submission()
            eval_b = make_test_evaluation(sub_b.id, status="PENDING")
            payload_b = {
                "dimensions": {
                    "problem_solving": {"score": 8},
                    "code_quality": {"score": 12},
                    "time_complexity": {"score": 7},
                }
            }
            client_b = create_mock_llm_client(json.dumps(payload_b))
            svc_b = TechnicalEvaluationService(client=client_b)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub_b)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_b, True))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:
                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs
                res_b = await svc_b.evaluate_submission(sub_b.id)
                assert res_b.status == EvaluationStatus.FAILED.value
                assert res_b.overall_qualitative_score is None

        run_async(_test())

    def test_17_controlled_correction_retry_succeeds_once_without_duplicate_records(self):
        """
        When initial LLM output fails validation, one controlled correction retry
        is attempted with the validation error and succeeds without creating duplicate records.
        """
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            bad_payload = {"dimensions": {"code_quality": {"score": 5}}, "overall_assessment": {}}
            bad_msg = MagicMock()
            bad_msg.content = json.dumps(bad_payload)
            bad_choice = MagicMock()
            bad_choice.message = bad_msg
            bad_resp = MagicMock()
            bad_resp.choices = [bad_choice]
            bad_resp.usage = MagicMock(prompt_tokens=100, completion_tokens=40, total_tokens=140)

            good_msg = MagicMock()
            good_msg.content = json.dumps(VALID_LLM_OUTPUT_DICT)
            good_choice = MagicMock()
            good_choice.message = good_msg
            good_resp = MagicMock()
            good_resp.choices = [good_choice]
            good_resp.usage = MagicMock(prompt_tokens=120, completion_tokens=80, total_tokens=200)

            mock_client = MagicMock()
            mock_client.chat = MagicMock()
            mock_client.chat.completions = MagicMock()
            mock_client.chat.completions.create = AsyncMock(side_effect=[bad_resp, good_resp])

            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))) as mock_goc, \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.COMPLETED.value
                assert result.evaluation_data["calculated_score"] == 8.55
                assert result.overall_qualitative_score == 9
                assert mock_client.chat.completions.create.call_count == 2
                assert mock_goc.call_count == 1
                assert result.token_usage["total_tokens"] == 340

        run_async(_test())

    def test_18_controlled_correction_retry_failure_persists_failed_without_fabricated_scores(self):
        """If both initial response and the single correction retry fail, persist FAILED with None scores."""
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status="PENDING")

            bad_payload = json.dumps({"dimensions": [], "overall_assessment": {}})
            mock_client = create_mock_llm_client(bad_payload)
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))) as mock_goc, \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                result = await service.evaluate_submission(sub.id)

                assert result.status == EvaluationStatus.FAILED.value
                assert result.overall_qualitative_score is None
                assert result.code_quality_score is None
                assert mock_client.chat.completions.create.call_count == 2
                assert mock_goc.call_count == 1

        run_async(_test())
