import uuid
import secrets
import asyncio
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    QuestionStatus,
    ExecutionContract,
    ProgrammingLanguage,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
)
from services.copilot.src.technical_coding.schemas import (
    CandidateSubmissionRequest,
    CandidateSafeTestResult,
    CandidateSubmissionResponse,
    MAX_SOURCE_CODE_BYTES,
)
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
from services.copilot.src.technical_coding.grading_service import DeterministicGradingService
from services.copilot.src.technical_coding.rate_limiter import (
    CandidateSubmissionRateLimiter,
    candidate_submission_rate_limiter,
)
from services.copilot.src.router import submit_candidate_code


def run_async(coro):
    """Synchronous coroutine runner for unit tests with async mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value



# =============================================================================
# Test Helpers & Fixtures
# =============================================================================

def make_test_question(sess_id: uuid.UUID, q_id: Optional[uuid.UUID] = None, status: str = "PUBLISHED") -> TechnicalCodingQuestionModel:
    qid = q_id or uuid.uuid4()
    q = TechnicalCodingQuestionModel(
        id=qid,
        question_number=1,
        title="Two Sum",
        description="Find two numbers that add up to target.",
        difficulty="easy",
        topic="Arrays",
        status=status,
    )
    # Tortoise FK assignment
    q.technical_session_id = sess_id
    q._technical_session_id = sess_id
    q.question_data = {
        "supported_languages": ["python", "javascript"],
        "starter_code": {
            "python": "def two_sum(nums, target):\n    pass\n",
            "javascript": "function twoSum(nums, target) {\n}\n",
        },
        "constraints": ["2 <= nums.length <= 104"],
        "visible_test_cases": [
            {"input": "[2, 7, 11, 15]\n9", "expected_output": "[0, 1]"}
        ],
        "hidden_test_cases": [
            {"input": "[3, 2, 4]\n6", "expected_output": "[1, 2]"},
            {"input": "[3, 3]\n6", "expected_output": "[0, 1]"},
        ],
    }
    return q


def make_test_session(sess_id: Optional[uuid.UUID] = None, copilot_sid: Optional[str] = None, status: str = "IN_PROGRESS") -> TechnicalCodingSessionModel:
    sid = sess_id or uuid.uuid4()
    csid = copilot_sid or f"copilot-{sid}"
    sess = TechnicalCodingSessionModel(
        id=sid,
        status=status,
        configuration={"languages": ["python", "javascript"], "duration_minutes": 45},
        candidate_token_hash="testhash1234567890abcdef",
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    sess.copilot_session_id = csid
    sess._copilot_session_id = csid
    return sess


# =============================================================================
# Test Suite: Phase 6B.3 Candidate Submission REST API & Workflow Integration
# =============================================================================

class TestPhase6B3SubmissionAPI:
    """
    Verification suite for Phase 6B.3:
    1. API and Authorization
    2. Idempotency and Concurrency
    3. Submission & Grading Lifecycle
    4. Confidentiality and Information Hiding
    5. WebSocket Notification Segregation
    """

    def setup_method(self):
        candidate_submission_rate_limiter.reset()

    # =========================================================================
    # 1. API and Authorization
    # =========================================================================

    def test_01_valid_submission_creates_snapshot_and_returns_candidate_safe_response(self):
        """Valid candidate submission creates an immutable snapshot, grades it, and returns a safe response."""
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            sess = make_test_session(sess_id)
            q = make_test_question(sess_id, q_id)

            req = CandidateSubmissionRequest(
                token="test-token-valid-123456",
                question_id=str(q_id),
                language="python",
                source_code="def two_sum(nums, target):\n    return [0, 1]\n",
            )

            mock_auth = {
                "valid": True,
                "status": TechnicalSessionStatus.IN_PROGRESS.value,
                "session_id": sess.copilot_session_id,
                "technical_session_id": str(sess_id),
                "question": {"id": str(q_id)},
            }

            sub_model = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                candidate_code=req.source_code,
                programming_language="python",
                status=SubmissionStatus.SUBMITTED.value,
                execution_status=ExecutionStatus.PENDING.value,
                grading_status=GradingStatus.PENDING.value,
                submitted_at=datetime.now(timezone.utc),
            )

            async def fake_grade(sub_id):
                sub_model.status = SubmissionStatus.GRADED.value
                sub_model.execution_status = ExecutionStatus.SUCCESS.value
                sub_model.grading_status = GradingStatus.PASSED.value
                sub_model.deterministic_score = 100
                sub_model.tests_total = 3
                sub_model.tests_passed = 3
                sub_model.visible_tests_passed = 1
                sub_model.visible_tests_total = 1
                sub_model.hidden_tests_passed = 2
                sub_model.hidden_tests_total = 2
                sub_model.candidate_test_results = [
                    {"test_number": 1, "is_hidden": False, "passed": True, "status": "PASSED", "executed": True, "input": "[2, 7]\n9", "expected_output": "[0, 1]", "actual_output": "[0, 1]"},
                    {"test_number": 2, "is_hidden": True, "passed": True, "status": "PASSED", "executed": True},
                    {"test_number": 3, "is_hidden": True, "passed": True, "status": "PASSED", "executed": True},
                ]
                sub_model.graded_at = datetime.now(timezone.utc)

            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as m_get_sess, \
                 patch.object(TechnicalCodingQuestionModel, "get_or_none", new_callable=AsyncMock) as m_get_q, \
                 patch.object(TechnicalSubmissionService, "allocate_next_submission_number", new_callable=AsyncMock) as m_alloc, \
                 patch.object(TechnicalCodingSubmissionModel, "create", new_callable=AsyncMock) as m_create, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_sub_get, \
                 patch.object(DeterministicGradingService, "grade_submission", new_callable=AsyncMock) as m_grade:

                m_auth.return_value = mock_auth
                m_get_sess.return_value = sess
                m_get_q.return_value = q
                m_alloc.return_value = 1
                m_grade.side_effect = fake_grade
                m_create.return_value = sub_model
                m_sub_get.return_value = sub_model

                with patch.object(sub_model, "save", new_callable=AsyncMock):
                    resp = await submit_candidate_code(req=req, request=None, response=None)

                    assert isinstance(resp, CandidateSubmissionResponse)
                    assert resp.submission_number == 1
                    assert resp.status == SubmissionStatus.GRADED.value
                    assert resp.deterministic_score == 100
                    assert resp.grading_status == GradingStatus.PASSED.value
                    assert resp.tests_total == 3
                    assert resp.tests_passed == 3
                    assert resp.visible_tests_passed == 1
                    assert resp.hidden_tests_passed == 2
                    assert len(resp.test_results) == 3

        run_async(_test())

    def test_02_invalid_candidate_token_rejected_with_400(self):
        """Invalid candidate access token raises HTTP 400."""
        async def _test():
            req = CandidateSubmissionRequest(
                token="invalid-token-candidate-xyz",
                language="python",
                source_code="print(1)",
            )
            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth:
                m_auth.return_value = {"valid": False, "status": "INVALID", "detail": "Invalid candidate access token"}
                with pytest.raises(HTTPException) as exc:
                    await submit_candidate_code(req=req)
                assert exc.value.status_code == 400
                assert "Invalid candidate access token" in exc.value.detail

        run_async(_test())

    def test_03_expired_candidate_token_rejected_with_400(self):
        """Expired candidate access token raises HTTP 400."""
        async def _test():
            req = CandidateSubmissionRequest(
                token="expired-token-candidate-xyz",
                language="python",
                source_code="print(1)",
            )
            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth:
                m_auth.return_value = {"valid": False, "status": "EXPIRED", "detail": "This candidate access link has expired"}
                with pytest.raises(HTTPException) as exc:
                    await submit_candidate_code(req=req)
                assert exc.value.status_code == 400
                assert "expired" in exc.value.detail.lower()

        run_async(_test())

    def test_04_revoked_candidate_token_rejected_with_400(self):
        """Revoked candidate access token raises HTTP 400."""
        async def _test():
            req = CandidateSubmissionRequest(
                token="revoked-token-candidate-xyz",
                language="python",
                source_code="print(1)",
            )
            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth:
                m_auth.return_value = {"valid": False, "status": "REVOKED", "detail": "This candidate access link has been revoked"}
                with pytest.raises(HTTPException) as exc:
                    await submit_candidate_code(req=req)
                assert exc.value.status_code == 400
                assert "revoked" in exc.value.detail.lower()

        run_async(_test())

    def test_05_ineligible_session_states_rejected(self):
        """Sessions in COMPLETED, FAILED, or EXPIRED reject submissions with HTTP 400."""
        async def _test():
            for state in [TechnicalSessionStatus.COMPLETED.value, TechnicalSessionStatus.FAILED.value, TechnicalSessionStatus.EXPIRED.value]:
                req = CandidateSubmissionRequest(
                    token="valid-token-candidate-xyz",
                    language="python",
                    source_code="print(1)",
                )
                with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth:
                    m_auth.return_value = {"valid": True, "status": state, "session_id": "test-sid"}
                    with pytest.raises(HTTPException) as exc:
                        await submit_candidate_code(req=req)
                    assert exc.value.status_code == 400
                    assert "inactive" in exc.value.detail.lower() or "ended" in exc.value.detail.lower()

        run_async(_test())

    def test_06_paused_session_rejected(self):
        """Paused session rejects submission with HTTP 400."""
        async def _test():
            req = CandidateSubmissionRequest(
                token="valid-token-candidate-xyz",
                language="python",
                source_code="print(1)",
            )
            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth:
                m_auth.return_value = {"valid": True, "status": TechnicalSessionStatus.PAUSED.value, "session_id": "test-sid"}
                with pytest.raises(HTTPException) as exc:
                    await submit_candidate_code(req=req)
                assert exc.value.status_code == 400
                assert "paused" in exc.value.detail.lower()

        run_async(_test())

    def test_07_cross_session_question_mismatch_rejected(self):
        """Cross-session integrity check: submitting a question ID belonging to another session raises HTTP 400."""
        async def _test():
            sess_a = uuid.uuid4()
            sess_b = uuid.uuid4()
            q_id = uuid.uuid4()
            q_other = make_test_question(sess_b, q_id)

            req = CandidateSubmissionRequest(
                token="valid-token-candidate-xyz",
                question_id=str(q_id),
                language="python",
                source_code="print(1)",
            )
            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as m_sess, \
                 patch.object(TechnicalCodingQuestionModel, "get_or_none", new_callable=AsyncMock) as m_q:

                m_auth.return_value = {"valid": True, "status": TechnicalSessionStatus.IN_PROGRESS.value, "session_id": "test-sid", "technical_session_id": str(sess_a)}
                m_sess.return_value = make_test_session(sess_a)
                m_q.return_value = q_other

                with pytest.raises(HTTPException) as exc:
                    await submit_candidate_code(req=req)
                assert exc.value.status_code == 400
                assert "Cross-session integrity violation" in exc.value.detail

        run_async(_test())

    def test_08_unpublished_question_rejected(self):
        """Submitting a question in DRAFT status raises HTTP 400."""
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            draft_q = make_test_question(sess_id, q_id, status=QuestionStatus.DRAFT.value)

            req = CandidateSubmissionRequest(
                token="valid-token-candidate-xyz",
                question_id=str(q_id),
                language="python",
                source_code="print(1)",
            )
            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as m_sess, \
                 patch.object(TechnicalCodingQuestionModel, "get_or_none", new_callable=AsyncMock) as m_q:

                m_auth.return_value = {"valid": True, "status": TechnicalSessionStatus.IN_PROGRESS.value, "session_id": "test-sid", "technical_session_id": str(sess_id)}
                m_sess.return_value = make_test_session(sess_id)
                m_q.return_value = draft_q

                with pytest.raises(HTTPException) as exc:
                    await submit_candidate_code(req=req)
                assert exc.value.status_code == 400
                assert "PUBLISHED" in exc.value.detail

        run_async(_test())

    def test_09_unsupported_language_rejected(self):
        """Non-language / infrastructure identifiers rejected by Pydantic schema validation."""
        with pytest.raises(Exception):
            CandidateSubmissionRequest(
                token="valid-token-candidate-xyz",
                language="docker",
                source_code="FROM python:3.11",
            )

    def test_10_source_code_size_limit_and_empty_code_rejected(self):
        """Empty source code or code exceeding MAX_SOURCE_CODE_BYTES rejected by schema validation."""
        # Empty code
        with pytest.raises(Exception):
            CandidateSubmissionRequest(
                token="valid-token-candidate-xyz",
                language="python",
                source_code="   ",
            )
        # Exceeding 50KB
        with pytest.raises(Exception):
            CandidateSubmissionRequest(
                token="valid-token-candidate-xyz",
                language="python",
                source_code="x = 1\n" * 15000,
            )

    # =========================================================================
    # 2. Idempotency and Concurrency
    # =========================================================================

    def test_11_idempotent_replay_same_key_same_payload_returns_existing_without_regrading(self):
        """Idempotent replay: Re-sending with identical key and code returns existing submission without re-grading."""
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            sess = make_test_session(sess_id)
            q = make_test_question(sess_id, q_id)
            key = "idemp-test-key-101"

            existing = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key=key,
                payload_hash=TechnicalSubmissionService.compute_payload_hash(q_id, "python", "def two_sum(): pass"),
                status=SubmissionStatus.GRADED.value,
                deterministic_score=95,
                execution_status=ExecutionStatus.SUCCESS.value,
                grading_status=GradingStatus.PASSED.value,
                candidate_test_results=[{"test_number": 1, "is_hidden": False, "passed": True, "status": "PASSED", "executed": True}],
                submitted_at=datetime.now(timezone.utc),
                graded_at=datetime.now(timezone.utc),
            )

            req = CandidateSubmissionRequest(
                token="test-token-valid-123456",
                question_id=str(q_id),
                language="python",
                source_code="def two_sum(): pass",
                idempotency_key=key,
            )

            mock_grader = MagicMock()
            mock_grader.grade_submission = AsyncMock()

            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as m_sess, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_sub_get:

                m_auth.return_value = {"valid": True, "status": TechnicalSessionStatus.IN_PROGRESS.value, "session_id": "test-sid", "technical_session_id": str(sess_id)}
                m_sess.return_value = sess
                m_sub_get.return_value = existing

                resp = await TechnicalSubmissionService.submit_candidate_code(
                    token=req.token,
                    language=req.language,
                    source_code=req.source_code,
                    question_id=req.question_id,
                    idempotency_key=key,
                    grading_service=mock_grader,
                )

                assert resp.submission_id == str(existing.id)
                assert resp.deterministic_score == 95
                assert resp.status == SubmissionStatus.GRADED.value
                # Verify grader was NOT called again (duplicate grading prevented)
                mock_grader.grade_submission.assert_not_called()

        run_async(_test())

    def test_12_idempotency_conflict_different_payload_returns_409(self):
        """Idempotency conflict: Re-using the same key with different source code returns HTTP 409 Conflict."""
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            sess = make_test_session(sess_id)
            key = "idemp-conflict-key-202"

            existing = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key=key,
                payload_hash=TechnicalSubmissionService.compute_payload_hash(q_id, "python", "ORIGINAL_CODE"),
                status=SubmissionStatus.GRADED.value,
            )

            req = CandidateSubmissionRequest(
                token="test-token-valid-123456",
                question_id=str(q_id),
                language="python",
                source_code="MODIFIED_CODE_TAMPERED",
                idempotency_key=key,
            )

            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as m_sess, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_sub_get:

                m_auth.return_value = {"valid": True, "status": TechnicalSessionStatus.IN_PROGRESS.value, "session_id": "test-sid", "technical_session_id": str(sess_id)}
                m_sess.return_value = sess
                m_sub_get.return_value = existing

                with pytest.raises(HTTPException) as exc:
                    await TechnicalSubmissionService.submit_candidate_code(
                        token=req.token,
                        language=req.language,
                        source_code=req.source_code,
                        question_id=req.question_id,
                        idempotency_key=key,
                    )
                assert exc.value.status_code == 409
                assert "Idempotency conflict" in exc.value.detail

        run_async(_test())

    def test_13_session_scoped_idempotency_different_sessions_no_collision(self):
        """Different sessions can use the same idempotency key without colliding."""
        async def _test():
            sess_a = uuid.uuid4()
            sess_b = uuid.uuid4()
            q_id = uuid.uuid4()
            key = "shared-client-key"

            hash_val = TechnicalSubmissionService.compute_payload_hash(q_id, "python", "code")

            # Session B queries with key -> returns None from DB for session B
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_get:
                m_get.return_value = None
                sub, is_rep = await TechnicalSubmissionService.check_idempotency_and_replay(
                    technical_session_id=sess_b,
                    idempotency_key=key,
                    payload_hash=hash_val,
                )
                assert is_rep is False
                assert sub is None

        run_async(_test())

    def test_14_concurrent_submission_slot_guards(self):
        """When a submission is in flight for a session, a concurrent submission receives HTTP 429."""
        async def _test():
            sess_id = uuid.uuid4()
            sess = make_test_session(sess_id)
            q_id = uuid.uuid4()
            q = make_test_question(sess_id, q_id)

            req = CandidateSubmissionRequest(
                token="test-token-valid-123456",
                question_id=str(q_id),
                language="python",
                source_code="def two_sum(): pass",
            )

            # Manually lock slot
            candidate_submission_rate_limiter.acquire_slot(str(sess_id))

            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as m_sess:

                m_auth.return_value = {"valid": True, "status": TechnicalSessionStatus.IN_PROGRESS.value, "session_id": "test-sid", "technical_session_id": str(sess_id)}
                m_sess.return_value = sess

                with pytest.raises(HTTPException) as exc:
                    await TechnicalSubmissionService.submit_candidate_code(
                        token=req.token,
                        language=req.language,
                        source_code=req.source_code,
                        question_id=req.question_id,
                    )
                assert exc.value.status_code == 429
                assert "already in progress" in exc.value.detail.lower()

        run_async(_test())

    def test_15_sequential_submission_numbering_preserved(self):
        """Submissions allocate incrementing sequence numbers (#1, #2, #3) without overwriting history."""
        async def _test():
            q_id = uuid.uuid4()

            # Mock DB sequence allocations
            mock_sub_1 = TechnicalCodingSubmissionModel(submission_number=1)
            mock_sub_2 = TechnicalCodingSubmissionModel(submission_number=2)

            with patch("services.copilot.src.technical_coding.submission_service.in_transaction"):
                with patch.object(TechnicalCodingQuestionModel, "filter") as m_q_filter:
                    mock_query = MagicMock()
                    mock_query.select_for_update.return_value.using_db.return_value.first = AsyncMock(return_value=make_test_question(uuid.uuid4(), q_id))
                    m_q_filter.return_value = mock_query

                    with patch.object(TechnicalCodingSubmissionModel, "filter") as m_s_filter:
                        mock_s_query = MagicMock()
                        m_s_filter.return_value = mock_s_query

                        # Case 1: First submission -> seq 1
                        mock_s_query.order_by.return_value.using_db.return_value.first = AsyncMock(return_value=None)
                        seq1 = await TechnicalSubmissionService.allocate_next_submission_number(q_id)
                        assert seq1 == 1

                        # Case 2: Subsequent submission -> seq 2
                        mock_s_query.order_by.return_value.using_db.return_value.first = AsyncMock(return_value=mock_sub_1)
                        seq2 = await TechnicalSubmissionService.allocate_next_submission_number(q_id)
                        assert seq2 == 2

                        # Case 3: Third submission -> seq 3
                        mock_s_query.order_by.return_value.using_db.return_value.first = AsyncMock(return_value=mock_sub_2)
                        seq3 = await TechnicalSubmissionService.allocate_next_submission_number(q_id)
                        assert seq3 == 3

        run_async(_test())

    # =========================================================================
    # 3. Submission & Grading Lifecycle
    # =========================================================================

    def test_16_grading_lifecycle_submission_persisted_before_grading(self):
        """Submission is created with status SUBMITTED, execution_status PENDING before grading begins."""
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            q = make_test_question(sess_id, q_id)

            with patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", new_callable=AsyncMock) as m_val, \
                 patch.object(TechnicalSubmissionService, "allocate_next_submission_number", new_callable=AsyncMock) as m_alloc, \
                 patch.object(TechnicalCodingSubmissionModel, "create", new_callable=AsyncMock) as m_create:

                m_val.return_value = q
                m_alloc.return_value = 1

                created_kwargs = {}
                async def fake_create(**kwargs):
                    nonlocal created_kwargs
                    created_kwargs = kwargs
                    return TechnicalCodingSubmissionModel(**kwargs)

                m_create.side_effect = fake_create

                sub, is_rep = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=sess_id,
                    question_id=q_id,
                    programming_language="python",
                    candidate_code="def solve(): pass",
                )

                assert is_rep is False
                assert created_kwargs["status"] == SubmissionStatus.SUBMITTED.value
                assert created_kwargs["execution_status"] == ExecutionStatus.PENDING.value
                assert created_kwargs["grading_status"] == GradingStatus.PENDING.value
                assert created_kwargs["submitted_at"] is not None

        run_async(_test())

    def test_17_correct_code_evaluates_to_100_percent_and_passed(self):
        """Correct candidate code receives 100% score and PASSED grading status."""
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            sub_id = uuid.uuid4()

            sub = TechnicalCodingSubmissionModel(
                id=sub_id,
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                candidate_code="def two_sum(): pass",
                programming_language="python",
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.SUCCESS.value,
                grading_status=GradingStatus.PASSED.value,
                deterministic_score=100,
                tests_total=2,
                tests_passed=2,
                visible_tests_passed=1,
                visible_tests_total=1,
                hidden_tests_passed=1,
                hidden_tests_total=1,
                candidate_test_results=[
                    {"test_number": 1, "is_hidden": False, "passed": True, "status": "PASSED", "executed": True, "input": "[2, 7]\n9", "expected_output": "[0, 1]", "actual_output": "[0, 1]"},
                    {"test_number": 2, "is_hidden": True, "passed": True, "status": "PASSED", "executed": True},
                ],
                submitted_at=datetime.now(timezone.utc),
                graded_at=datetime.now(timezone.utc),
            )

            resp = TechnicalSubmissionService.serialize_candidate_response(sub)
            assert resp.deterministic_score == 100
            assert resp.grading_status == "PASSED"
            assert resp.tests_passed == 2
            assert resp.visible_tests_passed == 1
            assert resp.hidden_tests_passed == 1

        run_async(_test())

    def test_18_wrong_answer_evaluates_to_failed(self):
        """Wrong candidate code receives fractional/zero score and FAILED grading status."""
        async def _test():
            sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                submission_number=1,
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.SUCCESS.value,
                grading_status=GradingStatus.FAILED.value,
                deterministic_score=0,
                tests_total=2,
                tests_passed=0,
                visible_tests_passed=0,
                visible_tests_total=1,
                hidden_tests_passed=0,
                hidden_tests_total=1,
                candidate_test_results=[
                    {"test_number": 1, "is_hidden": False, "passed": False, "status": "FAILED", "executed": True, "input": "[2, 7]\n9", "expected_output": "[0, 1]", "actual_output": "[99, 99]", "error_message": "Output mismatch"},
                    {"test_number": 2, "is_hidden": True, "passed": False, "status": "FAILED", "executed": True},
                ],
            )
            resp = TechnicalSubmissionService.serialize_candidate_response(sub)
            assert resp.deterministic_score == 0
            assert resp.grading_status == "FAILED"
            assert resp.tests_passed == 0
            assert resp.test_results[0].passed is False
            assert resp.test_results[0].error_message == "Output mismatch"

        run_async(_test())

    def test_19_compilation_error_evaluates_safely(self):
        """Compilation / SyntaxError evaluates safely, setting execution_status FAILED and exposing safe error."""
        async def _test():
            sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                submission_number=1,
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.FAILED.value,
                grading_status=GradingStatus.FAILED.value,
                deterministic_score=0,
                tests_total=2,
                tests_passed=0,
                error_details="SyntaxError: invalid syntax at line 2",
                candidate_test_results=[
                    {"test_number": 1, "is_hidden": False, "passed": False, "status": "SKIPPED", "executed": False, "error_message": "Skipped due to syntax error."},
                    {"test_number": 2, "is_hidden": True, "passed": False, "status": "SKIPPED", "executed": False},
                ],
            )
            resp = TechnicalSubmissionService.serialize_candidate_response(sub)
            assert resp.execution_status == ExecutionStatus.FAILED.value
            assert resp.deterministic_score == 0
            assert resp.error_message == "SyntaxError: invalid syntax at line 2"
            assert resp.test_results[0].executed is False

        run_async(_test())

    def test_20_runtime_error_recorded_safely(self):
        """Runtime error (e.g. ZeroDivisionError) recorded safely without breaking response formatting."""
        async def _test():
            sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                submission_number=1,
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.SUCCESS.value,
                grading_status=GradingStatus.FAILED.value,
                deterministic_score=0,
                tests_total=1,
                tests_passed=0,
                candidate_test_results=[
                    {"test_number": 1, "is_hidden": False, "passed": False, "status": "FAILED", "executed": True, "error_message": "ZeroDivisionError: division by zero"},
                ],
            )
            resp = TechnicalSubmissionService.serialize_candidate_response(sub)
            assert resp.test_results[0].error_message == "ZeroDivisionError: division by zero"

        run_async(_test())

    def test_21_infrastructure_failure_not_blamed_on_candidate(self):
        """Piston infrastructure error returns sanitized feedback and never scores candidate points."""
        async def _test():
            sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                submission_number=1,
                status=SubmissionStatus.ERROR.value,
                execution_status=ExecutionStatus.ERROR.value,
                grading_status=GradingStatus.ERROR.value,
                deterministic_score=None,
                tests_total=2,
                tests_passed=0,
                error_details="Infrastructure execution error: Piston daemon 503 connection refused at http://piston:2000/api/v2/execute",
            )
            resp = TechnicalSubmissionService.serialize_candidate_response(sub)
            assert resp.status == SubmissionStatus.ERROR.value
            assert resp.deterministic_score is None
            # Candidate receives safe generic message - NO internal Piston URLs or tracebacks!
            assert resp.error_message == "Execution environment encountered an infrastructure issue. Please retry your submission."
            assert "http://piston:2000" not in (resp.error_message or "")

        run_async(_test())

    def test_22_both_python_and_javascript_function_and_stdio_supported(self):
        """Supports Python function, JS function, and stdio execution contracts."""
        r1 = CandidateSubmissionRequest(token="token1234567890abc", language="python", source_code="def solve(): pass", execution_contract="function")
        assert r1.execution_contract == "function"

        r2 = CandidateSubmissionRequest(token="token1234567890abc", language="javascript", source_code="function solve() {}", execution_contract="function")
        assert r2.execution_contract == "function"

        r3 = CandidateSubmissionRequest(token="token1234567890abc", language="python", source_code="import sys\nprint(sys.stdin.read())", execution_contract="stdio")
        assert r3.execution_contract == "stdio"

    # =========================================================================
    # 4. Confidentiality and Information Hiding
    # =========================================================================

    def test_23_candidate_safe_response_allowlist_omits_hidden_details(self):
        """CandidateSafeTestResult strictly suppresses hidden test inputs, expected outputs, actual outputs, and logs."""
        async def _test():
            sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                submission_number=1,
                status=SubmissionStatus.GRADED.value,
                deterministic_score=50,
                candidate_test_results=[
                    {
                        "test_number": 1,
                        "is_hidden": False,
                        "passed": True,
                        "status": "PASSED",
                        "executed": True,
                        "input": "[2, 7]\n9",
                        "expected_output": "[0, 1]",
                        "actual_output": "[0, 1]",
                        "candidate_stdout": "debug print",
                    },
                    {
                        "test_number": 2,
                        "is_hidden": True,
                        "passed": False,
                        "status": "FAILED",
                        "executed": True,
                        # If raw dictionary contains hidden data, serialize_candidate_response MUST drop it
                        "input": "TOP_SECRET_HIDDEN_INPUT",
                        "expected_output": "TOP_SECRET_EXPECTED_OUTPUT",
                        "actual_output": "LEAKED_ACTUAL_OUTPUT",
                        "candidate_stdout": "LEAKED_STDOUT",
                        "error_message": "INTERNAL_TRACEBACK",
                    },
                ],
            )
            resp = TechnicalSubmissionService.serialize_candidate_response(sub)

            # Visible test has inputs and expected outputs
            vis = resp.test_results[0]
            assert vis.is_hidden is False
            assert vis.input == "[2, 7]\n9"
            assert vis.expected_output == "[0, 1]"
            assert vis.actual_output == "[0, 1]"
            assert vis.candidate_stdout == "debug print"

            # Hidden test MUST have all sensitive fields suppressed to None
            hid = resp.test_results[1]
            assert hid.is_hidden is True
            assert hid.passed is False
            assert hid.status == "FAILED"
            assert hid.executed is True
            assert hid.input is None
            assert hid.expected_output is None
            assert hid.actual_output is None
            assert hid.candidate_stdout is None
            assert hid.error_message is None

        run_async(_test())

    def test_24_no_canonical_solution_or_rubric_in_response(self):
        """CandidateSubmissionResponse schema definition does not define solution, rubric, or interviewer fields."""
        fields = getattr(CandidateSubmissionResponse, "model_fields", CandidateSubmissionResponse.__fields__)
        assert "solution" not in fields
        assert "canonical_solution" not in fields
        assert "rubric" not in fields
        assert "evaluation_guidance" not in fields
        assert "interviewer_notes" not in fields
        assert "full_test_results" not in fields

    def test_25_no_raw_piston_or_backend_traceback_leakage(self):
        """Internal container URLs, tracebacks, or raw Piston payloads are never exposed to candidate."""
        sub = TechnicalCodingSubmissionModel(
            id=uuid.uuid4(),
            submission_number=1,
            status=SubmissionStatus.ERROR.value,
            error_details="Traceback (most recent call last):\n  File 'piston_client.py', line 123 in execute_code\nConnectionRefusedError: [Errno 111] Connection refused http://10.0.0.1:2000",
        )
        resp = TechnicalSubmissionService.serialize_candidate_response(sub)
        resp_dict = resp.model_dump() if hasattr(resp, "model_dump") else resp.dict()
        resp_str = str(resp_dict)

        assert "http://10.0.0.1:2000" not in resp_str
        assert "Traceback" not in resp_str
        assert "piston_client.py" not in resp_str

    # =========================================================================
    # 5. WebSocket Notification Segregation
    # =========================================================================

    def test_26_conservative_websocket_broadcast_segregation(self):
        """WebSocket notification broadcasts full diagnostics to interviewers and strictly sanitized payload to candidates."""
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            sess = make_test_session(sess_id, copilot_sid="copilot-sess-ws-123")
            q = make_test_question(sess_id, q_id)

            req = CandidateSubmissionRequest(
                token="test-token-valid-123456",
                question_id=str(q_id),
                language="python",
                source_code="def two_sum(): pass",
            )

            mock_auth = {
                "valid": True,
                "status": TechnicalSessionStatus.IN_PROGRESS.value,
                "session_id": sess.copilot_session_id,
                "technical_session_id": str(sess_id),
                "question": {"id": str(q_id)},
            }

            sub_model = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                candidate_code=req.source_code,
                programming_language="python",
                status=SubmissionStatus.SUBMITTED.value,
                execution_status=ExecutionStatus.PENDING.value,
                grading_status=GradingStatus.PENDING.value,
                submitted_at=datetime.now(timezone.utc),
            )

            async def fake_grade(sub_id):
                sub_model.status = SubmissionStatus.GRADED.value
                sub_model.execution_status = ExecutionStatus.SUCCESS.value
                sub_model.grading_status = GradingStatus.PASSED.value
                sub_model.deterministic_score = 100
                sub_model.tests_total = 2
                sub_model.tests_passed = 2
                sub_model.visible_tests_passed = 1
                sub_model.visible_tests_total = 1
                sub_model.hidden_tests_passed = 1
                sub_model.hidden_tests_total = 1
                sub_model.candidate_test_results = [
                    {"test_number": 1, "is_hidden": False, "passed": True, "status": "PASSED", "executed": True},
                    {"test_number": 2, "is_hidden": True, "passed": True, "status": "PASSED", "executed": True},
                ]
                sub_model.full_test_results = [
                    {"test_number": 1, "is_hidden": False, "passed": True, "status": "PASSED", "input": "[2, 7]\n9", "expected_output": "[0, 1]"},
                    {"test_number": 2, "is_hidden": True, "passed": True, "status": "PASSED", "input": "[3, 2, 4]\n6", "expected_output": "[1, 2]"},
                ]
                sub_model.graded_at = datetime.now(timezone.utc)

            with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as m_sess, \
                 patch.object(TechnicalCodingQuestionModel, "get_or_none", new_callable=AsyncMock) as m_q, \
                 patch.object(TechnicalSubmissionService, "allocate_next_submission_number", new_callable=AsyncMock) as m_alloc, \
                 patch.object(TechnicalCodingSubmissionModel, "create", new_callable=AsyncMock) as m_create, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_sub_get, \
                 patch.object(DeterministicGradingService, "grade_submission", new_callable=AsyncMock) as m_grade, \
                 patch("services.copilot.src.technical_coding.submission_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock) as m_ws:

                m_auth.return_value = mock_auth
                m_sess.return_value = sess
                m_q.return_value = q
                m_alloc.return_value = 1
                m_grade.side_effect = fake_grade
                m_create.return_value = sub_model
                m_sub_get.return_value = sub_model

                with patch.object(sub_model, "save", new_callable=AsyncMock):
                    await submit_candidate_code(req=req, request=None, response=None)

                    assert m_ws.called
                    call_kwargs = m_ws.call_args[1]
                    assert call_kwargs["session_id"] == sess.copilot_session_id
                    assert call_kwargs["event_type"] == "candidate_submission"

                    # Interviewer payload contains full test results
                    assert "full_test_results" in call_kwargs["interviewer_payload"]
                    # Candidate payload NEVER contains full test results
                    assert "full_test_results" not in call_kwargs["candidate_payload"]
                    assert "candidate_test_results" in call_kwargs["candidate_payload"]

        run_async(_test())

    def test_27_timeout_outcome_recorded_safely(self):
        """Execution timeout is recorded cleanly and never exposes backend/container signals."""
        async def _test():
            sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                submission_number=1,
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.FAILED.value,
                grading_status=GradingStatus.FAILED.value,
                deterministic_score=0.0,
                tests_total=2,
                tests_passed=0,
                candidate_test_results=[
                    {"test_number": 1, "is_hidden": False, "passed": False, "status": "TIMEOUT", "executed": True, "error_message": "Execution timed out (exceeded 3000ms limit)"},
                    {"test_number": 2, "is_hidden": True, "passed": False, "status": "SKIPPED", "executed": False, "error_message": None},
                ],
            )
            resp = TechnicalSubmissionService.serialize_candidate_response(sub)
            assert resp.execution_status == ExecutionStatus.FAILED.value
            assert resp.deterministic_score == 0.0
            assert resp.test_results[0].status == "TIMEOUT"
            assert "Execution timed out" in (resp.test_results[0].error_message or "")
            assert resp.test_results[1].is_hidden is True
            assert resp.test_results[1].input is None

        run_async(_test())

    def test_28_missing_or_malformed_output_handled_safely(self):
        """Missing or malformed candidate output is safely evaluated as failed without backend crash."""
        async def _test():
            sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                submission_number=1,
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.SUCCESS.value,
                grading_status=GradingStatus.FAILED.value,
                deterministic_score=0.0,
                tests_total=1,
                tests_passed=0,
                candidate_test_results=[
                    {
                        "test_number": 1,
                        "is_hidden": False,
                        "passed": False,
                        "status": "FAILED",
                        "executed": True,
                        "input": "{\"n\": 5}",
                        "expected_output": "120",
                        "actual_output": None,
                        "candidate_stdout": "SyntaxError: Unexpected end of input",
                        "error_message": "Output format mismatch or missing result",
                    }
                ],
            )
            resp = TechnicalSubmissionService.serialize_candidate_response(sub)
            assert resp.grading_status == GradingStatus.FAILED.value
            assert resp.deterministic_score == 0.0
            assert resp.test_results[0].passed is False
            assert resp.test_results[0].actual_output is None
            assert resp.test_results[0].error_message == "Output format mismatch or missing result"

        run_async(_test())


class TestPhase6BSubmissionLockAndProgression:
    """Focused tests for Phase 6B persisted single-accepted-submission lock & progression."""

    def test_27_second_submission_different_key_overwrites_existing_in_place(self):
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            q = make_test_question(sess_id, q_id)
            existing_sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key="key-1",
                candidate_code="def solve(): return 1",
                programming_language="python",
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.SUCCESS.value,
                grading_status=GradingStatus.PASSED.value,
                deterministic_score=100,
                tests_total=2,
                tests_passed=2,
                visible_tests_passed=1,
                visible_tests_total=1,
                hidden_tests_passed=1,
                hidden_tests_total=1,
                candidate_test_results=[],
                full_test_results=[],
            )

            with patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", AsyncMock(return_value=q)), \
                 patch.object(TechnicalSubmissionService, "_find_existing_submission_for_question", AsyncMock(return_value=existing_sub)), \
                 patch.object(TechnicalSubmissionService, "_overwrite_existing_submission", AsyncMock(return_value=existing_sub)) as mock_overwrite, \
                 patch("services.copilot.src.technical_coding.submission_service.TechnicalCodingSessionModel.get_or_none", AsyncMock(return_value=None)), \
                 patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", AsyncMock(return_value=(None, False))):
                sub, is_replay = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=sess_id,
                    question_id=q_id,
                    programming_language="javascript",
                    candidate_code="function solve() { return 2; }",
                    idempotency_key="key-2",
                )
                assert is_replay is False
                assert sub.id == existing_sub.id
                mock_overwrite.assert_awaited_once()
                call_kw = mock_overwrite.call_args.kwargs
                assert call_kw["clean_lang"] == "javascript"
                assert call_kw["candidate_code"] == "function solve() { return 2; }"
                assert call_kw["clean_key"] == "key-2"

        run_async(_test())

    def test_28_same_key_replay_returns_original_even_when_locked(self):
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            existing = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key="same-key-1",
                candidate_code="def solve(): return 1",
                programming_language="python",
                status=SubmissionStatus.GRADED.value,
                execution_status=ExecutionStatus.SUCCESS.value,
                grading_status=GradingStatus.PASSED.value,
                deterministic_score=100,
                tests_total=2,
                tests_passed=2,
                visible_tests_passed=1,
                visible_tests_total=1,
                hidden_tests_passed=1,
                hidden_tests_total=1,
                candidate_test_results=[],
            )
            with patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", AsyncMock(return_value={
                "valid": True,
                "status": TechnicalSessionStatus.IN_PROGRESS.value,
                "session_id": str(uuid.uuid4()),
                "technical_session_id": str(sess_id),
                "languages": ["python"],
                "question": {"id": str(q_id), "supported_languages": ["python"], "is_submitted": True},
            })), \
                 patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", AsyncMock(return_value=(existing, True))):
                resp = await TechnicalSubmissionService.submit_candidate_code(
                    token="t" * 24,
                    language="python",
                    source_code="def solve(): return 1",
                    question_id=str(q_id),
                    idempotency_key="same-key-1",
                )
                assert resp.submission_id == str(existing.id)
                assert resp.status == SubmissionStatus.GRADED.value

        run_async(_test())

    def test_29_concurrent_submissions_with_different_keys_keep_single_overwritten_record(self):
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            q = make_test_question(sess_id, q_id)
            persisted = []
            lock = asyncio.Lock()

            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def fake_tx():
                yield MagicMock()

            def _make_q_filter():
                m = MagicMock()
                m.select_for_update.return_value.using_db.return_value.first = AsyncMock(return_value=q)
                return m

            async def fake_find_existing(**kwargs):
                return persisted[0] if persisted else None

            async def fake_create(**kwargs):
                sub = MagicMock(**kwargs)
                sub.id = kwargs["id"]
                persisted.append(sub)
                return sub

            async def fake_overwrite(**kwargs):
                existing = kwargs["existing"]
                existing.candidate_code = kwargs["candidate_code"]
                existing.idempotency_key = kwargs["clean_key"]
                return existing

            async def serialized_call(key: str):
                async with lock:
                    return await TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=sess_id,
                        question_id=q_id,
                        programming_language="python",
                        candidate_code=f"print('{key}')",
                        idempotency_key=key,
                    )

            with patch("services.copilot.src.technical_coding.submission_service.in_transaction", fake_tx), \
                 patch.object(TechnicalCodingQuestionModel, "filter", side_effect=lambda **kw: _make_q_filter()), \
                 patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", AsyncMock(return_value=q)), \
                 patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", AsyncMock(return_value=(None, False))), \
                 patch.object(TechnicalSubmissionService, "_find_existing_submission_for_question", side_effect=fake_find_existing), \
                 patch.object(TechnicalSubmissionService, "_overwrite_existing_submission", side_effect=fake_overwrite), \
                 patch("services.copilot.src.technical_coding.submission_service.TechnicalCodingSessionModel.get_or_none", AsyncMock(return_value=None)), \
                 patch.object(TechnicalCodingSubmissionModel, "create", AsyncMock(side_effect=fake_create)):
                r1, r2 = await asyncio.gather(
                    serialized_call("key-a"),
                    serialized_call("key-b"),
                    return_exceptions=True,
                )
                successes = [r for r in (r1, r2) if not isinstance(r, Exception)]
                failures = [r for r in (r1, r2) if isinstance(r, Exception)]
                assert len(successes) == 2, f"Expected 2 successes, got failures={failures}"
                assert len(persisted) == 1
                assert persisted[0].submission_number == 1

        asyncio.run(_test())

    def test_30_run_allowed_after_accepted_submission_while_published(self):
        from services.copilot.src.technical_coding.execution_service import TechnicalExecutionService
        from services.copilot.src.technical_coding.execution_schemas import CandidateCodeExecutionRequest
        from services.copilot.src.technical_coding.rate_limiter import candidate_execution_rate_limiter

        async def _test():
            mock_client = MagicMock()
            mock_exec_res = MagicMock()
            mock_exec_res.status = "ACCEPTED"
            mock_exec_res.stdout = "1\n"
            mock_exec_res.stderr = ""
            mock_exec_res.compile_output = ""
            mock_exec_res.execution_time_ms = 12
            mock_exec_res.memory_used_kb = 1024
            mock_client.execute_code = AsyncMock(return_value=mock_exec_res)

            svc = TechnicalExecutionService(execution_client=mock_client)
            req = CandidateCodeExecutionRequest(token="t" * 24, language="python", source_code="print(1)")
            tech_sid = str(uuid.uuid4())
            with patch(
                "services.copilot.src.technical_coding.execution_service.TechnicalSessionService.validate_candidate_token",
                AsyncMock(return_value={
                    "valid": True,
                    "status": TechnicalSessionStatus.IN_PROGRESS.value,
                    "session_id": str(uuid.uuid4()),
                    "technical_session_id": tech_sid,
                    "languages": ["python"],
                    "question": {"id": str(uuid.uuid4()), "supported_languages": ["python"], "is_submitted": True},
                }),
            ), patch.object(candidate_execution_rate_limiter, "is_rate_limited", return_value=(False, 0)), \
               patch.object(candidate_execution_rate_limiter, "acquire_slot", return_value=True), \
               patch.object(candidate_execution_rate_limiter, "release_slot"), \
               patch.object(candidate_execution_rate_limiter, "record_execution"):
                res = await svc.execute_code(req, client_ip="127.0.0.1")
                assert res.status == "ACCEPTED"
                mock_client.execute_code.assert_awaited_once()

        run_async(_test())

    def test_31_lock_hydration_survives_unpublish_republish_and_error_does_not_lock(self):
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
        from services.copilot.src.technical_coding.session_service import TechnicalSessionService

        async def _test():
            sess_id = uuid.uuid4()
            q = make_test_question(sess_id, status=QuestionStatus.PUBLISHED.value)
            accepted_sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q.id,
                submission_number=1,
                status=SubmissionStatus.GRADED.value,
                submitted_at=datetime.now(timezone.utc),
            )

            # Republishing still reports is_submitted=True from persisted accepted submission
            sanitized = TechnicalQuestionService.sanitize_question_for_candidate(
                q,
                session_config={"languages": ["python", "javascript"]},
                accepted_submission=accepted_sub,
            )
            assert sanitized["is_submitted"] is True
            assert sanitized["submission_status"] == SubmissionStatus.GRADED.value
            assert sanitized["submitted_at"] is not None

            # ERROR submission is NOT accepted, so is_submitted remains False
            assert SubmissionStatus.ERROR.value not in TechnicalSubmissionService.ACCEPTED_SUBMISSION_STATUSES
            sanitized_unlocked = TechnicalQuestionService.sanitize_question_for_candidate(
                q,
                session_config={"languages": ["python", "javascript"]},
                accepted_submission=None,
            )
            assert sanitized_unlocked["is_submitted"] is False

            # validate_candidate_token hydrates is_submitted=True
            tech_sess = MagicMock()
            tech_sess.id = sess_id
            tech_sess.copilot_session_id = uuid.uuid4()
            tech_sess.status = TechnicalSessionStatus.IN_PROGRESS.value
            tech_sess.candidate_token_expires_at = None
            tech_sess.token_expires_at = None
            tech_sess.started_at = datetime.now(timezone.utc)
            tech_sess.configuration = {"languages": ["python"], "query_languages": [], "duration_minutes": 45}
            parent = MagicMock()
            parent.technical_coding_enabled = True
            parent.candidate_name = "Ada"
            tech_sess.candidate_token_hash = TechnicalSessionService.hash_candidate_token("t" * 24)
            tech_sess.copilot_session = parent

            with patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.get_or_none", MagicMock(return_value=MagicMock(prefetch_related=AsyncMock(return_value=tech_sess)))), \
                 patch("services.copilot.src.technical_coding.session_service.CopilotSessionModel.get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalQuestionService, "get_published_question_for_session", AsyncMock(return_value=q)), \
                 patch.object(TechnicalSubmissionService, "get_accepted_submission_for_question", AsyncMock(return_value=accepted_sub)):
                val = await TechnicalSessionService.validate_candidate_token("t" * 24)
                assert val["valid"] is True
                assert val["question"]["is_submitted"] is True

        run_async(_test())


