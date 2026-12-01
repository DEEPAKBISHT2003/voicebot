import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Any
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    SubmissionStatus,
    EvaluationStatus,
    GradingStatus,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.report_service import TechnicalCodingReportService
from services.copilot.src.technical_coding.schemas import TechnicalCodingReportResponse
from services.copilot.src.engine.session import CopilotSessionEngine


def run_async(coro):
    """Synchronous coroutine runner for unit tests with async mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


class MockQuerySet:
    """Mock Tortoise ORM QuerySet supporting chaining (order_by) and awaiting."""
    def __init__(self, items):
        self._items = list(items) if items is not None else []

    def order_by(self, *args, **kwargs):
        return MockQuerySet(self._items)

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)

    def __getitem__(self, index):
        return self._items[index]

    def __await__(self):
        async def _coro():
            return self._items
        return _coro().__await__()


# =============================================================================
# Test Helpers
# =============================================================================

def make_test_session(
    sess_id: Optional[uuid.UUID] = None,
    copilot_sid: Optional[uuid.UUID] = None,
    status: str = TechnicalSessionStatus.COMPLETED.value,
) -> TechnicalCodingSessionModel:
    sid = sess_id or uuid.uuid4()
    csid = copilot_sid or uuid.uuid4()
    sess = MagicMock(spec=TechnicalCodingSessionModel)
    sess.id = sid
    sess.copilot_session_id = csid
    sess.status = status
    sess.configuration = {"languages": ["python", "javascript"], "duration_minutes": 45}
    sess.created_at = datetime.now(timezone.utc)
    sess.started_at = datetime.now(timezone.utc)
    sess.completed_at = datetime.now(timezone.utc)
    return sess


def make_test_question(
    sess_id: uuid.UUID,
    q_id: Optional[uuid.UUID] = None,
    title: str = "Two Sum",
    has_test_cases: bool = True,
    question_number: int = 1,
) -> TechnicalCodingQuestionModel:
    qid = q_id or uuid.uuid4()
    q = MagicMock(spec=TechnicalCodingQuestionModel)
    q.id = qid
    q.technical_session_id = sess_id
    q.question_number = question_number
    q.title = title
    q.description = "Given an array of integers nums and an integer target, return indices..."
    q.difficulty = "MEDIUM"
    q.programming_language = "python"
    q.topic = "Arrays & Hashing"
    q.status = "PUBLISHED"
    q.created_at = datetime.now(timezone.utc)
    if has_test_cases:
        q.question_data = {
            "starter_code": {"python": "def two_sum(nums, target):\n    pass\n"},
            "sample_test_cases": [{"input": "[2, 7, 11, 15]\n9", "expected_output": "[0, 1]"}],
            "hidden_test_cases": [{"input": "[3, 3]\n6", "expected_output": "[0, 1]"}],
        }
    else:
        q.question_data = {
            "title": title,
            "description": "Given an array of integers...",
            "input": "[2, 7, 11, 15]\n9",
            "expected_output": "[0, 1]",
        }
    return q


def make_test_submission(
    sess_id: uuid.UUID,
    q_id: uuid.UUID,
    sub_num: int = 1,
    sub_id: Optional[uuid.UUID] = None,
    deterministic_score: Optional[int] = 100,
    tests_total: int = 10,
    tests_passed: int = 10,
    visible_passed: int = 3,
    visible_total: int = 3,
    hidden_passed: int = 7,
    hidden_total: int = 7,
    status: str = SubmissionStatus.GRADED.value,
    grading_status: Optional[str] = GradingStatus.PASSED.value,
) -> TechnicalCodingSubmissionModel:
    sid = sub_id or uuid.uuid4()
    sub = MagicMock(spec=TechnicalCodingSubmissionModel)
    sub.id = sid
    sub.technical_session_id = sess_id
    sub.question_id = q_id
    sub.submission_number = sub_num
    sub.candidate_code = "def two_sum(nums, target):\n    seen = {}\n    for i, n in enumerate(nums):\n        if target - n in seen:\n            return [seen[target - n], i]\n        seen[n] = i\n"
    sub.programming_language = "python"
    sub.status = status
    sub.execution_status = "SUCCESS"
    sub.grading_status = grading_status
    sub.deterministic_score = deterministic_score
    sub.tests_total = tests_total
    sub.tests_passed = tests_passed
    sub.visible_tests_passed = visible_passed
    sub.visible_tests_total = visible_total
    sub.hidden_tests_passed = hidden_passed
    sub.hidden_tests_total = hidden_total
    sub.candidate_test_results = [{"test_id": 1, "status": "PASSED"}]
    sub.full_test_results = [{"test_id": 1, "status": "PASSED", "hidden_secret": "super_secret"}]
    sub.submitted_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    sub.created_at = sub.submitted_at
    sub.graded_at = sub.submitted_at + timedelta(seconds=2)
    return sub


def make_test_evaluation(
    sub_id: uuid.UUID,
    eval_id: Optional[uuid.UUID] = None,
    status: str = EvaluationStatus.COMPLETED.value,
    overall_score: Optional[int] = 9,
    error_message: Optional[str] = None,
) -> TechnicalCodingEvaluationModel:
    eid = eval_id or uuid.uuid4()
    ev = MagicMock(spec=TechnicalCodingEvaluationModel)
    ev.id = eid
    ev.submission_id = sub_id
    ev.status = status
    ev.error_message = error_message
    if status == EvaluationStatus.COMPLETED.value:
        dim_val = overall_score if overall_score is not None else 9
        ev.code_quality_score = dim_val
        ev.problem_solving_score = dim_val
        ev.algorithmic_efficiency_score = dim_val
        ev.overall_qualitative_score = overall_score
        ev.feedback = None
        ev.strengths = []
        ev.improvement_areas = []
        ev.complexity_analysis = {}
        ev.evaluation_data = {
            "dimensions": {
                "problem_solving": {"score": dim_val},
                "code_quality": {"score": dim_val},
                "time_complexity": {"score": dim_val},
                "space_complexity": {"score": dim_val},
            }
        }
        ev.evaluated_at = datetime.now(timezone.utc)
    else:
        ev.code_quality_score = None
        ev.problem_solving_score = None
        ev.algorithmic_efficiency_score = None
        ev.overall_qualitative_score = None
        ev.feedback = None
        ev.strengths = []
        ev.improvement_areas = []
        ev.complexity_analysis = {}
        ev.evaluation_data = {}
        ev.evaluated_at = None
    return ev


# =============================================================================
# Test Suite: Phase 2.3.1 Technical Coding Report Integration
# =============================================================================

class TestPhase231ReportIntegration:
    """
    Unit & integration tests verifying:
    1. Final report without a coding round.
    2. Final report with a completed coding round.
    3. Sample-only coding question with null deterministic score.
    4. Coding submission with deterministic test results (no hidden test leak).
    5. Pending AI evaluation.
    6. Failed AI evaluation.
    7. Multiple submission attempts.
    8. Multiple coding sessions, if supported.
    9. Existing verbal report fields remain unchanged.
    10. Coding evaluation completing after verbal report finalization.
    """

    # -------------------------------------------------------------------------
    # 1. Final report without a coding round
    # -------------------------------------------------------------------------
    def test_01_final_report_without_coding_round(self):
        copilot_sid = uuid.uuid4()

        with patch.object(
            TechnicalCodingSessionModel,
            "filter",
            return_value=MockQuerySet([]),
        ):
            res = run_async(
                TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid)
            )

        assert res is None, "Report service should return None when no technical coding session exists"

    # -------------------------------------------------------------------------
    # 2. Final report with a completed coding round
    # -------------------------------------------------------------------------
    def test_02_final_report_with_completed_coding_round(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id)
        sub = make_test_submission(sess_id=session.id, q_id=question.id)
        evaluation = make_test_evaluation(sub_id=sub.id)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([evaluation])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert report is not None
        assert report["has_technical_coding"] is True
        assert report["coding_round_status"] == TechnicalSessionStatus.COMPLETED.value

        # Session summary
        summary = report["session_summary"]
        assert summary["coding_round_status"] == TechnicalSessionStatus.COMPLETED.value
        assert summary["question_title"] == "Two Sum"
        assert summary["programming_language"] == "python"
        assert summary["submission_attempts_count"] == 1
        assert summary["latest_submission_status"] == SubmissionStatus.GRADED.value

        # Deterministic evaluation
        det = report["deterministic_evaluation"]
        assert det["deterministic_score"] == 100
        assert det["total_test_cases"] == 10
        assert det["passed_test_cases"] == 10
        assert det["failed_test_cases"] == 0
        assert det["visible_tests_passed"] == 3
        assert det["hidden_tests_passed"] == 7

        # Qualitative evaluation (4-dimension Phase 2.3.14 schema)
        qual = report["qualitative_evaluation"]
        assert qual["evaluation_status"] == EvaluationStatus.COMPLETED.value
        assert qual["overall_score"] == 9.0
        assert qual["problem_solving_score"] == 9.0
        assert qual["code_quality_score"] == 9.0
        assert qual["time_complexity_score"] == 9.0
        assert qual["space_complexity_score"] == 9.0
        assert "best_practices_score" not in qual
        assert "strengths" not in qual
        assert "areas_for_improvement" not in qual
        assert "feedback" not in qual
        assert report["coding_round_score"] == 9.0
        assert report["question_reports"][0]["question_score"] == 9.0

        # Submissions & selected submission
        assert report["latest_submission"]["submission_id"] == str(sub.id)
        assert report["selected_submission"]["is_latest"] is True
        assert len(report["submissions"]) == 1

        # Validates against Pydantic schema
        validated = TechnicalCodingReportResponse(**report)
        assert validated.has_technical_coding is True

    # -------------------------------------------------------------------------
    # 3. Sample-only coding question with null deterministic score (Phase 2.1)
    # -------------------------------------------------------------------------
    def test_03_sample_only_question_with_null_deterministic_score(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id, has_test_cases=False)
        sub = make_test_submission(
            sess_id=session.id,
            q_id=question.id,
            deterministic_score=None,
            tests_total=0,
            tests_passed=0,
            visible_passed=0,
            visible_total=0,
            hidden_passed=0,
            hidden_total=0,
            grading_status=None,
        )
        evaluation = make_test_evaluation(sub_id=sub.id, overall_score=8)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([evaluation])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        det = report["deterministic_evaluation"]
        assert det["deterministic_score"] is None, "Deterministic score must be strictly None (not 0) for sample-only format"
        assert det["total_test_cases"] == 0
        assert det["passed_test_cases"] == 0
        assert det["failed_test_cases"] == 0
        assert det["grading_status"] is None

        # Qualitative evaluation exists independently
        qual = report["qualitative_evaluation"]
        assert qual["evaluation_status"] == EvaluationStatus.COMPLETED.value
        assert qual["overall_score"] == 8

    # -------------------------------------------------------------------------
    # 4. Coding submission with deterministic test results (No hidden leaks)
    # -------------------------------------------------------------------------
    def test_04_deterministic_test_results_no_hidden_leaks(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id)
        sub = make_test_submission(
            sess_id=session.id,
            q_id=question.id,
            deterministic_score=75,
            tests_total=10,
            tests_passed=7,
            visible_passed=3,
            visible_total=4,
            hidden_passed=4,
            hidden_total=6,
            grading_status=GradingStatus.FAILED.value,
        )
        evaluation = make_test_evaluation(sub_id=sub.id)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([evaluation])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        det = report["deterministic_evaluation"]
        assert det["deterministic_score"] == 75
        assert det["total_test_cases"] == 10
        assert det["passed_test_cases"] == 7
        assert det["failed_test_cases"] == 3
        assert det["visible_tests_passed"] == 3
        assert det["visible_tests_total"] == 4
        assert det["hidden_tests_passed"] == 4
        assert det["hidden_tests_total"] == 6

        # Verify no hidden test leaks
        sub_record = report["submissions"][0]
        assert "full_test_results" not in sub_record
        assert "super_secret" not in str(report)

    # -------------------------------------------------------------------------
    # 5. Pending AI evaluation
    # -------------------------------------------------------------------------
    def test_05_pending_ai_evaluation(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id)
        sub = make_test_submission(sess_id=session.id, q_id=question.id)
        pending_evaluation = make_test_evaluation(sub_id=sub.id, status=EvaluationStatus.PENDING.value)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([pending_evaluation])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        qual = report["qualitative_evaluation"]
        assert qual["evaluation_status"] == EvaluationStatus.PENDING.value
        assert qual["overall_score"] is None, "Score must remain null when evaluation is pending"
        assert qual["code_quality_score"] is None
        assert qual["problem_solving_score"] is None
        assert qual["time_complexity_score"] is None
        assert qual["space_complexity_score"] is None
        assert qual["error"] is None
        assert report["coding_round_score"] is None

    # -------------------------------------------------------------------------
    # 6. Failed AI evaluation
    # -------------------------------------------------------------------------
    def test_06_failed_ai_evaluation(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id)
        sub = make_test_submission(sess_id=session.id, q_id=question.id)
        failed_evaluation = make_test_evaluation(
            sub_id=sub.id,
            status=EvaluationStatus.FAILED.value,
            error_message="LLM service timeout after 30s",
        )

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([failed_evaluation])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        qual = report["qualitative_evaluation"]
        assert qual["evaluation_status"] == EvaluationStatus.FAILED.value
        assert qual["overall_score"] is None
        assert qual["error"] == "LLM service timeout after 30s"

    # -------------------------------------------------------------------------
    # 7. Multiple submission attempts
    # -------------------------------------------------------------------------
    def test_07_multiple_submission_attempts(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id)

        sub1 = make_test_submission(sess_id=session.id, q_id=question.id, sub_num=1, deterministic_score=30)
        sub2 = make_test_submission(sess_id=session.id, q_id=question.id, sub_num=2, deterministic_score=60)
        sub3 = make_test_submission(sess_id=session.id, q_id=question.id, sub_num=3, deterministic_score=95)

        eval1 = make_test_evaluation(sub_id=sub1.id, overall_score=4)
        eval2 = make_test_evaluation(sub_id=sub2.id, overall_score=7)
        eval3 = make_test_evaluation(sub_id=sub3.id, overall_score=9)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub1, sub2, sub3])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([eval1, eval2, eval3])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert report["session_summary"]["submission_attempts_count"] == 3
        assert len(report["submissions"]) == 3

        # History preserves individual attempts accurately
        assert report["submissions"][0]["submission_number"] == 1
        assert report["submissions"][0]["deterministic_score"] == 30
        assert report["submissions"][0]["overall_qualitative_score"] == 4

        assert report["submissions"][1]["submission_number"] == 2
        assert report["submissions"][1]["deterministic_score"] == 60
        assert report["submissions"][1]["overall_qualitative_score"] == 7

        assert report["submissions"][2]["submission_number"] == 3
        assert report["submissions"][2]["deterministic_score"] == 95
        assert report["submissions"][2]["overall_qualitative_score"] == 9

        # Latest submission explicitly points to attempt 3
        assert report["latest_submission"]["submission_number"] == 3
        assert report["selected_submission"]["submission_number"] == 3
        assert report["selected_submission"]["is_latest"] is True

    # -------------------------------------------------------------------------
    # 8. Multiple coding sessions, if supported
    # -------------------------------------------------------------------------
    def test_08_multiple_coding_sessions(self):
        copilot_sid = uuid.uuid4()
        session1 = make_test_session(copilot_sid=copilot_sid)
        session2 = make_test_session(copilot_sid=copilot_sid)

        q1 = make_test_question(sess_id=session1.id, title="Problem One")
        q2 = make_test_question(sess_id=session2.id, title="Problem Two")

        sub1 = make_test_submission(sess_id=session1.id, q_id=q1.id)
        sub2 = make_test_submission(sess_id=session2.id, q_id=q2.id)

        eval1 = make_test_evaluation(sub_id=sub1.id)
        eval2 = make_test_evaluation(sub_id=sub2.id)

        def mock_filter_question(**kwargs):
            t_id = kwargs.get("technical_session_id")
            if t_id == session1.id:
                return MockQuerySet([q1])
            return MockQuerySet([q2])

        def mock_filter_sub(**kwargs):
            t_id = kwargs.get("technical_session_id")
            if t_id == session1.id:
                return MockQuerySet([sub1])
            return MockQuerySet([sub2])

        def mock_filter_eval(**kwargs):
            ids = kwargs.get("submission_id__in", [])
            res = []
            if sub1.id in ids:
                res.append(eval1)
            if sub2.id in ids:
                res.append(eval2)
            return MockQuerySet(res)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session1, session2])), \
             patch.object(TechnicalCodingQuestionModel, "filter", side_effect=mock_filter_question), \
             patch.object(TechnicalCodingSubmissionModel, "filter", side_effect=mock_filter_sub), \
             patch.object(TechnicalCodingEvaluationModel, "filter", side_effect=mock_filter_eval):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert report["sessions"] is not None
        assert len(report["sessions"]) == 2
        assert report["sessions"][0]["session_summary"]["question_title"] == "Problem One"
        assert report["sessions"][1]["session_summary"]["question_title"] == "Problem Two"

    # -------------------------------------------------------------------------
    # 9. Existing verbal report fields remain unchanged
    # -------------------------------------------------------------------------
    def test_09_existing_verbal_report_fields_remain_unchanged(self):
        copilot_sid = str(uuid.uuid4())
        mock_repo = MagicMock()
        mock_repo.save_session = AsyncMock()

        engine = CopilotSessionEngine(
            session_id=copilot_sid,
            repo=mock_repo,
            initial_transcript=[{"speaker": "Interviewer", "text": "Hello"}],
            confirmed_qa_pairs=[{"pair_id": "1", "question": "What is Python?", "answer": "Language", "accuracy_score": 90}],
        )
        engine.enable_optimized_final_eval = False
        engine.enable_final_eval_shadow = False

        dummy_eval_result = {
            "holistic_competency": {
                "score": 85,
                "dimensions": {
                    "technical_depth": {"score": 85, "summary": "Good depth"},
                    "practical_experience": {"score": 80, "summary": "Solid"},
                    "problem_solving": {"score": 90, "summary": "Analytical"},
                    "communication_clarity": {"score": 85, "summary": "Clear"},
                },
            },
            "question_analysis": [{"qa_id": "1", "question": "What is Python?", "answer": "Language", "accuracy_score": 90}],
            "strengths": ["Strong fundamentals"],
            "development_areas": ["System scale"],
            "jd_analysis": {},
            "resume_validation": {},
            "conversation_summary": "Solid candidate",
            "observer_notes": [],
        }

        with patch("services.copilot.src.services.final_evaluation.FinalEvaluationService.evaluate_final_interview", new=AsyncMock(return_value=dummy_eval_result)), \
             patch.object(TechnicalCodingReportService, "aggregate_technical_coding_report", new=AsyncMock(return_value={"has_technical_coding": True, "status": "COMPLETED"})):

            report = run_async(engine.finalize_report())

        # Verbal fields must be strictly preserved
        assert "executive_summary" in report
        assert report["overall_score"] is not None
        assert report["qa_accuracy_average"] == 90
        assert report["holistic_competency"]["score"] == 85
        # 70% QA (90) + 30% Holistic (85) = 63 + 25.5 = 88.5 -> banker's rounded to 88%
        assert report["overall_score"] == 88
        assert report["strengths"] == ["Strong fundamentals"]
        assert report["development_areas"] == ["System scale"]

        # Technical coding is cleanly added as a separate section
        assert "technical_coding" in report
        assert report["technical_coding"]["has_technical_coding"] is True

    # -------------------------------------------------------------------------
    # 10. Coding evaluation completing after verbal report finalization
    # -------------------------------------------------------------------------
    def test_10_coding_evaluation_completes_after_verbal_report_finalization(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id)
        sub = make_test_submission(sess_id=session.id, q_id=question.id)

        # 1. Initially, evaluation was PENDING at the moment verbal report was finalized
        initial_eval = make_test_evaluation(sub_id=sub.id, status=EvaluationStatus.PENDING.value)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([initial_eval])):

            initial_report_tc = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert initial_report_tc["qualitative_evaluation"]["evaluation_status"] == EvaluationStatus.PENDING.value
        assert initial_report_tc["qualitative_evaluation"]["overall_score"] is None

        final_report_data = {
            "session_id": str(copilot_sid),
            "is_finalized": True,
            "overall_score": 85,
            "technical_coding": initial_report_tc,
        }

        # 2. Later, background evaluation completes in database
        completed_eval = make_test_evaluation(sub_id=sub.id, status=EvaluationStatus.COMPLETED.value, overall_score=9)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([completed_eval])):

            refreshed_report, updated = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, final_report_data)
            )

        assert updated is True, "Report should detect that pending evaluation has now completed"
        refreshed_tc = refreshed_report["technical_coding"]
        assert refreshed_tc["qualitative_evaluation"]["evaluation_status"] == EvaluationStatus.COMPLETED.value
        assert refreshed_tc["qualitative_evaluation"]["overall_score"] == 9
        assert refreshed_tc["qualitative_evaluation"]["code_quality_score"] == 9
        assert refreshed_tc["qualitative_evaluation"]["time_complexity_score"] == 9

    # -------------------------------------------------------------------------
    # 11. Final report API serialization reaches endpoint response
    # -------------------------------------------------------------------------
    def test_11_final_report_api_serialization(self):
        from fastapi.testclient import TestClient
        from services.main import app
        from services.auth.src.deps import get_current_user

        client = TestClient(app)
        session_id = str(uuid.uuid4())
        mock_user = MagicMock()
        mock_user.id = uuid.uuid4()
        mock_user.email = "interviewer@voicebot.com"
        mock_user.role = "USER"

        app.dependency_overrides[get_current_user] = lambda: mock_user

        final_report_data = {
            "session_id": session_id,
            "is_finalized": True,
            "overall_score": 92,
            "technical_coding": {
                "has_technical_coding": True,
                "session_id": str(uuid.uuid4()),
                "coding_round_status": "COMPLETED",
                "session_summary": {
                    "coding_round_status": "COMPLETED",
                    "question_title": "Two Sum",
                    "problem_description": "Find target sum",
                    "programming_language": "python",
                    "submission_attempts_count": 1,
                    "latest_submission_status": "GRADED",
                },
                "deterministic_evaluation": {
                    "deterministic_score": 100,
                    "total_test_cases": 10,
                    "passed_test_cases": 10,
                    "failed_test_cases": 0,
                    "visible_tests_passed": 3,
                    "visible_tests_total": 3,
                    "hidden_tests_passed": 7,
                    "hidden_tests_total": 7,
                    "grading_status": "PASSED",
                },
                "qualitative_evaluation": {
                    "evaluation_status": "COMPLETED",
                    "overall_score": 8.8,
                    "problem_solving_score": 9,
                    "code_quality_score": 9,
                    "time_complexity_score": 9,
                    "space_complexity_score": 8,
                    "error": None,
                },
                "latest_submission": {
                    "submission_id": str(uuid.uuid4()),
                    "submission_number": 1,
                    "submitted_at": "2026-11-23T10:00:00Z",
                    "programming_language": "python",
                    "source_code": "def two_sum(): pass",
                    "status": "GRADED",
                    "execution_status": "SUCCESS",
                    "grading_status": "PASSED",
                    "deterministic_score": 100,
                },
                "selected_submission": {
                    "submission_id": str(uuid.uuid4()),
                    "submission_number": 1,
                    "submitted_at": "2026-11-23T10:00:00Z",
                    "programming_language": "python",
                    "source_code": "def two_sum(): pass",
                    "is_latest": True,
                    "selection_reason": "latest_submission",
                },
                "submissions": [],
                "questions": [],
                "sessions": None,
            },
        }

        # Put active session in memory
        app.state.copilot_sessions[session_id] = {
            "session_id": session_id,
            "is_active": False,
            "status": "Session completed.",
            "final_report": final_report_data,
            "report_ready": True,
            "report_status": "ready",
            "transcript": [],
        }

        try:
            resp = client.get(f"/api/copilot/{session_id}/status")
            assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
            data = resp.json()
            assert "final_report" in data
            assert data["final_report"]["technical_coding"]["has_technical_coding"] is True
            assert data["final_report"]["technical_coding"]["session_summary"]["question_title"] == "Two Sum"
            assert data["final_report"]["technical_coding"]["deterministic_evaluation"]["deterministic_score"] == 100
            assert data["final_report"]["technical_coding"]["qualitative_evaluation"]["overall_score"] == 8.8
        finally:
            app.dependency_overrides.clear()
            app.state.copilot_sessions.pop(session_id, None)

    # -------------------------------------------------------------------------
    # 12. Completed report refresh avoids unnecessary database operations
    # -------------------------------------------------------------------------
    def test_12_completed_report_refresh_avoids_db_queries(self):
        copilot_sid = uuid.uuid4()
        final_report_data = {
            "session_id": str(copilot_sid),
            "is_finalized": True,
            "technical_coding": {
                "has_technical_coding": True,
                "session_summary": {"latest_submission_status": "GRADED"},
                "qualitative_evaluation": {"evaluation_status": "COMPLETED"},
            },
        }

        def raise_if_queried(*args, **kwargs):
            raise AssertionError("Database should NOT be queried when report is already COMPLETED")

        with patch.object(TechnicalCodingSessionModel, "filter", side_effect=raise_if_queried):
            refreshed, has_changed = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, final_report_data)
            )

        assert has_changed is False
        assert refreshed == final_report_data

    # -------------------------------------------------------------------------
    # 13. Null coding report refresh avoids database operations
    # -------------------------------------------------------------------------
    def test_13_null_coding_report_refresh_avoids_db_queries(self):
        copilot_sid = uuid.uuid4()
        final_report_data = {
            "session_id": str(copilot_sid),
            "is_finalized": True,
            "technical_coding": None,
        }

        def raise_if_queried(*args, **kwargs):
            raise AssertionError("Database should NOT be queried when technical_coding is already explicitly None")

        with patch.object(TechnicalCodingSessionModel, "filter", side_effect=raise_if_queried):
            refreshed, has_changed = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, final_report_data)
            )

        assert has_changed is False
        assert refreshed == final_report_data

    # -------------------------------------------------------------------------
    # 14. Refresh failure does not break report retrieval
    # -------------------------------------------------------------------------
    def test_14_refresh_failure_does_not_break_report_retrieval(self):
        from services.copilot.src.services.repository import CopilotRepository
        from services.copilot.src.models.copilot import CopilotSessionModel

        sid_uuid = uuid.uuid4()
        session_id = str(sid_uuid)
        repo = CopilotRepository()

        mock_db_session = MagicMock()
        mock_db_session.session_id = sid_uuid
        mock_db_session.timestamp = datetime.now(timezone.utc)
        mock_db_session.jd = "Job Description"
        mock_db_session.resume = "Resume"
        mock_db_session.custom_prompt = ""
        mock_db_session.transcript = []
        mock_db_session.final_report = {
            "session_id": session_id,
            "is_finalized": True,
            "overall_score": 85,
            "technical_coding": {
                "qualitative_evaluation": {"evaluation_status": "PENDING"}
            },
        }
        mock_db_session.meeting_started_at = None
        mock_db_session.meeting_ended_at = None
        mock_db_session.meeting_duration_seconds = None

        with patch.object(CopilotSessionModel, "get_or_none", new=AsyncMock(return_value=mock_db_session)), \
             patch.object(TechnicalCodingReportService, "refresh_report_technical_coding", side_effect=RuntimeError("DB connection dropped")):

            # load_session must NOT raise RuntimeError
            result = run_async(repo.load_session(session_id))

        assert result is not None
        assert result["final_report"]["overall_score"] == 85

    # -------------------------------------------------------------------------
    # 15. Active session status poll updates when background evaluation completes
    # -------------------------------------------------------------------------
    def test_15_active_session_status_poll_updates_completed_evaluation(self):
        from fastapi.testclient import TestClient
        from services.main import app
        from services.auth.src.deps import get_current_user

        client = TestClient(app)
        session_id = str(uuid.uuid4())
        mock_user = MagicMock()
        mock_user.id = uuid.uuid4()
        mock_user.email = "interviewer@voicebot.com"
        mock_user.role = "USER"

        app.dependency_overrides[get_current_user] = lambda: mock_user

        initial_report = {
            "session_id": session_id,
            "is_finalized": True,
            "overall_score": 88,
            "technical_coding": {
                "has_technical_coding": True,
                "session_summary": {"latest_submission_status": "GRADED"},
                "qualitative_evaluation": {"evaluation_status": "PENDING", "overall_score": None},
            },
        }

        app.state.copilot_sessions[session_id] = {
            "session_id": session_id,
            "is_active": False,
            "final_report": initial_report,
            "report_ready": True,
            "report_status": "ready",
            "transcript": [],
        }

        fresh_completed_tc = {
            "has_technical_coding": True,
            "session_summary": {"latest_submission_status": "GRADED"},
            "qualitative_evaluation": {"evaluation_status": "COMPLETED", "overall_score": 9},
        }

        try:
            with patch.object(TechnicalCodingReportService, "aggregate_technical_coding_report", new=AsyncMock(return_value=fresh_completed_tc)), \
                 patch("services.copilot.src.services.repository.CopilotRepository.save_session", new=AsyncMock()):

                resp = client.get(f"/api/copilot/{session_id}/status")
                assert resp.status_code == 200
                data = resp.json()
                # Status poll dynamically updated the report to COMPLETED
                assert data["final_report"]["technical_coding"]["qualitative_evaluation"]["evaluation_status"] == "COMPLETED"
                assert data["final_report"]["technical_coding"]["qualitative_evaluation"]["overall_score"] == 9
        finally:
            app.dependency_overrides.clear()
            app.state.copilot_sessions.pop(session_id, None)

    # -------------------------------------------------------------------------
    # 16. Correct evaluation-to-submission association
    # -------------------------------------------------------------------------
    def test_16_correct_evaluation_to_submission_association(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        question = make_test_question(sess_id=session.id)

        sub1 = make_test_submission(sess_id=session.id, q_id=question.id, sub_num=1)
        sub2 = make_test_submission(sess_id=session.id, q_id=question.id, sub_num=2)

        eval1 = make_test_evaluation(sub_id=sub1.id, overall_score=6, status=EvaluationStatus.COMPLETED.value)
        eval2 = make_test_evaluation(sub_id=sub2.id, status=EvaluationStatus.PENDING.value)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([question])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub1, sub2])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([eval1, eval2])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        # Selected submission is attempt 2
        assert report["selected_submission"]["submission_number"] == 2
        assert report["latest_submission"]["submission_number"] == 2
        # Selected qualitative evaluation is attempt 2's evaluation (PENDING), NOT attempt 1's (COMPLETED 6)
        assert report["qualitative_evaluation"]["evaluation_status"] == EvaluationStatus.PENDING.value
        assert report["qualitative_evaluation"]["overall_score"] is None
        # History maintains attempt 1's completed evaluation
        assert report["submissions"][0]["submission_number"] == 1
        assert report["submissions"][0]["evaluation_status"] == EvaluationStatus.COMPLETED.value
        assert report["submissions"][0]["overall_qualitative_score"] == 6

    # -------------------------------------------------------------------------
    # 17. Authorization boundary protects final report endpoints
    # -------------------------------------------------------------------------
    def test_17_authorization_boundary_protects_final_report_endpoints(self):
        from fastapi.testclient import TestClient
        from services.main import app

        client = TestClient(app)
        session_id = str(uuid.uuid4())

        # Without authenticated credentials, finalize and status must be rejected
        resp_finalize = client.post(f"/api/copilot/{session_id}/finalize")
        assert resp_finalize.status_code == 401, f"Expected 401 Unauthorized, got {resp_finalize.status_code}"

        resp_status = client.get(f"/api/copilot/{session_id}/status")
        assert resp_status.status_code == 401, f"Expected 401 Unauthorized, got {resp_status.status_code}"


class TestPhase236MultiQuestionReportAggregation:
    """
    Phase 2.3.6: Question-by-Question Coding Report Aggregation Tests.
    Ensures submissions, deterministic grading, and qualitative evaluations
    are strictly isolated per question_id.
    """

    def test_01_two_questions_distinct_scores_evaluations_and_no_top_level_leakage(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)

        q1 = make_test_question(sess_id=session.id, title="Two Sum")
        q1.question_number = 1
        q2 = make_test_question(sess_id=session.id, title="Merge Intervals")
        q2.question_number = 2
        q2.programming_language = "javascript"

        # Interleaved submission order in DB (Q1 #1, Q2 #1, Q1 #2)
        q1_sub1 = make_test_submission(
            sess_id=session.id, q_id=q1.id, sub_num=1,
            deterministic_score=40, tests_total=10, tests_passed=4,
            visible_passed=2, visible_total=3, hidden_passed=2, hidden_total=7,
        )
        q2_sub1 = make_test_submission(
            sess_id=session.id, q_id=q2.id, sub_num=1,
            deterministic_score=90, tests_total=10, tests_passed=9,
            visible_passed=3, visible_total=3, hidden_passed=6, hidden_total=7,
        )
        q2_sub1.programming_language = "javascript"
        q1_sub2 = make_test_submission(
            sess_id=session.id, q_id=q1.id, sub_num=2,
            deterministic_score=70, tests_total=10, tests_passed=7,
            visible_passed=3, visible_total=3, hidden_passed=4, hidden_total=7,
        )

        ev_q1_1 = make_test_evaluation(sub_id=q1_sub1.id, overall_score=4)
        ev_q1_2 = make_test_evaluation(sub_id=q1_sub2.id, overall_score=7)
        ev_q2_1 = make_test_evaluation(sub_id=q2_sub1.id, overall_score=9)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub1, q2_sub1, q1_sub2])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev_q1_1, ev_q2_1, ev_q1_2])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        validated = TechnicalCodingReportResponse(**report)
        assert len(validated.question_reports) == 2

        qr1, qr2 = report["question_reports"][0], report["question_reports"][1]

        # Question 1 isolated state (2 attempts, latest=2, score=70%, qual=7)
        assert qr1["question_id"] == str(q1.id)
        assert qr1["question_number"] == 1
        assert qr1["question_title"] == "Two Sum"
        assert qr1["attempts_count"] == 2
        assert qr1["latest_submission"]["submission_id"] == str(q1_sub2.id)
        assert qr1["latest_submission"]["submission_number"] == 2
        assert qr1["deterministic_evaluation"]["deterministic_score"] == 70
        assert qr1["qualitative_evaluation"]["overall_score"] == 7
        assert [s["submission_id"] for s in qr1["submission_history"]] == [str(q1_sub1.id), str(q1_sub2.id)]
        assert all(s["question_id"] == str(q1.id) and s["question_number"] == 1 for s in qr1["submission_history"])

        # Question 2 isolated state (1 attempt, latest=1, score=90%, qual=9, javascript)
        assert qr2["question_id"] == str(q2.id)
        assert qr2["question_number"] == 2
        assert qr2["question_title"] == "Merge Intervals"
        assert qr2["language"] == "javascript"
        assert qr2["attempts_count"] == 1
        assert qr2["latest_submission"]["submission_id"] == str(q2_sub1.id)
        assert qr2["deterministic_evaluation"]["deterministic_score"] == 90
        assert qr2["qualitative_evaluation"]["overall_score"] == 9
        assert [s["submission_id"] for s in qr2["submission_history"]] == [str(q2_sub1.id)]

        # Top-level legacy fields mirror Question 1 ONLY (no Q2 leakage, no cross-question averaging)
        assert report["session_summary"]["question_title"] == "Two Sum"
        assert report["session_summary"]["submission_attempts_count"] == 2
        assert report["deterministic_evaluation"]["deterministic_score"] == 70
        assert report["qualitative_evaluation"]["overall_score"] == 7
        assert report["latest_submission"]["submission_id"] == str(q1_sub2.id)
        assert len(report["submissions"]) == 2

        # Hidden test secrets must never appear anywhere in serialized report
        assert "super_secret" not in str(report)

    def test_02_sample_only_question1_and_executable_question2(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)

        q1 = make_test_question(sess_id=session.id, title="Sample Only Problem", has_test_cases=False)
        q1.question_number = 1
        q2 = make_test_question(sess_id=session.id, title="Tested Problem", has_test_cases=True)
        q2.question_number = 2

        q1_sub = make_test_submission(
            sess_id=session.id, q_id=q1.id, sub_num=1,
            deterministic_score=None, tests_total=0, tests_passed=0,
            visible_passed=0, visible_total=0, hidden_passed=0, hidden_total=0,
            grading_status=None,
        )
        q2_sub = make_test_submission(
            sess_id=session.id, q_id=q2.id, sub_num=1,
            deterministic_score=80, tests_total=5, tests_passed=4,
            visible_passed=2, visible_total=2, hidden_passed=2, hidden_total=3,
        )

        ev1 = make_test_evaluation(sub_id=q1_sub.id, overall_score=8)
        ev2 = make_test_evaluation(sub_id=q2_sub.id, overall_score=7)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub, q2_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        qr1, qr2 = report["question_reports"][0], report["question_reports"][1]

        # Q1 remains strictly sample-only (no fabricated 0 score)
        assert qr1["deterministic_evaluation"]["total_test_cases"] == 0
        assert qr1["deterministic_evaluation"]["deterministic_score"] is None
        assert qr1["deterministic_evaluation"]["grading_status"] is None
        assert qr1["qualitative_evaluation"]["overall_score"] == 8

        # Q2 has its own executable deterministic score
        assert qr2["deterministic_evaluation"]["total_test_cases"] == 5
        assert qr2["deterministic_evaluation"]["deterministic_score"] == 80
        assert qr2["deterministic_evaluation"]["grading_status"] == GradingStatus.PASSED.value

    def test_03_pending_question2_while_question1_completed_triggers_refresh(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)

        q1 = make_test_question(sess_id=session.id, title="Q1 Completed")
        q1.question_number = 1
        q2 = make_test_question(sess_id=session.id, title="Q2 Pending")
        q2.question_number = 2

        q1_sub = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        q2_sub = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=1)

        ev1 = make_test_evaluation(sub_id=q1_sub.id, status=EvaluationStatus.COMPLETED.value, overall_score=9)
        ev2_pending = make_test_evaluation(sub_id=q2_sub.id, status=EvaluationStatus.PENDING.value, overall_score=None)
        ev2_done = make_test_evaluation(sub_id=q2_sub.id, status=EvaluationStatus.COMPLETED.value, overall_score=8)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub, q2_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2_pending])):

            pending_report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert pending_report["question_reports"][0]["qualitative_evaluation"]["evaluation_status"] == "COMPLETED"
        assert pending_report["question_reports"][1]["qualitative_evaluation"]["evaluation_status"] == "PENDING"
        assert pending_report["question_reports"][1]["qualitative_evaluation"]["overall_score"] is None

        # Even though Q1 (and top-level) is COMPLETED, refresh MUST detect Q2 is PENDING and refresh!
        final_report = {"technical_coding": pending_report}
        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub, q2_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2_done])):

            refreshed, changed = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, final_report)
            )

        assert changed is True
        assert refreshed["technical_coding"]["question_reports"][1]["qualitative_evaluation"]["evaluation_status"] == "COMPLETED"
        assert refreshed["technical_coding"]["question_reports"][1]["qualitative_evaluation"]["overall_score"] == 8

        # Once all questions are terminal, subsequent refresh avoids DB queries
        with patch.object(TechnicalCodingSessionModel, "filter", side_effect=AssertionError("Should not hit DB")):
            _, changed_again = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, refreshed)
            )
        assert changed_again is False

    def test_04_question_without_submissions_and_failed_evaluation_isolation(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)

        q1 = make_test_question(sess_id=session.id, title="Q1 Completed")
        q1.question_number = 1
        q2 = make_test_question(sess_id=session.id, title="Q2 Failed Eval")
        q2.question_number = 2
        q3 = make_test_question(sess_id=session.id, title="Q3 Unattempted")
        q3.question_number = 3

        q1_sub = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        q2_sub = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=1)

        ev1 = make_test_evaluation(sub_id=q1_sub.id, status=EvaluationStatus.COMPLETED.value, overall_score=9)
        ev2 = make_test_evaluation(
            sub_id=q2_sub.id,
            status=EvaluationStatus.FAILED.value,
            overall_score=None,
            error_message="DeepSeek timeout",
        )

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2, q3])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub, q2_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert len(report["question_reports"]) == 2
        qr1, qr2 = report["question_reports"]

        assert qr1["qualitative_evaluation"]["evaluation_status"] == "COMPLETED"
        assert qr1["qualitative_evaluation"]["overall_score"] == 9

        assert qr2["qualitative_evaluation"]["evaluation_status"] == "FAILED"
        assert qr2["qualitative_evaluation"]["error"] == "DeepSeek timeout"
        assert qr2["qualitative_evaluation"]["overall_score"] is None

    def test_05_multiple_coding_sessions_preserve_question_reports(self):
        copilot_sid = uuid.uuid4()
        sess1 = make_test_session(copilot_sid=copilot_sid)
        sess2 = make_test_session(copilot_sid=copilot_sid)

        s1_q1 = make_test_question(sess_id=sess1.id, title="S1 Q1")
        s2_q1 = make_test_question(sess_id=sess2.id, title="S2 Q1")
        s2_q2 = make_test_question(sess_id=sess2.id, title="S2 Q2")
        s2_q2.question_number = 2

        s1_sub = make_test_submission(sess_id=sess1.id, q_id=s1_q1.id, sub_num=1, deterministic_score=50)
        s2_sub1 = make_test_submission(sess_id=sess2.id, q_id=s2_q1.id, sub_num=1, deterministic_score=80)
        s2_sub2 = make_test_submission(sess_id=sess2.id, q_id=s2_q2.id, sub_num=1, deterministic_score=100)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([sess1, sess2])), \
             patch.object(TechnicalCodingQuestionModel, "filter", side_effect=[MockQuerySet([s1_q1]), MockQuerySet([s2_q1, s2_q2])]), \
             patch.object(TechnicalCodingSubmissionModel, "filter", side_effect=[MockQuerySet([s1_sub]), MockQuerySet([s2_sub1, s2_sub2])]), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert report["sessions"] is not None
        assert len(report["sessions"]) == 2
        assert len(report["sessions"][0]["question_reports"]) == 1
        assert len(report["sessions"][1]["question_reports"]) == 2
        assert report["sessions"][1]["question_reports"][0]["deterministic_evaluation"]["deterministic_score"] == 80
        assert report["sessions"][1]["question_reports"][1]["deterministic_evaluation"]["deterministic_score"] == 100

    def test_06_legacy_snapshot_without_question_reports_compatibility(self):
        copilot_sid = uuid.uuid4()
        legacy_completed_snapshot = {
            "technical_coding": {
                "has_technical_coding": True,
                "session_id": str(uuid.uuid4()),
                "coding_round_status": "COMPLETED",
                "session_summary": {"latest_submission_status": "GRADED"},
                "qualitative_evaluation": {"evaluation_status": "COMPLETED", "overall_score": 8},
                # Note: no question_reports key
            }
        }
        with patch.object(TechnicalCodingSessionModel, "filter", side_effect=AssertionError("Should not hit DB")):
            _, changed = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, legacy_completed_snapshot)
            )
        assert changed is False

    def test_07_refresh_cases_running_submitted_failed_completed_and_no_submissions(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        q1 = make_test_question(sess_id=session.id, title="Q1")
        q1.question_number = 1
        q2 = make_test_question(sess_id=session.id, title="Q2")
        q2.question_number = 2

        q1_sub = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        q2_sub = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=1)
        ev1_done = make_test_evaluation(sub_id=q1_sub.id, status=EvaluationStatus.COMPLETED.value, overall_score=9)
        ev1_fail = make_test_evaluation(sub_id=q1_sub.id, status=EvaluationStatus.FAILED.value, overall_score=None, error_message="err")
        ev2_done = make_test_evaluation(sub_id=q2_sub.id, status=EvaluationStatus.COMPLETED.value, overall_score=8)

        # Case A: Q1 COMPLETED + Q2 RUNNING -> must refresh
        report_q2_running = {
            "technical_coding": {
                "has_technical_coding": True,
                "session_id": str(session.id),
                "coding_round_status": "IN_PROGRESS",
                "session_summary": {"latest_submission_status": "GRADED"},
                "qualitative_evaluation": {"evaluation_status": "COMPLETED", "overall_score": 9},
                "question_reports": [
                    {"question_id": str(q1.id), "qualitative_evaluation": {"evaluation_status": "COMPLETED"}, "latest_submission": {"status": "GRADED"}, "submission_history": []},
                    {"question_id": str(q2.id), "qualitative_evaluation": {"evaluation_status": "RUNNING"}, "latest_submission": {"status": "GRADED"}, "submission_history": []},
                ],
            }
        }
        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub, q2_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1_done, ev2_done])):
            refreshed_a, changed_a = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, report_q2_running)
            )
        assert changed_a is True
        assert refreshed_a["technical_coding"]["question_reports"][1]["qualitative_evaluation"]["evaluation_status"] == "COMPLETED"

        # Case B: Q1 COMPLETED + Q2 SUBMITTED (in-flight submission) -> must refresh
        report_q2_submitted = {
            "technical_coding": {
                "has_technical_coding": True,
                "session_id": str(session.id),
                "coding_round_status": "IN_PROGRESS",
                "session_summary": {"latest_submission_status": "GRADED"},
                "qualitative_evaluation": {"evaluation_status": "COMPLETED", "overall_score": 9},
                "question_reports": [
                    {"question_id": str(q1.id), "qualitative_evaluation": {"evaluation_status": "COMPLETED"}, "latest_submission": {"status": "GRADED"}, "submission_history": []},
                    {"question_id": str(q2.id), "qualitative_evaluation": {"evaluation_status": "NOT_STARTED"}, "latest_submission": {"status": "SUBMITTED"}, "submission_history": [{"status": "SUBMITTED"}]},
                ],
            }
        }
        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub, q2_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1_done, ev2_done])):
            refreshed_b, changed_b = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, report_q2_submitted)
            )
        assert changed_b is True
        assert refreshed_b["technical_coding"]["question_reports"][1]["latest_submission"]["status"] == "GRADED"

        # Case C: Q1 FAILED + Q2 COMPLETED (both terminal) -> must NOT hit DB
        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub, q2_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1_fail, ev2_done])):
            terminal_report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        with patch.object(TechnicalCodingSessionModel, "filter", side_effect=AssertionError("Should not hit DB")):
            _, changed_c = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, {"technical_coding": terminal_report})
            )
        assert changed_c is False

        # Case D: Question without submissions (NOT_STARTED) alongside COMPLETED Q1 -> terminal, must NOT hit DB
        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_sub])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1_done])):
            unattempted_q2_report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert len(unattempted_q2_report["question_reports"]) == 1
        assert unattempted_q2_report["question_reports"][0]["question_id"] == str(q1.id)
        with patch.object(TechnicalCodingSessionModel, "filter", side_effect=AssertionError("Should not hit DB")):
            _, changed_d = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, {"technical_coding": unattempted_q2_report})
            )
        assert changed_d is False

    def test_08_independent_submission_numbering_and_multiple_attempts_both_questions(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        q1 = make_test_question(sess_id=session.id, title="Q1")
        q1.question_number = 1
        q2 = make_test_question(sess_id=session.id, title="Q2")
        q2.question_number = 2

        # Both Q1 and Q2 have independent submission_number 1 and 2
        q1_s1 = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1, deterministic_score=20)
        q1_s2 = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=2, deterministic_score=60)
        q2_s1 = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=1, deterministic_score=50)
        q2_s2 = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=2, deterministic_score=100)

        ev_q1_s1 = make_test_evaluation(sub_id=q1_s1.id, overall_score=3)
        ev_q1_s2 = make_test_evaluation(sub_id=q1_s2.id, overall_score=6)
        ev_q2_s1 = make_test_evaluation(sub_id=q2_s1.id, overall_score=5)
        ev_q2_s2 = make_test_evaluation(sub_id=q2_s2.id, overall_score=10)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([q1_s1, q2_s1, q1_s2, q2_s2])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev_q1_s1, ev_q1_s2, ev_q2_s1, ev_q2_s2])):

            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        qr1, qr2 = report["question_reports"]
        assert [s["submission_number"] for s in qr1["submission_history"]] == [1, 2]
        assert [s["submission_id"] for s in qr1["submission_history"]] == [str(q1_s1.id), str(q1_s2.id)]
        assert qr1["latest_submission"]["submission_id"] == str(q1_s2.id)
        assert qr1["selected_submission"]["submission_id"] == str(q1_s2.id)
        assert qr1["qualitative_evaluation"]["overall_score"] == 6

        assert [s["submission_number"] for s in qr2["submission_history"]] == [1, 2]
        assert [s["submission_id"] for s in qr2["submission_history"]] == [str(q2_s1.id), str(q2_s2.id)]
        assert qr2["latest_submission"]["submission_id"] == str(q2_s2.id)
        assert qr2["selected_submission"]["submission_id"] == str(q2_s2.id)
        assert qr2["qualitative_evaluation"]["overall_score"] == 10


class TestPhase2313CodingRoundFinalization:
    """
    Phase 2.3.13: Verifies active coding rounds conclude to COMPLETED on interview
    finalization, transitioning only PUBLISHED questions while preserving SUPERSEDED.
    """

    def test_01_active_coding_session_becomes_completed_and_preserves_superseded(self):
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
        from services.copilot.src.technical_coding.constants import QuestionStatus

        copilot_sid = uuid.uuid4()
        tech_sess = make_test_session(copilot_sid=copilot_sid, status=TechnicalSessionStatus.IN_PROGRESS.value)
        tech_sess.completed_at = None
        tech_sess.save = AsyncMock()

        mock_q_qs = MagicMock()
        mock_q_qs.update = AsyncMock(return_value=1)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([tech_sess])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=mock_q_qs) as mock_q_filter:
            transitioned = run_async(TechnicalQuestionService.finalize_active_round_for_copilot_session(copilot_sid))

        assert transitioned is True
        assert tech_sess.status == TechnicalSessionStatus.COMPLETED.value
        assert tech_sess.completed_at is not None
        tech_sess.save.assert_awaited_once()
        # Only PUBLISHED questions are transitioned; SUPERSEDED questions remain untouched
        mock_q_filter.assert_called_once_with(
            technical_session_id=tech_sess.id,
            status=QuestionStatus.PUBLISHED.value,
        )
        mock_q_qs.update.assert_awaited_once_with(status=QuestionStatus.COMPLETED.value)

    def test_02_already_terminal_coding_session_unchanged_and_idempotent(self):
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService

        for terminal_status in (
            TechnicalSessionStatus.COMPLETED.value,
            TechnicalSessionStatus.EXPIRED.value,
            TechnicalSessionStatus.FAILED.value,
        ):
            copilot_sid = uuid.uuid4()
            tech_sess = make_test_session(copilot_sid=copilot_sid, status=terminal_status)
            tech_sess.save = AsyncMock()

            with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([tech_sess])), \
                 patch.object(TechnicalCodingQuestionModel, "filter") as mock_q_filter:
                transitioned = run_async(
                    TechnicalQuestionService.finalize_active_round_for_copilot_session(copilot_sid)
                )

            assert transitioned is False
            assert tech_sess.status == terminal_status
            tech_sess.save.assert_not_awaited()
            mock_q_filter.assert_not_called()

    def test_03_missing_coding_session_handled_safely(self):
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([])):
            assert run_async(TechnicalQuestionService.finalize_active_round_for_copilot_session(uuid.uuid4())) is False
        assert run_async(TechnicalQuestionService.finalize_active_round_for_copilot_session("not-a-uuid")) is False

    def test_04_finalize_report_concludes_active_round_and_failure_leaves_state_intact(self):
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService

        copilot_sid = str(uuid.uuid4())
        mock_repo = MagicMock()
        mock_repo.save_session = AsyncMock()
        engine = CopilotSessionEngine(session_id=copilot_sid, repo=mock_repo)
        engine.jd = "Python Engineer"
        engine.resume = "5 years Python"
        engine.transcript = [{"speaker": "Candidate", "text": "Hello"}]
        engine.confirmed_qa_pairs = [{"question": "Q", "answer": "A", "accuracy_score": 80}]
        engine.enable_optimized_final_eval = False
        engine.enable_final_eval_shadow = False

        # Case A: Successful finalization concludes coding session BEFORE aggregating report
        completed_tc = {
            "has_technical_coding": True,
            "session_id": str(uuid.uuid4()),
            "coding_round_status": "COMPLETED",
            "session_summary": {"coding_round_status": "COMPLETED"},
            "deterministic_evaluation": {"deterministic_score": None, "total_test_cases": 0},
            "qualitative_evaluation": {"evaluation_status": "COMPLETED", "overall_score": 8},
            "submissions": [],
            "questions": [],
            "question_reports": [],
        }
        mock_eval_res = {
            "overall_score": 80,
            "qa_accuracy_average": 80,
            "holistic_competency": {"score": 80, "dimensions": {}},
        }
        with patch("services.copilot.src.services.final_evaluation.FinalEvaluationService.evaluate_final_interview", new=AsyncMock(return_value=mock_eval_res)), \
             patch.object(TechnicalQuestionService, "finalize_active_round_for_copilot_session", new=AsyncMock(return_value=True)) as mock_fin, \
             patch.object(TechnicalCodingReportService, "aggregate_technical_coding_report", new=AsyncMock(return_value=completed_tc)):
            res = run_async(engine.finalize_report())

        assert res["is_finalized"] is True
        assert res["technical_coding"]["coding_round_status"] == "COMPLETED"
        mock_fin.assert_awaited_once_with(copilot_sid)

        # Case B: Report-generation failure earlier in finalize_report does NOT conclude coding round
        engine2 = CopilotSessionEngine(session_id=str(uuid.uuid4()), repo=mock_repo)
        engine2.transcript = [{"speaker": "Candidate", "text": "Hello"}]
        engine2.confirmed_qa_pairs = []
        engine2.enable_optimized_final_eval = False
        engine2.enable_final_eval_shadow = False

        with patch("services.copilot.src.services.final_evaluation.FinalEvaluationService.evaluate_final_interview", new=AsyncMock(side_effect=RuntimeError("LLM down"))), \
             patch.object(TechnicalQuestionService, "finalize_active_round_for_copilot_session", new=AsyncMock()) as mock_fin2:
            res2 = run_async(engine2.finalize_report())

        assert res2["is_finalized"] is False
        mock_fin2.assert_not_awaited()


class TestPhase2314ScoringAndReportSimplification:
    """
    Phase 2.3.14: Verifies 4-dimension question scoring, equal-weight coding_round_score
    aggregation, exclusion of pending/running/failed questions, null when none completed,
    async refresh recalculation, legacy 5-dimension compatibility, and multi-session isolation.
    """

    def _make_eval_with_dims(
        self,
        sub_id: uuid.UUID,
        ps: float,
        cq: float,
        tc: float,
        sc: float,
        status: str = EvaluationStatus.COMPLETED.value,
        include_legacy_best_practices: bool = False,
    ) -> TechnicalCodingEvaluationModel:
        ev = MagicMock(spec=TechnicalCodingEvaluationModel)
        ev.id = uuid.uuid4()
        ev.submission_id = sub_id
        ev.status = status
        ev.problem_solving_score = int(round(ps))
        ev.code_quality_score = int(round(cq))
        ev.algorithmic_efficiency_score = int(round(tc))
        ev.overall_qualitative_score = int(round(ps * 0.35 + cq * 0.25 + tc * 0.20 + sc * 0.20))
        ev.feedback = "Legacy feedback" if include_legacy_best_practices else None
        ev.strengths = ["Legacy strength"] if include_legacy_best_practices else []
        ev.improvement_areas = ["Legacy improvement"] if include_legacy_best_practices else []
        ev.complexity_analysis = {}
        ev.evaluation_data = {
            "dimensions": {
                "problem_solving": {"score": ps},
                "code_quality": {"score": cq},
                "time_complexity": {"score": tc},
                "space_complexity": {"score": sc},
                **(
                    {"best_practices": {"score": 10, "explanation": "Legacy explanation"}}
                    if include_legacy_best_practices
                    else {}
                ),
            },
        }
        ev.evaluated_at = datetime.now(timezone.utc)
        return ev

    def test_01_two_questions_8_5_and_7_5_produce_aggregate_8_0(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        q1 = make_test_question(sess_id=session.id, question_number=1, title="Q1")
        q2 = make_test_question(sess_id=session.id, question_number=2, title="Q2")
        sub1 = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        sub2 = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=1)

        # Q1: 9*0.35 + 8*0.25 + 8*0.20 + 9*0.20 = 3.15 + 2.00 + 1.60 + 1.80 = 8.55 -> wait, exact 8.5:
        # 8*0.35 + 9*0.25 + 8.5*0.20 + 8.75*0.20 = 2.8 + 2.25 + 1.7 + 1.75 = 8.5
        ev1 = self._make_eval_with_dims(sub1.id, ps=8, cq=9, tc=8.5, sc=8.75)
        # Q2: 8*0.35 + 7*0.25 + 8*0.20 + 6.75*0.20 = 2.8 + 1.75 + 1.6 + 1.35 = 7.5
        ev2 = self._make_eval_with_dims(sub2.id, ps=8, cq=7, tc=8, sc=6.75)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([sub1, sub2])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2])):
            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert report["question_reports"][0]["question_score"] == 8.5
        assert report["question_reports"][1]["question_score"] == 7.5
        assert report["coding_round_score"] == 8.0

    def test_02_pending_running_failed_excluded_and_none_completed_returns_null(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        q1 = make_test_question(sess_id=session.id, question_number=1, title="Completed Q")
        q2 = make_test_question(sess_id=session.id, question_number=2, title="Pending Q")
        q3 = make_test_question(sess_id=session.id, question_number=3, title="Running Q")
        q4 = make_test_question(sess_id=session.id, question_number=4, title="Failed Q")

        s1 = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        s2 = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=1)
        s3 = make_test_submission(sess_id=session.id, q_id=q3.id, sub_num=1)
        s4 = make_test_submission(sess_id=session.id, q_id=q4.id, sub_num=1)

        ev1 = self._make_eval_with_dims(s1.id, ps=8, cq=9, tc=8.5, sc=8.75, status=EvaluationStatus.COMPLETED.value)
        ev2 = make_test_evaluation(sub_id=s2.id, status=EvaluationStatus.PENDING.value)
        ev3 = make_test_evaluation(sub_id=s3.id, status=EvaluationStatus.RUNNING.value)
        ev4 = make_test_evaluation(sub_id=s4.id, status=EvaluationStatus.FAILED.value, error_message="Timeout")

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2, q3, q4])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([s1, s2, s3, s4])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2, ev3, ev4])):
            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert report["question_reports"][0]["question_score"] == 8.5
        assert report["question_reports"][1]["question_score"] is None
        assert report["question_reports"][2]["question_score"] is None
        assert report["question_reports"][3]["question_score"] is None
        # Only Q1 is completed; Q2/Q3/Q4 excluded (NOT treated as 0)
        assert report["coding_round_score"] == 8.5

        # When NO questions have completed evaluations -> coding_round_score is None
        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q2, q3, q4])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([s2, s3, s4])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev2, ev3, ev4])):
            none_report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert none_report["coding_round_score"] is None

    def test_03_refresh_recalculates_aggregate_when_async_eval_completes(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        q1 = make_test_question(sess_id=session.id, question_number=1, title="Q1")
        q2 = make_test_question(sess_id=session.id, question_number=2, title="Q2")
        s1 = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        s2 = make_test_submission(sess_id=session.id, q_id=q2.id, sub_num=1)

        ev1 = self._make_eval_with_dims(s1.id, ps=8, cq=9, tc=8.5, sc=8.75)
        ev2_pending = make_test_evaluation(sub_id=s2.id, status=EvaluationStatus.PENDING.value)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([s1, s2])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2_pending])):
            initial_tc = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert initial_tc["coding_round_score"] == 8.5

        ev2_done = self._make_eval_with_dims(s2.id, ps=8, cq=7, tc=8, sc=6.75)
        final_report = {"technical_coding": initial_tc}
        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([s1, s2])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([ev1, ev2_done])):
            refreshed, changed = run_async(
                TechnicalCodingReportService.refresh_report_technical_coding(copilot_sid, final_report)
            )

        assert changed is True
        assert refreshed["technical_coding"]["coding_round_score"] == 8.0

    def test_04_legacy_five_dimension_records_remain_readable_without_mutation(self):
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)
        q1 = make_test_question(sess_id=session.id, question_number=1, title="Legacy Q")
        s1 = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        legacy_ev = self._make_eval_with_dims(
            s1.id, ps=9, cq=8, tc=7, sc=6, include_legacy_best_practices=True
        )

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([s1])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([legacy_ev])):
            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        # 9*0.35 + 8*0.25 + 7*0.20 + 6*0.20 = 7.75
        assert report["question_reports"][0]["question_score"] == 7.75
        assert report["coding_round_score"] == 7.75
        qual = report["qualitative_evaluation"]
        assert "best_practices_score" not in qual
        assert "strengths" not in qual
        assert "feedback" not in qual
        # Original in-memory/DB record remains completely untouched
        assert "best_practices" in legacy_ev.evaluation_data["dimensions"]
        assert legacy_ev.strengths == ["Legacy strength"]

    def test_05_excludes_unpublished_or_unsubmitted_questions_from_report(self):
        """Only published questions with candidate submissions appear in question_reports and questions."""
        copilot_sid = uuid.uuid4()
        session = make_test_session(copilot_sid=copilot_sid)

        q1 = make_test_question(sess_id=session.id, question_number=1, title="Published & Submitted (Superseded)")
        q1.status = "SUPERSEDED"
        q1.published_at = datetime.now(timezone.utc)

        q2 = make_test_question(sess_id=session.id, question_number=2, title="Unpublished Draft")
        q2.status = "GENERATED"
        q2.published_at = None

        q3 = make_test_question(sess_id=session.id, question_number=3, title="Published & Submitted (Completed)")
        q3.status = "COMPLETED"
        q3.published_at = datetime.now(timezone.utc)

        q4 = make_test_question(sess_id=session.id, question_number=4, title="Published Without Submission")
        q4.status = "PUBLISHED"
        q4.published_at = datetime.now(timezone.utc)

        s1 = make_test_submission(sess_id=session.id, q_id=q1.id, sub_num=1)
        s3 = make_test_submission(sess_id=session.id, q_id=q3.id, sub_num=1)

        with patch.object(TechnicalCodingSessionModel, "filter", return_value=MockQuerySet([session])), \
             patch.object(TechnicalCodingQuestionModel, "filter", return_value=MockQuerySet([q1, q2, q3, q4])), \
             patch.object(TechnicalCodingSubmissionModel, "filter", return_value=MockQuerySet([s1, s3])), \
             patch.object(TechnicalCodingEvaluationModel, "filter", return_value=MockQuerySet([])):
            report = run_async(TechnicalCodingReportService.aggregate_technical_coding_report(copilot_sid))

        assert len(report["question_reports"]) == 2
        assert [qr["question_id"] for qr in report["question_reports"]] == [str(q1.id), str(q3.id)]
        assert [q["question_id"] for q in report["questions"]] == [str(q1.id), str(q3.id)]





