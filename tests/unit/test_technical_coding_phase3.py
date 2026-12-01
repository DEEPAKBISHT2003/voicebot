import uuid
import secrets
import hashlib
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, AsyncMock, patch
import pytest
from fastapi import HTTPException

from services.copilot.src.technical_coding.constants import TechnicalSessionStatus
from services.copilot.src.technical_coding.schemas import (
    CandidateTokenValidationRequest,
    CandidateTokenValidationResponse,
    CandidateQuestionResponse,
)
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
from services.copilot.src.technical_coding.rate_limiter import candidate_rate_limiter
from services.copilot.src.models.copilot import CopilotSessionModel
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
)
from services.copilot.src.router import (
    validate_candidate_access_token,
    bootstrap_candidate_workspace,
)


def run_async(coro):
    """
    Synchronous coroutine runner for unit tests with async mocks.
    Avoids spinning up Windows socketpair event loops that encounter loopback sandbox blocks.
    """
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


# 1. Valid token retrieves published question and sanitized metadata
def test_01_valid_token_retrieves_published_question_and_metadata():
    """Verify that a valid token returns candidate-safe metadata including published question and starter code."""
    sid = uuid.uuid4()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    start_time = datetime.now(timezone.utc) - timedelta(minutes=10)

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.candidate_name = "Alan Turing"
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.IN_PROGRESS.value
    mock_tech.candidate_token_hash = token_hash
    mock_tech.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    mock_tech.started_at = start_time
    mock_tech.configuration = {
        "languages": ["python", "javascript"],
        "duration_minutes": 60,
    }
    mock_tech.copilot_session = mock_parent

    mock_question = MagicMock()
    mock_question.id = uuid.uuid4()
    mock_question.question_number = 1
    mock_question.title = "Two Sum"
    mock_question.description = "Given an array of integers, return indices of the two numbers that add up to target."
    mock_question.difficulty = "easy"
    mock_question.topic = "Arrays & Hashing"
    mock_question.status = "PUBLISHED"
    mock_question.published_at = datetime.now(timezone.utc)
    mock_question.question_data = {
        "examples": [
            {"input": "nums = [2,7,11,15], target = 9", "output": "[0,1]", "explanation": "2 + 7 = 9"}
        ],
        "constraints": ["2 <= nums.length <= 10^4", "-10^9 <= nums[i] <= 10^9"],
        "expected_input_format": "List of integers and target integer",
        "expected_output_format": "List of two indices",
        "starter_code": {
            "python": "def two_sum(nums, target):\n    pass",
            "javascript": "function twoSum(nums, target) {\n}",
        },
        "hidden_test_cases": [{"input": "secret", "output": "secret"}],
    }

    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=mock_tech)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        with patch.object(TechnicalQuestionService, "get_published_question_for_session", new_callable=AsyncMock) as mock_get_q:
            mock_get_q.return_value = mock_question

            res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))

            assert res["valid"] is True
            assert res["session_id"] == str(sid)
            assert res["candidate_name"] == "Alan Turing"
            assert res["duration_minutes"] == 60
            assert res["started_at"] == start_time.isoformat()
            assert res["question"] is not None
            assert res["question"]["title"] == "Two Sum"
            assert res["question"]["difficulty"] == "easy"
            assert res["question"]["topic"] == "Arrays & Hashing"
            assert len(res["question"]["examples"]) == 1
            assert res["question"]["examples"][0]["input"] == "nums = [2,7,11,15], target = 9"
            assert len(res["question"]["constraints"]) == 2
            assert "hidden_test_cases" not in res["question"]
            assert "python" in res["question"]["starter_code"]
            assert "javascript" in res["question"]["starter_code"]


# 2. Draft questions are never returned
def test_02_draft_question_is_never_returned():
    """Verify that questions in DRAFT status are strictly filtered out and never returned to candidate."""
    sid = uuid.uuid4()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.candidate_name = "Ada Lovelace"
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value
    mock_tech.candidate_token_hash = token_hash
    mock_tech.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    mock_tech.started_at = None
    mock_tech.configuration = {"languages": ["python", "javascript"], "duration_minutes": 45}
    mock_tech.copilot_session = mock_parent

    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=mock_tech)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        # Service queries for published question: returns None because question is still in DRAFT
        with patch.object(TechnicalQuestionService, "get_published_question_for_session", new_callable=AsyncMock) as mock_get_q:
            mock_get_q.return_value = None

            res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))

            assert res["valid"] is True
            assert res["question"] is None
            assert res["started_at"] is None


# 3. Hidden test cases and internal evaluations are never exposed
def test_03_hidden_test_cases_and_internal_evaluations_never_exposed():
    """Verify that TechnicalQuestionService.sanitize_question_for_candidate purges secret test cases."""
    mock_q = MagicMock()
    mock_q.id = uuid.uuid4()
    mock_q.question_number = 2
    mock_q.title = "Reverse Linked List"
    mock_q.description = "Reverse a singly linked list."
    mock_q.difficulty = "medium"
    mock_q.topic = "Linked Lists"
    mock_q.published_at = datetime.now(timezone.utc)
    mock_q.question_data = {
        "examples": [{"input": "1->2->3", "output": "3->2->1"}],
        "constraints": ["0 <= nodes <= 5000"],
        "hidden_test_cases": [{"input": "edge-case-cycle", "output": "error"}],
        "ai_grading_rubric": {"rubric": "strict"},
        "canonical_solution": "def reverse(head): ...",
    }

    sanitized = TechnicalQuestionService.sanitize_question_for_candidate(mock_q)

    assert sanitized is not None
    assert sanitized["title"] == "Reverse Linked List"
    assert "hidden_test_cases" not in sanitized
    assert "ai_grading_rubric" not in sanitized
    assert "canonical_solution" not in sanitized
    assert len(sanitized["examples"]) == 1
    assert len(sanitized["constraints"]) == 1


# 4. Bootstrap endpoint retrieves workspace data
def test_04_bootstrap_endpoint_valid_token():
    """Verify that /technical-coding/candidate/bootstrap correctly bootstraps the candidate workspace."""
    raw_token = secrets.token_urlsafe(32)
    req = CandidateTokenValidationRequest(token=raw_token)

    mock_response = MagicMock()
    mock_response.headers = {}

    expected_payload = {
        "valid": True,
        "status": TechnicalSessionStatus.IN_PROGRESS.value,
        "session_id": str(uuid.uuid4()),
        "candidate_name": "Katherine Johnson",
        "languages": ["python", "javascript"],
        "duration_minutes": 45,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "question": {
            "id": str(uuid.uuid4()),
            "question_number": 1,
            "title": "Fibonacci Number",
            "description": "Calculate F(n)",
            "difficulty": "easy",
            "topic": "Dynamic Programming",
            "examples": [{"input": "n = 2", "output": "1"}],
            "constraints": ["0 <= n <= 30"],
            "starter_code": {"python": "def fib(n):\n    pass"},
            "published_at": datetime.now(timezone.utc).isoformat(),
        },
    }

    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_val:
        mock_val.return_value = expected_payload

        res = run_async(bootstrap_candidate_workspace(req, request=None, response=mock_response))

        assert res["valid"] is True
        assert res["candidate_name"] == "Katherine Johnson"
        assert res["question"]["title"] == "Fibonacci Number"
        assert mock_response.headers.get("Cache-Control") == "no-store, no-cache, must-revalidate"


# 5. Bootstrap endpoint rejects invalid token
def test_05_bootstrap_endpoint_rejects_invalid_token():
    """Verify that bootstrap endpoint rejects invalid tokens with HTTP 400."""
    req = CandidateTokenValidationRequest(token="invalid-token-candidate-xyz123")

    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_val:
        mock_val.return_value = {"valid": False, "status": "INVALID", "detail": "Invalid candidate access token"}

        with pytest.raises(HTTPException) as exc_info:
            run_async(bootstrap_candidate_workspace(req, request=None, response=None))

        assert exc_info.value.status_code == 400
        assert "Invalid candidate access token" in exc_info.value.detail


# 6. Bootstrap endpoint rejects expired and revoked tokens
def test_06_bootstrap_endpoint_rejects_expired_and_revoked_tokens():
    """Verify that bootstrap endpoint rejects expired and revoked tokens with HTTP 400."""
    req = CandidateTokenValidationRequest(token="some-expired-or-revoked-token-12345")

    # Expired
    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_val:
        mock_val.return_value = {"valid": False, "status": "EXPIRED", "detail": "This candidate access link has expired"}

        with pytest.raises(HTTPException) as exc_info:
            run_async(bootstrap_candidate_workspace(req, request=None, response=None))
        assert exc_info.value.status_code == 400
        assert "expired" in exc_info.value.detail.lower()

    # Revoked
    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_val:
        mock_val.return_value = {"valid": False, "status": "REVOKED", "detail": "This candidate access link has been revoked"}

        with pytest.raises(HTTPException) as exc_info:
            run_async(bootstrap_candidate_workspace(req, request=None, response=None))
        assert exc_info.value.status_code == 400
        assert "revoked" in exc_info.value.detail.lower()


# 7. Ineligible session states rejected on bootstrap
def test_07_bootstrap_endpoint_rejects_ineligible_session_states():
    """Verify that completed or failed sessions cannot bootstrap the candidate workspace."""
    req = CandidateTokenValidationRequest(token="concluded-session-token-12345")

    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_val:
        mock_val.return_value = {
            "valid": False,
            "status": "INELIGIBLE",
            "detail": "This technical coding session is no longer active",
        }

        with pytest.raises(HTTPException) as exc_info:
            run_async(bootstrap_candidate_workspace(req, request=None, response=None))
        assert exc_info.value.status_code == 400
        assert "no longer active" in exc_info.value.detail.lower()


# 8. No secrets or hashes exposed in candidate validation / bootstrap responses
def test_08_no_secrets_or_hashes_exposed_in_candidate_responses():
    """Verify that Pydantic models for candidate responses do not define or expose token hash fields."""
    response_fields = getattr(CandidateTokenValidationResponse, "model_fields", CandidateTokenValidationResponse.__fields__)
    assert "candidate_token_hash" not in response_fields
    assert "raw_token" not in response_fields
    assert "token_hash" not in response_fields
    assert "secret" not in response_fields
    assert "interviewer_jwt" not in response_fields

    q_fields = getattr(CandidateQuestionResponse, "model_fields", CandidateQuestionResponse.__fields__)
    assert "hidden_test_cases" not in q_fields
    assert "rubric" not in q_fields
    assert "solution" not in q_fields
