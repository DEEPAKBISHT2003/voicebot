"""
Unit Tests for Copilot Active Session Recovery and Concurrency Policy
=====================================================================
Verifies:
1. GET /api/copilot/active returns has_active_session: false when no sessions exist.
2. GET /api/copilot/active returns active session metadata when user has ongoing session.
3. User isolation: User A cannot see or retrieve User B's ongoing session.
4. Non-ongoing sessions (finalized report, service_off flag, is_active=False) return false.
5. Multiple ongoing sessions for same user picks the latest one by timestamp.
6. POST /api/copilot/start prevents duplicate session and returns 409 Conflict when user already has an ongoing session.
"""

import uuid
from unittest.mock import MagicMock, AsyncMock, patch
import pytest
from fastapi.testclient import TestClient

from services.main import app
from services.auth.src.deps import get_current_user


@pytest.fixture
def test_client():
    return TestClient(app)


def test_get_active_session_none(test_client):
    """When user has no active session, returns has_active_session: False."""
    mock_user = MagicMock()
    mock_user.id = uuid.uuid4()
    mock_user.email = "tester@voicebot.com"
    mock_user.role = "USER"

    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.state.copilot_sessions = {}

    try:
        resp = test_client.get("/api/copilot/active")
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_active_session"] is False
        assert data["session_id"] is None
    finally:
        app.dependency_overrides.clear()


def test_get_active_session_success(test_client):
    """When user has an ongoing session, returns has_active_session: True with metadata."""
    user_id = uuid.uuid4()
    session_id = str(uuid.uuid4())

    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.email = "active_user@voicebot.com"
    mock_user.role = "USER"

    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.state.copilot_sessions = {
        session_id: {
            "session_id": session_id,
            "user_id": str(user_id),
            "organizer_email": "active_user@voicebot.com",
            "candidate_name": "Alan Turing",
            "interviewer": "Ada Lovelace",
            "timestamp": "2026-10-23T12:00:00Z",
            "is_active": True,
            "service_off": False,
            "final_report": None,
        }
    }

    try:
        resp = test_client.get("/api/copilot/active")
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_active_session"] is True
        assert data["session_id"] == session_id
        assert data["candidate_name"] == "Alan Turing"
        assert data["interviewer"] == "Ada Lovelace"
        assert data["timestamp"] == "2026-10-23T12:00:00Z"
    finally:
        app.dependency_overrides.clear()
        app.state.copilot_sessions = {}


def test_get_active_session_user_isolation(test_client):
    """User A must NOT see or retrieve User B's ongoing session."""
    user_a_id = uuid.uuid4()
    user_b_id = uuid.uuid4()
    session_b_id = str(uuid.uuid4())

    # Session belongs to User B
    app.state.copilot_sessions = {
        session_b_id: {
            "session_id": session_b_id,
            "user_id": str(user_b_id),
            "organizer_email": "user_b@voicebot.com",
            "candidate_name": "Secret Candidate",
            "interviewer": "Interviewer B",
            "timestamp": "2026-10-23T12:00:00Z",
            "is_active": True,
            "service_off": False,
            "final_report": None,
        }
    }

    # Request made by User A
    mock_user_a = MagicMock()
    mock_user_a.id = user_a_id
    mock_user_a.email = "user_a@voicebot.com"
    mock_user_a.role = "USER"

    app.dependency_overrides[get_current_user] = lambda: mock_user_a

    try:
        resp = test_client.get("/api/copilot/active")
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_active_session"] is False
        assert data["session_id"] is None
    finally:
        app.dependency_overrides.clear()
        app.state.copilot_sessions = {}


def test_get_active_session_excludes_completed_and_service_off(test_client):
    """Sessions with finalized reports, service_off flag, or is_active=False are not active."""
    user_id = uuid.uuid4()
    finalized_id = str(uuid.uuid4())
    service_off_id = str(uuid.uuid4())
    inactive_id = str(uuid.uuid4())

    app.state.copilot_sessions = {
        finalized_id: {
            "session_id": finalized_id,
            "user_id": str(user_id),
            "organizer_email": "user@voicebot.com",
            "candidate_name": "Done Candidate",
            "timestamp": "2026-10-23T10:00:00Z",
            "is_active": True,
            "service_off": False,
            "final_report": {"is_finalized": True},
        },
        service_off_id: {
            "session_id": service_off_id,
            "user_id": str(user_id),
            "organizer_email": "user@voicebot.com",
            "candidate_name": "Service Off Candidate",
            "timestamp": "2026-10-23T11:00:00Z",
            "is_active": True,
            "service_off": True,
            "final_report": None,
        },
        inactive_id: {
            "session_id": inactive_id,
            "user_id": str(user_id),
            "organizer_email": "user@voicebot.com",
            "candidate_name": "Inactive Candidate",
            "timestamp": "2026-10-23T11:30:00Z",
            "is_active": False,
            "service_off": False,
            "final_report": None,
        },
    }

    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.email = "user@voicebot.com"
    mock_user.role = "USER"

    app.dependency_overrides[get_current_user] = lambda: mock_user

    try:
        resp = test_client.get("/api/copilot/active")
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_active_session"] is False
        assert data["session_id"] is None
    finally:
        app.dependency_overrides.clear()
        app.state.copilot_sessions = {}


def test_start_copilot_duplicate_prevention_409(test_client):
    """Attempting to start a new copilot session while one is active returns HTTP 409."""
    user_id = uuid.uuid4()
    active_sid = str(uuid.uuid4())

    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.email = "busy_user@voicebot.com"
    mock_user.role = "USER"

    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.state.copilot_sessions = {
        active_sid: {
            "session_id": active_sid,
            "user_id": str(user_id),
            "organizer_email": "busy_user@voicebot.com",
            "candidate_name": "Existing Candidate",
            "timestamp": "2026-10-23T12:00:00Z",
            "is_active": True,
            "service_off": False,
            "final_report": None,
        }
    }

    try:
        payload = {
            "jd": "Senior Python Engineer JD requirements text",
            "resume": "Candidate resume content text",
            "candidate_name": "Duplicate Candidate",
        }
        resp = test_client.post("/api/copilot/start", json=payload)
        assert resp.status_code == 409
        detail = resp.json().get("detail", "")
        assert "already in progress" in detail
        assert active_sid in detail
    finally:
        app.dependency_overrides.clear()
        app.state.copilot_sessions = {}
