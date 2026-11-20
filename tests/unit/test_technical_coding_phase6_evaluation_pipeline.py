"""
Unit Tests for Phase 6B.4 Sub-Phase 6B.4.4:
Durable Asynchronous Evaluation Dispatch and Pipeline Integration.

Verifies all 12 core requirements:
1. Evaluation dispatch after successful deterministic grading.
2. No dispatch after failed deterministic grading.
3. Submission response does not wait for LLM evaluation.
4. Duplicate submission requests do not create duplicate evaluation records.
5. Duplicate dispatch attempts are safe.
6. Application restart and pending-work recovery.
7. Stale RUNNING evaluation recovery.
8. Multiple workers attempting to claim the same evaluation.
9. Expired worker lease cannot persist a stale result.
10. Provider outage and bounded retry behavior.
11. Scheduling failure does not invalidate a completed submission.
12. Existing submission API response remains backward compatible.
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
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    EvaluationStatus,
    RubricDimension,
    DEFAULT_RUBRIC_WEIGHTS,
    MAX_EVALUATION_RETRIES,
    STALE_EVALUATION_TIMEOUT_SECONDS,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.schemas import (
    CandidateSubmissionResponse,
)
from services.copilot.src.technical_coding.evaluation_service import (
    TechnicalEvaluationService,
    is_transient_failure,
)
from services.copilot.src.technical_coding.submission_service import (
    TechnicalSubmissionService,
)


def run_async(coro):
    """Synchronous runner for async unit test coroutines."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


# =============================================================================
# Mock LLM & Data Factories
# =============================================================================

VALID_LLM_OUTPUT_DICT = {
    "dimensions": {
        "code_quality": {
            "score": 8,
            "explanation": "Clear function breakdown with idiomatic variable names.",
            "evidence": "def two_sum(nums, target):",
            "suggestions": ["Add type hints."],
        },
        "problem_solving": {
            "score": 9,
            "explanation": "Optimal single-pass hash map approach handles duplicates.",
            "evidence": "seen_map[val] = idx",
            "suggestions": [],
        },
        "time_complexity": {
            "score": 9,
            "expected": "O(N)",
            "estimated": "O(N)",
            "explanation": "Single iteration through array with O(1) hash map lookups.",
            "suggestions": [],
        },
        "space_complexity": {
            "score": 8,
            "expected": "O(N)",
            "estimated": "O(N)",
            "explanation": "Auxiliary hash map stores at most N elements.",
            "suggestions": [],
        },
        "best_practices": {
            "score": 8,
            "explanation": "Proper exception handling and early return guards.",
            "evidence": "if not nums: return []",
            "suggestions": [],
        },
    },
    "overall_assessment": {
        "strengths": [
            "Optimal O(N) time complexity approach using hash map.",
            "Clean, readable variable naming and early termination guards.",
        ],
        "weaknesses": [
            "Missing docstrings on private helper routines.",
        ],
        "improvement_areas": [
            "Add PEP 484 type annotations for parameters and return types.",
        ],
        "interviewer_feedback": (
            "Strong candidate performance demonstrating excellent algorithmic problem solving and clean coding conventions."
        ),
    },
}


class MockMessage:
    def __init__(self, content: str):
        self.content = content


class MockChoice:
    def __init__(self, content: str):
        self.message = MockMessage(content)


class MockUsage:
    def __init__(self, prompt_tokens=100, completion_tokens=50, total_tokens=150):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens


class MockChatCompletion:
    def __init__(self, content: str):
        self.choices = [MockChoice(content)]
        self.usage = MockUsage()


def create_mock_llm_client(content: str = "", raise_exc: Optional[Exception] = None):
    mock_client = MagicMock()
    mock_client.chat = MagicMock()
    mock_client.chat.completions = MagicMock()
    if raise_exc:
        mock_client.chat.completions.create = AsyncMock(side_effect=raise_exc)
    else:
        mock_client.chat.completions.create = AsyncMock(return_value=MockChatCompletion(content))
    return mock_client


def make_test_submission(
    sub_id: Optional[uuid.UUID] = None,
    status: str = "GRADED",
    score: int = 100,
) -> TechnicalCodingSubmissionModel:
    sid = sub_id or uuid.uuid4()
    sess_id = uuid.uuid4()
    q_id = uuid.uuid4()
    sub = TechnicalCodingSubmissionModel(
        id=sid,
        technical_session_id=sess_id,
        question_id=q_id,
        submission_number=1,
        programming_language="python",
        candidate_code="def two_sum(nums, target):\n    return []\n",
        execution_contract="function",
        status=status,
        execution_status="SUCCESS" if status == "GRADED" else "ERROR",
        grading_status="PASSED" if status == "GRADED" else "ERROR",
        deterministic_score=score if status == "GRADED" else None,
        tests_passed=10 if status == "GRADED" else 0,
        tests_total=10,
        visible_tests_passed=3,
        visible_tests_total=3,
        hidden_tests_passed=7,
        hidden_tests_total=7,
        candidate_test_results=[
            {"test_number": 1, "is_hidden": False, "passed": True, "status": "PASSED", "executed": True}
        ],
        full_test_results=[
            {"test_number": 1, "is_hidden": False, "passed": True, "status": "PASSED", "executed": True},
            {"test_number": 2, "is_hidden": True, "passed": True, "status": "PASSED", "executed": True},
        ],
        submitted_at=datetime.now(timezone.utc),
        graded_at=datetime.now(timezone.utc),
        question_snapshot={
            "title": "Two Sum",
            "description": "Find two indices that sum to target.",
            "difficulty": "easy",
            "expected_time_complexity": "O(N)",
            "expected_space_complexity": "O(N)",
            "constraints": ["2 <= nums.length <= 10^4"],
        },
    )
    sub.technical_session_id = sess_id
    sub._technical_session_id = sess_id
    sub.question_id = q_id
    sub._question_id = q_id
    return sub


def make_test_evaluation(
    sub_id: uuid.UUID,
    status: str = "PENDING",
    evaluated_at: Optional[datetime] = None,
    evaluation_data: Optional[Dict[str, Any]] = None,
) -> TechnicalCodingEvaluationModel:
    eval_model = TechnicalCodingEvaluationModel(
        id=uuid.uuid4(),
        submission_id=sub_id,
        status=status,
        evaluated_at=evaluated_at,
        evaluation_data=evaluation_data or {"retry_count": 0, "retry_eligible": True},
    )
    eval_model.submission_id = sub_id
    eval_model._submission_id = sub_id
    return eval_model


# =============================================================================
# Test Suite: Sub-Phase 6B.4.4 Pipeline Integration & Durable Dispatch
# =============================================================================

class TestTechnicalEvaluationPipeline:
    """Verifies durable asynchronous dispatch, recovery, and pipeline safety."""

    @pytest.fixture(autouse=True)
    def patch_model_save(self):
        """Globally mock Model.save for unit tests."""
        with patch.object(TechnicalCodingEvaluationModel, "save", AsyncMock()), \
             patch.object(TechnicalCodingSubmissionModel, "save", AsyncMock()):
            yield

    def test_01_evaluation_dispatch_after_successful_deterministic_grading(self):
        """
        Req 1: Verify evaluation is dispatched after successful deterministic grading.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            
            with patch.object(TechnicalSubmissionService, "get_submission_by_id", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalEvaluationService, "dispatch_evaluation", AsyncMock()) as mock_dispatch, \
                 patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", AsyncMock(return_value={"valid": True, "status": "IN_PROGRESS", "technical_session_id": str(sub.technical_session_id), "question": {"id": str(sub.question_id)}})), \
                 patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", AsyncMock(return_value=(None, False))), \
                 patch.object(TechnicalSubmissionService, "create_submission_snapshot", AsyncMock(return_value=(sub, False))), \
                 patch("services.copilot.src.technical_coding.ws_manager.technical_ws_manager.broadcast_event", AsyncMock()):

                mock_grading = MagicMock()
                mock_grading.grade_submission = AsyncMock()

                res = await TechnicalSubmissionService.submit_candidate_code(
                    token="valid-token",
                    language="python",
                    source_code="def two_sum(): pass",
                    question_id=str(sub.question_id),
                    grading_service=mock_grading,
                )

                assert res.status == SubmissionStatus.GRADED.value
                assert mock_dispatch.called
                assert mock_dispatch.call_args[0][0].id == sub.id

        run_async(_test())

    def test_02_no_evaluation_dispatch_after_failed_deterministic_grading(self):
        """
        Req 2: Verify NO evaluation dispatch occurs if deterministic grading fails.
        """
        async def _test():
            sub_failed = make_test_submission(status=SubmissionStatus.ERROR.value)
            
            with patch.object(TechnicalSubmissionService, "get_submission_by_id", AsyncMock(return_value=sub_failed)), \
                 patch.object(TechnicalEvaluationService, "dispatch_evaluation", AsyncMock()) as mock_dispatch, \
                 patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", AsyncMock(return_value={"valid": True, "status": "IN_PROGRESS", "technical_session_id": str(sub_failed.technical_session_id), "question": {"id": str(sub_failed.question_id)}})), \
                 patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", AsyncMock(return_value=(None, False))), \
                 patch.object(TechnicalSubmissionService, "create_submission_snapshot", AsyncMock(return_value=(sub_failed, False))), \
                 patch("services.copilot.src.technical_coding.ws_manager.technical_ws_manager.broadcast_event", AsyncMock()):

                mock_grading = MagicMock()
                mock_grading.grade_submission = AsyncMock()

                res = await TechnicalSubmissionService.submit_candidate_code(
                    token="valid-token",
                    language="python",
                    source_code="def broken_syntax(",
                    question_id=str(sub_failed.question_id),
                    grading_service=mock_grading,
                )

                assert res.status == SubmissionStatus.ERROR.value
                assert not mock_dispatch.called

        run_async(_test())

    def test_03_submission_response_does_not_wait_for_llm_evaluation(self):
        """
        Req 3: Verify candidate submission response returns immediately without waiting for LLM.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            eval_record = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            # dispatch_evaluation creates PENDING DB record and returns immediately
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, True))), \
                 patch.object(TechnicalEvaluationService, "evaluate_submission_async", AsyncMock()) as mock_eval_async:

                dispatched = await TechnicalEvaluationService.dispatch_evaluation(sub)

                assert dispatched is not None
                assert dispatched.status == EvaluationStatus.PENDING.value

        run_async(_test())

    def test_04_duplicate_submission_requests_do_not_create_duplicate_evaluations(self):
        """
        Req 4: Verify duplicate submission replay does not re-dispatch evaluation.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)

            with patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", AsyncMock(return_value=(sub, True))), \
                 patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", AsyncMock(return_value={"valid": True, "status": "IN_PROGRESS", "technical_session_id": str(sub.technical_session_id), "question": {"id": str(sub.question_id)}})), \
                 patch.object(TechnicalEvaluationService, "dispatch_evaluation", AsyncMock()) as mock_dispatch:

                res = await TechnicalSubmissionService.submit_candidate_code(
                    token="valid-token",
                    language="python",
                    source_code="def two_sum(): pass",
                    idempotency_key="unique-key-123",
                    question_id=str(sub.question_id),
                )

                assert res.submission_id == str(sub.id)
                assert not mock_dispatch.called

        run_async(_test())

    def test_05_duplicate_dispatch_attempts_are_safe(self):
        """
        Req 5: Duplicate calls to dispatch_evaluation return existing record without duplicate work.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            eval_completed = make_test_evaluation(sub.id, status=EvaluationStatus.COMPLETED.value)

            with patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_completed, False))):
                res = await TechnicalEvaluationService.dispatch_evaluation(sub)
                assert res.status == EvaluationStatus.COMPLETED.value

            eval_running = make_test_evaluation(sub.id, status=EvaluationStatus.RUNNING.value)
            with patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_running, False))):
                res2 = await TechnicalEvaluationService.dispatch_evaluation(sub)
                assert res2.status == EvaluationStatus.RUNNING.value

        run_async(_test())

    def test_06_application_restart_and_pending_work_recovery(self):
        """
        Req 6: Application restart discovers PENDING evaluations and processes them.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            pending_eval = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(pending_eval, False))), \
                 patch("services.copilot.src.technical_coding.evaluation_service.technical_evaluation_service", service):

                mock_qs_pending = MagicMock()
                mock_qs_pending.limit = AsyncMock(return_value=[pending_eval])
                mock_qs_empty = MagicMock()
                mock_qs_empty.limit = AsyncMock(return_value=[])

                def filter_side_effect(**kwargs):
                    if kwargs.get("status") == EvaluationStatus.PENDING.value:
                        return mock_qs_pending
                    qs = MagicMock()
                    qs.limit = AsyncMock(return_value=[])
                    qs.update = AsyncMock(return_value=1)
                    return qs

                mock_filter.side_effect = filter_side_effect

                recovered = await TechnicalEvaluationService.recover_and_process_evaluations()

                assert len(recovered) == 1
                assert recovered[0] == pending_eval.id
                assert pending_eval.status == EvaluationStatus.COMPLETED.value

        run_async(_test())

    def test_07_stale_running_evaluation_recovery(self):
        """
        Req 7: Discovers stale RUNNING evaluation past timeout and reclaims lease.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            stale_time = datetime.now(timezone.utc) - timedelta(seconds=120)
            stale_eval = make_test_evaluation(sub.id, status=EvaluationStatus.RUNNING.value, evaluated_at=stale_time)

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(stale_eval, False))), \
                 patch("services.copilot.src.technical_coding.evaluation_service.technical_evaluation_service", service):

                mock_qs_stale = MagicMock()
                mock_qs_stale.limit = AsyncMock(return_value=[stale_eval])

                def filter_side_effect(**kwargs):
                    if kwargs.get("status") == EvaluationStatus.RUNNING.value and "evaluated_at__lt" in kwargs:
                        return mock_qs_stale
                    qs = MagicMock()
                    qs.limit = AsyncMock(return_value=[])
                    qs.update = AsyncMock(return_value=1)
                    return qs

                mock_filter.side_effect = filter_side_effect

                recovered = await TechnicalEvaluationService.recover_and_process_evaluations()

                assert len(recovered) == 1
                assert recovered[0] == stale_eval.id
                assert stale_eval.status == EvaluationStatus.COMPLETED.value

        run_async(_test())

    def test_08_multiple_workers_attempting_to_claim_same_evaluation(self):
        """
        Req 8: Under concurrent claims, only one worker wins atomic lease; the other is deflected.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            eval_record = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            # Worker 2 sees claimed_count == 0 (another worker updated it first)
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter, \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_record)):

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=0)  # Contested!
                mock_filter.return_value = mock_qs

                res = await service.evaluate_submission(sub.id)

                assert mock_client.chat.completions.create.call_count == 0
                assert res.id == eval_record.id

        run_async(_test())

    def test_09_expired_worker_lease_cannot_persist_stale_result(self):
        """
        Req 9: A worker with an expired/reclaimed lease has its completion write rejected.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            eval_record = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            mock_client = create_mock_llm_client(json.dumps(VALID_LLM_OUTPUT_DICT))
            service = TechnicalEvaluationService(client=mock_client)

            # When claiming lease: returns 1
            # When writing completed evaluation: returns 0 (lease lost to another worker!)
            call_counts = {"update_count": 0}

            def mock_update(*args, **kwargs):
                call_counts["update_count"] += 1
                if call_counts["update_count"] == 1:
                    return 1  # Claim succeeded
                return 0  # Completion write rejected (fencing token mismatched)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter, \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_record)):

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(side_effect=mock_update)
                mock_filter.return_value = mock_qs

                res = await service.evaluate_submission(sub.id)

                # Update was attempted twice (claim, completion write)
                assert call_counts["update_count"] == 2
                assert res is not None

        run_async(_test())

    def test_10_provider_outage_and_bounded_retry_behavior(self):
        """
        Req 10: Transient failures are retried with bounded retries; permanent failures are not.
        """
        async def _test():
            # 1. Test transient failure classification
            assert is_transient_failure("TimeoutError: Request timed out after 30s") is True
            assert is_transient_failure("RateLimitError: 429 Too Many Requests") is True
            assert is_transient_failure("APIConnectionError: Failed to connect to host") is True
            assert is_transient_failure("503 Service Unavailable") is True

            # 2. Test permanent failure classification
            assert is_transient_failure("ValidationError: 1 validation error for RawAIQualitativeEvaluation") is False
            assert is_transient_failure("JSONDecodeError: Expecting value: line 1 column 1") is False
            assert is_transient_failure("AuthenticationError: Invalid API Key") is False

            # 3. Test bounded retry persistence
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)
            eval_record = make_test_evaluation(
                sub.id,
                status=EvaluationStatus.PENDING.value,
                evaluation_data={"retry_count": 2, "retry_eligible": True},
            )

            mock_client = create_mock_llm_client(raise_exc=asyncio.TimeoutError("Gateway Timeout"))
            service = TechnicalEvaluationService(client=mock_client, max_retries=3)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                res = await service.evaluate_submission(sub.id)

                assert res.status == EvaluationStatus.FAILED.value
                assert res.evaluation_data["retry_count"] == 3
                # Reached max retries (3) -> retry_eligible becomes False
                assert res.evaluation_data["retry_eligible"] is False

        run_async(_test())

    def test_11_scheduling_failure_does_not_invalidate_completed_submission(self):
        """
        Req 11: Exception during dispatch_evaluation does not roll back or fail submission API response.
        """
        async def _test():
            sub = make_test_submission(status=SubmissionStatus.GRADED.value)

            with patch.object(TechnicalSubmissionService, "get_submission_by_id", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalEvaluationService, "dispatch_evaluation", AsyncMock(side_effect=RuntimeError("DB Pool Exhausted"))), \
                 patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", AsyncMock(return_value={"valid": True, "status": "IN_PROGRESS", "technical_session_id": str(sub.technical_session_id), "question": {"id": str(sub.question_id)}})), \
                 patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", AsyncMock(return_value=(None, False))), \
                 patch.object(TechnicalSubmissionService, "create_submission_snapshot", AsyncMock(return_value=(sub, False))), \
                 patch("services.copilot.src.technical_coding.ws_manager.technical_ws_manager.broadcast_event", AsyncMock()):

                mock_grading = MagicMock()
                mock_grading.grade_submission = AsyncMock()

                res = await TechnicalSubmissionService.submit_candidate_code(
                    token="valid-token",
                    language="python",
                    source_code="def two_sum(): pass",
                    question_id=str(sub.question_id),
                    grading_service=mock_grading,
                )

                # Submission still succeeds with full graded response
                assert res.status == SubmissionStatus.GRADED.value
                assert res.submission_id == str(sub.id)
                assert res.deterministic_score == 100

        run_async(_test())

    def test_12_existing_submission_api_response_backward_compatibility(self):
        """
        Req 12: Verify CandidateSubmissionResponse schema backward compatibility.
        """
        sub = make_test_submission(status=SubmissionStatus.GRADED.value)
        response = TechnicalSubmissionService.serialize_candidate_response(sub)

        assert isinstance(response, CandidateSubmissionResponse)
        assert response.submission_id == str(sub.id)
        assert response.submission_number == 1
        assert response.status == "GRADED"
        assert response.execution_status == "SUCCESS"
        assert response.grading_status == "PASSED"
        assert response.deterministic_score == 100
        assert response.tests_total == 10
        assert response.tests_passed == 10
        assert response.visible_tests_passed == 3
        assert response.visible_tests_total == 3
        assert response.hidden_tests_passed == 7
        assert response.hidden_tests_total == 7
        assert len(response.test_results) == 1
        # Hidden tests are never leaked
        assert not response.test_results[0].is_hidden
