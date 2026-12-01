import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from services.copilot.src.technical_coding.ai_question_generator import AITechnicalQuestionGenerator
from services.copilot.src.technical_coding.constants import QuestionStatus, SubmissionStatus, TechnicalSessionStatus
from services.copilot.src.technical_coding.execution_schemas import CandidateCodeExecutionRequest
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
from services.copilot.src.technical_coding.schemas import CandidateSubmissionRequest
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService


# ---------------------------------------------------------------------------
# 1. Question Generation Compatibility
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["cpp", "go", "rust", "scala"])
def test_01_resolve_allowed_languages_preserves_submit_only_languages(lang):
    """Non-runtime programming languages are preserved by resolve_allowed_languages_for_question."""
    q = MagicMock()
    q.topic = lang
    q.programming_language = lang
    q.question_data = {"supported_languages": [lang]}

    allowed = TechnicalQuestionService.resolve_allowed_languages_for_question(
        q,
        session_config={"languages": ["python", lang], "query_languages": []},
    )
    assert allowed == [lang]


def test_02_ai_generator_prompt_for_submit_only_vs_runtime_supported():
    """Submit-only prompts avoid Piston execution assumptions; runtime prompts preserve standard behavior."""
    gen = AITechnicalQuestionGenerator(api_key="mock-key", base_url="http://mock-llm")

    submit_only_prompt = gen._build_user_prompt(
        job_description="Systems Engineer with Go.",
        difficulty="medium",
        topics=["go"],
        languages=["go"],
        number_of_questions=2,
        original_technologies=["Go"],
        execution_mode="submit_only",
    )
    assert "Target programming languages: go." in submit_only_prompt
    assert "submit_only" in submit_only_prompt
    assert "no integrated compiler" in submit_only_prompt

    runtime_prompt = gen._build_user_prompt(
        job_description="Backend Engineer with Python.",
        difficulty="medium",
        topics=["python"],
        languages=["python"],
        number_of_questions=2,
        original_technologies=["Python", "FastAPI"],
        execution_mode="run_and_submit",
    )
    assert "Target programming languages: python." in runtime_prompt
    assert "no integrated compiler" not in runtime_prompt


@pytest.mark.asyncio
async def test_03_generate_questions_passes_topic_context_and_execution_mode_for_submit_only_and_sql():
    """generate_questions includes C++/Go/SQL without filtering by runtime and forwards topic context."""
    sid = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Engineer with Go, Python, PostgreSQL, Snowflake, Kafka."
    tech_session = MagicMock()
    tech_session.id = uuid.uuid4()
    tech_session.configuration = {
        "jd_derived": True,
        "difficulty": "medium",
        "topics": ["go", "python", "sql"],
        "jd_topics": ["go", "python", "sql"],
        "languages": ["go", "python"],
        "query_languages": ["sql"],
        "original_technologies": ["Go", "Python", "PostgreSQL", "Snowflake", "Kafka"],
        "topic_details": [
            {"id": "go", "context_technologies": ["Go"]},
            {"id": "python", "context_technologies": ["Python"]},
            {"id": "sql", "context_technologies": ["PostgreSQL", "Snowflake", "Kafka"]},
        ],
    }

    batch = MagicMock(id=uuid.uuid4(), completed_topics=[], question_ids=[])
    captured_calls = []

    async def fake_gen(**kwargs):
        captured_calls.append(kwargs)
        q = MagicMock()
        q.title = f"Problem for {kwargs['topics'][0]}"
        return [q]

    with (
        patch("services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none", new_callable=AsyncMock, return_value=parent),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock, return_value=tech_session),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._claim_or_resume_batch", new_callable=AsyncMock, return_value=(batch, "lease-1", False)),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService.get_questions_for_session", new_callable=AsyncMock, return_value=[]),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._persist_topic_questions", new_callable=AsyncMock, return_value=[MagicMock(id=uuid.uuid4(), title="Problem")]),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._finalize_or_fail_batch", new_callable=AsyncMock, return_value=batch),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._load_batch_questions", new_callable=AsyncMock, return_value=[]),
        patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock),
        patch("services.copilot.src.technical_coding.question_service.ai_question_generator.generate_questions", side_effect=fake_gen),
    ):
        await TechnicalQuestionService.generate_questions(sid, idempotency_key="batch-8b3-1")

    assert len(captured_calls) == 3
    by_topic = {c["topics"][0]: c for c in captured_calls}
    assert by_topic["go"]["languages"] == ["go"]
    assert by_topic["go"]["execution_mode"] == "submit_only"
    assert by_topic["go"]["original_technologies"] == ["Go"]

    assert by_topic["python"]["languages"] == ["python"]
    assert by_topic["python"]["execution_mode"] == "run_and_submit"

    assert by_topic["sql"]["languages"] == []
    assert by_topic["sql"]["query_languages"] == ["sql"]
    assert by_topic["sql"]["execution_mode"] == "submit_only"
    assert by_topic["sql"]["original_technologies"] == ["PostgreSQL", "Snowflake", "Kafka"]


# ---------------------------------------------------------------------------
# 2. Candidate Submission & Run Schema Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_lang,expected",
    [
        ("cpp", "cpp"),
        ("C++", "cpp"),
        ("go", "go"),
        ("Golang", "go"),
        ("rust", "rust"),
        ("scala", "scala"),
        ("ruby", "ruby"),
        ("kotlin", "kotlin"),
        ("swift", "swift"),
        ("php", "php"),
        ("sql", "sql"),
        ("xquery", "xquery"),
    ],
)
def test_04_submission_schema_accepts_submit_only_and_query_languages(raw_lang, expected):
    """CandidateSubmissionRequest accepts submit-only programming languages and query languages."""
    req = CandidateSubmissionRequest(
        token="valid-candidate-token-123456",
        language=raw_lang,
        source_code="code here",
    )
    assert req.language == expected


@pytest.mark.parametrize("bad_lang", ["aws", "docker", "fastapi", "kubernetes", "postgresql", "   "])
def test_05_submission_schema_rejects_infra_and_framework_identifiers(bad_lang):
    """CandidateSubmissionRequest rejects infrastructure, framework, database, and blank identifiers."""
    with pytest.raises(ValidationError):
        CandidateSubmissionRequest(
            token="valid-candidate-token-123456",
            language=bad_lang,
            source_code="code here",
        )


@pytest.mark.parametrize("lang", ["cpp", "go", "rust", "scala", "ruby", "sql", "xquery"])
def test_06_run_schema_still_rejects_submit_only_languages(lang):
    """CandidateCodeExecutionRequest remains strictly restricted to integrated runtime languages."""
    with pytest.raises(ValidationError):
        CandidateCodeExecutionRequest(
            token="valid-candidate-token-123456",
            language=lang,
            source_code="code here",
        )


# ---------------------------------------------------------------------------
# 3. Submission & Evaluation Routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["go", "cpp", "rust", "scala", "sql"])
@pytest.mark.asyncio
async def test_07_submit_only_and_query_languages_bypass_piston_and_dispatch_llm_evaluation(lang):
    """Submit-only languages and SQL bypass grading_service/Piston and dispatch qualitative evaluation."""
    tech_sess_id = uuid.uuid4()
    copilot_sid = uuid.uuid4()
    q_id = uuid.uuid4()
    sub_id = uuid.uuid4()

    auth_res = {
        "valid": True,
        "status": TechnicalSessionStatus.IN_PROGRESS.value,
        "session_id": str(copilot_sid),
        "technical_session_id": str(tech_sess_id),
        "question": {"id": str(q_id), "status": QuestionStatus.PUBLISHED.value},
    }

    sub_obj = MagicMock()
    sub_obj.id = sub_id
    sub_obj.submission_number = 1
    sub_obj.status = SubmissionStatus.GRADED.value
    sub_obj.execution_status = None
    sub_obj.grading_status = None
    sub_obj.deterministic_score = None
    sub_obj.tests_total = 0
    sub_obj.tests_passed = 0
    sub_obj.visible_tests_passed = 0
    sub_obj.visible_tests_total = 0
    sub_obj.hidden_tests_passed = 0
    sub_obj.hidden_tests_total = 0
    sub_obj.candidate_test_results = []
    sub_obj.full_test_results = []
    sub_obj.total_execution_time_ms = None
    sub_obj.peak_memory_used_kb = None
    sub_obj.error_details = None
    sub_obj.submitted_at = None
    sub_obj.graded_at = None
    sub_obj.programming_language = lang
    sub_obj.test_cases_snapshot = []

    mock_grading = MagicMock()
    mock_grading.grade_submission = AsyncMock()

    with (
        patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", new_callable=AsyncMock, return_value=auth_res),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.is_rate_limited", return_value=(False, 0)),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.acquire_slot", return_value=True),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.record_execution"),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.release_slot"),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.create_submission_snapshot", new_callable=AsyncMock, return_value=(sub_obj, False)),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.update_submission_grading_results", new_callable=AsyncMock) as mock_update_grading,
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.get_submission_by_id", new_callable=AsyncMock, return_value=sub_obj),
        patch("services.copilot.src.technical_coding.evaluation_service.TechnicalEvaluationService.dispatch_evaluation", new_callable=AsyncMock) as mock_dispatch_eval,
        patch("services.copilot.src.technical_coding.submission_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock),
    ):
        res = await TechnicalSubmissionService.submit_candidate_code(
            token="valid-candidate-token-123456",
            language=lang,
            source_code="package main\nfunc main() {}",
            question_id=str(q_id),
            grading_service=mock_grading,
        )

    mock_grading.grade_submission.assert_not_called()
    mock_update_grading.assert_awaited_once()
    call_kwargs = mock_update_grading.call_args.kwargs
    assert call_kwargs["status"] == SubmissionStatus.GRADED.value
    assert call_kwargs["deterministic_score"] is None
    assert call_kwargs["tests_total"] == 0
    assert call_kwargs["execution_status"] is None
    assert call_kwargs["grading_status"] is None
    mock_dispatch_eval.assert_awaited_once_with(sub_obj)
    assert res.deterministic_score is None
    assert res.tests_total == 0


@pytest.mark.asyncio
async def test_08_runtime_supported_language_retains_piston_grading_path():
    """Runtime-supported languages (e.g. python) still invoke deterministic grading_service."""
    tech_sess_id = uuid.uuid4()
    copilot_sid = uuid.uuid4()
    q_id = uuid.uuid4()
    sub_id = uuid.uuid4()

    auth_res = {
        "valid": True,
        "status": TechnicalSessionStatus.IN_PROGRESS.value,
        "session_id": str(copilot_sid),
        "technical_session_id": str(tech_sess_id),
        "question": {"id": str(q_id), "status": QuestionStatus.PUBLISHED.value},
    }

    sub_obj = MagicMock()
    sub_obj.id = sub_id
    sub_obj.submission_number = 1
    sub_obj.status = SubmissionStatus.GRADED.value
    sub_obj.execution_status = "SUCCESS"
    sub_obj.grading_status = "PASSED"
    sub_obj.deterministic_score = 100
    sub_obj.tests_total = 2
    sub_obj.tests_passed = 2
    sub_obj.visible_tests_passed = 1
    sub_obj.visible_tests_total = 1
    sub_obj.hidden_tests_passed = 1
    sub_obj.hidden_tests_total = 1
    sub_obj.candidate_test_results = []
    sub_obj.full_test_results = []
    sub_obj.total_execution_time_ms = 12
    sub_obj.peak_memory_used_kb = 1024
    sub_obj.error_details = None
    sub_obj.submitted_at = None
    sub_obj.graded_at = None
    sub_obj.programming_language = "python"
    sub_obj.test_cases_snapshot = []

    mock_grading = MagicMock()
    mock_grading.grade_submission = AsyncMock()

    with (
        patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", new_callable=AsyncMock, return_value=auth_res),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.is_rate_limited", return_value=(False, 0)),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.acquire_slot", return_value=True),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.record_execution"),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.release_slot"),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.create_submission_snapshot", new_callable=AsyncMock, return_value=(sub_obj, False)),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.get_submission_by_id", new_callable=AsyncMock, return_value=sub_obj),
        patch("services.copilot.src.technical_coding.evaluation_service.TechnicalEvaluationService.dispatch_evaluation", new_callable=AsyncMock) as mock_dispatch_eval,
        patch("services.copilot.src.technical_coding.submission_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock),
    ):
        res = await TechnicalSubmissionService.submit_candidate_code(
            token="valid-candidate-token-123456",
            language="python",
            source_code="def solve(): return 1",
            question_id=str(q_id),
            grading_service=mock_grading,
        )

    mock_grading.grade_submission.assert_awaited_once_with(sub_id)
    mock_dispatch_eval.assert_awaited_once_with(sub_obj)
    assert res.deterministic_score == 100


@pytest.mark.asyncio
async def test_09_submit_candidate_code_rejects_non_language_identifier():
    """Direct calls to submit_candidate_code reject non-language identifiers cleanly."""
    auth_res = {
        "valid": True,
        "status": TechnicalSessionStatus.IN_PROGRESS.value,
        "session_id": str(uuid.uuid4()),
        "technical_session_id": str(uuid.uuid4()),
        "question": {"id": str(uuid.uuid4()), "status": QuestionStatus.PUBLISHED.value},
    }
    with patch(
        "services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token",
        new_callable=AsyncMock,
        return_value=auth_res,
    ):
        with pytest.raises(HTTPException) as exc:
            await TechnicalSubmissionService.submit_candidate_code(
                token="valid-candidate-token-123456",
                language="docker",
                source_code="FROM alpine",
            )
    assert exc.value.status_code == 400
