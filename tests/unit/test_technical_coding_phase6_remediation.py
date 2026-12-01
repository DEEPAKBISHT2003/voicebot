import uuid
import hashlib
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    EvaluationStatus,
    QuestionStatus,
    ExecutionContract,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService


def run_async(coro):
    """Synchronous coroutine runner for unit tests with async mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


class TestPhase6B1Remediation:
    """
    Phase 6B.1.1 Verification Suite:
    1. Idempotency Scope & Replay Integrity
    2. Submission Immutability Enforcement & Service Boundaries
    3. Transactional Sequence Number Allocation
    4. Session and Question Ownership & Lifecycle Integrity
    5. Deterministic vs Qualitative Score Separation
    6. Migration Script Consistency
    """

    # =========================================================================
    # 1. Idempotency Scope & Replay Integrity
    # =========================================================================

    def test_idempotency_same_session_same_payload_returns_existing(self):
        """Idempotent replay: Re-sending with the same key and same code returns the existing submission."""
        sess_id = uuid.uuid4()
        q_id = uuid.uuid4()
        key = "idemp-key-001"
        code = "def solution(): return 1"
        lang = "python"
        payload_hash = TechnicalSubmissionService.compute_payload_hash(q_id, lang, code)

        existing_sub = TechnicalCodingSubmissionModel(
            id=uuid.uuid4(),
            technical_session_id=sess_id,
            question_id=q_id,
            submission_number=1,
            idempotency_key=key,
            payload_hash=payload_hash,
            candidate_code=code,
            programming_language=lang,
            status=SubmissionStatus.GRADED.value,
        )

        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=existing_sub)):
            sub, is_replay = run_async(
                TechnicalSubmissionService.check_idempotency_and_replay(
                    technical_session_id=sess_id,
                    idempotency_key=key,
                    payload_hash=payload_hash,
                )
            )
            assert is_replay is True
            assert sub.id == existing_sub.id

    def test_idempotency_same_session_different_payload_rejected_with_conflict(self):
        """Idempotency conflict: Re-using the same key with different source code is rejected."""
        sess_id = uuid.uuid4()
        q_id = uuid.uuid4()
        key = "idemp-key-001"
        original_hash = TechnicalSubmissionService.compute_payload_hash(q_id, "python", "code A")
        tampered_hash = TechnicalSubmissionService.compute_payload_hash(q_id, "python", "code B (tampered)")

        existing_sub = TechnicalCodingSubmissionModel(
            id=uuid.uuid4(),
            technical_session_id=sess_id,
            question_id=q_id,
            submission_number=1,
            idempotency_key=key,
            payload_hash=original_hash,
            candidate_code="code A",
            programming_language="python",
        )

        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=existing_sub)):
            with pytest.raises(ValueError, match="Idempotency conflict"):
                run_async(
                    TechnicalSubmissionService.check_idempotency_and_replay(
                        technical_session_id=sess_id,
                        idempotency_key=key,
                        payload_hash=tampered_hash,
                    )
                )

    def test_idempotency_different_sessions_same_key_no_collision(self):
        """Cross-session idempotency: Same key used in a different session does not collide."""
        sess_a = uuid.uuid4()
        sess_b = uuid.uuid4()
        q_id = uuid.uuid4()
        key = "client-retry-key-1"
        payload_hash = TechnicalSubmissionService.compute_payload_hash(q_id, "python", "code")

        # Session B queries DB for its own session_id -> returns None (no collision with session A)
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=None)):
            sub, is_replay = run_async(
                TechnicalSubmissionService.check_idempotency_and_replay(
                    technical_session_id=sess_b,
                    idempotency_key=key,
                    payload_hash=payload_hash,
                )
            )
            assert is_replay is False
            assert sub is None

    # =========================================================================
    # 2. Submission Immutability Enforcement & Service Boundaries
    # =========================================================================

    def test_submission_immutability_all_fields_rejected(self):
        """Verify that every protected field raises ValueError if mutated after DB persistence."""
        sub_id = uuid.uuid4()
        sess_id = uuid.uuid4()
        q_id = uuid.uuid4()

        def make_persisted_sub():
            s = TechnicalCodingSubmissionModel(
                id=sub_id,
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key="key",
                payload_hash="hash1",
                candidate_code="code1",
                programming_language="python",
                execution_contract="function",
                question_snapshot={"title": "Q1"},
                test_cases_snapshot=[{"input": "1"}],
            )
            s._saved_in_db = True
            return s

        # 1. candidate_code
        s1 = make_persisted_sub()
        s1_orig = make_persisted_sub()
        s1.candidate_code = "tampered"
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s1_orig)):
            with pytest.raises(ValueError, match="candidate_code cannot be modified"):
                run_async(s1.save())

        # 2. question_snapshot
        s2 = make_persisted_sub()
        s2_orig = make_persisted_sub()
        s2.question_snapshot = {"title": "tampered"}
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s2_orig)):
            with pytest.raises(ValueError, match="question_snapshot cannot be modified"):
                run_async(s2.save())

        # 3. test_cases_snapshot
        s3 = make_persisted_sub()
        s3_orig = make_persisted_sub()
        s3.test_cases_snapshot = [{"input": "999"}]
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s3_orig)):
            with pytest.raises(ValueError, match="test_cases_snapshot cannot be modified"):
                run_async(s3.save())

        # 4. programming_language
        s4 = make_persisted_sub()
        s4_orig = make_persisted_sub()
        s4.programming_language = "javascript"
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s4_orig)):
            with pytest.raises(ValueError, match="programming_language cannot be modified"):
                run_async(s4.save())

        # 5. execution_contract
        s5 = make_persisted_sub()
        s5_orig = make_persisted_sub()
        s5.execution_contract = "stdio"
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s5_orig)):
            with pytest.raises(ValueError, match="execution_contract cannot be modified"):
                run_async(s5.save())

        # 6. payload_hash
        s6 = make_persisted_sub()
        s6_orig = make_persisted_sub()
        s6.payload_hash = "different_hash"
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s6_orig)):
            with pytest.raises(ValueError, match="payload_hash cannot be modified"):
                run_async(s6.save())

        # 7. question_id
        s7 = make_persisted_sub()
        s7_orig = make_persisted_sub()
        s7.question_id = uuid.uuid4()
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s7_orig)):
            with pytest.raises(ValueError, match="question_id cannot be modified"):
                run_async(s7.save())

        # 8. technical_session_id
        s8 = make_persisted_sub()
        s8_orig = make_persisted_sub()
        s8.technical_session_id = uuid.uuid4()
        with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=s8_orig)):
            with pytest.raises(ValueError, match="technical_session_id cannot be modified"):
                run_async(s8.save())

    def test_submission_service_controlled_grading_mutation(self):
        """TechnicalSubmissionService safely updates mutable execution metadata."""
        sub_id = uuid.uuid4()
        sub = TechnicalCodingSubmissionModel(
            id=sub_id,
            submission_number=1,
            candidate_code="def solution(): pass",
            programming_language="python",
            status=SubmissionStatus.SUBMITTED.value,
        )

        with patch.object(TechnicalSubmissionService, "get_submission_by_id", AsyncMock(return_value=sub)):
            with patch.object(sub, "save", AsyncMock()):
                updated = run_async(
                    TechnicalSubmissionService.update_submission_grading_results(
                        submission_id=sub_id,
                        status=SubmissionStatus.GRADED.value,
                        execution_status=ExecutionStatus.SUCCESS.value,
                        grading_status=GradingStatus.PASSED.value,
                        deterministic_score=100,
                        tests_total=5,
                        tests_passed=5,
                        visible_tests_passed=2,
                        visible_tests_total=2,
                        hidden_tests_passed=3,
                        hidden_tests_total=3,
                        candidate_test_results=[{"id": 1, "passed": True}],
                        full_test_results=[{"id": 1, "passed": True}, {"id": 2, "passed": True}],
                        total_execution_time_ms=45,
                        peak_memory_used_kb=1024,
                    )
                )
                assert updated.status == SubmissionStatus.GRADED.value
                assert updated.deterministic_score == 100
                assert updated.tests_passed == 5
                assert updated.candidate_code == "def solution(): pass"  # Immutable code preserved

    # =========================================================================
    # 3. Transactional Sequence Number Allocation
    # =========================================================================

    def test_transactional_sequence_allocation(self):
        """Sequence numbers allocate monotonically: 1 for first submission, N+1 thereafter."""
        q_id = uuid.uuid4()

        # Case A: First submission for question -> sequence 1
        mock_question = TechnicalCodingQuestionModel(id=q_id, question_number=1)
        mock_query_q = MagicMock()
        mock_query_q.select_for_update.return_value.using_db.return_value.first = AsyncMock(return_value=mock_question)

        mock_query_s = MagicMock()
        mock_query_s.order_by.return_value.using_db.return_value.first = AsyncMock(return_value=None)

        with patch("services.copilot.src.technical_coding.submission_service.in_transaction"):
            with patch.object(TechnicalCodingQuestionModel, "filter", return_value=mock_query_q):
                with patch.object(TechnicalCodingSubmissionModel, "filter", return_value=mock_query_s):
                    seq1 = run_async(TechnicalSubmissionService.allocate_next_submission_number(q_id))
                    assert seq1 == 1

        # Case B: Existing submission #3 -> sequence 4
        existing_latest = TechnicalCodingSubmissionModel(submission_number=3)
        mock_query_s.order_by.return_value.using_db.return_value.first = AsyncMock(return_value=existing_latest)

        with patch("services.copilot.src.technical_coding.submission_service.in_transaction"):
            with patch.object(TechnicalCodingQuestionModel, "filter", return_value=mock_query_q):
                with patch.object(TechnicalCodingSubmissionModel, "filter", return_value=mock_query_s):
                    seq2 = run_async(TechnicalSubmissionService.allocate_next_submission_number(q_id))
                    assert seq2 == 4

    # =========================================================================
    # 4. Session and Question Ownership & Lifecycle Integrity
    # =========================================================================

    def test_cross_session_question_association_rejected(self):
        """Cross-session integrity: Attempting to submit against a question from another session raises ValueError."""
        sess_legit = uuid.uuid4()
        sess_attacker = uuid.uuid4()
        q_id = uuid.uuid4()

        question = TechnicalCodingQuestionModel(
            id=q_id,
            status=QuestionStatus.PUBLISHED.value,
        )
        question.technical_session_id = sess_legit

        with patch.object(TechnicalCodingQuestionModel, "get_or_none", AsyncMock(return_value=question)):
            with pytest.raises(ValueError, match="Cross-session integrity violation"):
                run_async(
                    TechnicalSubmissionService.validate_session_and_question_integrity(
                        technical_session_id=sess_attacker,
                        question_id=q_id,
                    )
                )

    def test_question_lifecycle_only_published_accepts_submissions(self):
        """Lifecycle integrity: Only PUBLISHED questions accept submissions; DRAFT, SUPERSEDED, COMPLETED, ARCHIVED rejected."""
        sess_id = uuid.uuid4()
        q_id = uuid.uuid4()

        for invalid_status in [
            QuestionStatus.DRAFT.value,
            QuestionStatus.GENERATED.value,
            QuestionStatus.APPROVED.value,
            QuestionStatus.SUPERSEDED.value,
            QuestionStatus.COMPLETED.value,
            QuestionStatus.ARCHIVED.value,
        ]:
            q = TechnicalCodingQuestionModel(
                id=q_id,
                status=invalid_status,
            )
            q.technical_session_id = sess_id
            with patch.object(TechnicalCodingQuestionModel, "get_or_none", AsyncMock(return_value=q)):
                with pytest.raises(ValueError, match="only PUBLISHED questions can receive submissions"):
                    run_async(
                        TechnicalSubmissionService.validate_session_and_question_integrity(
                            technical_session_id=sess_id,
                            question_id=q_id,
                        )
                    )

        # PUBLISHED status must succeed
        valid_q = TechnicalCodingQuestionModel(
            id=q_id,
            status=QuestionStatus.PUBLISHED.value,
        )
        valid_q.technical_session_id = sess_id
        with patch.object(TechnicalCodingQuestionModel, "get_or_none", AsyncMock(return_value=valid_q)):
            validated = run_async(
                TechnicalSubmissionService.validate_session_and_question_integrity(
                    technical_session_id=sess_id,
                    question_id=q_id,
                )
            )
            assert validated.id == q_id

    # =========================================================================
    # 5. Score Separation: Deterministic (0-100) vs Qualitative Rubric (0-10)
    # =========================================================================

    def test_score_separation_authoritative_source_of_truth(self):
        """
        Verify strict score separation:
        - Deterministic correctness (0-100) is stored ONLY on TechnicalCodingSubmissionModel.deterministic_score.
        - Qualitative AI evaluation dimensions are strictly 0-10 integers in TechnicalCodingEvaluationModel.
        """
        sub_fields = TechnicalCodingSubmissionModel._meta.fields_map
        eval_fields = TechnicalCodingEvaluationModel._meta.fields_map

        # Submission model houses deterministic correctness
        assert "deterministic_score" in sub_fields

        # Evaluation model houses qualitative rubric dimensions only (0 to 10 scale)
        assert "code_quality_score" in eval_fields
        assert "algorithmic_efficiency_score" in eval_fields
        assert "edge_case_awareness_score" in eval_fields
        assert "problem_solving_score" in eval_fields
        assert "overall_qualitative_score" in eval_fields

        # Evaluation model does NOT store or duplicate correctness_score
        assert "correctness_score" not in eval_fields

    # =========================================================================
    # 6. Standalone Migration Script Consistency
    # =========================================================================

    def test_migration_sql_script_consistency(self):
        """Verify scripts/migrate_phase6_submissions.sql contains all expected columns and indexes."""
        with open("scripts/migrate_phase6_submissions.sql", "r", encoding="utf-8") as f:
            sql_content = f.read()

        # Submission table columns
        assert "idempotency_key" in sql_content
        assert "payload_hash" in sql_content
        assert "question_snapshot" in sql_content
        assert "execution_contract" in sql_content
        assert "test_cases_snapshot" in sql_content
        assert "deterministic_score" in sql_content
        assert "candidate_test_results" in sql_content
        assert "full_test_results" in sql_content

        # Evaluation table columns (0-10 rubric)
        assert "code_quality_score" in sql_content
        assert "algorithmic_efficiency_score" in sql_content
        assert "edge_case_awareness_score" in sql_content
        assert "problem_solving_score" in sql_content
        assert "overall_qualitative_score" in sql_content

        # Session-scoped idempotency index
        assert "idx_tech_subs_session_idempotency" in sql_content
        assert "idx_tech_subs_payload_hash" in sql_content
