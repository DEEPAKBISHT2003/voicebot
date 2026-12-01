import uuid
import pytest
from unittest.mock import AsyncMock, patch

from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    EvaluationStatus,
    ExecutionContract,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)


def run_async(coro):
    """Synchronous coroutine runner for unit tests with async mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


class TestPhase6B1ModelsAndMigration:
    """
    Phase 6B.1 Verification Suite:
    - Verifies TechnicalCodingSubmissionModel fields, constraints, and immutability.
    - Verifies TechnicalCodingEvaluationModel rubric dimensions, telemetry, and error handling.
    - Verifies migration compatibility logic.
    """

    def test_submission_model_field_definitions(self):
        """Confirm all Phase 6B submission fields and defaults are properly declared."""
        fields_map = TechnicalCodingSubmissionModel._meta.fields_map

        # Primary and foreign keys
        assert "id" in fields_map
        assert "technical_session" in fields_map
        assert "question" in fields_map

        # Sequence and session-scoped idempotency
        assert "submission_number" in fields_map
        assert "idempotency_key" in fields_map
        assert "payload_hash" in fields_map
        assert fields_map["idempotency_key"].index is True
        assert fields_map["payload_hash"].index is True

        # Immutability snapshots and contracts
        assert "candidate_code" in fields_map
        assert "programming_language" in fields_map
        assert "question_snapshot" in fields_map
        assert "execution_contract" in fields_map
        assert "test_cases_snapshot" in fields_map

        # Status and scoring
        assert "status" in fields_map
        assert fields_map["status"].default == SubmissionStatus.SUBMITTED.value
        assert "execution_status" in fields_map
        assert "grading_status" in fields_map
        assert "deterministic_score" in fields_map

        # Test counts and partitioned results
        assert "tests_total" in fields_map
        assert "tests_passed" in fields_map
        assert "visible_tests_passed" in fields_map
        assert "visible_tests_total" in fields_map
        assert "hidden_tests_passed" in fields_map
        assert "hidden_tests_total" in fields_map
        assert "candidate_test_results" in fields_map
        assert "full_test_results" in fields_map

        # Performance and errors
        assert "total_execution_time_ms" in fields_map
        assert "peak_memory_used_kb" in fields_map
        assert "error_details" in fields_map
        assert "submitted_at" in fields_map
        assert "graded_at" in fields_map
        assert "created_at" in fields_map

        # Unique together constraints: (question, sequence) and session-scoped idempotency
        expected_unique = (
            ("question", "submission_number"),
            ("technical_session", "idempotency_key"),
        )
        assert TechnicalCodingSubmissionModel._meta.unique_together == expected_unique

    def test_evaluation_model_field_definitions(self):
        """Confirm all Phase 6B evaluation rubric and feedback fields are properly declared."""
        fields_map = TechnicalCodingEvaluationModel._meta.fields_map

        # Primary and submission foreign key
        assert "id" in fields_map
        assert "submission" in fields_map
        assert "status" in fields_map
        assert fields_map["status"].default == EvaluationStatus.PENDING.value

        # Dimension scores (0 to 10 scale)
        assert "code_quality_score" in fields_map
        assert "algorithmic_efficiency_score" in fields_map
        assert "edge_case_awareness_score" in fields_map
        assert "problem_solving_score" in fields_map
        assert "overall_qualitative_score" in fields_map

        # Qualitative analysis and feedback
        assert "feedback" in fields_map
        assert "strengths" in fields_map
        assert "improvement_areas" in fields_map
        assert "complexity_analysis" in fields_map

        # Structured data, telemetry, and error handling
        assert "evaluation_data" in fields_map
        assert "token_usage" in fields_map
        assert "duration_ms" in fields_map
        assert "error_message" in fields_map
        assert "evaluated_at" in fields_map
        assert "created_at" in fields_map

    def test_submission_immutability_enforcement_on_candidate_code(self):
        """Verify that attempting to modify candidate_code on an existing persisted submission raises ValueError."""
        sub = TechnicalCodingSubmissionModel(
            id=uuid.uuid4(),
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Test Question"},
            execution_contract=ExecutionContract.FUNCTION.value,
        )
        sub._saved_in_db = True

        original_record = TechnicalCodingSubmissionModel(
            id=sub.id,
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Test Question"},
            execution_contract=ExecutionContract.FUNCTION.value,
        )

        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=original_record)):
            sub.candidate_code = "def solution():\n    return 999  # Tampered"
            with pytest.raises(ValueError, match="Immutable field violation: candidate_code cannot be modified"):
                run_async(sub.save())

    def test_submission_immutability_enforcement_on_question_snapshot(self):
        """Verify that attempting to modify question_snapshot raises ValueError."""
        sub = TechnicalCodingSubmissionModel(
            id=uuid.uuid4(),
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Original Problem"},
            execution_contract=ExecutionContract.FUNCTION.value,
        )
        sub._saved_in_db = True

        original_record = TechnicalCodingSubmissionModel(
            id=sub.id,
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Original Problem"},
            execution_contract=ExecutionContract.FUNCTION.value,
        )

        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=original_record)):
            sub.question_snapshot = {"title": "Altered Problem"}
            with pytest.raises(ValueError, match="Immutable field violation: question_snapshot cannot be modified"):
                run_async(sub.save())

    def test_submission_immutability_enforcement_on_submission_number(self):
        """Verify that attempting to modify submission_number raises ValueError."""
        sub = TechnicalCodingSubmissionModel(
            id=uuid.uuid4(),
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Original Problem"},
            execution_contract=ExecutionContract.FUNCTION.value,
        )
        sub._saved_in_db = True

        original_record = TechnicalCodingSubmissionModel(
            id=sub.id,
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Original Problem"},
            execution_contract=ExecutionContract.FUNCTION.value,
        )

        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=original_record)):
            sub.submission_number = 2
            with pytest.raises(ValueError, match="Immutable field violation: submission_number cannot be modified"):
                run_async(sub.save())

    def test_submission_mutable_fields_allowed_during_grading(self):
        """Verify that status, score, test results, and error details can be updated upon grading."""
        sub = TechnicalCodingSubmissionModel(
            id=uuid.uuid4(),
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Test Question"},
            execution_contract=ExecutionContract.FUNCTION.value,
            status=SubmissionStatus.SUBMITTED.value,
        )
        sub._saved_in_db = True

        original_record = TechnicalCodingSubmissionModel(
            id=sub.id,
            submission_number=1,
            candidate_code="def solution():\n    return 42",
            programming_language="python",
            question_snapshot={"title": "Test Question"},
            execution_contract=ExecutionContract.FUNCTION.value,
            status=SubmissionStatus.SUBMITTED.value,
        )

        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=original_record)):
            with patch("tortoise.models.Model.save", AsyncMock()):
                sub.status = SubmissionStatus.GRADED.value
                sub.deterministic_score = 100
                sub.tests_passed = 5
                sub.tests_total = 5
                sub.execution_status = ExecutionStatus.SUCCESS.value
                sub.grading_status = GradingStatus.PASSED.value
                sub.candidate_test_results = [{"test": 1, "passed": True}]
                run_async(sub.save())

                assert sub.status == SubmissionStatus.GRADED.value
                assert sub.deterministic_score == 100

    def test_submission_meta_ordering_uses_scalar_question_id_and_resolves_cleanly(self):
        """Regression test: Meta.ordering must use scalar fields (not FK relation 'question') so Tortoise resolves queries cleanly."""
        from tortoise.fields.relational import RelationalField

        ordering = TechnicalCodingSubmissionModel._meta.ordering
        assert len(ordering) >= 1
        for field_name, _ in ordering:
            field_obj = TechnicalCodingSubmissionModel._meta.fields_map[field_name]
            assert not isinstance(field_obj, RelationalField), (
                f"Meta.ordering field '{field_name}' must not be a RelationalField"
            )
