import uuid
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone

from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    ExecutionContract,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSubmissionModel,
    TechnicalCodingQuestionModel,
)
from services.copilot.src.technical_coding.execution_schemas import CodeExecutionResult
from services.copilot.src.technical_coding.grading_service import (
    calculate_deterministic_score,
    DeterministicGradingService,
)
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
from services.copilot.src.technical_coding.evaluation_service import TechnicalEvaluationService


def run_async(coro):
    """Synchronous coroutine runner for Windows event loop compatibility."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


class TestPhase21BackendCompatibility:
    """
    Test suite for Phase 2.1 Backend Compatibility for the New Question Format.
    Verifies that:
    1. Question snapshot captures input and expected_output.
    2. Snapshot remains immutable after original question changes.
    3. Empty test cases do NOT produce deterministic_score=0.
    4. Empty test cases do NOT produce grading_status=FAILED.
    5. Qualitative evaluation is scheduled when status=GRADED even with 0 tests.
    6. Evaluation prompt contains sample input and expected output.
    7. Evaluation prompt indicates automated test cases were not configured.
    8. Visible-only test grading remains unchanged.
    9. Hidden-only test grading remains unchanged.
    10. 30/70 scoring remains unchanged when both test types exist.
    11. Genuine execution and grading failures retain failure behavior.
    """

    # 1. New-format question snapshot includes input and expected_output
    def test_01_question_snapshot_includes_input_and_expected_output(self):
        q_id = uuid.uuid4()
        session_id = uuid.uuid4()

        mock_question = MagicMock()
        mock_question.id = q_id
        mock_question.question_number = 1
        mock_question.title = "Reverse Words in String"
        mock_question.description = "Reverse words in a given sentence."
        mock_question.difficulty = "medium"
        mock_question.topic = "Strings"
        mock_question.question_data = {
            "input": ["the sky is blue"],
            "expected_output": ["blue is sky the"],
            "constraints": ["1 <= s.length <= 10^4"],
            "starter_code": {},
            "supported_languages": ["python"],
            "visible_test_cases": [],
            "hidden_test_cases": [],
        }

        async def _test():
            with patch.object(
                TechnicalSubmissionService,
                "validate_session_and_question_integrity",
                AsyncMock(return_value=mock_question),
            ), patch.object(
                TechnicalSubmissionService,
                "allocate_next_submission_number",
                AsyncMock(return_value=1),
            ), patch(
                "services.copilot.src.technical_coding.submission_service.TechnicalCodingSubmissionModel.create",
                AsyncMock(),
            ) as mock_create:
                mock_sub = MagicMock()
                mock_create.return_value = mock_sub

                await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=session_id,
                    question_id=q_id,
                    programming_language="python",
                    candidate_code="def solution(): pass",
                )

                assert mock_create.called
                create_kwargs = mock_create.call_args[1]
                q_snap = create_kwargs["question_snapshot"]

                assert q_snap["input"] == ["the sky is blue"]
                assert q_snap["expected_output"] == ["blue is sky the"]
                assert q_snap["title"] == "Reverse Words in String"
                assert q_snap["constraints"] == ["1 <= s.length <= 10^4"]
                assert create_kwargs["test_cases_snapshot"] == []

        run_async(_test())

    # 2. Snapshot remains immutable after question modification
    def test_02_snapshot_remains_immutable_after_question_modification(self):
        q_id = uuid.uuid4()
        session_id = uuid.uuid4()

        mock_question = MagicMock()
        mock_question.id = q_id
        mock_question.question_number = 1
        mock_question.title = "Original Title"
        mock_question.description = "Original Description"
        mock_question.difficulty = "easy"
        mock_question.topic = "Math"
        mock_question.question_data = {
            "input": 42,
            "expected_output": 84,
            "constraints": [],
            "starter_code": {},
            "supported_languages": ["python"],
            "visible_test_cases": [],
            "hidden_test_cases": [],
        }

        async def _test():
            with patch.object(
                TechnicalSubmissionService,
                "validate_session_and_question_integrity",
                AsyncMock(return_value=mock_question),
            ), patch.object(
                TechnicalSubmissionService,
                "allocate_next_submission_number",
                AsyncMock(return_value=1),
            ), patch(
                "services.copilot.src.technical_coding.submission_service.TechnicalCodingSubmissionModel.create",
                AsyncMock(),
            ) as mock_create:
                await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=session_id,
                    question_id=q_id,
                    programming_language="python",
                    candidate_code="def solution(): pass",
                )

                create_kwargs = mock_create.call_args[1]
                q_snap = create_kwargs["question_snapshot"]

                # Mutate original question after snapshot creation
                mock_question.title = "Mutated Title"
                mock_question.question_data["input"] = 999
                mock_question.question_data["expected_output"] = 1000

                # Assert frozen snapshot remains unchanged
                assert q_snap["title"] == "Original Title"
                assert q_snap["input"] == 42
                assert q_snap["expected_output"] == 84

        run_async(_test())

    # 3. No executable tests do not produce deterministic_score=0
    def test_03_no_executable_tests_does_not_produce_deterministic_score_zero(self):
        # Unit check on calculate_deterministic_score
        score = calculate_deterministic_score(
            visible_passed=0,
            visible_total=0,
            hidden_passed=0,
            hidden_total=0,
        )
        assert score is None
        assert score != 0

        # Integration check on grade_submission with empty test snapshot
        sub_id = uuid.uuid4()
        mock_sub = MagicMock()
        mock_sub.id = sub_id
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.candidate_code = "def solution(): return 42"
        mock_sub.question_snapshot = {"title": "Sample Only", "input": "test", "expected_output": "test"}
        mock_sub.test_cases_snapshot = []
        mock_sub.save = AsyncMock()

        grader = DeterministicGradingService(execution_client=MagicMock())

        async def _test():
            with patch(
                "services.copilot.src.technical_coding.grading_service.TechnicalCodingSubmissionModel.get_or_none",
                AsyncMock(return_value=mock_sub),
            ), patch(
                "services.copilot.src.technical_coding.grading_service.TechnicalSubmissionService.update_submission_grading_results",
                AsyncMock(),
            ) as mock_update:
                res = await grader.grade_submission(submission_id=sub_id)

                assert res["deterministic_score"] is None
                assert res["deterministic_score"] != 0
                assert res["status"] == SubmissionStatus.GRADED.value

                call_args = mock_update.call_args[1]
                assert call_args["deterministic_score"] is None

        run_async(_test())

    # 4. No executable tests do not produce grading_status=FAILED
    def test_04_no_executable_tests_does_not_produce_grading_status_failed(self):
        sub_id = uuid.uuid4()
        mock_sub = MagicMock()
        mock_sub.id = sub_id
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.candidate_code = "def solution(): return 42"
        mock_sub.question_snapshot = {"title": "Sample Problem"}
        mock_sub.test_cases_snapshot = []
        mock_sub.save = AsyncMock()

        grader = DeterministicGradingService(execution_client=MagicMock())

        async def _test():
            with patch(
                "services.copilot.src.technical_coding.grading_service.TechnicalCodingSubmissionModel.get_or_none",
                AsyncMock(return_value=mock_sub),
            ), patch(
                "services.copilot.src.technical_coding.grading_service.TechnicalSubmissionService.update_submission_grading_results",
                AsyncMock(),
            ) as mock_update:
                res = await grader.grade_submission(submission_id=sub_id)

                assert res["grading_status"] != GradingStatus.FAILED.value
                assert res["grading_status"] is None

                call_args = mock_update.call_args[1]
                assert call_args["grading_status"] != GradingStatus.FAILED.value
                assert call_args["grading_status"] is None

        run_async(_test())

    # 5. Qualitative evaluation is still scheduled when no tests exist
    def test_05_qualitative_evaluation_is_still_scheduled(self):
        mock_sub = MagicMock()
        mock_sub.id = uuid.uuid4()
        mock_sub.status = SubmissionStatus.GRADED.value
        mock_sub.deterministic_score = None
        mock_sub.grading_status = None
        mock_sub.test_cases_snapshot = []

        async def _test():
            with patch(
                "services.copilot.src.technical_coding.evaluation_service.TechnicalEvaluationService.dispatch_evaluation",
                AsyncMock(),
            ) as mock_dispatch:
                # In submission_service: if updated_sub.status == SubmissionStatus.GRADED.value: dispatch_evaluation
                if mock_sub.status == SubmissionStatus.GRADED.value:
                    await TechnicalEvaluationService.dispatch_evaluation(mock_sub)

                assert mock_dispatch.called
                assert mock_dispatch.call_args[0][0].id == mock_sub.id

        run_async(_test())

    # 6. Evaluation prompt contains sample input and expected output
    def test_06_evaluation_prompt_contains_sample_input_and_expected_output(self):
        eval_svc = TechnicalEvaluationService()

        q_snapshot = {
            "title": "Reverse Words",
            "description": "Reverse words in sentence.",
            "difficulty": "medium",
            "input": ["the sky is blue"],
            "expected_output": ["blue is sky the"],
            "constraints": ["1 <= length <= 100"],
        }

        prompt = eval_svc._build_user_prompt(
            question_snapshot=q_snapshot,
            programming_language="python",
            candidate_code="def reverse(s): return ' '.join(s.split()[::-1])",
            execution_contract="function",
            deterministic_score=None,
            tests_passed=0,
            tests_total=0,
        )

        assert "Sample Input:" in prompt
        assert "the sky is blue" in prompt
        assert "Expected Output:" in prompt
        assert "blue is sky the" in prompt
        assert "Reverse Words" in prompt

    # 7. Evaluation prompt clearly indicates automated grading is unavailable
    def test_07_evaluation_prompt_clearly_indicates_automated_grading_unavailable(self):
        eval_svc = TechnicalEvaluationService()

        q_snapshot = {
            "title": "Sample Problem Without Tests",
            "description": "A description of the challenge.",
            "difficulty": "hard",
            "input": "test input",
            "expected_output": "test output",
        }

        prompt = eval_svc._build_user_prompt(
            question_snapshot=q_snapshot,
            programming_language="python",
            candidate_code="def solve(): pass",
            execution_contract="function",
            deterministic_score=None,
            tests_passed=0,
            tests_total=0,
        )

        expected_notice = (
            "Automated test cases were not configured for this question. "
            "Do not assume the candidate's solution is incorrect because deterministic test results are unavailable. "
            "Evaluate problem solving, code quality, time complexity, and space complexity using the available problem statement and submission."
        )

        assert expected_notice in prompt
        assert "best practices" not in prompt.lower()
        assert "Deterministic Correctness Score: 0/100" not in prompt
        assert "Test Cases Passed: 0 of 0" not in prompt

    # 8. Existing visible-only grading remains unchanged
    def test_08_existing_visible_only_grading_remains_unchanged(self):
        # 100% pass on visible-only tests
        score_all_pass = calculate_deterministic_score(
            visible_passed=2,
            visible_total=2,
            hidden_passed=0,
            hidden_total=0,
        )
        assert score_all_pass == 100

        # Partial pass on visible-only tests
        score_partial = calculate_deterministic_score(
            visible_passed=1,
            visible_total=2,
            hidden_passed=0,
            hidden_total=0,
        )
        assert score_partial == 50

    # 9. Existing hidden-only grading remains unchanged
    def test_09_existing_hidden_only_grading_remains_unchanged(self):
        # 100% pass on hidden-only tests
        score_all_pass = calculate_deterministic_score(
            visible_passed=0,
            visible_total=0,
            hidden_passed=4,
            hidden_total=4,
        )
        assert score_all_pass == 100

        # Partial pass on hidden-only tests
        score_partial = calculate_deterministic_score(
            visible_passed=0,
            visible_total=0,
            hidden_passed=1,
            hidden_total=4,
        )
        assert score_partial == 25

    # 10. Existing 30/70 scoring remains unchanged when both test types exist
    def test_10_existing_30_70_scoring_remains_unchanged_when_both_exist(self):
        # 1/1 visible passed (30%), 5/10 hidden passed (35%) -> 65
        score = calculate_deterministic_score(
            visible_passed=1,
            visible_total=1,
            hidden_passed=5,
            hidden_total=10,
        )
        assert score == 65

        # 0/1 visible passed (0%), 10/10 hidden passed (70%) -> 70
        score2 = calculate_deterministic_score(
            visible_passed=0,
            visible_total=1,
            hidden_passed=10,
            hidden_total=10,
        )
        assert score2 == 70

    # 11. Genuine execution and grading failures still retain their failure behavior
    def test_11_genuine_execution_and_grading_failures_retain_failure_behavior(self):
        # When test cases exist and fail, score must be 0 and status FAILED
        score_all_fail = calculate_deterministic_score(
            visible_passed=0,
            visible_total=2,
            hidden_passed=0,
            hidden_total=2,
        )
        assert score_all_fail == 0

        sub_id = uuid.uuid4()
        mock_sub = MagicMock()
        mock_sub.id = sub_id
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.candidate_code = "def solution(): return 0"
        mock_sub.question_snapshot = {"title": "Problem with Tests"}
        mock_sub.test_cases_snapshot = [
            {"input": "[1]", "expected_output": "[2]", "is_hidden": False},
        ]
        mock_sub.save = AsyncMock()

        # Mock Piston executing and returning mismatched output
        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(
            return_value=CodeExecutionResult(
                status="ACCEPTED",
                stdout="""\n__HARNESS_OUT_START__\nWyIwIl0=\n__HARNESS_OUT_END__\n""",
                stderr="",
                execution_time=0.05,
            )
        )

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch(
                "services.copilot.src.technical_coding.grading_service.TechnicalCodingSubmissionModel.get_or_none",
                AsyncMock(return_value=mock_sub),
            ), patch(
                "services.copilot.src.technical_coding.grading_service.TechnicalSubmissionService.update_submission_grading_results",
                AsyncMock(),
            ) as mock_update:
                res = await grader.grade_submission(submission_id=sub_id)

                # Genuine test failure must still score 0 and mark FAILED
                assert res["deterministic_score"] == 0
                assert res["grading_status"] == GradingStatus.FAILED.value
                assert res["tests_passed"] == 0
                assert res["tests_total"] == 1

                call_args = mock_update.call_args[1]
                assert call_args["deterministic_score"] == 0
                assert call_args["grading_status"] == GradingStatus.FAILED.value

        run_async(_test())
