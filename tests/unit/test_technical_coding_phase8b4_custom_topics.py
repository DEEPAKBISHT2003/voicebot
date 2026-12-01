import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from services.copilot.src.router import add_technical_coding_topic
from services.copilot.src.technical_coding.constants import (
    QuestionStatus,
    SubmissionStatus,
    TechnicalSessionStatus,
)
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
from services.copilot.src.technical_coding.schemas import (
    AddTechnicalCodingTopicRequest,
    CandidateResponseFormat,
    CandidateSubmissionRequest,
    TopicCategory,
    TopicProvenance,
)
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService


def _make_tx_harness(tech_session):
    """Creates a mock in_transaction() + select_for_update() harness with an asyncio row lock."""
    row_lock = asyncio.Lock()

    @asynccontextmanager
    async def fake_in_transaction():
        async with row_lock:
            yield MagicMock(name="tx_conn")

    def fake_filter(**_kwargs):
        q = MagicMock()
        q.select_for_update.return_value = q
        q.using_db.return_value = q
        q.first = AsyncMock(return_value=tech_session)
        return q

    return fake_in_transaction, fake_filter


@pytest.mark.asyncio
async def test_01_add_topic_api_authorization_and_disabled_round():
    """Add Topic API enforces ownership/authorization and technical_coding_enabled."""
    sid = uuid.uuid4()
    parent = MagicMock()
    parent.technical_coding_enabled = False
    parent.user_id = uuid.uuid4()

    with (
        patch("services.copilot.src.router.CopilotSessionModel.get_or_none", new_callable=AsyncMock, return_value=parent),
        patch("services.copilot.src.router._check_copilot_session_ownership", side_effect=HTTPException(status_code=403, detail="Forbidden")),
    ):
        with pytest.raises(HTTPException) as exc:
            await add_technical_coding_topic(
                session_id=str(sid),
                req=AddTechnicalCodingTopicRequest(topic="Go"),
                current_user=MagicMock(id=uuid.uuid4()),
            )
        assert exc.value.status_code == 403

    with (
        patch("services.copilot.src.router.CopilotSessionModel.get_or_none", new_callable=AsyncMock, return_value=parent),
        patch("services.copilot.src.router._check_copilot_session_ownership"),
    ):
        with pytest.raises(HTTPException) as exc2:
            await add_technical_coding_topic(
                session_id=str(sid),
                req=AddTechnicalCodingTopicRequest(topic="Go"),
                current_user=MagicMock(id=parent.user_id),
            )
        assert exc2.value.status_code == 400


@pytest.mark.asyncio
async def test_02_add_interviewer_topic_preserves_jd_topics_and_sets_provenance():
    """Custom topics receive interviewer_added provenance inside transaction while jd_topics stays untouched."""
    sid = uuid.uuid4()
    tech_session = MagicMock()
    tech_session.status = TechnicalSessionStatus.IN_PROGRESS.value
    tech_session.configuration = {
        "enabled": True,
        "jd_derived": True,
        "topics": ["python", "sql"],
        "jd_topics": ["python", "sql"],
        "languages": ["python"],
        "query_languages": ["sql"],
        "questions_per_topic": 2,
        "number_of_questions": 4,
        "topic_details": [
            {
                "id": "python",
                "label": "Python",
                "category": "programming_language",
                "source": "jd_derived",
                "response_format": "code",
                "editor_language": "python",
            },
            {
                "id": "sql",
                "label": "SQL",
                "category": "query_generalized",
                "source": "jd_derived",
                "response_format": "query",
                "editor_language": "sql",
            },
        ],
    }
    tech_session.save = AsyncMock()
    fake_tx, fake_filter = _make_tx_harness(tech_session)

    with (
        patch("services.copilot.src.technical_coding.session_service.in_transaction", side_effect=fake_tx),
        patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.filter", side_effect=fake_filter),
    ):
        desc_elixir, cfg = await TechnicalSessionService.add_interviewer_topic(sid, "Elixir")

    assert desc_elixir.id == "elixir"
    assert desc_elixir.source == TopicProvenance.INTERVIEWER_ADDED
    assert desc_elixir.category == TopicCategory.PROGRAMMING_LANGUAGE
    assert desc_elixir.response_format == CandidateResponseFormat.CODE
    assert cfg.jd_topics == ["python", "sql"]
    assert cfg.topics == ["python", "sql", "elixir"]
    assert cfg.languages == ["python", "elixir"]
    assert cfg.number_of_questions == 6
    tech_session.save.assert_awaited_once()


@pytest.mark.asyncio
async def test_03_duplicate_prevention_and_ended_round_rejection():
    """Duplicate topics (including aliases) return 409; ended rounds reject new topics with 400."""
    sid = uuid.uuid4()
    active_sess = MagicMock()
    active_sess.status = TechnicalSessionStatus.CREATED.value
    active_sess.configuration = {
        "enabled": True,
        "topics": ["go"],
        "languages": ["go"],
        "query_languages": [],
    }
    fake_tx, fake_filter = _make_tx_harness(active_sess)

    with (
        patch("services.copilot.src.technical_coding.session_service.in_transaction", side_effect=fake_tx),
        patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.filter", side_effect=fake_filter),
    ):
        with pytest.raises(HTTPException) as dup_exc:
            await TechnicalSessionService.add_interviewer_topic(sid, "Golang")
        assert dup_exc.value.status_code == 409

    for ended_status in (
        TechnicalSessionStatus.COMPLETED.value,
        TechnicalSessionStatus.EXPIRED.value,
        TechnicalSessionStatus.FAILED.value,
    ):
        ended_sess = MagicMock(status=ended_status, configuration={"enabled": True, "topics": []})
        fake_end_tx, fake_end_filter = _make_tx_harness(ended_sess)
        with (
            patch("services.copilot.src.technical_coding.session_service.in_transaction", side_effect=fake_end_tx),
            patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.filter", side_effect=fake_end_filter),
        ):
            with pytest.raises(HTTPException) as end_exc:
                await TechnicalSessionService.add_interviewer_topic(sid, "Rust")
            assert end_exc.value.status_code == 400


@pytest.mark.asyncio
async def test_04_dsa_system_design_and_api_design_topics():
    """DSA, System Design, and API Design are accepted with appropriate category and response format."""
    sid = uuid.uuid4()
    tech_session = MagicMock()
    tech_session.status = TechnicalSessionStatus.IN_PROGRESS.value
    tech_session.configuration = {
        "enabled": True,
        "topics": ["python"],
        "jd_topics": ["python"],
        "languages": ["python"],
        "query_languages": [],
        "questions_per_topic": 2,
        "topic_details": [],
    }
    tech_session.save = AsyncMock()
    fake_tx, fake_filter = _make_tx_harness(tech_session)

    with (
        patch("services.copilot.src.technical_coding.session_service.in_transaction", side_effect=fake_tx),
        patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.filter", side_effect=fake_filter),
    ):
        dsa_desc, _ = await TechnicalSessionService.add_interviewer_topic(sid, "DSA")
        sys_desc, _ = await TechnicalSessionService.add_interviewer_topic(sid, "System Design")
        api_desc, cfg = await TechnicalSessionService.add_interviewer_topic(sid, "API Design")

    assert dsa_desc.category == TopicCategory.ALGORITHM_DATA_STRUCTURE
    assert dsa_desc.response_format == CandidateResponseFormat.CODE
    assert dsa_desc.editor_language == "python"

    assert sys_desc.category == TopicCategory.SYSTEM_API_DESIGN
    assert sys_desc.response_format == CandidateResponseFormat.TEXT_OR_CODE
    assert sys_desc.editor_language is None

    assert api_desc.category == TopicCategory.SYSTEM_API_DESIGN
    assert api_desc.response_format == CandidateResponseFormat.TEXT_OR_CODE
    assert api_desc.editor_language is None

    assert "dsa" not in cfg.languages
    assert "system_design" not in cfg.languages
    assert "api_design" not in cfg.languages


@pytest.mark.asyncio
async def test_05_elixir_survives_question_persistence_and_candidate_sanitization():
    """Unlisted programming languages like Elixir survive _persist_topic_questions and candidate sanitization."""
    created_records = []

    async def fake_create(**kwargs):
        rec = MagicMock()
        rec.id = uuid.uuid4()
        rec.technical_session_id = kwargs["technical_session_id"]
        rec.question_number = kwargs["question_number"]
        rec.title = kwargs["title"]
        rec.description = kwargs["description"]
        rec.difficulty = kwargs["difficulty"]
        rec.programming_language = kwargs["programming_language"]
        rec.topic = kwargs["topic"]
        rec.question_data = kwargs["question_data"]
        rec.status = kwargs["status"]
        rec.published_at = None
        created_records.append(rec)
        return rec

    batch = MagicMock(
        id=uuid.uuid4(),
        lease_token="lease-elixir",
        status="PENDING",
        completed_topics=[],
        question_ids=[],
        save=AsyncMock(),
    )
    batch.lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=60)

    gen_q1 = MagicMock(
        title="GenServer Rate Limiter",
        description="Implement a token-bucket rate limiter in Elixir.",
        input="limit=5",
        expected_output="ok",
        supported_languages=[],
        input_format=None,
        output_format=None,
        constraints=[],
        examples=[],
        starter_code={},
        visible_test_cases=[],
        hidden_test_cases=[],
        solution_approach="",
        expected_time_complexity="O(1)",
        expected_space_complexity="O(n)",
        evaluation_guidance="",
    )

    session_cfg = {
        "languages": ["python", "elixir"],
        "query_languages": [],
        "topic_details": [
            {
                "id": "elixir",
                "label": "Elixir",
                "category": "programming_language",
                "source": "interviewer_added",
                "response_format": "code",
                "editor_language": "elixir",
            }
        ],
    }

    with (
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.filter", return_value=MagicMock(first=AsyncMock(return_value=MagicMock()))),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.filter", return_value=MagicMock(first=AsyncMock(return_value=batch))),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingQuestionModel.filter", return_value=MagicMock(order_by=AsyncMock(return_value=[]))),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingQuestionModel.create", side_effect=fake_create),
        patch("services.copilot.src.technical_coding.question_service.in_transaction", side_effect=RuntimeError("no db")),
    ):
        saved = await TechnicalQuestionService._persist_topic_questions(
            tech_session_id=uuid.uuid4(),
            batch_id=batch.id,
            lease_token="lease-elixir",
            topic="elixir",
            difficulty="medium",
            generated=[gen_q1],
            session_config=session_cfg,
            topic_detail=session_cfg["topic_details"][0],
        )

    assert len(saved) == 1
    assert saved[0].programming_language == "elixir"
    assert saved[0].question_data["supported_languages"] == ["elixir"]
    assert saved[0].question_data["execution_mode"] == "submit_only"
    assert saved[0].question_data["runtime_supported"] is False

    sanitized = TechnicalQuestionService.sanitize_question_for_candidate(
        saved[0],
        session_config=session_cfg,
    )
    assert sanitized["supported_languages"] == ["elixir"]
    assert sanitized["execution_mode"] == "submit_only"
    assert sanitized["runtime_supported"] is False
    assert sanitized["response_format"] == "code"
    assert sanitized["editor_language"] == "elixir"


@pytest.mark.asyncio
async def test_06_concurrent_add_topic_requests_serialize_cleanly():
    """Concurrent add_interviewer_topic calls serialize via transaction lock without lost updates or duplicates."""
    sid = uuid.uuid4()
    tech_session = MagicMock()
    tech_session.status = TechnicalSessionStatus.IN_PROGRESS.value
    tech_session.configuration = {
        "enabled": True,
        "jd_derived": True,
        "topics": ["python"],
        "jd_topics": ["python"],
        "languages": ["python"],
        "query_languages": [],
        "questions_per_topic": 2,
        "topic_details": [
            {
                "id": "python",
                "label": "Python",
                "category": "programming_language",
                "source": "jd_derived",
                "response_format": "code",
                "editor_language": "python",
            }
        ],
    }

    async def delayed_save(**_kwargs):
        await asyncio.sleep(0.01)

    tech_session.save = AsyncMock(side_effect=delayed_save)
    fake_tx, fake_filter = _make_tx_harness(tech_session)

    with (
        patch("services.copilot.src.technical_coding.session_service.in_transaction", side_effect=fake_tx),
        patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.filter", side_effect=fake_filter),
    ):
        # 1. Two different topics added concurrently -> both persist
        res_a, res_b = await asyncio.gather(
            TechnicalSessionService.add_interviewer_topic(sid, "Go"),
            TechnicalSessionService.add_interviewer_topic(sid, "Rust"),
        )
        assert {res_a[0].id, res_b[0].id} == {"go", "rust"}
        assert tech_session.configuration["topics"] == ["python", "go", "rust"] or set(
            tech_session.configuration["topics"]
        ) == {"python", "go", "rust"}
        assert tech_session.configuration["jd_topics"] == ["python"]

        # 2. Two concurrent requests for same normalized topic -> one succeeds, one raises 409
        results = await asyncio.gather(
            TechnicalSessionService.add_interviewer_topic(sid, "Scala"),
            TechnicalSessionService.add_interviewer_topic(sid, "scala"),
            return_exceptions=True,
        )
        successes = [r for r in results if not isinstance(r, Exception)]
        conflicts = [r for r in results if isinstance(r, HTTPException) and r.status_code == 409]
        assert len(successes) == 1
        assert len(conflicts) == 1


@pytest.mark.parametrize(
    "framework_name,expected_lang",
    [
        ("FastAPI", "python"),
        ("Django", "python"),
        ("Spring", "java"),
        ("Spring Boot", "java"),
    ],
)
@pytest.mark.asyncio
async def test_07_framework_names_normalize_to_parent_language_and_prevent_duplicates(framework_name, expected_lang):
    """Framework names normalize to parent language, retain context, and reject duplicates with 409."""
    sid = uuid.uuid4()
    tech_session = MagicMock()
    tech_session.status = TechnicalSessionStatus.IN_PROGRESS.value
    tech_session.configuration = {
        "enabled": True,
        "jd_derived": True,
        "topics": ["sql"],
        "jd_topics": ["sql"],
        "languages": [],
        "query_languages": ["sql"],
        "questions_per_topic": 2,
        "topic_details": [],
    }
    tech_session.save = AsyncMock()
    fake_tx, fake_filter = _make_tx_harness(tech_session)

    with (
        patch("services.copilot.src.technical_coding.session_service.in_transaction", side_effect=fake_tx),
        patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.filter", side_effect=fake_filter),
    ):
        desc, cfg = await TechnicalSessionService.add_interviewer_topic(sid, framework_name)
        assert desc.id == expected_lang
        assert desc.category == TopicCategory.PROGRAMMING_LANGUAGE
        assert desc.context_technologies == [framework_name]
        assert expected_lang in cfg.languages
        assert framework_name.lower() not in cfg.languages

        # Adding the same parent language or another framework of it returns 409
        with pytest.raises(HTTPException) as dup:
            await TechnicalSessionService.add_interviewer_topic(sid, expected_lang)
        assert dup.value.status_code == 409


@pytest.mark.asyncio
async def test_08_invalid_add_topic_inputs_return_400_not_500():
    """Invalid/infra inputs produce controlled HTTP 400 errors rather than unhandled 500s."""
    sid = uuid.uuid4()
    tech_session = MagicMock(
        status=TechnicalSessionStatus.IN_PROGRESS.value,
        configuration={"enabled": True, "topics": ["python"], "languages": ["python"], "query_languages": []},
    )
    fake_tx, fake_filter = _make_tx_harness(tech_session)

    with (
        patch("services.copilot.src.technical_coding.session_service.in_transaction", side_effect=fake_tx),
        patch("services.copilot.src.technical_coding.session_service.TechnicalCodingSessionModel.filter", side_effect=fake_filter),
    ):
        for bad in ("Docker", "AWS", "   ", "a", "bad\x00topic"):
            with pytest.raises(HTTPException) as exc:
                await TechnicalSessionService.add_interviewer_topic(sid, bad)
            assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "topic_slug",
    [
        "distributed_caching",
        "microservices_architecture",
        "system_design",
        "api_design",
        "dsa",
        "sql",
        "python",
        "elixir",
    ],
)
def test_09_submission_schema_accepts_arbitrary_custom_topics_and_languages(topic_slug):
    """CandidateSubmissionRequest accepts arbitrary normalized custom topics without fixed slug lists."""
    req = CandidateSubmissionRequest(
        token="valid-candidate-token-123456",
        language=topic_slug,
        source_code="Answer content",
    )
    assert req.language == topic_slug


@pytest.mark.asyncio
async def test_10_arbitrary_custom_topic_submission_bypasses_piston_and_enforces_question_metadata():
    """Arbitrary conceptual topics like distributed_caching bypass Piston when allowed by question, and reject when disallowed."""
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

    sub_obj = MagicMock(
        id=sub_id,
        submission_number=1,
        status=SubmissionStatus.GRADED.value,
        execution_status=None,
        grading_status=None,
        deterministic_score=None,
        tests_total=0,
        tests_passed=0,
        visible_tests_passed=0,
        visible_tests_total=0,
        hidden_tests_passed=0,
        hidden_tests_total=0,
        candidate_test_results=[],
        full_test_results=[],
        total_execution_time_ms=None,
        peak_memory_used_kb=None,
        error_details=None,
        submitted_at=None,
        graded_at=None,
        programming_language="distributed_caching",
        test_cases_snapshot=[],
    )
    mock_grading = MagicMock(grade_submission=AsyncMock())

    with (
        patch("services.copilot.src.technical_coding.session_service.TechnicalSessionService.validate_candidate_token", new_callable=AsyncMock, return_value=auth_res),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.is_rate_limited", return_value=(False, 0)),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.acquire_slot", return_value=True),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.record_execution"),
        patch("services.copilot.src.technical_coding.submission_service.candidate_submission_rate_limiter.release_slot"),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.create_submission_snapshot", new_callable=AsyncMock, return_value=(sub_obj, False)),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.update_submission_grading_results", new_callable=AsyncMock) as mock_update_grading,
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.get_submission_by_id", new_callable=AsyncMock, return_value=sub_obj),
        patch("services.copilot.src.technical_coding.evaluation_service.TechnicalEvaluationService.dispatch_evaluation", new_callable=AsyncMock) as mock_eval,
        patch("services.copilot.src.technical_coding.submission_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock),
    ):
        res = await TechnicalSubmissionService.submit_candidate_code(
            token="valid-candidate-token-123456",
            language="distributed_caching",
            source_code="Use consistent hashing with Redis cluster.",
            question_id=str(q_id),
            grading_service=mock_grading,
        )

    mock_grading.grade_submission.assert_not_called()
    assert mock_update_grading.call_args.kwargs["deterministic_score"] is None
    assert mock_update_grading.call_args.kwargs["tests_total"] == 0
    mock_eval.assert_awaited_once_with(sub_obj)
    assert res.deterministic_score is None

    # Disallowed custom topic rejected by published question's supported_languages
    python_only_q = MagicMock(
        id=q_id,
        technical_session_id=tech_sess_id,
        status=QuestionStatus.PUBLISHED.value,
        topic="python",
        programming_language="python",
        question_data={"supported_languages": ["python"]},
    )
    with (
        patch("services.copilot.src.technical_coding.submission_service.TechnicalSubmissionService.validate_session_and_question_integrity", new_callable=AsyncMock, return_value=python_only_q),
        patch("services.copilot.src.technical_coding.submission_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock, return_value=MagicMock(configuration={"languages": ["python"]})),
    ):
        with pytest.raises(ValueError, match="not allowed for this question"):
            await TechnicalSubmissionService.create_submission_snapshot(
                technical_session_id=tech_sess_id,
                question_id=q_id,
                programming_language="distributed_caching",
                candidate_code="Not allowed here",
            )
