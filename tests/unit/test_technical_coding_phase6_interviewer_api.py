"""
Unit Tests for Phase 6B.4 Sub-Phase 6B.4.5:
Interviewer Evaluation APIs & Real-Time WebSocket Delivery.

Verifies all 16 core requirements:
HTTP APIs:
1. Interviewer successfully retrieves a completed evaluation.
2. Interviewer retrieves a pending evaluation.
3. Interviewer retrieves a failed evaluation.
4. Unauthorized user cannot retrieve an evaluation (401).
5. Interviewer cannot access another interviewer's submission (403).
6. Candidate cannot retrieve interviewer-only feedback.
7. Invalid submission ID is handled correctly (404).
8. Triggering evaluation does not create duplicate work (idempotent).
9. Triggering evaluation for an ungraded submission is rejected (400).
10. Session summary counts and averages are correct, with question ownership validation.

WebSocket:
11. Authorized interviewer receives evaluation status events.
12. Candidate does not receive interviewer-only evaluation events.
13. Unauthorized WebSocket subscription is rejected (4001/4003).
14. Disconnected interviewer does not interrupt evaluation processing.
15. Completed event is sent only after successful database persistence.
16. Failed event contains safe error information.
"""

import uuid
import json
import asyncio
import time
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List
from unittest.mock import AsyncMock, patch, MagicMock
import pytest
from fastapi import HTTPException

from services.copilot.src.core.config import Settings
from services.copilot.src.models.copilot import CopilotSessionModel
from services.auth.src.models.user import UserModel
from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    EvaluationStatus,
    RubricDimension,
    DEFAULT_RUBRIC_WEIGHTS,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.schemas import (
    QualitativeEvaluationResponse,
    EvaluationTriggerRequest,
    SessionEvaluationSummaryResponse,
)
from services.copilot.src.technical_coding.evaluation_service import (
    TechnicalEvaluationService,
)
from services.copilot.src.technical_coding.ws_manager import (
    TechnicalCodingWSManager,
    technical_ws_manager,
)
from services.copilot.src.router import (
    get_submission_qualitative_evaluation,
    trigger_submission_qualitative_evaluation,
    get_session_evaluations_summary,
    interviewer_technical_coding_websocket,
)


def run_async(coro):
    """Synchronous runner for async unit test coroutines."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


# =============================================================================
# Mock Data Factories
# =============================================================================

def make_test_user(user_id: Optional[uuid.UUID] = None, email: str = "interviewer@company.com", role: str = "INTERVIEWER"):
    uid = user_id or uuid.uuid4()
    user = MagicMock()
    user.id = uid
    user.email = email
    user.role = role
    user.is_active = True
    return user


def make_test_parent_session(session_id: Optional[uuid.UUID] = None, user_id: Optional[uuid.UUID] = None, email: str = "interviewer@company.com"):
    sid = session_id or uuid.uuid4()
    parent = MagicMock()
    parent.session_id = sid
    parent.user_id = user_id or uuid.uuid4()
    parent.organizer_email = email
    parent.technical_coding_enabled = True
    return parent


def make_test_submission(sub_id: Optional[uuid.UUID] = None, tech_sess_id: Optional[uuid.UUID] = None, q_id: Optional[uuid.UUID] = None, status: str = "GRADED"):
    sid = sub_id or uuid.uuid4()
    ts_id = tech_sess_id or uuid.uuid4()
    qid = q_id or uuid.uuid4()
    sub = MagicMock()
    sub.id = sid
    sub.technical_session_id = ts_id
    sub._technical_session_id = ts_id
    sub.question_id = qid
    sub._question_id = qid
    sub.submission_number = 1
    sub.status = status
    sub.deterministic_score = 100 if status == "GRADED" else None
    return sub


def make_test_evaluation(
    sub_id: uuid.UUID,
    eval_id: Optional[uuid.UUID] = None,
    status: str = "COMPLETED",
    score: int = 8,
    error_message: Optional[str] = None,
):
    eid = eval_id or uuid.uuid4()
    ev = MagicMock()
    ev.id = eid
    ev.submission_id = sub_id
    ev._submission_id = sub_id
    ev.status = status
    ev.code_quality_score = 8 if status == "COMPLETED" else None
    ev.problem_solving_score = 9 if status == "COMPLETED" else None
    ev.algorithmic_efficiency_score = 8 if status == "COMPLETED" else None
    ev.edge_case_awareness_score = None
    ev.overall_qualitative_score = score if status == "COMPLETED" else None
    ev.feedback = "Good candidate solution." if status == "COMPLETED" else None
    ev.strengths = ["Optimal hash map approach"] if status == "COMPLETED" else []
    ev.improvement_areas = ["Add docstrings"] if status == "COMPLETED" else []
    ev.complexity_analysis = {"time_complexity": {"expected": "O(N)", "estimated": "O(N)"}} if status == "COMPLETED" else {}
    ev.evaluation_data = {
        "dimensions": {
            "code_quality": {"score": 8, "explanation": "Clean."},
            "space_complexity": {"score": 8, "expected": "O(N)", "estimated": "O(N)"},
        },
        "overall_assessment": {"weaknesses": ["Minor naming quirks"]},
        "retry_count": 0,
        "retry_eligible": True,
    }
    ev.token_usage = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
    ev.duration_ms = 450
    ev.error_message = error_message
    ev.evaluated_at = datetime.now(timezone.utc)
    ev.created_at = datetime.now(timezone.utc)
    return ev


# =============================================================================
# Test Suite: Sub-Phase 6B.4.5 Interviewer Evaluation APIs & WebSockets
# =============================================================================

class TestInterviewerEvaluationAPIs:
    """Verifies all HTTP endpoints for interviewer evaluation retrieval, trigger, and summary."""

    def test_01_interviewer_retrieves_completed_evaluation(self):
        """Req 1: Authorized interviewer successfully retrieves a completed evaluation."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            eval_rec = make_test_evaluation(sub.id, status=EvaluationStatus.COMPLETED.value, score=8)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_rec)):

                res = await get_submission_qualitative_evaluation(
                    session_id=str(parent.session_id),
                    submission_id=str(sub.id),
                    current_user=user,
                )

                assert isinstance(res, QualitativeEvaluationResponse)
                assert res.status == EvaluationStatus.COMPLETED.value
                assert res.overall_qualitative_score == 8
                assert res.code_quality_score == 8
                assert res.space_complexity_score == 8
                assert res.feedback == "Good candidate solution."
                assert "Optimal hash map approach" in res.strengths
                assert "Minor naming quirks" in res.weaknesses

        run_async(_test())

    def test_02_interviewer_retrieves_pending_evaluation(self):
        """Req 2: Interviewer retrieves a pending evaluation without waiting or failing."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            eval_rec = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_rec)):

                res = await get_submission_qualitative_evaluation(
                    session_id=str(parent.session_id),
                    submission_id=str(sub.id),
                    current_user=user,
                )

                assert res.status == EvaluationStatus.PENDING.value
                assert res.overall_qualitative_score is None

        run_async(_test())

    def test_03_interviewer_retrieves_failed_evaluation(self):
        """Req 3: Interviewer retrieves a failed evaluation with safe error information."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            eval_rec = make_test_evaluation(sub.id, status=EvaluationStatus.FAILED.value, error_message="LLM provider rate limit exceeded")

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_rec)):

                res = await get_submission_qualitative_evaluation(
                    session_id=str(parent.session_id),
                    submission_id=str(sub.id),
                    current_user=user,
                )

                assert res.status == EvaluationStatus.FAILED.value
                assert "rate limit exceeded" in res.error_message

        run_async(_test())

    def test_04_unauthorized_user_cannot_retrieve_evaluation(self):
        """Req 4: Unauthenticated or missing credentials rejected via get_current_user."""
        from services.auth.src.deps import get_current_user
        async def _test():
            with pytest.raises(HTTPException) as exc_info:
                await get_current_user(None)
            assert exc_info.value.status_code == 401

        run_async(_test())

    def test_05_interviewer_cannot_access_another_interviewers_submission(self):
        """Req 5: Interviewer B receives 403 when trying to access Interviewer A's session."""
        async def _test():
            user_a = make_test_user(email="owner@company.com")
            user_b = make_test_user(email="other@company.com")
            parent = make_test_parent_session(user_id=user_a.id, email=user_a.email)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)):
                with pytest.raises(HTTPException) as exc_info:
                    await get_submission_qualitative_evaluation(
                        session_id=str(parent.session_id),
                        submission_id=str(uuid.uuid4()),
                        current_user=user_b,
                    )
                assert exc_info.value.status_code == 403
                assert "permission to view" in exc_info.value.detail.lower()

        run_async(_test())

    def test_06_candidate_token_cannot_access_interviewer_endpoint(self):
        """Req 6: Candidate access token cannot authenticate against interviewer endpoints."""
        from services.auth.src.deps import get_current_user
        from fastapi.security import HTTPAuthorizationCredentials
        async def _test():
            raw_candidate_token = "cand_sec_" + "a" * 64
            creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw_candidate_token)
            with pytest.raises(HTTPException) as exc_info:
                await get_current_user(creds)
            assert exc_info.value.status_code == 401

        run_async(_test())

    def test_07_invalid_submission_id_handled(self):
        """Req 7: Malformed or non-existent submission ID returns 404."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())

            # 1. Malformed UUID format
            with pytest.raises(HTTPException) as exc_info:
                await get_submission_qualitative_evaluation(
                    session_id=str(parent.session_id),
                    submission_id="not-a-valid-uuid",
                    current_user=user,
                )
            assert exc_info.value.status_code == 404

            # 2. Submission not found in session
            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=None)):

                with pytest.raises(HTTPException) as exc_info2:
                    await get_submission_qualitative_evaluation(
                        session_id=str(parent.session_id),
                        submission_id=str(uuid.uuid4()),
                        current_user=user,
                    )
                assert exc_info2.value.status_code == 404
                assert "not found in this session" in exc_info2.value.detail

        run_async(_test())

    def test_08_triggering_evaluation_idempotent_no_duplicate_work(self):
        """Req 8: Triggering evaluation for completed submission returns existing evaluation without re-dispatching."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            eval_rec = make_test_evaluation(sub.id, status=EvaluationStatus.COMPLETED.value, score=8)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_rec)), \
                 patch.object(TechnicalEvaluationService, "dispatch_evaluation", AsyncMock()) as mock_dispatch:

                res = await trigger_submission_qualitative_evaluation(
                    session_id=str(parent.session_id),
                    submission_id=str(sub.id),
                    current_user=user,
                )

                assert res.status == EvaluationStatus.COMPLETED.value
                assert not mock_dispatch.called

        run_async(_test())

    def test_09_triggering_evaluation_for_ungraded_submission_rejected(self):
        """Req 9: Triggering evaluation for submission that is not GRADED returns 400."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub_running = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.RUNNING_TESTS.value)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub_running)):

                with pytest.raises(HTTPException) as exc_info:
                    await trigger_submission_qualitative_evaluation(
                        session_id=str(parent.session_id),
                        submission_id=str(sub_running.id),
                        current_user=user,
                    )
                assert exc_info.value.status_code == 400
                assert "Only successfully GRADED submissions" in exc_info.value.detail

        run_async(_test())

    def test_09b_triggering_evaluation_with_weight_overrides_rejected(self):
        """Req 1 / User Correction 1: Rubric weight overrides are rejected with 400."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            req = EvaluationTriggerRequest(rubric_weights={
                "code_quality": 0.25,
                "problem_solving": 0.30,
                "time_complexity": 0.15,
                "space_complexity": 0.15,
                "best_practices": 0.15,
            })

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)),                  patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)):
                with pytest.raises(HTTPException) as exc_info:
                    await trigger_submission_qualitative_evaluation(
                        session_id=str(parent.session_id),
                        submission_id=str(sub.id),
                        req=req,
                        current_user=user,
                    )
                assert exc_info.value.status_code == 400
                assert "Rubric weight overrides are not permitted" in exc_info.value.detail

        run_async(_test())

    def test_10_session_evaluations_summary_counts_and_averages(self):
        """Req 10: Session summary calculates aggregate counts and averages correctly with question ownership."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            qid = uuid.uuid4()

            sub1_id = uuid.uuid4()
            sub2_id = uuid.uuid4()
            sub3_id = uuid.uuid4()

            mock_subs = [
                {"id": sub1_id, "submission_number": 1, "status": "GRADED", "deterministic_score": 100},
                {"id": sub2_id, "submission_number": 2, "status": "GRADED", "deterministic_score": 80},
                {"id": sub3_id, "submission_number": 3, "status": "ERROR", "deterministic_score": None},
            ]

            mock_evals = [
                {"submission_id": sub1_id, "status": "COMPLETED", "overall_qualitative_score": 8, "evaluated_at": datetime.now(timezone.utc)},
                {"submission_id": sub2_id, "status": "COMPLETED", "overall_qualitative_score": 10, "evaluated_at": datetime.now(timezone.utc)},
                {"submission_id": sub3_id, "status": "FAILED", "overall_qualitative_score": None, "evaluated_at": None},
            ]

            # 1. Question ownership validation failure
            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingQuestionModel, "filter") as mock_q_filter:

                mock_q_filter.return_value.exists = AsyncMock(return_value=False)
                with pytest.raises(HTTPException) as exc_info:
                    await get_session_evaluations_summary(
                        session_id=str(parent.session_id),
                        question_id=str(qid),
                        current_user=user,
                    )
                assert exc_info.value.status_code == 404
                assert "Question" in exc_info.value.detail and "not found" in exc_info.value.detail

            # 2. Successful summary aggregation
            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingQuestionModel, "filter") as mock_q_filter, \
                 patch.object(TechnicalCodingSubmissionModel, "filter") as mock_sub_filter, \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_eval_filter:

                mock_q_filter.return_value.exists = AsyncMock(return_value=True)

                mock_sub_qs = MagicMock()
                mock_sub_qs.filter = MagicMock(return_value=mock_sub_qs)
                mock_sub_qs.order_by = MagicMock(return_value=mock_sub_qs)
                mock_sub_qs.values = AsyncMock(return_value=mock_subs)
                mock_sub_filter.return_value = mock_sub_qs

                mock_eval_qs = MagicMock()
                mock_eval_qs.values = AsyncMock(return_value=mock_evals)
                mock_eval_filter.return_value = mock_eval_qs

                summary = await get_session_evaluations_summary(
                    session_id=str(parent.session_id),
                    question_id=str(qid),
                    current_user=user,
                )

                assert isinstance(summary, SessionEvaluationSummaryResponse)
                assert summary.total_submissions == 3
                assert summary.completed_evaluations == 2
                assert summary.failed_evaluations == 1
                assert summary.average_qualitative_score == 9.0
                assert len(summary.submissions) == 3

        run_async(_test())

    def test_10b_session_evaluations_summary_preserves_two_decimal_calculated_score_and_legacy_fallback(self):
        """Phase 2.3.14.1: Uses evaluation_data['calculated_score'] with 2-decimal precision, falls back for legacy records, and excludes pending/failed."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())

            sub1_id = uuid.uuid4()
            sub2_id = uuid.uuid4()
            sub3_id = uuid.uuid4()
            sub4_id = uuid.uuid4()

            mock_subs = [
                {"id": sub1_id, "submission_number": 1, "status": "GRADED", "deterministic_score": 100},
                {"id": sub2_id, "submission_number": 2, "status": "GRADED", "deterministic_score": 80},
                {"id": sub3_id, "submission_number": 3, "status": "GRADED", "deterministic_score": 60},
                {"id": sub4_id, "submission_number": 4, "status": "ERROR", "deterministic_score": None},
            ]

            mock_evals = [
                {
                    "submission_id": sub1_id,
                    "status": "COMPLETED",
                    "overall_qualitative_score": 9,
                    "evaluation_data": {"calculated_score": 8.55},
                    "evaluated_at": datetime.now(timezone.utc),
                },
                {
                    "submission_id": sub2_id,
                    "status": "COMPLETED",
                    "overall_qualitative_score": 7,  # legacy record without calculated_score
                    "evaluation_data": {},
                    "evaluated_at": datetime.now(timezone.utc),
                },
                {
                    "submission_id": sub3_id,
                    "status": "PENDING",
                    "overall_qualitative_score": None,
                    "evaluation_data": {},
                    "evaluated_at": None,
                },
                {
                    "submission_id": sub4_id,
                    "status": "FAILED",
                    "overall_qualitative_score": None,
                    "evaluation_data": {},
                    "evaluated_at": None,
                },
            ]

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)), \
                 patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)), \
                 patch.object(TechnicalCodingSubmissionModel, "filter") as mock_sub_filter, \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_eval_filter:

                mock_sub_qs = MagicMock()
                mock_sub_qs.order_by = MagicMock(return_value=mock_sub_qs)
                mock_sub_qs.values = AsyncMock(return_value=mock_subs)
                mock_sub_filter.return_value = mock_sub_qs

                mock_eval_qs = MagicMock()
                mock_eval_qs.values = AsyncMock(return_value=mock_evals)
                mock_eval_filter.return_value = mock_eval_qs

                summary = await get_session_evaluations_summary(
                    session_id=str(parent.session_id),
                    question_id=None,
                    current_user=user,
                )

                assert summary.completed_evaluations == 2
                assert summary.pending_evaluations == 1
                assert summary.failed_evaluations == 1
                assert summary.submissions[0].overall_qualitative_score == 8.55
                assert summary.submissions[1].overall_qualitative_score == 7.0
                assert summary.submissions[2].overall_qualitative_score is None
                assert summary.submissions[3].overall_qualitative_score is None
                # (8.55 + 7.0) / 2 = 7.775 -> rounded to 2 decimal places: 7.78
                assert summary.average_qualitative_score == 7.78

        run_async(_test())


# =============================================================================
# Test Suite: Sub-Phase 6B.4.5 WebSocket Real-Time Evaluation Delivery
# =============================================================================


    # =========================================================================
    # Phase 6B.4.5 Security and Correctness Audit Tests
    # =========================================================================

    def test_17_ws_auth_missing_auth_timeout_rejected(self):
        """Audit 1: Missing first-message auth before timeout closes WebSocket with 4001."""
        async def _test():
            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            mock_ws.receive_text = AsyncMock(side_effect=asyncio.TimeoutError())
            mock_ws.close = AsyncMock()

            with patch.object(technical_ws_manager, "register_interviewer", AsyncMock()) as mock_reg:
                await interviewer_technical_coding_websocket(
                    websocket=mock_ws,
                    session_id=str(uuid.uuid4()),
                )
                assert mock_ws.close.called
                assert mock_ws.close.call_args[1]["code"] == 4001
                assert "Authentication timed out" in mock_ws.close.call_args[1]["reason"]
                assert not mock_reg.called

        run_async(_test())

    def test_18_ws_auth_candidate_token_rejected(self):
        """Audit 1: Candidate access token provided as JWT payload is rejected with 4001."""
        async def _test():
            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            mock_ws.receive_text = AsyncMock(return_value=json.dumps({"type": "authenticate", "token": "cand_access_token_xyz"}))
            mock_ws.close = AsyncMock()

            with patch("services.auth.src.security.decode_access_token", side_effect=Exception("Invalid JWT signature")),                  patch.object(technical_ws_manager, "register_interviewer", AsyncMock()) as mock_reg:
                await interviewer_technical_coding_websocket(
                    websocket=mock_ws,
                    session_id=str(uuid.uuid4()),
                )
                assert mock_ws.close.called
                assert mock_ws.close.call_args[1]["code"] == 4001
                assert not mock_reg.called

        run_async(_test())

    def test_19_ws_auth_cross_interviewer_access_rejected(self):
        """Audit 1: Valid JWT of another interviewer attempting to access session is rejected with 4003."""
        async def _test():
            interviewer_b = make_test_user(user_id=uuid.uuid4(), email="other@company.com")
            parent_a = make_test_parent_session(user_id=uuid.uuid4(), email="owner@company.com")

            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            mock_ws.receive_text = AsyncMock(return_value=json.dumps({"type": "authenticate", "token": "valid_token_b"}))
            mock_ws.close = AsyncMock()

            with patch("services.auth.src.security.decode_access_token", return_value={"sub": str(interviewer_b.id)}),                  patch.object(UserModel, "get_or_none", AsyncMock(return_value=interviewer_b)),                  patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent_a)),                  patch.object(technical_ws_manager, "register_interviewer", AsyncMock()) as mock_reg:
                await interviewer_technical_coding_websocket(
                    websocket=mock_ws,
                    session_id=str(parent_a.session_id),
                )
                assert mock_ws.close.called
                assert mock_ws.close.call_args[1]["code"] == 4003
                assert "Forbidden" in mock_ws.close.call_args[1]["reason"]
                assert not mock_reg.called

        run_async(_test())

    def test_20_ws_auth_nonexistent_session_rejected(self):
        """Audit 1: Valid JWT connecting to nonexistent session is closed with 4004."""
        async def _test():
            user = make_test_user()
            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            mock_ws.receive_text = AsyncMock(return_value=json.dumps({"type": "authenticate", "token": "valid_token"}))
            mock_ws.close = AsyncMock()

            with patch("services.auth.src.security.decode_access_token", return_value={"sub": str(user.id)}),                  patch.object(UserModel, "get_or_none", AsyncMock(return_value=user)),                  patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=None)),                  patch.object(technical_ws_manager, "register_interviewer", AsyncMock()) as mock_reg:
                await interviewer_technical_coding_websocket(
                    websocket=mock_ws,
                    session_id=str(uuid.uuid4()),
                )
                assert mock_ws.close.called
                assert mock_ws.close.call_args[1]["code"] == 4004
                assert not mock_reg.called

        run_async(_test())

    def test_21_ws_registration_and_cleanup_verified(self):
        """Audit 1: Verified socket registration on connect and guaranteed unregister on disconnect."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            sid_str = str(parent.session_id)

            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            # First send auth, then disconnect
            mock_ws.receive_text = AsyncMock(side_effect=[
                json.dumps({"type": "authenticate", "token": "valid_token"}),
                Exception("WebSocketDisconnect"),
            ])
            mock_ws.send_text = AsyncMock()

            real_mgr = TechnicalCodingWSManager()
            with patch("services.auth.src.security.decode_access_token", return_value={"sub": str(user.id)}),                  patch.object(UserModel, "get_or_none", AsyncMock(return_value=user)),                  patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)),                  patch("services.copilot.src.router.technical_ws_manager", real_mgr):
                await interviewer_technical_coding_websocket(
                    websocket=mock_ws,
                    session_id=sid_str,
                )
                # After disconnect, socket must be cleaned up
                assert mock_ws not in real_mgr.interviewer_sockets.get(sid_str, set())

        run_async(_test())

    def test_22_cross_session_submission_retrieval_rejected_404(self):
        """Audit 2: Accessing valid submission belonging to a different session returns 404."""
        async def _test():
            user = make_test_user()
            parent_a = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess_a = MagicMock(id=uuid.uuid4())
            # submission_b belongs to tech_sess_b, NOT tech_sess_a
            tech_sess_b_id = uuid.uuid4()
            sub_b = make_test_submission(tech_sess_id=tech_sess_b_id)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent_a)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess_a)),                  patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=None)):
                # Router filters by (id=sub_b.id, technical_session=tech_sess_a) -> None
                with pytest.raises(HTTPException) as exc_info:
                    await get_submission_qualitative_evaluation(
                        session_id=str(parent_a.session_id),
                        submission_id=str(sub_b.id),
                        current_user=user,
                    )
                assert exc_info.value.status_code == 404
                assert "not found in this session" in exc_info.value.detail

        run_async(_test())

    def test_23_cross_session_submission_trigger_rejected_404(self):
        """Audit 2: Triggering evaluation for submission belonging to another session returns 404."""
        async def _test():
            user = make_test_user()
            parent_a = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess_a = MagicMock(id=uuid.uuid4())
            sub_b_id = uuid.uuid4()

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent_a)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess_a)),                  patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=None)):
                with pytest.raises(HTTPException) as exc_info:
                    await trigger_submission_qualitative_evaluation(
                        session_id=str(parent_a.session_id),
                        submission_id=str(sub_b_id),
                        req=None,
                        current_user=user,
                    )
                assert exc_info.value.status_code == 404
                assert "not found in this session" in exc_info.value.detail

        run_async(_test())

    def test_24_summary_endpoint_cross_session_question_rejected_404(self):
        """Audit 2: Question filter with question from another session returns 404."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            foreign_qid = uuid.uuid4()

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)),                  patch.object(TechnicalCodingQuestionModel, "filter", MagicMock(return_value=MagicMock(exists=AsyncMock(return_value=False)))):
                with pytest.raises(HTTPException) as exc_info:
                    await get_session_evaluations_summary(
                        session_id=str(parent.session_id),
                        question_id=str(foreign_qid),
                        current_user=user,
                    )
                assert exc_info.value.status_code == 404
                assert "not found in this session" in exc_info.value.detail

        run_async(_test())

    def test_25_admin_user_can_access_any_session_evaluation(self):
        """Audit 2: Admin user is authorized across all sessions per application rules."""
        async def _test():
            admin_user = make_test_user(role="ADMIN")
            # Session owned by a regular user
            parent = make_test_parent_session(user_id=uuid.uuid4(), email="other@company.com")
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id)
            eval_record = make_test_evaluation(sub.id)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)),                  patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)),                  patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_record)):
                resp = await get_submission_qualitative_evaluation(
                    session_id=str(parent.session_id),
                    submission_id=str(sub.id),
                    current_user=admin_user,
                )
                assert resp.id == str(eval_record.id)
                assert resp.status == EvaluationStatus.COMPLETED.value

        run_async(_test())

    def test_26_failed_db_update_produces_no_broadcast_event(self):
        """Audit 3: When database update fails or claimed_count is 0, no WebSocket event is emitted."""
        async def _test():
            eval_svc = TechnicalEvaluationService()
            sub = make_test_submission(status="GRADED")
            eval_rec = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_rec, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_rec)), \
                 patch.object(TechnicalCodingEvaluationModel, "filter", MagicMock(return_value=MagicMock(update=AsyncMock(return_value=0)))), \
                 patch.object(eval_svc, "_safe_broadcast_event", AsyncMock()) as mock_bcast:
                # Attempt to evaluate - lease claim contested (update returns 0)
                await eval_svc.evaluate_submission(sub.id)
                # Verify running event was NEVER broadcast
                assert not mock_bcast.called

        run_async(_test())

    def test_27_stale_worker_losing_lease_cannot_persist_or_emit_events(self):
        """Audit 3: Stale worker whose lease was reclaimed returns 0 on update and emits zero events."""
        async def _test():
            eval_svc = TechnicalEvaluationService()
            sub = make_test_submission(status="GRADED")
            sub.question_snapshot = {"title": "Problem", "description": "Desc"}
            sub.source_code = "def solve(): pass"
            sub.language = "python"
            sub.execution_contract = "standard_io"
            sub.error_details = None
            eval_rec = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            # Claim lease succeeds (update returns 1)
            # Completion update returns 0 (lease expired/reclaimed)
            update_mock = AsyncMock(side_effect=[1, 0])

            mock_llm_json = {
                "dimensions": {
                    "code_quality": {"score": 8, "evidence": "Good", "explanation": "Clean."},
                    "problem_solving": {"score": 8, "evidence": "Good", "explanation": "Clean."},
                    "time_complexity": {"score": 8, "expected": "O(1)", "estimated": "O(1)", "complexity_bottlenecks": "None", "explanation": "Clean."},
                    "space_complexity": {"score": 8, "expected": "O(1)", "estimated": "O(1)", "space_hotspots": "None", "explanation": "Clean."},
                    "best_practices": {"score": 8, "evidence": "Good", "explanation": "Clean."},
                },
                "overall_assessment": {
                    "strengths": ["Clean code"],
                    "weaknesses": [],
                    "improvement_areas": [],
                    "interviewer_feedback": "Solid",
                }
            }
            mock_choice = MagicMock()
            mock_choice.message.content = json.dumps(mock_llm_json)
            mock_completion = MagicMock()
            mock_completion.choices = [mock_choice]
            mock_completion.usage = MagicMock(prompt_tokens=10, completion_tokens=10, total_tokens=20)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_rec, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_rec)), \
                 patch.object(TechnicalCodingEvaluationModel, "filter", MagicMock(return_value=MagicMock(update=update_mock))), \
                 patch.object(eval_svc.client.chat.completions, "create", AsyncMock(return_value=mock_completion)), \
                 patch.object(eval_svc, "_safe_broadcast_event", AsyncMock()) as mock_bcast:
                res = await eval_svc.evaluate_submission(sub.id)
                # Completed event must NOT be emitted because completed_count was 0
                completed_events = [c for c in mock_bcast.call_args_list if c[1].get("event_type") == "technical_evaluation.completed"]
                assert len(completed_events) == 0

        run_async(_test())

    def test_28_unexpected_fields_in_trigger_payload_rejected(self):
        """Audit 4: Extra unexpected fields in trigger payload are strictly rejected."""
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            EvaluationTriggerRequest.model_validate({"unexpected_custom_field": "disallowed_value"})

    def test_29_permanent_failure_cannot_be_retriggered(self):
        """Audit 4: Permanently failed evaluations cannot be retriggered (400)."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            eval_failed = make_test_evaluation(sub.id, status=EvaluationStatus.FAILED.value)
            eval_failed.evaluation_data = {"retry_eligible": False, "retry_count": 1}

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)),                  patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)),                  patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_failed)):
                with pytest.raises(HTTPException) as exc_info:
                    await trigger_submission_qualitative_evaluation(
                        session_id=str(parent.session_id),
                        submission_id=str(sub.id),
                        req=None,
                        current_user=user,
                    )
                assert exc_info.value.status_code == 400
                assert "permanently" in exc_info.value.detail

        run_async(_test())

    def test_30_exhausted_retries_cannot_be_retriggered(self):
        """Audit 4: Evaluations that exhausted MAX_EVALUATION_RETRIES cannot be retriggered (400)."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            eval_failed = make_test_evaluation(sub.id, status=EvaluationStatus.FAILED.value)
            eval_failed.evaluation_data = {"retry_eligible": True, "retry_count": Settings.MAX_EVALUATION_RETRIES}

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)),                  patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)),                  patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_failed)):
                with pytest.raises(HTTPException) as exc_info:
                    await trigger_submission_qualitative_evaluation(
                        session_id=str(parent.session_id),
                        submission_id=str(sub.id),
                        req=None,
                        current_user=user,
                    )
                assert exc_info.value.status_code == 400
                assert "maximum retry limit" in exc_info.value.detail

        run_async(_test())

    def test_31_active_running_lease_cannot_be_overridden(self):
        """Audit 4: Active RUNNING lease returns existing evaluation immediately without re-dispatching."""
        async def _test():
            user = make_test_user()
            parent = make_test_parent_session(user_id=user.id, email=user.email)
            tech_sess = MagicMock(id=uuid.uuid4())
            sub = make_test_submission(tech_sess_id=tech_sess.id, status=SubmissionStatus.GRADED.value)
            eval_running = make_test_evaluation(sub.id, status=EvaluationStatus.RUNNING.value)

            with patch.object(CopilotSessionModel, "get_or_none", AsyncMock(return_value=parent)),                  patch.object(TechnicalCodingSessionModel, "get_or_none", AsyncMock(return_value=tech_sess)),                  patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)),                  patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_running)),                  patch.object(TechnicalEvaluationService, "evaluate_submission", AsyncMock()) as mock_eval:
                resp = await trigger_submission_qualitative_evaluation(
                    session_id=str(parent.session_id),
                    submission_id=str(sub.id),
                    req=None,
                    current_user=user,
                )
                assert resp.status == EvaluationStatus.RUNNING.value
                assert not mock_eval.called

        run_async(_test())

class TestWebSocketEvaluationDelivery:
    """Verifies interviewer WebSocket event push, candidate isolation, and lease safety."""

    def test_11_authorized_interviewer_receives_status_events(self):
        """Req 11: Authorized interviewer receives evaluation status events."""
        async def _test():
            ws_manager = TechnicalCodingWSManager()
            mock_ws = AsyncMock()
            mock_ws.send_text = AsyncMock()
            session_id = "test-session-uuid-11"

            await ws_manager.register_interviewer(session_id, mock_ws)

            # Broadcast completed evaluation event
            payload = {
                "submission_id": "sub-123",
                "evaluation_id": "eval-123",
                "status": "COMPLETED",
                "overall_qualitative_score": 9,
            }
            await ws_manager.broadcast_event(
                session_id=session_id,
                event_type="technical_evaluation.completed",
                interviewer_payload=payload,
                candidate_payload=None,
            )

            assert mock_ws.send_text.called
            sent_raw = mock_ws.send_text.call_args[0][0]
            sent_obj = json.loads(sent_raw)
            assert sent_obj["type"] == "technical_evaluation.completed"
            assert sent_obj["data"]["overall_qualitative_score"] == 9
            assert sent_obj["session_id"] == session_id

        run_async(_test())

    def test_12_candidate_does_not_receive_interviewer_evaluation_events(self):
        """Req 12: Candidate connection does NOT receive interviewer-only evaluation events."""
        async def _test():
            ws_manager = TechnicalCodingWSManager()
            mock_cand_ws = AsyncMock()
            mock_cand_ws.send_text = AsyncMock()
            session_id = "test-session-uuid-12"

            await ws_manager.register_candidate(session_id, mock_cand_ws)

            # Broadcast evaluation event with candidate_payload=None
            await ws_manager.broadcast_event(
                session_id=session_id,
                event_type="technical_evaluation.completed",
                interviewer_payload={"overall_qualitative_score": 9},
                candidate_payload=None,
            )

            # Candidate socket must receive ZERO calls
            assert not mock_cand_ws.send_text.called

        run_async(_test())

    def test_13_unauthorized_websocket_subscription_rejected(self):
        """Req 13: Unauthorized interviewer or candidate token rejected on interviewer WebSocket."""
        async def _test():
            mock_ws = AsyncMock()
            mock_ws.accept = AsyncMock()
            mock_ws.receive_text = AsyncMock(return_value=json.dumps({"type": "authenticate", "token": "invalid-token"}))
            mock_ws.close = AsyncMock()

            # Invalid JWT token
            with patch("services.auth.src.security.decode_access_token", side_effect=Exception("Invalid signature")):
                await interviewer_technical_coding_websocket(
                    websocket=mock_ws,
                    session_id=str(uuid.uuid4()),
                )
                assert mock_ws.close.called
                assert mock_ws.close.call_args[1]["code"] in (4001, 4003)

        run_async(_test())

    def test_14_disconnected_interviewer_does_not_interrupt_evaluation(self):
        """Req 14: Disconnected interviewer does not interrupt evaluation processing."""
        async def _test():
            ws_manager = TechnicalCodingWSManager()
            broken_ws = AsyncMock()
            broken_ws.send_text = AsyncMock(side_effect=Exception("Connection reset by peer"))
            session_id = "test-session-uuid-14"

            await ws_manager.register_interviewer(session_id, broken_ws)

            # Should not raise exception
            await ws_manager.broadcast_event(
                session_id=session_id,
                event_type="technical_evaluation.completed",
                interviewer_payload={"score": 8},
            )

            # Broken socket removed automatically
            assert broken_ws not in ws_manager.interviewer_sockets.get(session_id, set())

        run_async(_test())

    def test_15_completed_event_sent_only_after_successful_persistence(self):
        """Req 15: If database update rejects stale worker lease, completed event is NOT sent."""
        async def _test():
            sub = make_test_submission()
            eval_record = make_test_evaluation(sub.id, status=EvaluationStatus.PENDING.value)

            # Stale worker: completed_count is 0
            call_counts = {"update_count": 0}
            def mock_update(*args, **kwargs):
                call_counts["update_count"] += 1
                if call_counts["update_count"] == 1:
                    return 1  # Claim lease
                return 0  # Expired lease on completion!

            mock_client = MagicMock()
            mock_client.chat = MagicMock()
            mock_client.chat.completions = MagicMock()
            mock_choice = MagicMock()
            mock_choice.message.content = json.dumps({
                "dimensions": {
                    "code_quality": {"score": 8, "explanation": "Clean."},
                    "problem_solving": {"score": 9, "explanation": "Optimal."},
                    "time_complexity": {"score": 9, "expected": "O(N)", "estimated": "O(N)", "explanation": "O(N)."},
                    "space_complexity": {"score": 8, "expected": "O(N)", "estimated": "O(N)", "explanation": "O(N)."},
                    "best_practices": {"score": 8, "explanation": "Clean."},
                },
                "overall_assessment": {"strengths": ["Clean code"], "weaknesses": []},
            })
            mock_client.chat.completions.create = AsyncMock(return_value=MagicMock(choices=[mock_choice], usage=None))

            service = TechnicalEvaluationService(client=mock_client)

            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", AsyncMock(return_value=sub)), \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_create", AsyncMock(return_value=(eval_record, False))), \
                 patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter, \
                 patch.object(TechnicalCodingEvaluationModel, "get_or_none", AsyncMock(return_value=eval_record)), \
                 patch.object(TechnicalEvaluationService, "_safe_broadcast_event", AsyncMock()) as mock_broadcast, \
                 patch.object(TechnicalEvaluationService, "resolve_copilot_session_id", AsyncMock(return_value="copilot-sess-15")):

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(side_effect=mock_update)
                mock_filter.return_value = mock_qs

                await service.evaluate_submission(sub.id)

                # "technical_evaluation.running" was broadcast on lease claim,
                # but "technical_evaluation.completed" was NEVER broadcast because lease expired!
                event_types = [call[1]["event_type"] for call in mock_broadcast.call_args_list]
                assert "technical_evaluation.running" in event_types
                assert "technical_evaluation.completed" not in event_types

        run_async(_test())

    def test_16_failed_event_contains_sanitized_error_info(self):
        """Req 16: Failed event sanitizes sensitive stack traces and credentials."""
        async def _test():
            eval_record = make_test_evaluation(uuid.uuid4(), status=EvaluationStatus.RUNNING.value)
            service = TechnicalEvaluationService()

            with patch.object(TechnicalCodingEvaluationModel, "filter") as mock_filter, \
                 patch.object(TechnicalEvaluationService, "_safe_broadcast_event", AsyncMock()) as mock_broadcast:

                mock_qs = MagicMock()
                mock_qs.update = AsyncMock(return_value=1)
                mock_filter.return_value = mock_qs

                sensitive_err = "InternalError at /path/to/file.py line 42 with sk-proj-supersecretkey: connection timeout"
                await service._persist_failure(
                    eval_record=eval_record,
                    error_message=sensitive_err,
                    duration_ms=250,
                    lease_time=datetime.now(timezone.utc),
                    copilot_session_id="copilot-sess-16",
                )

                assert mock_broadcast.called
                sent_payload = mock_broadcast.call_args[1]["payload"]
                assert sent_payload["status"] == "FAILED"
                # Internal credential & stack trace sanitized
                assert "sk-proj" not in sent_payload["error_message"]
                assert "line 42" not in sent_payload["error_message"]
                assert sent_payload["error_message"] == "Evaluation execution encountered a service error."

        run_async(_test())
