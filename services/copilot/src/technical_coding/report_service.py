import uuid
from datetime import datetime
from typing import Optional, Dict, Any, List, Union, Tuple
from loguru import logger

from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    QuestionStatus,
    SubmissionStatus,
    EvaluationStatus,
    DEFAULT_RUBRIC_WEIGHTS,
    MIN_RUBRIC_SCORE,
    MAX_RUBRIC_SCORE,
    calculate_weighted_score,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.schemas import TechnicalCodingReportResponse


def _iso(dt: Optional[datetime]) -> Optional[str]:
    """Formats a datetime object to an ISO 8601 string or returns None."""
    if not dt:
        return None
    return dt.isoformat()


class TechnicalCodingReportService:
    """
    Aggregates technical coding assessment results (questions, submissions,
    deterministic grading, and AI qualitative evaluations) for inclusion
    in the final interview report.
    """

    @staticmethod
    def _build_deterministic_evaluation(
        selected_sub: Optional[TechnicalCodingSubmissionModel],
    ) -> Dict[str, Any]:
        """Builds deterministic grading summary for a single submission (0-test-safe)."""
        if not selected_sub or selected_sub.status in (
            SubmissionStatus.SUBMITTED.value,
            SubmissionStatus.RUNNING_TESTS.value,
        ):
            return {
                "deterministic_score": None,
                "total_test_cases": 0,
                "passed_test_cases": 0,
                "failed_test_cases": 0,
                "visible_tests_passed": 0,
                "visible_tests_total": 0,
                "hidden_tests_passed": 0,
                "hidden_tests_total": 0,
                "grading_status": selected_sub.grading_status if selected_sub else None,
            }
        if (selected_sub.tests_total or 0) == 0:
            # Sample-only question: deterministic score remains strictly null (never artificial 0)
            return {
                "deterministic_score": None,
                "total_test_cases": 0,
                "passed_test_cases": 0,
                "failed_test_cases": 0,
                "visible_tests_passed": 0,
                "visible_tests_total": 0,
                "hidden_tests_passed": 0,
                "hidden_tests_total": 0,
                "grading_status": None,
            }
        tot = selected_sub.tests_total or 0
        passed = selected_sub.tests_passed or 0
        failed = max(0, tot - passed)
        return {
            "deterministic_score": selected_sub.deterministic_score,
            "total_test_cases": tot,
            "passed_test_cases": passed,
            "failed_test_cases": failed,
            "visible_tests_passed": selected_sub.visible_tests_passed or 0,
            "visible_tests_total": selected_sub.visible_tests_total or 0,
            "hidden_tests_passed": selected_sub.hidden_tests_passed or 0,
            "hidden_tests_total": selected_sub.hidden_tests_total or 0,
            "grading_status": selected_sub.grading_status,
        }

    @staticmethod
    def _extract_dimension_score(val: Any) -> Optional[float]:
        """Returns a rounded float score in 0-10 when valid, otherwise None."""
        if val is None or isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        fval = float(val)
        if fval < float(MIN_RUBRIC_SCORE) or fval > float(MAX_RUBRIC_SCORE):
            return None
        return round(fval, 2)

    @classmethod
    def _extract_completed_scores(
        cls,
        eval_record: TechnicalCodingEvaluationModel,
    ) -> Dict[str, Optional[float]]:
        """
        Extracts the 4 required dimension scores and deterministic weighted overall score
        from both new 4-dimension and legacy 5-dimension evaluation records without mutating DB.
        """
        eval_data = eval_record.evaluation_data or {}
        dims = eval_data.get("dimensions", {}) if isinstance(eval_data, dict) else {}
        comp_analysis = eval_record.complexity_analysis or {}

        def _dim_score(dim_key: str, fallback: Any = None) -> Optional[float]:
            dim_obj = dims.get(dim_key) if isinstance(dims, dict) else None
            if isinstance(dim_obj, dict):
                s = cls._extract_dimension_score(dim_obj.get("score"))
                if s is not None:
                    return s
            elif not isinstance(dim_obj, bool) and isinstance(dim_obj, (int, float)):
                s = cls._extract_dimension_score(dim_obj)
                if s is not None:
                    return s
            return cls._extract_dimension_score(fallback)

        ps_score = _dim_score("problem_solving", eval_record.problem_solving_score)
        cq_score = _dim_score("code_quality", eval_record.code_quality_score)

        tc_fallback = eval_record.algorithmic_efficiency_score
        if tc_fallback is None and isinstance(comp_analysis, dict):
            tc_obj = comp_analysis.get("time_complexity")
            if isinstance(tc_obj, dict):
                tc_fallback = tc_obj.get("score")
        tc_score = _dim_score("time_complexity", tc_fallback)

        sc_fallback = None
        if isinstance(comp_analysis, dict):
            sc_obj = comp_analysis.get("space_complexity")
            if isinstance(sc_obj, dict):
                sc_fallback = sc_obj.get("score")
        sc_score = _dim_score("space_complexity", sc_fallback)

        overall_score: Optional[float] = None
        if all(s is not None for s in (ps_score, cq_score, tc_score, sc_score)):
            overall_score = calculate_weighted_score(
                {
                    "problem_solving": ps_score,
                    "code_quality": cq_score,
                    "time_complexity": tc_score,
                    "space_complexity": sc_score,
                },
                weights=DEFAULT_RUBRIC_WEIGHTS,
            )
        else:
            calc = eval_data.get("calculated_score") if isinstance(eval_data, dict) else None
            overall_score = cls._extract_dimension_score(calc)
            if overall_score is None:
                overall_score = cls._extract_dimension_score(eval_record.overall_qualitative_score)

        return {
            "overall_score": overall_score,
            "problem_solving_score": ps_score,
            "code_quality_score": cq_score,
            "time_complexity_score": tc_score,
            "space_complexity_score": sc_score,
        }

    @classmethod
    def _build_qualitative_evaluation(
        cls,
        selected_eval: Optional[TechnicalCodingEvaluationModel],
    ) -> Dict[str, Any]:
        """Builds 4-dimension qualitative AI evaluation payload for a single submission."""
        if not selected_eval:
            return {
                "evaluation_status": "NOT_STARTED",
                "overall_score": None,
                "problem_solving_score": None,
                "code_quality_score": None,
                "time_complexity_score": None,
                "space_complexity_score": None,
                "error": None,
            }
        if selected_eval.status in (
            EvaluationStatus.PENDING.value,
            EvaluationStatus.RUNNING.value,
        ):
            return {
                "evaluation_status": selected_eval.status,
                "overall_score": None,
                "problem_solving_score": None,
                "code_quality_score": None,
                "time_complexity_score": None,
                "space_complexity_score": None,
                "error": None,
            }
        if selected_eval.status == EvaluationStatus.FAILED.value:
            return {
                "evaluation_status": EvaluationStatus.FAILED.value,
                "overall_score": None,
                "problem_solving_score": None,
                "code_quality_score": None,
                "time_complexity_score": None,
                "space_complexity_score": None,
                "error": selected_eval.error_message or "Evaluation execution failed.",
            }

        extracted = cls._extract_completed_scores(selected_eval)
        return {
            "evaluation_status": EvaluationStatus.COMPLETED.value,
            "overall_score": extracted["overall_score"],
            "problem_solving_score": extracted["problem_solving_score"],
            "code_quality_score": extracted["code_quality_score"],
            "time_complexity_score": extracted["time_complexity_score"],
            "space_complexity_score": extracted["space_complexity_score"],
            "error": None,
        }

    @classmethod
    def _build_question_assessment(
        cls,
        question: TechnicalCodingQuestionModel,
        q_submissions: List[TechnicalCodingSubmissionModel],
        eval_map: Dict[Any, TechnicalCodingEvaluationModel],
    ) -> Dict[str, Any]:
        """
        Builds an isolated assessment dict for a single coding question using
        only submissions linked to that question.
        """
        ordered_subs = sorted(q_submissions, key=lambda s: (s.submission_number or 0))
        latest_sub = ordered_subs[-1] if ordered_subs else None
        selected_sub = latest_sub
        selected_eval = eval_map.get(selected_sub.id) if selected_sub else None

        prog_lang = None
        if latest_sub and latest_sub.programming_language:
            prog_lang = latest_sub.programming_language
        elif question.programming_language:
            prog_lang = question.programming_language

        submission_history = []
        for s in ordered_subs:
            ev = eval_map.get(s.id)
            s_tot = s.tests_total or 0
            s_pass = s.tests_passed or 0
            submission_history.append({
                "submission_id": str(s.id),
                "question_id": str(question.id),
                "question_number": question.question_number,
                "submission_number": s.submission_number,
                "submitted_at": _iso(s.submitted_at or s.created_at),
                "programming_language": s.programming_language,
                "source_code": s.candidate_code,
                "status": s.status,
                "execution_status": s.execution_status,
                "grading_status": s.grading_status,
                "deterministic_score": s.deterministic_score,
                "total_test_cases": s_tot,
                "passed_test_cases": s_pass,
                "failed_test_cases": max(0, s_tot - s_pass),
                "visible_tests_passed": s.visible_tests_passed or 0,
                "visible_tests_total": s.visible_tests_total or 0,
                "hidden_tests_passed": s.hidden_tests_passed or 0,
                "hidden_tests_total": s.hidden_tests_total or 0,
                "evaluation_status": ev.status if ev else None,
                "overall_qualitative_score": (
                    cls._extract_completed_scores(ev)["overall_score"]
                    if (ev and ev.status == EvaluationStatus.COMPLETED.value)
                    else None
                ),
            })

        latest_submission_dict = None
        if latest_sub:
            latest_submission_dict = {
                "submission_id": str(latest_sub.id),
                "question_id": str(question.id),
                "question_number": question.question_number,
                "submission_number": latest_sub.submission_number,
                "submitted_at": _iso(latest_sub.submitted_at or latest_sub.created_at),
                "programming_language": latest_sub.programming_language,
                "source_code": latest_sub.candidate_code,
                "status": latest_sub.status,
                "execution_status": latest_sub.execution_status,
                "grading_status": latest_sub.grading_status,
                "deterministic_score": latest_sub.deterministic_score,
            }

        selected_submission_dict = None
        if selected_sub:
            selected_submission_dict = {
                "submission_id": str(selected_sub.id),
                "question_id": str(question.id),
                "question_number": question.question_number,
                "submission_number": selected_sub.submission_number,
                "submitted_at": _iso(selected_sub.submitted_at or selected_sub.created_at),
                "programming_language": selected_sub.programming_language,
                "source_code": selected_sub.candidate_code,
                "is_latest": True,
                "selection_reason": "latest_submission",
            }

        qualitative_eval_dict = cls._build_qualitative_evaluation(selected_eval)

        return {
            "question_id": str(question.id),
            "question_number": question.question_number,
            "question_title": question.title,
            "problem_description": question.description,
            "difficulty": question.difficulty,
            "language": prog_lang,
            "status": question.status,
            "attempts_count": len(ordered_subs),
            "question_score": qualitative_eval_dict.get("overall_score"),
            "latest_submission": latest_submission_dict,
            "selected_submission": selected_submission_dict,
            "submission_history": submission_history,
            "deterministic_evaluation": cls._build_deterministic_evaluation(selected_sub),
            "qualitative_evaluation": qualitative_eval_dict,
        }

    @classmethod
    async def aggregate_technical_coding_report(
        cls,
        copilot_session_id: Union[str, uuid.UUID],
    ) -> Optional[Dict[str, Any]]:
        """
        Queries and aggregates the technical coding assessment state for a given
        Copilot interview session. Returns None if no technical coding round exists.
        """
        try:
            sid = uuid.UUID(str(copilot_session_id))
        except (ValueError, AttributeError):
            logger.warning(f"[ReportService] Invalid copilot_session_id: '{copilot_session_id}'")
            return None

        # Fetch all technical coding sessions for this copilot session (ordered chronologically)
        tech_sessions = await TechnicalCodingSessionModel.filter(
            copilot_session_id=sid
        ).order_by("created_at")

        if not tech_sessions:
            return None

        # Gather sessions data (supporting multiple sessions if present)
        sessions_data = []
        for sess in tech_sessions:
            sess_report = await cls._build_single_session_report(sess)
            sessions_data.append(sess_report)

        # Primary session is the latest one
        primary_report = sessions_data[-1]

        if len(tech_sessions) > 1:
            primary_report["sessions"] = sessions_data
        else:
            primary_report["sessions"] = None

        return primary_report

    @classmethod
    async def _build_single_session_report(
        cls,
        tech_session: TechnicalCodingSessionModel,
    ) -> Dict[str, Any]:
        """
        Builds the structured technical coding report for a single coding session,
        grouping submissions strictly by their associated question_id.
        """
        # Retrieve all questions for this session ordered by question_number
        questions = await TechnicalCodingQuestionModel.filter(
            technical_session_id=tech_session.id
        ).order_by("question_number")

        # Retrieve all submissions for this session ordered by submission_number
        submissions = await TechnicalCodingSubmissionModel.filter(
            technical_session_id=tech_session.id
        ).order_by("submission_number")

        # Fetch all associated evaluation records in a single query
        sub_ids = [s.id for s in submissions]
        eval_records = (
            await TechnicalCodingEvaluationModel.filter(submission_id__in=sub_ids)
            if sub_ids
            else []
        )
        eval_map = {e.submission_id: e for e in eval_records}

        # Group submissions strictly by their question_id foreign key
        subs_by_question: Dict[Any, List[TechnicalCodingSubmissionModel]] = {}
        for s in submissions:
            qid = getattr(s, "question_id", None)
            if qid is None and len(questions) == 1:
                qid = questions[0].id
            subs_by_question.setdefault(qid, []).append(s)

        # Include only questions published by the interviewer that also have candidate submissions
        published_statuses = {
            QuestionStatus.PUBLISHED.value,
            QuestionStatus.SUPERSEDED.value,
            QuestionStatus.COMPLETED.value,
        }
        reportable_questions = [
            q
            for q in questions
            if (getattr(q, "published_at", None) is not None or q.status in published_statuses)
            and bool(subs_by_question.get(q.id))
        ]

        # Build independent per-question reports
        question_reports = [
            cls._build_question_assessment(
                question=q,
                q_submissions=subs_by_question.get(q.id, []),
                eval_map=eval_map,
            )
            for q in reportable_questions
        ]

        # Mirror Question 1's report only for legacy top-level fields (never aggregate across questions)
        if question_reports:
            q1 = question_reports[0]
            q1_latest = q1["latest_submission"]
            session_summary = {
                "coding_round_status": tech_session.status,
                "question_title": q1["question_title"],
                "problem_description": q1["problem_description"],
                "programming_language": q1["language"],
                "submission_attempts_count": q1["attempts_count"],
                "latest_submission_status": q1_latest["status"] if q1_latest else None,
            }
            deterministic_evaluation = q1["deterministic_evaluation"]
            qualitative_evaluation = q1["qualitative_evaluation"]
            latest_submission_dict = q1["latest_submission"]
            selected_submission_dict = q1["selected_submission"]
            submission_history = q1["submission_history"]
        else:
            session_summary = {
                "coding_round_status": tech_session.status,
                "question_title": None,
                "problem_description": None,
                "programming_language": None,
                "submission_attempts_count": 0,
                "latest_submission_status": None,
            }
            deterministic_evaluation = cls._build_deterministic_evaluation(None)
            qualitative_evaluation = cls._build_qualitative_evaluation(None)
            latest_submission_dict = None
            selected_submission_dict = None
            submission_history = []

        # Questions summary
        questions_summary = [
            {
                "question_id": str(q.id),
                "question_number": q.question_number,
                "title": q.title,
                "description": q.description,
                "difficulty": q.difficulty,
                "programming_language": q.programming_language,
                "status": q.status,
            }
            for q in reportable_questions
        ]

        # Aggregate coding round score: equal-weight average of completed question scores
        evaluated_question_scores = [
            qr["question_score"]
            for qr in question_reports
            if (
                (qr.get("qualitative_evaluation") or {}).get("evaluation_status") == EvaluationStatus.COMPLETED.value
                and isinstance(qr.get("question_score"), (int, float))
                and not isinstance(qr.get("question_score"), bool)
            )
        ]
        coding_round_score = (
            round(sum(evaluated_question_scores) / len(evaluated_question_scores), 2)
            if evaluated_question_scores
            else None
        )

        report_payload = {
            "has_technical_coding": True,
            "session_id": str(tech_session.id),
            "coding_round_status": tech_session.status,
            "coding_round_score": coding_round_score,
            "session_summary": session_summary,
            "deterministic_evaluation": deterministic_evaluation,
            "qualitative_evaluation": qualitative_evaluation,
            "latest_submission": latest_submission_dict,
            "selected_submission": selected_submission_dict,
            "submissions": submission_history,
            "questions": questions_summary,
            "question_reports": question_reports,
        }

        # Contract validation through schema
        validated = TechnicalCodingReportResponse(**report_payload)
        return validated.model_dump() if hasattr(validated, "model_dump") else validated.dict()

    @classmethod
    def _has_in_flight_work(cls, tc_section: Dict[str, Any]) -> bool:
        """Checks top-level, question_reports, and sessions for pending/running work."""
        if not isinstance(tc_section, dict):
            return False

        in_flight_eval_states = (
            EvaluationStatus.PENDING.value,
            EvaluationStatus.RUNNING.value,
        )
        in_flight_sub_states = (
            SubmissionStatus.SUBMITTED.value,
            SubmissionStatus.RUNNING_TESTS.value,
        )

        # Legacy / top-level checks
        qual_eval = tc_section.get("qualitative_evaluation") or {}
        if qual_eval.get("evaluation_status") in in_flight_eval_states:
            return True

        sess_summary = tc_section.get("session_summary") or {}
        if sess_summary.get("latest_submission_status") in in_flight_sub_states:
            return True

        # Per-question checks
        for qr in tc_section.get("question_reports") or []:
            if not isinstance(qr, dict):
                continue
            q_qual = qr.get("qualitative_evaluation") or {}
            if q_qual.get("evaluation_status") in in_flight_eval_states:
                return True
            q_latest = qr.get("latest_submission") or {}
            if q_latest.get("status") in in_flight_sub_states:
                return True
            for sub in qr.get("submission_history") or []:
                if not isinstance(sub, dict):
                    continue
                if sub.get("status") in in_flight_sub_states:
                    return True
                if sub.get("evaluation_status") in in_flight_eval_states:
                    return True

        # Multi-session checks
        for child_sess in tc_section.get("sessions") or []:
            if cls._has_in_flight_work(child_sess):
                return True

        return False

    @classmethod
    async def refresh_report_technical_coding(
        cls,
        copilot_session_id: Union[str, uuid.UUID],
        final_report: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], bool]:
        """
        Refreshes the technical_coding section in final_report if it was previously
        pending, running, or unpopulated while a technical coding session was configured.
        Avoids stale pending evaluation data across reports.
        Returns (updated_final_report, has_changed).
        """
        if not isinstance(final_report, dict):
            return final_report, False

        try:
            sid = uuid.UUID(str(copilot_session_id))
        except (ValueError, AttributeError):
            return final_report, False

        existing_tc = final_report.get("technical_coding")

        # 1. If technical_coding was explicitly evaluated as None (no coding round), skip DB query.
        if "technical_coding" in final_report and existing_tc is None:
            return final_report, False

        # 2. If technical_coding already exists and no question/session is in-flight, skip DB query.
        if isinstance(existing_tc, dict) and not cls._has_in_flight_work(existing_tc):
            return final_report, False

        # 3. Query fresh technical coding state
        fresh_tc = await cls.aggregate_technical_coding_report(sid)

        # 4. If fresh state differs from existing, update report
        if fresh_tc != existing_tc:
            final_report["technical_coding"] = fresh_tc
            return final_report, True

        return final_report, False
