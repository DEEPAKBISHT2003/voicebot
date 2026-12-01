"""
Unit tests for Phase 2 — Backend Foundation: JD-Only Coding Configuration.

Verifies:
1. Resume exclusion from coding question generation (service + AI generator).
2. JD-only coding skill analysis (languages, query languages, frameworks, non-coding skills).
3. JD experience years extraction and difficulty mapping (0-2 easy, 3-5 medium, 6+ moderately_difficult, missing medium).
4. Configuration defaults (2 questions/topic, JD-derived fields, no question generation at init).
5. Temporary candidate link default expiry updated to 75 minutes across schema, service, and router.
"""

import inspect
import uuid
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from services.copilot.src.technical_coding.ai_question_generator import AITechnicalQuestionGenerator
from services.copilot.src.technical_coding.constants import (
    CodingDifficulty,
    DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES,
    DEFAULT_LANGUAGES,
    DEFAULT_QUESTIONS_PER_TOPIC,
    MAX_QUESTIONS,
)
from services.copilot.src.technical_coding.jd_analyzer import (
    analyze_jd_for_coding,
    extract_jd_experience_years,
    map_experience_to_difficulty,
)
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
from services.copilot.src.technical_coding.schemas import (
    CandidateLinkGenerationRequest,
    TechnicalCodingConfig,
)
from services.copilot.src.technical_coding.session_service import TechnicalSessionService


# ---------------------------------------------------------------------------
# Scope 1: Remove resume dependency
# ---------------------------------------------------------------------------

def test_ai_generator_has_no_resume_parameter():
    sig_gen = inspect.signature(AITechnicalQuestionGenerator.generate_questions)
    sig_prompt = inspect.signature(AITechnicalQuestionGenerator._build_user_prompt)
    assert "resume" not in sig_gen.parameters
    assert "resume" not in sig_prompt.parameters


def test_ai_generator_prompt_excludes_resume_context():
    gen = AITechnicalQuestionGenerator(api_key="mock-key", base_url="http://mock-llm")
    prompt = gen._build_user_prompt(
        job_description="Senior Python & FastAPI Backend Engineer with 6+ years experience.",
        difficulty=CodingDifficulty.MODERATELY_DIFFICULT.value,
        topics=["python"],
        languages=["python"],
        number_of_questions=2,
        original_technologies=["Python", "FastAPI"],
    )
    assert "Candidate Resume Context" not in prompt
    assert "Job Description Context" in prompt
    assert "moderately_difficult" in prompt
    assert "Python, FastAPI" in prompt


@pytest.mark.asyncio
async def test_changing_resume_does_not_change_question_generator_input():
    captured_calls = []

    fake_q = MagicMock()
    fake_q.title = "Two Sum"
    fake_q.description = "Find two indices."
    fake_q.input = "[2,7,11,15], 9"
    fake_q.expected_output = "[0, 1]"
    fake_q.supported_languages = ["python"]
    fake_q.input_format = ""
    fake_q.output_format = ""
    fake_q.constraints = ""
    fake_q.examples = []
    fake_q.starter_code = {}
    fake_q.visible_test_cases = []
    fake_q.hidden_test_cases = []
    fake_q.solution_approach = ""
    fake_q.expected_time_complexity = "O(n)"
    fake_q.expected_space_complexity = "O(n)"
    fake_q.evaluation_guidance = ""
    fake_q.difficulty = "medium"
    fake_q.topic = "python"

    async def fake_generate_questions(**kwargs):
        captured_calls.append(kwargs)
        return [fake_q]

    sid = uuid.uuid4()
    jd_text = "Looking for a Python and PostgreSQL developer with 4 years of experience."

    parent_a = MagicMock()
    parent_a.jd = jd_text
    parent_a.resume = "10 years Rust, Go, Haskell, Kubernetes, PhD in Compilers"

    parent_b = MagicMock()
    parent_b.jd = jd_text
    parent_b.resume = "Junior JavaScript intern, HTML/CSS only"

    tech_session = MagicMock()
    tech_session.id = uuid.uuid4()
    tech_session.configuration = {
        "difficulty": "medium",
        "topics": ["python", "sql"],
        "languages": ["python"],
        "number_of_questions": 4,
        "original_technologies": ["Python", "PostgreSQL"],
    }

    batch_a = MagicMock(id=uuid.uuid4(), completed_topics=[], question_ids=[])
    batch_b = MagicMock(id=uuid.uuid4(), completed_topics=[], question_ids=[])
    persisted_mock = [MagicMock(id=uuid.uuid4(), title="Two Sum")]

    with (
        patch(
            "services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none",
            new_callable=AsyncMock,
            side_effect=[parent_a, parent_b],
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=tech_session,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalSessionService.refresh_jd_derived_config_if_needed",
            new_callable=AsyncMock,
            return_value=tech_session,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService._claim_or_resume_batch",
            new_callable=AsyncMock,
            side_effect=[(batch_a, "lease-a", False), (batch_b, "lease-b", False)],
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService._persist_topic_questions",
            new_callable=AsyncMock,
            return_value=persisted_mock,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService._finalize_or_fail_batch",
            new_callable=AsyncMock,
            side_effect=[batch_a, batch_b],
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService.get_questions_for_session",
            new_callable=AsyncMock,
            return_value=persisted_mock,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService.serialize_question_for_interviewer",
            return_value={"title": "Two Sum"},
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event",
            new_callable=AsyncMock,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.ai_question_generator.generate_questions",
            side_effect=fake_generate_questions,
        ),
    ):
        await TechnicalQuestionService.generate_questions(sid, idempotency_key="resume-test-1")
        await TechnicalQuestionService.generate_questions(sid, idempotency_key="resume-test-2")

    assert len(captured_calls) == 4
    assert captured_calls[:2] == captured_calls[2:]
    assert "resume" not in captured_calls[0]
    assert captured_calls[0]["job_description"] == jd_text


# ---------------------------------------------------------------------------
# Scope 2: JD-only coding skill analysis
# ---------------------------------------------------------------------------

def test_jd_analyzer_extracts_and_normalizes_coding_skills_and_excludes_infra():
    jd = """
    We are hiring a Full-Stack Engineer (4+ years experience) with strong skills in:
    - Python, FastAPI, Django
    - Java with Spring Boot
    - C# / .NET Core
    - TypeScript and React
    - PostgreSQL and XQuery
    - AWS, Azure, Docker, Kubernetes, Terraform, CI/CD, and Agile communication
    """
    result = analyze_jd_for_coding(jd)

    assert "python" in result.coding_topics
    assert "java" in result.coding_topics
    assert "csharp" in result.coding_topics
    assert "typescript" in result.coding_topics
    assert "sql" in result.coding_topics
    assert "xquery" not in result.coding_topics

    assert result.query_languages == ["sql"]
    assert "xquery" in {t.lower() for t in result.original_technologies}

    # Non-coding infra/soft skills are separated out and not in coding_topics
    assert "aws" in result.non_coding_skills
    assert "docker" in result.non_coding_skills
    assert "kubernetes" in result.non_coding_skills
    for non_coding in ("aws", "azure", "docker", "kubernetes", "terraform"):
        assert non_coding not in result.coding_topics

    # Original terminology preserved
    orig_lower = {t.lower() for t in result.original_technologies}
    assert "fastapi" in orig_lower
    assert "spring boot" in orig_lower
    assert "postgresql" in orig_lower
    assert "react" in orig_lower


# ---------------------------------------------------------------------------
# Scope 3: JD-based difficulty mapping
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "jd_text,expected_diff",
    [
        ("Junior developer with 0-2 years of Python experience.", CodingDifficulty.EASY.value),
        ("Software Engineer, 1+ years experience required.", CodingDifficulty.EASY.value),
        ("Backend Engineer with 3-5 years of experience.", CodingDifficulty.MEDIUM.value),
        ("4+ years experience building APIs.", CodingDifficulty.MEDIUM.value),
        ("Senior Staff Engineer with 6+ years of experience.", CodingDifficulty.MODERATELY_DIFFICULT.value),
        ("Principal Engineer requiring 8 years of experience.", CodingDifficulty.MODERATELY_DIFFICULT.value),
        ("Python developer needed for exciting team.", CodingDifficulty.MEDIUM.value),
    ],
)
def test_jd_experience_to_difficulty_mapping(jd_text, expected_diff):
    years = extract_jd_experience_years(jd_text)
    assert map_experience_to_difficulty(years) == expected_diff


def test_moderately_difficult_enum_exists_and_6plus_not_hard():
    assert CodingDifficulty.MODERATELY_DIFFICULT.value == "moderately_difficult"
    assert map_experience_to_difficulty(6) == "moderately_difficult"
    assert map_experience_to_difficulty(6) != CodingDifficulty.HARD.value


# ---------------------------------------------------------------------------
# Scope 4: Configuration defaults & initialization without question generation
# ---------------------------------------------------------------------------

def test_build_jd_derived_config_defaults_and_compatibility():
    jd = "Senior Backend Engineer with 7+ years experience in Python, FastAPI, PostgreSQL, and Docker."
    cfg = TechnicalSessionService.build_jd_derived_config(jd)

    assert cfg.enabled is True
    assert cfg.jd_derived is True
    assert cfg.difficulty == CodingDifficulty.MODERATELY_DIFFICULT.value
    assert cfg.questions_per_topic == DEFAULT_QUESTIONS_PER_TOPIC == 2
    assert cfg.number_of_questions == min(len(cfg.topics) * 2, MAX_QUESTIONS)
    assert "python" in cfg.languages
    # Phase 2 backward-compatibility: executable languages stay within ProgrammingLanguage
    assert all(lang in ("python", "javascript") for lang in cfg.languages)
    assert "sql" in cfg.query_languages
    assert "docker" in cfg.non_coding_skills


@pytest.mark.asyncio
async def test_session_init_uses_jd_only_and_does_not_generate_questions():
    sid = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Need a JavaScript and Node.js engineer with 2 years experience."
    parent.resume = "10 years Python C++ expert"

    created_payload = {}

    async def fake_create(**kwargs):
        created_payload.update(kwargs)
        model = MagicMock()
        model.id = uuid.uuid4()
        model.configuration = kwargs["configuration"]
        return model

    with (
        patch(
            "services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "services.copilot.src.technical_coding.session_service.CopilotSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=parent,
        ),
        patch(
            "services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.create",
            side_effect=fake_create,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService.generate_questions",
            new_callable=AsyncMock,
        ) as mock_gen_q,
    ):
        await TechnicalSessionService.create_or_get_technical_session(sid, config=None)

    cfg = created_payload["configuration"]
    assert cfg["jd_derived"] is True
    assert cfg["difficulty"] == CodingDifficulty.EASY.value
    assert cfg["languages"] == ["javascript"]
    assert "python" not in cfg["topics"]
    mock_gen_q.assert_not_called()


# ---------------------------------------------------------------------------
# Scope 5: Temporary candidate link expiry default (75 minutes)
# ---------------------------------------------------------------------------

def test_candidate_link_request_default_expiry_is_75_minutes():
    req = CandidateLinkGenerationRequest()
    assert DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES == 75
    assert req.duration_minutes == 75


@pytest.mark.asyncio
async def test_generate_candidate_link_defaults_to_75_minutes():
    sid = uuid.uuid4()
    mock_session = MagicMock()
    mock_session.configuration = {}
    mock_session.save = AsyncMock()

    with patch(
        "services.copilot.src.technical_coding.session_service.TechnicalSessionService.create_or_get_technical_session",
        new_callable=AsyncMock,
        return_value=mock_session,
    ):
        await TechnicalSessionService.generate_candidate_link(sid)

    assert mock_session.configuration["token_duration_minutes"] == 75


@pytest.mark.asyncio
async def test_router_generate_candidate_access_link_defaults_to_75_minutes():
    from services.copilot.src.router import generate_candidate_access_link

    sid = str(uuid.uuid4())
    parent = MagicMock()
    parent.technical_coding_enabled = True
    parent.user_id = None
    parent.organizer_email = None

    with (
        patch(
            "services.copilot.src.router.CopilotSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=parent,
        ),
        patch(
            "services.copilot.src.router.TechnicalSessionService.generate_candidate_link",
            new_callable=AsyncMock,
            return_value={"duration_minutes": 75, "token": "tok"},
        ) as mock_gen_link,
    ):
        await generate_candidate_access_link(session_id=sid, req=None, current_user=None)

    mock_gen_link.assert_awaited_once()
    assert mock_gen_link.call_args.kwargs["duration_minutes"] == 75


# ---------------------------------------------------------------------------
# Phase 2.2: JD-only enforcement & SQL/XQuery compatibility tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_phase22_start_copilot_ignores_manual_jd_derived_false_override():
    from services.copilot.src.router import StartCopilotRequest, start_copilot

    req = StartCopilotRequest(
        jd="Senior Java and Spring Boot Engineer with 7+ years experience.",
        resume="10 years Python",
        technical_coding_enabled=True,
        technical_coding=TechnicalCodingConfig(
            enabled=True,
            jd_derived=False,
            languages=["python"],
            difficulty="easy",
            topics=["Graphs"],
            number_of_questions=5,
        ),
    )

    mock_repo = MagicMock()
    mock_repo.create_session = AsyncMock(return_value=str(uuid.uuid4()))

    mock_engine = MagicMock()
    mock_engine.initialize = AsyncMock()
    mock_engine.precompile = AsyncMock()
    mock_engine.generate_initial_suggestions = AsyncMock()

    with (
        patch("services.copilot.src.router.is_session_ongoing", return_value=False),
        patch("services.copilot.src.router.CopilotSessionEngine", return_value=mock_engine),
        patch("services.copilot.src.router.compute_readiness", return_value={"ready": True}),
    ):
        await start_copilot(req=req, repo=mock_repo, active_sessions={}, current_user=None)

    mock_repo.create_session.assert_awaited_once()
    passed_cfg = mock_repo.create_session.call_args.kwargs["technical_coding"]
    assert passed_cfg.jd_derived is True
    assert passed_cfg.difficulty == CodingDifficulty.MODERATELY_DIFFICULT.value
    assert passed_cfg.topics == ["java"]
    assert passed_cfg.number_of_questions == 2


@pytest.mark.asyncio
async def test_phase22_direct_session_create_ignores_manual_config_override():
    sid = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Backend Engineer with 4 years of PostgreSQL and SQL experience."
    parent.resume = "Python and Rust"

    created_payload = {}

    async def fake_create(**kwargs):
        created_payload.update(kwargs)
        model = MagicMock()
        model.id = uuid.uuid4()
        model.configuration = kwargs["configuration"]
        return model

    manual_override = TechnicalCodingConfig(
        enabled=True,
        jd_derived=False,
        languages=["python"],
        difficulty="easy",
        topics=["Arrays"],
        number_of_questions=5,
    )

    with (
        patch(
            "services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "services.copilot.src.technical_coding.session_service.CopilotSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=parent,
        ),
        patch(
            "services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.create",
            side_effect=fake_create,
        ),
    ):
        await TechnicalSessionService.create_or_get_technical_session(sid, config=manual_override)

    cfg = created_payload["configuration"]
    assert cfg["jd_derived"] is True
    assert cfg["languages"] == []
    assert cfg["query_languages"] == ["sql"]
    assert cfg["topics"] == ["sql"]
    assert cfg["difficulty"] == CodingDifficulty.MEDIUM.value
    assert cfg["number_of_questions"] == 2


@pytest.mark.asyncio
async def test_phase22_question_generation_ignores_request_overrides():
    from services.copilot.src.technical_coding.schemas import QuestionGenerationRequest

    captured_calls = []
    fake_q = MagicMock()
    fake_q.title = "SQL Aggregation"
    fake_q.description = "Write a SQL query."
    fake_q.input = "orders table"
    fake_q.expected_output = "totals"
    fake_q.supported_languages = ["python"]
    fake_q.input_format = ""
    fake_q.output_format = ""
    fake_q.constraints = ""
    fake_q.examples = []
    fake_q.starter_code = {}
    fake_q.visible_test_cases = []
    fake_q.hidden_test_cases = []
    fake_q.solution_approach = ""
    fake_q.expected_time_complexity = "O(n)"
    fake_q.expected_space_complexity = "O(1)"
    fake_q.evaluation_guidance = ""
    fake_q.difficulty = "moderately_difficult"
    fake_q.topic = "sql"

    async def fake_generate_questions(**kwargs):
        captured_calls.append(kwargs)
        return [fake_q]

    sid = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Senior SQL Engineer with 7+ years PostgreSQL experience."

    tech_session = MagicMock()
    tech_session.id = uuid.uuid4()
    tech_session.configuration = {
        "difficulty": "moderately_difficult",
        "topics": ["sql"],
        "languages": [],
        "query_languages": ["sql"],
        "number_of_questions": 2,
        "original_technologies": ["SQL", "PostgreSQL"],
    }

    override_req = QuestionGenerationRequest(
        difficulty="easy",
        topics=["sql"],
        languages=["javascript"],
        number_of_questions=5,
        custom_instructions="Use Rust and Docker",
    )

    batch_sql = MagicMock(id=uuid.uuid4(), completed_topics=[], question_ids=[])
    persisted_sql = [MagicMock(id=uuid.uuid4(), title="SQL Aggregation")]

    with (
        patch(
            "services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=parent,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none",
            new_callable=AsyncMock,
            return_value=tech_session,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalSessionService.refresh_jd_derived_config_if_needed",
            new_callable=AsyncMock,
            return_value=tech_session,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService._claim_or_resume_batch",
            new_callable=AsyncMock,
            return_value=(batch_sql, "lease-sql", False),
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService._persist_topic_questions",
            new_callable=AsyncMock,
            return_value=persisted_sql,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService._finalize_or_fail_batch",
            new_callable=AsyncMock,
            return_value=batch_sql,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService.get_questions_for_session",
            new_callable=AsyncMock,
            return_value=persisted_sql,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalQuestionService.serialize_question_for_interviewer",
            return_value={"title": "SQL Aggregation"},
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event",
            new_callable=AsyncMock,
        ),
        patch(
            "services.copilot.src.technical_coding.question_service.ai_question_generator.generate_questions",
            side_effect=fake_generate_questions,
        ),
    ):
        await TechnicalQuestionService.generate_questions(sid, req=override_req, idempotency_key="sql-override-1")

    assert len(captured_calls) == 1
    call = captured_calls[0]
    assert call["difficulty"] == "moderately_difficult"
    assert call["topics"] == ["sql"]
    assert call["languages"] == []
    assert call["query_languages"] == ["sql"]
    assert call["number_of_questions"] == 2
    assert "custom_instructions" not in call


def test_phase22_sql_only_jd_produces_empty_languages_and_sql_query_language():
    cfg = TechnicalSessionService.build_jd_derived_config(
        "Database Engineer with 4 years of SQL and PostgreSQL experience."
    )
    assert cfg.languages == []
    assert cfg.query_languages == ["sql"]
    assert cfg.topics == ["sql"]


def test_phase22_xquery_only_jd_produces_empty_languages_and_xquery_query_language():
    cfg = TechnicalSessionService.build_jd_derived_config(
        "XML Developer with 4 years of XQuery experience."
    )
    assert cfg.languages == []
    assert cfg.query_languages == ["sql"]
    assert cfg.topics == ["sql"]
    assert "xquery" in {t.lower() for t in (cfg.original_technologies or [])}


def test_phase22_sql_xquery_prompts_exclude_python_and_javascript():
    gen = AITechnicalQuestionGenerator(api_key="mock-key", base_url="http://mock-llm")
    sql_prompt = gen._build_user_prompt(
        job_description="Database Engineer with SQL and PostgreSQL.",
        difficulty="medium",
        topics=["sql"],
        languages=[],
        query_languages=["sql"],
        number_of_questions=2,
        original_technologies=["sql", "postgresql"],
    )
    assert "Target programming languages:" not in sql_prompt
    assert "Target query languages: sql." in sql_prompt
    assert "python" not in sql_prompt.lower()
    assert "javascript" not in sql_prompt.lower()

    xq_prompt = gen._build_user_prompt(
        job_description="XML Developer with XQuery.",
        difficulty="medium",
        topics=["xquery"],
        languages=[],
        query_languages=["xquery"],
        number_of_questions=2,
        original_technologies=["xquery"],
    )
    assert "Target programming languages:" not in xq_prompt
    assert "Target query languages: xquery." in xq_prompt
    assert "python" not in xq_prompt.lower()
    assert "javascript" not in xq_prompt.lower()


def test_phase22_mixed_python_and_sql_jd_preserves_both_categories():
    cfg = TechnicalSessionService.build_jd_derived_config(
        "Backend Engineer with 4 years of Python, FastAPI, and PostgreSQL experience."
    )
    assert cfg.languages == ["python"]
    assert cfg.query_languages == ["sql"]
    assert cfg.topics == ["python", "sql"]
    assert cfg.number_of_questions == 4


@pytest.mark.asyncio
async def test_phase22_existing_session_retrieval_does_not_overwrite_state():
    sid = uuid.uuid4()
    existing_session = MagicMock()
    existing_session.id = uuid.uuid4()
    existing_session.status = "LIVE"
    existing_session.candidate_token_hash = "existing-hash"
    existing_session.configuration = {
        "enabled": True,
        "languages": ["python"],
        "difficulty": "medium",
        "topics": ["python"],
        "number_of_questions": 2,
        "jd_derived": True,
    }
    existing_session.save = AsyncMock()

    with patch(
        "services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.get_or_none",
        new_callable=AsyncMock,
        return_value=existing_session,
    ):
        result = await TechnicalSessionService.create_or_get_technical_session(
            sid,
            config=TechnicalCodingConfig(enabled=True, languages=["javascript"], difficulty="easy"),
        )

    assert result is existing_session
    assert existing_session.status == "LIVE"
    assert existing_session.candidate_token_hash == "existing-hash"
    assert existing_session.configuration["languages"] == ["python"]
    existing_session.save.assert_not_called()
