"""
Unit tests for Phase 5 Stage A — Backend Executable-Language Integration.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from services.copilot.src.technical_coding.constants import ProgrammingLanguage, QuestionStatus
from services.copilot.src.technical_coding.execution_schemas import CandidateCodeExecutionRequest
from services.copilot.src.technical_coding.execution_service import TechnicalExecutionService
from services.copilot.src.technical_coding.models import TechnicalCodingQuestionModel
from services.copilot.src.technical_coding.piston_client import PistonClient
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
from services.copilot.src.technical_coding.schemas import CandidateSubmissionRequest
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService


@pytest.mark.parametrize(
    "lang,expected_piston,expected_file",
    [
        ("python", "python", "solution.py"),
        ("javascript", "javascript", "solution.js"),
        ("java", "java-compiled", "Main.java"),
        ("csharp", "csharp", "Program.cs"),
        ("typescript", "typescript", "solution.ts"),
    ],
)
def test_piston_client_maps_all_five_executable_languages(lang, expected_piston, expected_file):
    client = PistonClient(base_url="http://127.0.0.1:2000/api/v2")
    piston_lang, version, filename = client._get_target_language_and_version(lang)
    assert piston_lang == expected_piston
    assert version == "*"
    assert filename == expected_file


@pytest.mark.parametrize("lang", ["python", "javascript", "java", "csharp", "typescript"])
def test_run_schema_accepts_all_five_executable_languages(lang):
    req = CandidateCodeExecutionRequest(
        token="a" * 32,
        language=lang,
        source_code="print(1)",
    )
    assert req.language == lang


@pytest.mark.parametrize("lang", ["sql", "xquery", "ruby", "go"])
def test_run_schema_rejects_query_and_unsupported_languages(lang):
    with pytest.raises(ValidationError):
        CandidateCodeExecutionRequest(
            token="a" * 32,
            language=lang,
            source_code="SELECT 1;",
        )


def test_jd_derived_config_retains_java_csharp_typescript():
    jd = "Senior Engineer with 5 years in Python, Java (Spring Boot), C# (.NET), and TypeScript (Angular)."
    cfg = TechnicalSessionService.build_jd_derived_config(jd)
    assert "python" in cfg.languages
    assert "java" in cfg.languages
    assert "csharp" in cfg.languages
    assert "typescript" in cfg.languages


def test_resolve_allowed_languages_strictly_uses_language_topic():
    q = MagicMock()
    q.topic = "java"
    q.programming_language = "python,javascript"
    q.question_data = {"supported_languages": ["python", "javascript"]}
    assert TechnicalQuestionService.resolve_allowed_languages_for_question(q) == ["java"]

    sanitized = TechnicalQuestionService.sanitize_question_for_candidate(
        MagicMock(
            id=uuid.uuid4(),
            question_number=1,
            title="Java Streams",
            description="Filter list",
            difficulty="medium",
            topic="java",
            programming_language="python,javascript",
            question_data={"supported_languages": ["python", "javascript"]},
            published_at=None,
        )
    )
    assert sanitized["supported_languages"] == ["java"]
    assert sanitized["programming_language"] == "java"


@pytest.mark.asyncio
async def test_execution_rejects_language_mismatch_against_published_question():
    exec_svc = TechnicalExecutionService(execution_client=MagicMock())
    req = CandidateCodeExecutionRequest(
        token="a" * 32,
        language="python",
        source_code="print(1)",
    )
    auth_res = {
        "valid": True,
        "status": "IN_PROGRESS",
        "session_id": str(uuid.uuid4()),
        "languages": ["python", "java"],
        "question": {
            "id": str(uuid.uuid4()),
            "supported_languages": ["java"],
        },
    }
    with patch(
        "services.copilot.src.technical_coding.execution_service.TechnicalSessionService.validate_candidate_token",
        new_callable=AsyncMock,
        return_value=auth_res,
    ):
        with pytest.raises(HTTPException) as exc:
            await exec_svc.execute_code(req, client_ip="127.0.0.1")
    assert exc.value.status_code == 400
    assert "java" in exc.value.detail


@pytest.mark.asyncio
async def test_submission_rejects_language_different_from_published_question():
    tech_sid = uuid.uuid4()
    q_id = uuid.uuid4()
    question = MagicMock()
    question.id = q_id
    question.topic = "typescript"
    question.programming_language = "python,javascript"
    question.question_data = {"supported_languages": ["python", "javascript"]}
    question.status = QuestionStatus.PUBLISHED.value

    tech_session = MagicMock()
    tech_session.configuration = {"languages": ["python", "typescript"]}

    with (
        patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", new_callable=AsyncMock, return_value=question),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock, return_value=tech_session),
    ):
        with pytest.raises(ValueError) as exc:
            await TechnicalSubmissionService.create_submission_snapshot(
                technical_session_id=tech_sid,
                question_id=q_id,
                programming_language="python",
                candidate_code="print(1)",
            )
    assert "typescript" in str(exc.value)


# ---------------------------------------------------------------------------
# Stage B: SQL / XQuery Submit-only Evaluation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("lang", ["python", "javascript", "java", "csharp", "typescript", "sql", "xquery"])
def test_submit_schema_accepts_all_seven_supported_languages(lang):
    req = CandidateSubmissionRequest(
        token="a" * 32,
        language=lang,
        source_code="SELECT 1;",
    )
    assert req.language == lang


@pytest.mark.parametrize("lang", ["sql", "xquery"])
def test_piston_client_never_maps_query_languages(lang):
    client = PistonClient(base_url="http://127.0.0.1:2000/api/v2")
    piston_lang, ver, _ = client._get_target_language_and_version(lang)
    assert piston_lang is None
    assert ver is None


@pytest.mark.asyncio
@pytest.mark.parametrize("query_lang,query_code", [
    ("sql", "SELECT department_id, COUNT(*) FROM employees GROUP BY department_id;"),
    ("xquery", "for $b in doc('books.xml')/catalog/book return $b/title"),
])
async def test_sql_xquery_submission_bypasses_grading_and_dispatches_to_llm_evaluation(query_lang, query_code):
    tech_sid = uuid.uuid4()
    copilot_sid = uuid.uuid4()
    q_id = uuid.uuid4()
    sub_id = uuid.uuid4()

    auth_res = {
        "valid": True,
        "status": "IN_PROGRESS",
        "session_id": str(copilot_sid),
        "technical_session_id": str(tech_sid),
        "languages": [],
        "query_languages": [query_lang],
        "question": {"id": str(q_id), "supported_languages": [query_lang]},
    }

    fake_sub = MagicMock()
    fake_sub.id = sub_id
    fake_sub.question_id = q_id
    fake_sub.submission_number = 1
    fake_sub.programming_language = query_lang
    fake_sub.candidate_code = query_code
    fake_sub.status = "GRADED"
    fake_sub.execution_status = None
    fake_sub.grading_status = None
    fake_sub.deterministic_score = None
    fake_sub.tests_total = 0
    fake_sub.tests_passed = 0
    fake_sub.visible_tests_passed = 0
    fake_sub.visible_tests_total = 0
    fake_sub.hidden_tests_passed = 0
    fake_sub.hidden_tests_total = 0
    fake_sub.candidate_test_results = []
    fake_sub.submitted_at = None
    fake_sub.created_at = None
    fake_sub.graded_at = None
    fake_sub.error_details = None

    mock_grading = MagicMock()
    mock_grading.grade_submission = AsyncMock()

    with (
        patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", new_callable=AsyncMock, return_value=auth_res),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.is_rate_limited", return_value=(False, 0)),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.acquire_slot", return_value=True),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.record_execution"),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.release_slot"),
        patch.object(TechnicalSubmissionService, "check_idempotency_and_replay", new_callable=AsyncMock, return_value=(None, False)),
        patch.object(TechnicalSubmissionService, "create_submission_snapshot", new_callable=AsyncMock, return_value=(fake_sub, False)),
        patch.object(TechnicalSubmissionService, "update_submission_grading_results", new_callable=AsyncMock) as mock_update_grading,
        patch.object(TechnicalSubmissionService, "get_submission_by_id", new_callable=AsyncMock, return_value=fake_sub),
        patch("services.copilot.src.technical_coding.evaluation_service.TechnicalEvaluationService.dispatch_evaluation", new_callable=AsyncMock) as mock_dispatch_eval,
        patch("services.copilot.src.technical_coding.submission_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock),
    ):
        res = await TechnicalSubmissionService.submit_candidate_code(
            token="a" * 32,
            question_id=str(q_id),
            language=query_lang,
            source_code=query_code,
            idempotency_key=f"idem-{query_lang}",
            grading_service=mock_grading,
        )

    mock_grading.grade_submission.assert_not_called()
    mock_update_grading.assert_awaited_once()
    kwargs = mock_update_grading.call_args.kwargs
    assert kwargs["deterministic_score"] is None
    assert kwargs["tests_total"] == 0
    assert kwargs["execution_status"] is None
    assert kwargs["grading_status"] is None
    mock_dispatch_eval.assert_awaited_once_with(fake_sub)
    assert res.status == "GRADED"
    assert res.execution_status is None
    assert res.grading_status is None
    assert res.deterministic_score is None
    assert res.tests_total == 0


def test_report_and_pdf_handle_sql_xquery_null_deterministic_score():
    from services.copilot.src.technical_coding.report_service import TechnicalCodingReportService
    from services.copilot.src.services.pdf_report_generator import generate_report_pdf

    q = MagicMock()
    q.id = uuid.uuid4()
    q.question_number = 1
    q.title = "SQL Department Counts"
    q.description = "Write a SQL query."
    q.difficulty = "medium"
    q.programming_language = "sql"
    q.status = "COMPLETED"

    sub = MagicMock()
    sub.id = uuid.uuid4()
    sub.question_id = q.id
    sub.submission_number = 1
    sub.submitted_at = None
    sub.created_at = None
    sub.programming_language = "sql"
    sub.candidate_code = "SELECT 1;"
    sub.status = "GRADED"
    sub.execution_status = None
    sub.grading_status = None
    sub.deterministic_score = None
    sub.tests_total = 0
    sub.tests_passed = 0
    sub.visible_tests_passed = 0
    sub.visible_tests_total = 0
    sub.hidden_tests_passed = 0
    sub.hidden_tests_total = 0

    ev = MagicMock()
    ev.submission_id = sub.id
    ev.status = "COMPLETED"
    ev.overall_qualitative_score = 8
    ev.problem_solving_score = 8
    ev.code_quality_score = 8
    ev.algorithmic_efficiency_score = 8
    ev.edge_case_awareness_score = 8
    ev.complexity_analysis = {}
    ev.evaluation_data = {
        "dimensions": {
            "problem_solving": {"score": 8},
            "code_quality": {"score": 8},
            "time_complexity": {"score": 8},
            "space_complexity": {"score": 8},
        },
        "calculated_score": 8.0,
    }

    assessment = TechnicalCodingReportService._build_question_assessment(q, [sub], {sub.id: ev})
    assert assessment["language"] == "sql"
    assert assessment["deterministic_evaluation"]["deterministic_score"] is None
    assert assessment["deterministic_evaluation"]["total_test_cases"] == 0
    assert assessment["qualitative_evaluation"]["evaluation_status"] == "COMPLETED"
    assert assessment["question_score"] == 8.0

    pdf_bytes = generate_report_pdf(
        final_report={
            "technical_coding": {
                "has_technical_coding": True,
                "coding_round_score": 8.0,
                "session_summary": {"coding_round_status": "COMPLETED"},
                "question_reports": [assessment],
            }
        },
        session_id="sess-sql",
        candidate_name="Test Candidate",
    )
    assert isinstance(pdf_bytes, bytes) and len(pdf_bytes) > 100


# ==============================================================================
# Phase 5E: JD-Only Language Enforcement and Fail-Closed Hardening Tests
# ==============================================================================


def test_phase5e_jd_with_no_coding_language_returns_empty_lists_and_rejects_generation():
    from services.copilot.src.technical_coding.jd_analyzer import analyze_jd_for_coding
    from services.copilot.src.technical_coding.session_service import TechnicalSessionService
    from services.copilot.src.technical_coding.question_service import TechnicalQuestionService

    jd = "Hiring a Product Manager with strong stakeholder communication and Agile roadmap experience."
    analysis = analyze_jd_for_coding(jd)
    assert analysis.coding_topics == []
    assert analysis.executable_languages == []
    assert analysis.query_languages == []
    assert analysis.recommended_number_of_questions == 0

    cfg = TechnicalSessionService.build_jd_derived_config(jd)
    assert cfg.languages == []
    assert cfg.query_languages == []
    assert not cfg.topics
    assert cfg.jd_derived is True

    fake_parent = MagicMock()
    fake_parent.session_id = uuid.uuid4()
    fake_parent.user_id = "user-1"
    fake_parent.jd = jd
    fake_parent.technical_coding_enabled = True

    fake_tech = MagicMock()
    fake_tech.id = uuid.uuid4()
    fake_tech.configuration = cfg.model_dump() if hasattr(cfg, "model_dump") else cfg.dict()

    with patch("services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none", AsyncMock(return_value=fake_parent)), \
         patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", AsyncMock(return_value=fake_tech)):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(TechnicalQuestionService.generate_questions(fake_parent.session_id, idempotency_key="idem-no-langs"))
        assert exc.value.status_code == 400


def test_phase5e_missing_and_unsupported_question_metadata_never_defaults_to_python():
    from services.copilot.src.technical_coding.question_service import TechnicalQuestionService

    q_missing = TechnicalCodingQuestionModel(
        id=uuid.uuid4(),
        question_number=1,
        title="Missing Langs",
        description="No language metadata",
        difficulty="medium",
        topic="Algorithms",
        status=QuestionStatus.PUBLISHED.value,
        question_data={},
    )
    sid_missing = uuid.uuid4()
    q_missing.technical_session_id = sid_missing
    q_missing._technical_session_id = sid_missing
    assert TechnicalQuestionService.resolve_allowed_languages_for_question(q_missing) == []
    cand_missing = TechnicalQuestionService.sanitize_question_for_candidate(q_missing)
    assert cand_missing["supported_languages"] == []
    assert cand_missing["programming_language"] is None
    intr_missing = TechnicalQuestionService.serialize_question_for_interviewer(q_missing)
    assert intr_missing["supported_languages"] == []

    q_unsupported = TechnicalCodingQuestionModel(
        id=uuid.uuid4(),
        question_number=2,
        title="Unsupported Langs",
        description="Unsupported language metadata",
        difficulty="medium",
        topic="Systems",
        programming_language="cobol",
        status=QuestionStatus.PUBLISHED.value,
        question_data={"supported_languages": ["ruby", "elixir"]},
    )
    sid_unsup = uuid.uuid4()
    q_unsupported.technical_session_id = sid_unsup
    q_unsupported._technical_session_id = sid_unsup
    assert TechnicalQuestionService.resolve_allowed_languages_for_question(q_unsupported) == []
    cand_unsup = TechnicalQuestionService.sanitize_question_for_candidate(q_unsupported)
    assert cand_unsup["supported_languages"] == []
    intr_unsup = TechnicalQuestionService.serialize_question_for_interviewer(q_unsupported)
    assert intr_unsup["supported_languages"] == []


def test_phase5e_empty_allowlist_and_unassigned_language_reject_submission_and_execution():
    from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
    from services.copilot.src.technical_coding.execution_service import TechnicalExecutionService
    from services.copilot.src.technical_coding.execution_schemas import CandidateCodeExecutionRequest

    sess_id = uuid.uuid4()
    q_id = uuid.uuid4()
    q_empty = TechnicalCodingQuestionModel(
        id=q_id,
        question_number=1,
        title="Unconfigured",
        description="No allowed languages",
        difficulty="medium",
        topic="Algorithms",
        status=QuestionStatus.PUBLISHED.value,
        question_data={},
    )
    q_empty._technical_session_id = sess_id

    with patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", AsyncMock(return_value=q_empty)), \
         patch("services.copilot.src.technical_coding.submission_service.TechnicalCodingSessionModel.get_or_none", AsyncMock(return_value=None)):
        with pytest.raises(ValueError, match="not allowed"):
            asyncio.run(TechnicalSubmissionService.create_submission_snapshot(
                technical_session_id=sess_id,
                question_id=q_id,
                programming_language="python",
                candidate_code="print(1)",
            ))

    q_java = TechnicalCodingQuestionModel(
        id=q_id,
        question_number=1,
        title="Java Only",
        description="Java problem",
        difficulty="medium",
        topic="java",
        status=QuestionStatus.PUBLISHED.value,
        question_data={"supported_languages": ["java"]},
    )
    q_java._technical_session_id = sess_id
    with patch.object(TechnicalSubmissionService, "validate_session_and_question_integrity", AsyncMock(return_value=q_java)), \
         patch("services.copilot.src.technical_coding.submission_service.TechnicalCodingSessionModel.get_or_none", AsyncMock(return_value=None)):
        with pytest.raises(ValueError, match="not allowed"):
            asyncio.run(TechnicalSubmissionService.create_submission_snapshot(
                technical_session_id=sess_id,
                question_id=q_id,
                programming_language="python",
                candidate_code="print(1)",
            ))

    exec_svc = TechnicalExecutionService(execution_client=MagicMock())
    req = CandidateCodeExecutionRequest(token="t" * 20, language="python", source_code="print(1)")
    with patch(
        "services.copilot.src.technical_coding.execution_service.TechnicalSessionService.validate_candidate_token",
        AsyncMock(return_value={
            "valid": True,
            "status": "IN_PROGRESS",
            "session_id": "sess-empty",
            "languages": [],
            "question": {"id": str(q_id), "supported_languages": []},
        }),
    ):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(exec_svc.execute_code(req, client_ip="127.0.0.1"))
        assert exc.value.status_code == 400


def test_phase5e_query_only_and_mixed_sessions_with_session_config_propagation():
    from services.copilot.src.technical_coding.session_service import TechnicalSessionService
    from services.copilot.src.technical_coding.question_service import TechnicalQuestionService

    sql_jd = "Database Engineer with 4 years of PostgreSQL and SQL tuning experience."
    sql_cfg = TechnicalSessionService.build_jd_derived_config(sql_jd)
    assert sql_cfg.languages == []
    assert sql_cfg.query_languages == ["sql"]

    mixed_jd = "Full-stack Engineer with 5 years of TypeScript, C#, and SQL."
    mixed_cfg = TechnicalSessionService.build_jd_derived_config(mixed_jd)
    assert set(mixed_cfg.languages) == {"typescript", "csharp"}
    assert mixed_cfg.query_languages == ["sql"]

    q_algo = TechnicalCodingQuestionModel(
        id=uuid.uuid4(),
        technical_session_id=uuid.uuid4(),
        question_number=1,
        title="Algo",
        description="Algorithm problem",
        difficulty="medium",
        topic="Algorithms",
        status=QuestionStatus.PUBLISHED.value,
        question_data={"supported_languages": ["python", "typescript", "csharp"]},
    )
    sanitized = TechnicalQuestionService.sanitize_question_for_candidate(
        q_algo,
        session_config={"languages": ["typescript", "csharp"], "query_languages": ["sql"]},
    )
    assert sanitized["supported_languages"] == ["typescript", "csharp"]
    assert "python" not in sanitized["supported_languages"]


