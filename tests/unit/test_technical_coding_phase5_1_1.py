import uuid
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException
from loguru import logger

from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    QuestionStatus,
    RoundControlAction,
    CodingDifficulty,
    ProgrammingLanguage,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
)
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
from services.copilot.src.technical_coding.session_service import TechnicalSessionService


def run_async(coro):
    """Synchronous coroutine runner for unit tests with async mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


# ==============================================================================
# 1. Regression Tests: No Raw Token or Token Hash Prefix in Logs
# ==============================================================================

def test_no_raw_token_or_hash_prefix_logged_on_link_generation():
    """
    Verify that generating a candidate link logs non-sensitive session ID and expiry,
    but NEVER logs raw candidate tokens, full hashes, or truncated hash prefixes.
    """
    captured_logs = []

    def sink(message):
        captured_logs.append(message.record["message"])

    handler_id = logger.add(sink, level="DEBUG")

    try:
        copilot_sid = uuid.uuid4()
        mock_sess = MagicMock(spec=TechnicalCodingSessionModel)
        mock_sess.id = uuid.uuid4()
        mock_sess.copilot_session_id = copilot_sid
        mock_sess.status = TechnicalSessionStatus.CREATED.value
        mock_sess.configuration = {"languages": ["python"]}
        mock_sess.candidate_token_hash = None
        mock_sess.token_expires_at = None
        mock_sess.save = AsyncMock()

        with patch.object(TechnicalSessionService, "create_or_get_technical_session", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_sess

            res = run_async(TechnicalSessionService.generate_candidate_link(
                copilot_session_id=copilot_sid,
                base_url="https://interview.example.com",
            ))

            raw_token = res["candidate_token"]
            token_hash = TechnicalSessionService.hash_candidate_token(raw_token)
            hash_prefix = token_hash[:8]

            # Inspect all captured logs
            for log_msg in captured_logs:
                # 1. Raw token must NEVER appear in any log message
                assert raw_token not in log_msg, f"Raw token leaked in log: '{log_msg}'"
                # 2. Full token hash must NEVER appear in any log message
                assert token_hash not in log_msg, f"Token hash leaked in log: '{log_msg}'"
                # 3. Hash prefix must NEVER appear in any log message
                assert hash_prefix not in log_msg, f"Hash prefix leaked in log: '{log_msg}'"
                assert "hash_prefix=" not in log_msg

            # Verify that safe session metadata was logged
            assert any(f"Generated candidate access link for session {copilot_sid}" in msg for msg in captured_logs)
    finally:
        logger.remove(handler_id)


def test_no_raw_token_or_hash_prefix_logged_on_token_validation():
    """
    Verify that token validation logs authentication outcomes, but NEVER
    logs the raw token, full hash, or truncated hash prefixes even on failure.
    """
    captured_logs = []

    def sink(message):
        captured_logs.append(message.record["message"])

    handler_id = logger.add(sink, level="DEBUG")

    try:
        raw_token = "cand-test-token-at-least-32-chars-long"
        token_hash = TechnicalSessionService.hash_candidate_token(raw_token)
        hash_prefix = token_hash[:8]

        # Case 1: Token not found in DB
        with patch.object(TechnicalCodingSessionModel, "get_or_none") as mock_query:
            mock_filter = MagicMock()
            mock_filter.prefetch_related = MagicMock(return_value=AsyncMock(return_value=None)())
            mock_query.return_value = mock_filter

            res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))
            assert res["valid"] is False

            for log_msg in captured_logs:
                assert raw_token not in log_msg, f"Raw token leaked: {log_msg}"
                assert token_hash not in log_msg, f"Token hash leaked: {log_msg}"
                assert hash_prefix not in log_msg, f"Hash prefix leaked: {log_msg}"
                assert "hash_prefix" not in log_msg

            assert any("token not found or invalid" in msg for msg in captured_logs)

        captured_logs.clear()

        # Case 2: Successful validation
        copilot_sid = uuid.uuid4()
        parent_copilot = MagicMock()
        parent_copilot.technical_coding_enabled = True
        parent_copilot.candidate_name = "Alan Turing"

        session_mock = MagicMock()
        session_mock.id = uuid.uuid4()
        session_mock.copilot_session_id = copilot_sid
        session_mock.candidate_token_hash = token_hash
        session_mock.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        session_mock.status = TechnicalSessionStatus.IN_PROGRESS.value
        session_mock.configuration = {}
        session_mock.started_at = None
        session_mock.copilot_session = parent_copilot

        with patch.object(TechnicalCodingSessionModel, "get_or_none") as mock_query:
            mock_filter = MagicMock()
            mock_filter.prefetch_related = MagicMock(return_value=AsyncMock(return_value=session_mock)())
            mock_query.return_value = mock_filter

            with patch("services.copilot.src.technical_coding.question_service.TechnicalQuestionService.get_published_question_for_session", new_callable=AsyncMock) as mock_pub:
                mock_pub.return_value = None

                res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))
                assert res["valid"] is True

                for log_msg in captured_logs:
                    assert raw_token not in log_msg
                    assert token_hash not in log_msg
                    assert hash_prefix not in log_msg

                assert any(f"Successfully validated token for session {copilot_sid}" in msg for msg in captured_logs)
    finally:
        logger.remove(handler_id)


# ==============================================================================
# 2. Regression Tests: Question Lifecycle Semantics & SUPERSEDED State
# ==============================================================================

def test_publishing_next_question_marks_previous_as_superseded_not_completed():
    """
    Verify that publishing another question transitions the previously published question
    to SUPERSEDED, ensuring we do not falsely indicate candidate completion.
    """
    mock_sess = MagicMock(spec=TechnicalCodingSessionModel)
    mock_sess.id = uuid.uuid4()
    mock_sess.copilot_session_id = uuid.uuid4()
    mock_sess.status = TechnicalSessionStatus.IN_PROGRESS.value
    mock_sess.save = AsyncMock()

    mock_q2 = MagicMock(spec=TechnicalCodingQuestionModel)
    mock_q2.id = uuid.uuid4()
    mock_q2.technical_session_id = mock_sess.id
    mock_q2.question_number = 2
    mock_q2.title = "Question 2 Problem Title"
    mock_q2.description = "Solve problem 2 with optimal time and space complexity."
    mock_q2.difficulty = "medium"
    mock_q2.topic = "Arrays"
    mock_q2.status = QuestionStatus.APPROVED.value
    mock_q2.created_at = datetime.now(timezone.utc)
    mock_q2.published_at = None
    mock_q2.question_data = {
        "starter_code": {
            "python": "def solve2(): pass",
            "javascript": "function solve2() {}",
        },
        "examples": [{"input": "1", "output": "2"}],
        "visible_test_cases": [{"input": "1", "expected_output": "2"}],
        "hidden_test_cases": [{"input": "3", "expected_output": "4"}],
    }
    mock_q2.save = AsyncMock()

    mock_filter_qs = MagicMock()
    mock_exclude_qs = MagicMock()
    mock_exclude_qs.update = AsyncMock(return_value=1)
    mock_filter_qs.exclude.return_value = mock_exclude_qs

    with patch.object(TechnicalQuestionService, "get_question_by_id", new_callable=AsyncMock) as mock_get_q:
        mock_get_q.return_value = mock_q2
        with patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_s:
            mock_get_s.return_value = mock_sess
            with patch.object(TechnicalCodingQuestionModel, "filter", return_value=mock_filter_qs):
                with patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock):

                    run_async(TechnicalQuestionService.publish_question(
                        technical_session_id=mock_sess.id,
                        question_id=mock_q2.id,
                    ))

                    # 1. Newly published question is PUBLISHED
                    assert mock_q2.status == QuestionStatus.PUBLISHED.value

                    # 2. Previously published question is SUPERSEDED (NOT COMPLETED!)
                    mock_exclude_qs.update.assert_awaited_once_with(status=QuestionStatus.SUPERSEDED.value)


def test_reopening_superseded_question_succeeds():
    """
    Verify that an interviewer can reopen/re-publish a previously superseded question.
    """
    mock_sess = MagicMock(spec=TechnicalCodingSessionModel)
    mock_sess.id = uuid.uuid4()
    mock_sess.copilot_session_id = uuid.uuid4()
    mock_sess.status = TechnicalSessionStatus.IN_PROGRESS.value
    mock_sess.save = AsyncMock()

    mock_q1 = MagicMock(spec=TechnicalCodingQuestionModel)
    mock_q1.id = uuid.uuid4()
    mock_q1.technical_session_id = mock_sess.id
    mock_q1.question_number = 1
    mock_q1.title = "Question 1 Previously Superseded"
    mock_q1.description = "Solve problem 1 with optimal time and space complexity."
    mock_q1.difficulty = "easy"
    mock_q1.topic = "Arrays"
    mock_q1.status = QuestionStatus.SUPERSEDED.value  # Superseded state
    mock_q1.created_at = datetime.now(timezone.utc)
    mock_q1.published_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    mock_q1.question_data = {
        "starter_code": {
            "python": "def solve1(): pass",
            "javascript": "function solve1() {}",
        },
        "examples": [{"input": "0", "output": "0"}],
        "visible_test_cases": [{"input": "0", "expected_output": "0"}],
        "hidden_test_cases": [{"input": "1", "expected_output": "1"}],
    }
    mock_q1.save = AsyncMock()

    mock_filter_qs = MagicMock()
    mock_exclude_qs = MagicMock()
    mock_exclude_qs.update = AsyncMock(return_value=1)
    mock_filter_qs.exclude.return_value = mock_exclude_qs

    with patch.object(TechnicalQuestionService, "get_question_by_id", new_callable=AsyncMock) as mock_get_q:
        mock_get_q.return_value = mock_q1
        with patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_s:
            mock_get_s.return_value = mock_sess
            with patch.object(TechnicalCodingQuestionModel, "filter", return_value=mock_filter_qs):
                with patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock):

                    res = run_async(TechnicalQuestionService.publish_question(
                        technical_session_id=mock_sess.id,
                        question_id=mock_q1.id,
                    ))

                    # Reopened question becomes PUBLISHED
                    assert mock_q1.status == QuestionStatus.PUBLISHED.value
                    mock_q1.save.assert_awaited_once()


def test_prevent_invalid_question_transitions():
    """
    Verify that invalid question transitions are strictly rejected with HTTP 400.
    - DRAFT -> PUBLISHED rejected
    - GENERATED -> PUBLISHED rejected
    - ARCHIVED -> PUBLISHED rejected
    - COMPLETED -> PUBLISHED rejected
    - ARCHIVED -> APPROVED rejected
    - COMPLETED -> APPROVED rejected
    """
    mock_sess = MagicMock(spec=TechnicalCodingSessionModel)
    mock_sess.id = uuid.uuid4()
    mock_sess.status = TechnicalSessionStatus.IN_PROGRESS.value

    # 1. Unapproved DRAFT and GENERATED, as well as final ARCHIVED and COMPLETED cannot be published
    for invalid_status in (
        QuestionStatus.DRAFT.value,
        QuestionStatus.GENERATED.value,
        QuestionStatus.ARCHIVED.value,
        QuestionStatus.COMPLETED.value,
    ):
        mock_q = MagicMock(spec=TechnicalCodingQuestionModel)
        mock_q.id = uuid.uuid4()
        mock_q.title = f"Test Problem {invalid_status}"
        mock_q.description = "A valid question description with sufficient length."
        mock_q.difficulty = "easy"
        mock_q.status = invalid_status
        mock_q.question_data = {
            "starter_code": {"python": "pass", "javascript": "pass"},
            "examples": [{"input": "1", "output": "1"}],
            "visible_test_cases": [{"input": "1", "expected_output": "1"}],
            "hidden_test_cases": [{"input": "2", "expected_output": "2"}],
        }

        with patch.object(TechnicalQuestionService, "get_question_by_id", new_callable=AsyncMock) as mock_get_q:
            mock_get_q.return_value = mock_q
            with patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_s:
                mock_get_s.return_value = mock_sess

                with pytest.raises(HTTPException) as exc_info:
                    run_async(TechnicalQuestionService.publish_question(
                        technical_session_id=mock_sess.id,
                        question_id=mock_q.id,
                    ))

                assert exc_info.value.status_code == 400
                assert "Only approved or superseded questions can be published" in exc_info.value.detail

    # 2. COMPLETED or ARCHIVED questions cannot be approved
    for final_status in (QuestionStatus.COMPLETED.value, QuestionStatus.ARCHIVED.value):
        mock_q = MagicMock(spec=TechnicalCodingQuestionModel)
        mock_q.id = uuid.uuid4()
        mock_q.title = "Final Question"
        mock_q.description = "A valid question description."
        mock_q.difficulty = "easy"
        mock_q.status = final_status
        mock_q.question_data = {}

        with patch.object(TechnicalQuestionService, "get_question_by_id", new_callable=AsyncMock) as mock_get_q:
            mock_get_q.return_value = mock_q

            with pytest.raises(HTTPException) as exc_info:
                run_async(TechnicalQuestionService.approve_question(
                    technical_session_id=mock_sess.id,
                    question_id=mock_q.id,
                ))

            assert exc_info.value.status_code == 400
            assert "Cannot approve completed or archived question" in exc_info.value.detail
