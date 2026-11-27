import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from tortoise.exceptions import IntegrityError

from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    QuestionStatus,
    STALE_SUBMISSION_TIMEOUT_SECONDS,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
)
from services.copilot.src.technical_coding.schemas import CandidateSubmissionRequest
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
from services.copilot.src.technical_coding.grading_service import DeterministicGradingService
from services.copilot.src.router import submit_candidate_code


def run_async(coro):
    """Synchronous runner for async unit test coroutines with mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


def make_test_question(session_id: uuid.UUID, question_id: uuid.UUID):
    q = TechnicalCodingQuestionModel(
        id=question_id,
        technical_session_id=session_id,
        question_number=1,
        title="Two Sum",
        description="Find two numbers.",
        difficulty="easy",
        topic="Arrays",
        status=QuestionStatus.PUBLISHED.value,
        question_data={
            "supported_languages": ["python"],
            "starter_code": {"python": "def two_sum(nums, target): pass"},
            "visible_test_cases": [{"input": "[2, 7]\n9", "expected_output": "[0, 1]"}],
            "hidden_test_cases": [{"input": "[3, 2, 4]\n6", "expected_output": "[1, 2]"}],
        },
    )
    return q


class TestPhase6B31Audit:
    """
    Focused unit & integrity test suite for Phase 6B.3.1.
    All tests are explicitly classified as Unit/Mock Tests (in-memory async mocks)
    validating cross-worker race conditions, database uniqueness recovery,
    stale submission discovery, and sequence locking contracts.
    """

    def test_01_concurrent_identical_idempotency_requests_integrity_error_recovery(self):
        """
        Simulates cross-worker race condition:
        Worker 1 inserts (session_id, idempotency_key).
        Worker 2 simultaneously attempts insert, raising database IntegrityError.
        Worker 2 must catch IntegrityError, fetch the inserted record, verify payload hash,
        and return it as an idempotent replay without duplicate grading or HTTP 500 crash.
        """
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            key = "worker-race-key-1"
            q = make_test_question(sess_id, q_id)
            code = "def two_sum(): pass"
            payload_hash = TechnicalSubmissionService.compute_payload_hash(q_id, "python", code)

            existing_sub = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key=key,
                payload_hash=payload_hash,
                candidate_code=code,
                programming_language="python",
                status=SubmissionStatus.GRADED.value,
                deterministic_score=100,
            )

            with patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", new_callable=AsyncMock) as m_val, \
                 patch.object(TechnicalSubmissionService, "allocate_next_submission_number", new_callable=AsyncMock) as m_alloc, \
                 patch.object(TechnicalCodingSubmissionModel, "create", new_callable=AsyncMock) as m_create, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_get:

                m_val.return_value = q
                m_alloc.return_value = 1
                # First check returns None (simulating near-simultaneous check before Worker 1's commit)
                # Then Worker 2's insert raises IntegrityError because Worker 1 committed first!
                m_create.side_effect = IntegrityError("duplicate key value violates unique constraint idx_tech_subs_session_idempotency")
                m_get.side_effect = [None, existing_sub]

                sub, is_rep = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=sess_id,
                    question_id=q_id,
                    programming_language="python",
                    candidate_code=code,
                    idempotency_key=key,
                )

                assert is_rep is True
                assert sub.id == existing_sub.id
                assert sub.submission_number == 1

        run_async(_test())

    def test_02_concurrent_conflicting_payload_requests_integrity_error_rejected(self):
        """
        Simulates cross-worker race condition with CONFLICTING payloads:
        Worker 1 inserts with payload A.
        Worker 2 attempts insert with payload B under same key, getting IntegrityError.
        Worker 2 fetches existing record, detects payload hash mismatch, and raises ValueError (409 Conflict).
        """
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            key = "worker-conflict-key-2"
            q = make_test_question(sess_id, q_id)
            code_a = "def two_sum(): return 1"
            code_b = "def two_sum(): return 2"  # Conflicting payload!
            hash_a = TechnicalSubmissionService.compute_payload_hash(q_id, "python", code_a)

            existing_sub_a = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key=key,
                payload_hash=hash_a,
                candidate_code=code_a,
                programming_language="python",
                status=SubmissionStatus.GRADED.value,
            )

            with patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", new_callable=AsyncMock) as m_val, \
                 patch.object(TechnicalSubmissionService, "allocate_next_submission_number", new_callable=AsyncMock) as m_alloc, \
                 patch.object(TechnicalCodingSubmissionModel, "create", new_callable=AsyncMock) as m_create, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_get:

                m_val.return_value = q
                m_alloc.return_value = 1
                m_create.side_effect = IntegrityError("duplicate key value violates unique constraint")
                m_get.side_effect = [None, existing_sub_a]

                with pytest.raises(ValueError) as exc_info:
                    await TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=sess_id,
                        question_id=q_id,
                        programming_language="python",
                        candidate_code=code_b,
                        idempotency_key=key,
                    )

                assert "Idempotency conflict" in str(exc_info.value)

        run_async(_test())

    def test_03_duplicate_grading_prevention_on_active_in_progress(self):
        """
        Active in-progress submission (< STALE_SUBMISSION_TIMEOUT_SECONDS):
        Replay returns existing submission without re-invoking grade_submission.
        """
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            key = "active-key"
            code = "def solve(): pass"
            payload_hash = TechnicalSubmissionService.compute_payload_hash(q_id, "python", code)

            # Created 5 seconds ago (actively grading)
            sub_active = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key=key,
                payload_hash=payload_hash,
                candidate_code=code,
                programming_language="python",
                status=SubmissionStatus.RUNNING_TESTS.value,
                execution_status=ExecutionStatus.RUNNING.value,
                grading_status=GradingStatus.PENDING.value,
                submitted_at=datetime.now(timezone.utc) - timedelta(seconds=5),
            )

            mock_auth = {
                "valid": True,
                "status": "IN_PROGRESS",
                "session_id": "copilot-sess-1",
                "technical_session_id": str(sess_id),
                "question": {"id": str(q_id)},
            }

            req = CandidateSubmissionRequest(
                token="valid-token-12345",
                question_id=str(q_id),
                language="python",
                source_code=code,
                idempotency_key=key,
            )

            with patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_get, \
                 patch.object(DeterministicGradingService, "grade_submission", new_callable=AsyncMock) as m_grade:

                m_auth.return_value = mock_auth
                m_get.return_value = sub_active

                resp = await submit_candidate_code(req=req)
                assert resp.status == SubmissionStatus.RUNNING_TESTS.value
                # Grading service must NOT be called again
                assert not m_grade.called

        run_async(_test())

    def test_04_stale_in_progress_submission_triggers_recovery_grading(self):
        """
        Interrupted / crashed submission (> STALE_SUBMISSION_TIMEOUT_SECONDS):
        Worker died during tests 90 seconds ago.
        When candidate retries with same idempotency key, system detects staleness,
        triggers recovery grading on the existing record, updates status, and returns graded result.
        """
        async def _test():
            sess_id = uuid.uuid4()
            q_id = uuid.uuid4()
            key = "stale-key-1"
            code = "def solve(): pass"
            payload_hash = TechnicalSubmissionService.compute_payload_hash(q_id, "python", code)

            # Created 90 seconds ago (stale, process crashed)
            sub_stale = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                technical_session_id=sess_id,
                question_id=q_id,
                submission_number=1,
                idempotency_key=key,
                payload_hash=payload_hash,
                candidate_code=code,
                programming_language="python",
                status=SubmissionStatus.RUNNING_TESTS.value,
                execution_status=ExecutionStatus.RUNNING.value,
                grading_status=GradingStatus.PENDING.value,
                submitted_at=datetime.now(timezone.utc) - timedelta(seconds=90),
                test_cases_snapshot=[],
            )

            mock_auth = {
                "valid": True,
                "status": "IN_PROGRESS",
                "session_id": "copilot-sess-1",
                "technical_session_id": str(sess_id),
                "question": {"id": str(q_id)},
            }

            req = CandidateSubmissionRequest(
                token="valid-token-12345",
                question_id=str(q_id),
                language="python",
                source_code=code,
                idempotency_key=key,
            )

            async def fake_recovery_grade(sub_id):
                sub_stale.status = SubmissionStatus.GRADED.value
                sub_stale.execution_status = ExecutionStatus.SUCCESS.value
                sub_stale.grading_status = GradingStatus.PASSED.value
                sub_stale.deterministic_score = 100
                sub_stale.tests_total = 1
                sub_stale.tests_passed = 1
                sub_stale.graded_at = datetime.now(timezone.utc)

            with patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", new_callable=AsyncMock) as m_auth, \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as m_get, \
                 patch.object(DeterministicGradingService, "grade_submission", new_callable=AsyncMock) as m_grade, \
                 patch("services.copilot.src.technical_coding.submission_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock):

                m_auth.return_value = mock_auth
                m_get.return_value = sub_stale
                m_grade.side_effect = fake_recovery_grade

                with patch.object(sub_stale, "save", new_callable=AsyncMock):
                    resp = await submit_candidate_code(req=req)
                    # Must trigger recovery grading
                    assert m_grade.called
                    assert resp.status == SubmissionStatus.GRADED.value
                    assert resp.deterministic_score == 100

        run_async(_test())

    def test_05_recover_stale_submissions_sweeper(self):
        """
        Background sweeper: recovers orphaned submissions stuck in SUBMITTED or RUNNING_TESTS
        older than max_age_seconds, transitioning them safely to ERROR with diagnostics.
        """
        async def _test():
            cutoff_sub1 = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                status=SubmissionStatus.RUNNING_TESTS.value,
                created_at=datetime.now(timezone.utc) - timedelta(seconds=300),
            )
            cutoff_sub2 = TechnicalCodingSubmissionModel(
                id=uuid.uuid4(),
                status=SubmissionStatus.SUBMITTED.value,
                created_at=datetime.now(timezone.utc) - timedelta(seconds=200),
            )

            mock_filter = AsyncMock(return_value=[cutoff_sub1, cutoff_sub2])
            with patch.object(TechnicalCodingSubmissionModel, "filter", mock_filter):
                with patch.object(cutoff_sub1, "save", new_callable=AsyncMock), \
                     patch.object(cutoff_sub2, "save", new_callable=AsyncMock):

                    recovered_ids = await TechnicalSubmissionService.recover_stale_submissions(max_age_seconds=120)

                    assert len(recovered_ids) == 2
                    assert cutoff_sub1.status == SubmissionStatus.ERROR.value
                    assert cutoff_sub1.execution_status == ExecutionStatus.ERROR.value
                    assert cutoff_sub2.status == SubmissionStatus.ERROR.value
                    assert "interrupted by a system restart" in cutoff_sub1.error_details

        run_async(_test())

    def test_06_concurrent_submission_numbering_atomic_transaction(self):
        """
        Validates that allocate_next_submission_number uses select_for_update
        and respects the transactional connection passed into it.
        """
        async def _test():
            q_id = uuid.uuid4()
            mock_conn = MagicMock()
            q = make_test_question(uuid.uuid4(), q_id)
            latest_sub = TechnicalCodingSubmissionModel(submission_number=3)

            with patch.object(TechnicalCodingQuestionModel, "filter") as m_q_filter, \
                 patch.object(TechnicalCodingSubmissionModel, "filter") as m_s_filter:

                m_q_query = MagicMock()
                m_q_query.select_for_update.return_value.using_db.return_value.first = AsyncMock(return_value=q)
                m_q_filter.return_value = m_q_query

                m_s_query = MagicMock()
                m_s_query.order_by.return_value.using_db.return_value.first = AsyncMock(return_value=latest_sub)
                m_s_filter.return_value = m_s_query

                next_num = await TechnicalSubmissionService.allocate_next_submission_number(q_id, conn=mock_conn)
                assert next_num == 4
                m_q_query.select_for_update.assert_called_once()
                m_q_query.select_for_update.return_value.using_db.assert_called_once_with(mock_conn)

        run_async(_test())

    def test_07_process_local_limiter_vs_cross_worker_db_constraint(self):
        """
        Audits the process-local rate limiter versus cross-worker database uniqueness:
        Confirms that in-memory rate limiter protects single-worker event loops,
        while PostgreSQL unique constraints (idx_tech_subs_session_idempotency & idx_tech_subs_question_seq)
        provide the authoritative cross-worker multi-process integrity boundary.
        """
        from services.copilot.src.technical_coding.rate_limiter import CandidateSubmissionRateLimiter
        limiter = CandidateSubmissionRateLimiter(max_runs_per_hour=20, window_seconds=3600)
        sess_key = "session-100"

        # Worker 1 acquires slot
        assert limiter.acquire_slot(sess_key) is True
        # In same process, subsequent acquire is blocked
        assert limiter.acquire_slot(sess_key) is False

        # In a separate process, an unshared limiter instance would acquire slot:
        worker_2_limiter = CandidateSubmissionRateLimiter(max_runs_per_hour=20, window_seconds=3600)
        assert worker_2_limiter.acquire_slot(sess_key) is True

        # Therefore, cross-worker safety relies strictly on PostgreSQL row-level locks
        # and unique constraints (idx_tech_subs_session_idempotency, idx_tech_subs_question_seq),
        # not on process-local memory.
        limiter.release_slot(sess_key)
        assert limiter.acquire_slot(sess_key) is True
        limiter.release_slot(sess_key)
