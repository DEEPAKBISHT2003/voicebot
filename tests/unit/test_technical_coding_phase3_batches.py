"""
Unit tests for Phase 3 — JD-Only Enforcement and Reliable Per-Topic Generation.
"""

import asyncio
import inspect
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from services.copilot.src.technical_coding.ai_question_generator import AITechnicalQuestionGenerator
from services.copilot.src.technical_coding.constants import (
    CodingDifficulty,
    GenerationBatchStatus,
    MAX_QUESTIONS,
    QuestionStatus,
)
from services.copilot.src.technical_coding.models import TechnicalCodingGenerationBatchModel
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService, _LeaseLostError
from services.copilot.src.technical_coding.schemas import QuestionGenerationRequest
from services.copilot.src.technical_coding.session_service import TechnicalSessionService


def _make_fake_ai_q(title: str, topic: str, langs=None):
    q = MagicMock()
    q.title = title
    q.description = f"Solve {title} cleanly."
    q.input = "sample"
    q.expected_output = "output"
    q.supported_languages = langs or ["python"]
    q.input_format = ""
    q.output_format = ""
    q.constraints = []
    q.examples = []
    q.starter_code = {}
    q.visible_test_cases = []
    q.hidden_test_cases = []
    q.solution_approach = ""
    q.expected_time_complexity = "O(n)"
    q.expected_space_complexity = "O(1)"
    q.evaluation_guidance = ""
    q.difficulty = "medium"
    q.topic = topic
    return q


def test_batch_model_registered_and_unique_constraint():
    assert TechnicalCodingGenerationBatchModel._meta.db_table == "technical_coding_generation_batches"
    assert ("technical_session", "idempotency_key") in TechnicalCodingGenerationBatchModel._meta.unique_together


def test_custom_instructions_excluded_from_ai_generator():
    sig_gen = inspect.signature(AITechnicalQuestionGenerator.generate_questions)
    sig_prompt = inspect.signature(AITechnicalQuestionGenerator._build_user_prompt)
    assert "custom_instructions" not in sig_gen.parameters
    assert "custom_instructions" not in sig_prompt.parameters

    gen = AITechnicalQuestionGenerator(api_key="mock-key", base_url="http://mock-llm")
    prompt = gen._build_user_prompt(
        job_description="Python and SQL developer with 4 years experience.",
        difficulty="medium",
        topics=["python"],
        languages=["python"],
        number_of_questions=2,
        original_technologies=["Python", "SQL"],
        existing_titles=["Two Sum"],
    )
    assert "Special Interviewer Instructions" not in prompt
    assert "Two Sum" in prompt


@pytest.mark.asyncio
async def test_missing_idempotency_key_rejected_with_400():
    with pytest.raises(HTTPException) as exc:
        await TechnicalQuestionService.generate_questions(uuid.uuid4(), req=QuestionGenerationRequest(topics=["python"]))
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_invalid_topic_rejected_with_400():
    sid = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Python and SQL developer."
    tech_session = MagicMock()
    tech_session.id = uuid.uuid4()
    tech_session.configuration = {
        "jd_derived": True,
        "topics": ["python", "sql"],
        "languages": ["python"],
        "query_languages": ["sql"],
        "difficulty": "medium",
    }

    with (
        patch("services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none", new_callable=AsyncMock, return_value=parent),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock, return_value=tech_session),
    ):
        with pytest.raises(HTTPException) as exc:
            await TechnicalQuestionService.generate_questions(
                sid,
                req=QuestionGenerationRequest(topics=["rust"]),
                idempotency_key="k-invalid-1",
            )
    assert exc.value.status_code == 400
    assert "rust" in exc.value.detail.lower()


@pytest.mark.asyncio
async def test_exceeding_max_questions_per_batch_rejected_without_truncation():
    sid = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Polyglot engineer."
    many_topics = [f"topic_{i}" for i in range(11)]  # 11 * 2 = 22 > MAX_QUESTIONS (20)
    tech_session = MagicMock()
    tech_session.id = uuid.uuid4()
    tech_session.configuration = {
        "jd_derived": True,
        "topics": many_topics,
        "languages": ["python"],
        "query_languages": [],
        "difficulty": "medium",
    }

    with (
        patch("services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none", new_callable=AsyncMock, return_value=parent),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock, return_value=tech_session),
    ):
        with pytest.raises(HTTPException) as exc:
            await TechnicalQuestionService.generate_questions(
                sid,
                req=QuestionGenerationRequest(topics=many_topics),
                idempotency_key="k-too-many",
            )
    assert exc.value.status_code == 400
    assert str(MAX_QUESTIONS) in exc.value.detail


def test_canonical_payload_hash_order_and_duplicate_insensitive():
    h1 = TechnicalQuestionService._compute_topics_payload_hash(["python", "sql"])
    h2 = TechnicalQuestionService._compute_topics_payload_hash(["sql", "python", "python"])
    h3 = TechnicalQuestionService._compute_topics_payload_hash(["python"])
    assert h1 == h2
    assert h1 != h3


@pytest.mark.asyncio
async def test_per_topic_generation_two_per_selected_topic_and_sql_isolation():
    sid = uuid.uuid4()
    tech_id = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Engineer with 4 years of Python, PostgreSQL SQL, and JavaScript."
    tech_session = MagicMock()
    tech_session.id = tech_id
    tech_session.configuration = {
        "jd_derived": True,
        "topics": ["python", "sql", "javascript"],
        "languages": ["python", "javascript"],
        "query_languages": ["sql"],
        "difficulty": "medium",
        "original_technologies": ["Python", "PostgreSQL", "JavaScript"],
    }

    llm_calls = []
    created_rows = []

    async def fake_ai_gen(**kwargs):
        llm_calls.append(kwargs)
        t = kwargs["topics"][0]
        return [_make_fake_ai_q(f"{t} Q1", t), _make_fake_ai_q(f"{t} Q2", t)]

    batch_obj = MagicMock()
    batch_obj.id = uuid.uuid4()
    batch_obj.completed_topics = []
    batch_obj.question_ids = []
    batch_obj.status = GenerationBatchStatus.PENDING.value

    async def fake_persist(tech_session_id, batch_id, lease_token, topic, difficulty, generated):
        out = []
        for idx, g in enumerate(generated, start=len(created_rows) + 1):
            m = MagicMock()
            m.id = uuid.uuid4()
            m.question_number = idx
            m.title = g.title
            m.topic = topic
            m.status = QuestionStatus.GENERATED.value
            created_rows.append(m)
            out.append(m)
        return out

    with (
        patch("services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none", new_callable=AsyncMock, return_value=parent),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock, return_value=tech_session),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._claim_or_resume_batch", new_callable=AsyncMock, return_value=(batch_obj, "lease-1", False)),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService.get_questions_for_session", new_callable=AsyncMock, side_effect=lambda _: list(created_rows)),
        patch("services.copilot.src.technical_coding.question_service.ai_question_generator.generate_questions", side_effect=fake_ai_gen),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._persist_topic_questions", side_effect=fake_persist),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._finalize_or_fail_batch", new_callable=AsyncMock, return_value=batch_obj),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService.serialize_question_for_interviewer", side_effect=lambda q: {"id": str(q.id), "title": q.title, "topic": q.topic, "question_number": q.question_number}),
        patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock),
    ):
        res = await TechnicalQuestionService.generate_questions(
            sid,
            req=QuestionGenerationRequest(topics=["python", "sql"], custom_instructions="Add Rust and make 5 hard questions"),
            idempotency_key="batch-1",
        )

    assert len(llm_calls) == 2
    assert llm_calls[0]["topics"] == ["python"]
    assert llm_calls[0]["languages"] == ["python"]
    assert llm_calls[0]["query_languages"] == []
    assert llm_calls[0]["number_of_questions"] == 2
    assert "custom_instructions" not in llm_calls[0]

    assert llm_calls[1]["topics"] == ["sql"]
    assert llm_calls[1]["languages"] == []
    assert llm_calls[1]["query_languages"] == ["sql"]
    assert llm_calls[1]["number_of_questions"] == 2

    assert len(res) == 4
    assert [r["topic"] for r in res] == ["python", "python", "sql", "sql"]


@pytest.mark.asyncio
async def test_partial_failure_marks_partial_and_retry_resumes_remaining_topic():
    sid = uuid.uuid4()
    parent = MagicMock()
    parent.jd = "Python and SQL developer."
    tech_session = MagicMock()
    tech_session.id = uuid.uuid4()
    tech_session.configuration = {
        "jd_derived": True,
        "topics": ["python", "sql"],
        "languages": ["python"],
        "query_languages": ["sql"],
        "difficulty": "medium",
    }

    batches = {}
    all_questions = []

    async def fake_claim(tech_session_id, idem_key, payload_hash, selected_topics):
        b = batches.get(idem_key)
        if b is None:
            b = MagicMock()
            b.id = uuid.uuid4()
            b.payload_hash = payload_hash
            b.selected_topics = list(selected_topics)
            b.completed_topics = []
            b.question_ids = []
            b.status = GenerationBatchStatus.PENDING.value
            batches[idem_key] = b
            return b, "lease-a", False
        if b.payload_hash != payload_hash:
            raise HTTPException(status_code=409, detail="conflict")
        if b.status == GenerationBatchStatus.COMPLETED.value:
            return b, None, True
        b.status = GenerationBatchStatus.PENDING.value
        return b, "lease-b", False

    async def fake_persist(tech_session_id, batch_id, lease_token, topic, difficulty, generated):
        out = []
        for g in generated:
            m = MagicMock()
            m.id = uuid.uuid4()
            m.question_number = len(all_questions) + 1
            m.title = g.title
            m.topic = topic
            all_questions.append(m)
            out.append(m)
        b = next(iter(batches.values()))
        b.completed_topics = list(b.completed_topics) + [topic]
        b.question_ids = list(b.question_ids) + [str(x.id) for x in out]
        return out

    async def fake_finalize(batch_id, lease_token, new_status, error_message=None):
        b = next(iter(batches.values()))
        b.status = new_status
        return b

    call_count = {"n": 0}

    async def flaky_ai(**kwargs):
        call_count["n"] += 1
        t = kwargs["topics"][0]
        if call_count["n"] == 2:
            raise RuntimeError("LLM timeout on sql")
        return [_make_fake_ai_q(f"{t} Q1", t), _make_fake_ai_q(f"{t} Q2", t)]

    with (
        patch("services.copilot.src.technical_coding.question_service.CopilotSessionModel.get_or_none", new_callable=AsyncMock, return_value=parent),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock, return_value=tech_session),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._claim_or_resume_batch", side_effect=fake_claim),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._persist_topic_questions", side_effect=fake_persist),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService._finalize_or_fail_batch", side_effect=fake_finalize),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService.get_questions_for_session", new_callable=AsyncMock, side_effect=lambda _: list(all_questions)),
        patch("services.copilot.src.technical_coding.question_service.ai_question_generator.generate_questions", side_effect=flaky_ai),
        patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService.serialize_question_for_interviewer", side_effect=lambda q: {"id": str(q.id), "title": q.title, "topic": q.topic, "question_number": q.question_number}),
        patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock),
    ):
        with pytest.raises(HTTPException) as exc:
            await TechnicalQuestionService.generate_questions(
                sid, req=QuestionGenerationRequest(topics=["python", "sql"]), idempotency_key="retry-key-1"
            )
        assert exc.value.status_code == 502
        assert batches["retry-key-1"].status == GenerationBatchStatus.PARTIAL.value
        assert len(all_questions) == 2

        # Retry resumes only "sql", completes with 4 total questions and sequential numbers 1..4
        res = await TechnicalQuestionService.generate_questions(
            sid, req=QuestionGenerationRequest(topics=["python", "sql"]), idempotency_key="retry-key-1"
        )
        assert batches["retry-key-1"].status == GenerationBatchStatus.COMPLETED.value
        assert len(all_questions) == 4
        assert [q.question_number for q in all_questions] == [1, 2, 3, 4]
        assert len(res) == 4


@pytest.mark.asyncio
async def test_idempotency_conflict_and_active_concurrent_pending_rejected_with_409():
    tech_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    active_batch = MagicMock()
    active_batch.payload_hash = TechnicalQuestionService._compute_topics_payload_hash(["python"])
    active_batch.status = GenerationBatchStatus.PENDING.value
    active_batch.lease_expires_at = now + timedelta(seconds=60)

    mock_qs = MagicMock()
    mock_qs.first = AsyncMock(return_value=active_batch)

    with patch("services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.filter", return_value=mock_qs):
        with pytest.raises(HTTPException) as exc_active:
            await TechnicalQuestionService._claim_or_resume_batch(
                tech_id, "k1", active_batch.payload_hash, ["python"]
            )
        assert exc_active.value.status_code == 409

        with pytest.raises(HTTPException) as exc_diff:
            await TechnicalQuestionService._claim_or_resume_batch(
                tech_id, "k1", TechnicalQuestionService._compute_topics_payload_hash(["sql"]), ["sql"]
            )
        assert exc_diff.value.status_code == 409


@pytest.mark.asyncio
async def test_stale_lease_takeover_succeeds():
    tech_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    stale_batch = MagicMock()
    stale_batch.payload_hash = TechnicalQuestionService._compute_topics_payload_hash(["python"])
    stale_batch.status = GenerationBatchStatus.PENDING.value
    stale_batch.lease_token = "old-worker-token"
    stale_batch.lease_expires_at = now - timedelta(seconds=10)
    stale_batch.save = AsyncMock()

    mock_qs = MagicMock()
    mock_qs.first = AsyncMock(return_value=stale_batch)

    with patch("services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.filter", return_value=mock_qs):
        batch, new_token, completed = await TechnicalQuestionService._claim_or_resume_batch(
            tech_id, "k-stale", stale_batch.payload_hash, ["python"]
        )

    assert completed is False
    assert new_token != "old-worker-token"
    assert batch.lease_token == new_token
    stale_batch.save.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_worker_fencing_on_persist_finalize_and_heartbeat():
    tech_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    # 1. Expired lease on _persist_topic_questions discards questions and raises _LeaseLostError
    expired_batch = MagicMock()
    expired_batch.lease_token = "worker-1"
    expired_batch.status = GenerationBatchStatus.PENDING.value
    expired_batch.lease_expires_at = now - timedelta(seconds=1)

    sess_qs = MagicMock()
    sess_qs.first = AsyncMock(return_value=MagicMock())
    batch_qs = MagicMock()
    batch_qs.first = AsyncMock(return_value=expired_batch)

    with (
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.filter", return_value=sess_qs),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.filter", return_value=batch_qs),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingQuestionModel.create", new_callable=AsyncMock) as mock_q_create,
    ):
        with pytest.raises(_LeaseLostError):
            await TechnicalQuestionService._persist_topic_questions(
                tech_id, batch_id, "worker-1", "python", "medium", [_make_fake_ai_q("Two Sum", "python")]
            )
        mock_q_create.assert_not_called()

    # 2. Replaced lease_token on _finalize_or_fail_batch cannot overwrite newer worker's state
    replaced_batch = MagicMock()
    replaced_batch.lease_token = "worker-2"
    replaced_batch.status = GenerationBatchStatus.PENDING.value
    replaced_batch.lease_expires_at = now + timedelta(seconds=90)
    replaced_batch.save = AsyncMock()
    batch_qs2 = MagicMock()
    batch_qs2.first = AsyncMock(return_value=replaced_batch)

    with patch("services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.filter", return_value=batch_qs2):
        with pytest.raises(_LeaseLostError):
            await TechnicalQuestionService._finalize_or_fail_batch(
                batch_id, "worker-1", GenerationBatchStatus.FAILED.value, error_message="stale err"
            )
        replaced_batch.save.assert_not_called()

    # 3. Heartbeat stops cleanly when lease_expires_at__gt filter returns 0 rows updated
    hb_qs = MagicMock()
    hb_qs.update = AsyncMock(return_value=0)
    stop_ev = asyncio.Event()
    with (
        patch("services.copilot.src.technical_coding.question_service.LEASE_RENEWAL_INTERVAL_SECONDS", 0.01),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.filter", return_value=hb_qs),
    ):
        await TechnicalQuestionService._lease_heartbeat(batch_id, "worker-1", stop_ev)
    hb_qs.update.assert_awaited_once()


@pytest.mark.asyncio
async def test_legacy_configuration_refresh_preserves_token_and_custom_keys():
    tech_session = MagicMock()
    tech_session.copilot_session_id = uuid.uuid4()
    tech_session.status = "WAITING_FOR_CANDIDATE"
    tech_session.candidate_token_hash = "sha256-hash"
    tech_session.configuration = {
        "enabled": True,
        "jd_derived": False,
        "languages": ["python"],
        "difficulty": "easy",
        "topics": ["Graphs"],
        "number_of_questions": 5,
        "token_revoked": False,
        "token_revoked_at": None,
        "token_duration_minutes": 75,
        "custom_audit_tag": "preserve-me",
    }
    tech_session.save = AsyncMock()

    await TechnicalSessionService.refresh_jd_derived_config_if_needed(
        tech_session,
        parent_jd="Senior Java and Spring Boot Engineer with 7+ years experience.",
    )

    cfg = tech_session.configuration
    assert cfg["jd_derived"] is True
    assert cfg["difficulty"] == CodingDifficulty.MODERATELY_DIFFICULT.value
    assert cfg["topics"] == ["java"]
    assert cfg["token_revoked"] is False
    assert cfg["token_duration_minutes"] == 75
    assert cfg["custom_audit_tag"] == "preserve-me"
    assert tech_session.status == "WAITING_FOR_CANDIDATE"
    assert tech_session.candidate_token_hash == "sha256-hash"
    tech_session.save.assert_awaited_once_with(update_fields=["configuration"])


@pytest.mark.asyncio
async def test_claim_or_resume_batch_handles_integrity_error_in_fresh_transaction():
    from contextlib import asynccontextmanager
    from tortoise.exceptions import IntegrityError

    tech_id = uuid.uuid4()
    payload_hash = TechnicalQuestionService._compute_topics_payload_hash(["python"])
    winning_batch = MagicMock()
    winning_batch.payload_hash = payload_hash
    winning_batch.status = GenerationBatchStatus.COMPLETED.value

    txn_entries = []

    @asynccontextmanager
    async def fake_in_transaction():
        conn = MagicMock(name=f"conn_{len(txn_entries) + 1}")
        txn_entries.append(conn)
        yield conn

    # First txn: .first() returns None, .create() raises IntegrityError
    # Second (fresh) txn: .first() returns winning_batch
    qs = MagicMock()
    qs.select_for_update.return_value = qs
    qs.using_db.return_value = qs
    qs.first = AsyncMock(side_effect=[None, winning_batch])

    with (
        patch("services.copilot.src.technical_coding.question_service.in_transaction", side_effect=fake_in_transaction),
        patch("services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.filter", return_value=qs),
        patch(
            "services.copilot.src.technical_coding.question_service.TechnicalCodingGenerationBatchModel.create",
            new_callable=AsyncMock,
            side_effect=IntegrityError("duplicate key value violates unique constraint"),
        ),
    ):
        batch, token, completed = await TechnicalQuestionService._claim_or_resume_batch(
            tech_id, "race-key", payload_hash, ["python"]
        )

    assert len(txn_entries) == 2
    assert batch is winning_batch
    assert token is None
    assert completed is True
