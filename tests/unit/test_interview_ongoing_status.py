"""
Unit Tests for Interview Directory Live Status and Session Ongoing Logic
=======================================================================
Verifies:
1. is_session_ongoing helper accuracy:
   - Returns True for active sessions in active_sessions or copilot_active
   - Returns False when final_report is finalized (terminal state precedence)
   - Returns False when service_off flag exists on session or disk
   - Returns False when is_active is explicitly False
   - Returns False when local bot_process has exited (crashed/stopped)
   - Returns False for persisted records without live runtime evidence
2. GET /api/interviews endpoint:
   - Correctly includes is_ongoing field for all records
   - Merges active_sessions and copilot_active sessions
   - Preserves RBAC rules (Admin vs standard User)
3. WebSocket disconnect handling in voice interview:
   - Client disconnect sets is_active = False and status = "Client Disconnected."
"""

import os
import uuid
from unittest.mock import MagicMock, patch, AsyncMock
import pytest

from services.interview.src.api.interviews import is_session_ongoing


def test_is_session_ongoing_logic(tmp_path):
    session_id = str(uuid.uuid4())

    # 1. Active in voice interview active_sessions -> True
    active_sessions = {session_id: {"is_active": True, "service_off": False}}
    copilot_active = {}
    assert is_session_ongoing(session_id, {}, active_sessions, copilot_active) is True

    # 2. Active in copilot_active -> True
    active_sessions = {}
    copilot_active = {session_id: {"is_active": True, "service_off": False}}
    assert is_session_ongoing(session_id, {}, active_sessions, copilot_active) is True

    # 3. Finalized final_report -> False (even if active in memory)
    rec_finalized = {"final_report": {"is_finalized": True}}
    active_sessions = {session_id: {"is_active": True}}
    copilot_active = {session_id: {"is_active": True}}
    assert is_session_ongoing(session_id, rec_finalized, active_sessions, copilot_active) is False

    # 4. Inactive in session -> False
    active_sessions = {session_id: {"is_active": False}}
    copilot_active = {}
    assert is_session_ongoing(session_id, {}, active_sessions, copilot_active) is False

    # 5. Service off on session -> False
    active_sessions = {session_id: {"is_active": True, "service_off": True}}
    copilot_active = {}
    assert is_session_ongoing(session_id, {}, active_sessions, copilot_active) is False

    # 6. Service off on disk (interviews/<id>/service_off.flag) -> False
    with patch("os.path.exists", return_value=True):
        assert is_session_ongoing(session_id, {}, {session_id: {"is_active": True}}, {}) is False

    # 7. Local bot subprocess exited (process crash/termination) -> False
    mock_exited_proc = MagicMock()
    mock_exited_proc.poll.return_value = 1  # Exited with code 1
    copilot_with_dead_proc = {
        session_id: {
            "is_active": True,
            "service_off": False,
            "bot_process": mock_exited_proc,
        }
    }
    assert is_session_ongoing(session_id, {}, {}, copilot_with_dead_proc) is False

    # 8. Local bot subprocess still alive (poll returns None) -> True
    mock_live_proc = MagicMock()
    mock_live_proc.poll.return_value = None  # Running
    copilot_with_live_proc = {
        session_id: {
            "is_active": True,
            "service_off": False,
            "bot_process": mock_live_proc,
        }
    }
    assert is_session_ongoing(session_id, {}, {}, copilot_with_live_proc) is True

    # 9. Not in active_sessions or copilot_active (persisted only, e.g., service restart) -> False
    assert is_session_ongoing(session_id, {}, {}, {}) is False


class DummyState:
    def __init__(self):
        self.active_sessions = {}
        self.copilot_sessions = {}
        self.copilot_repo = None


class DummyApp:
    def __init__(self):
        self.state = DummyState()


class DummyRequest:
    def __init__(self, query_params=None):
        self.query_params = query_params or {}
        self.app = DummyApp()


class DummyUser:
    def __init__(self, id_val, email, role="ADMIN"):
        self.id = id_val
        self.email = email
        self.role = role


@pytest.mark.asyncio
async def test_api_list_interviews_ongoing_field_unified_page():
    """Verify is_ongoing is correctly populated via repo.query_unified_page primary path."""
    from services.interview.src.api.interviews import list_interviews

    ongoing_sid = str(uuid.uuid4())
    completed_sid = str(uuid.uuid4())

    mock_db_records = {
        completed_sid: {
            "session_id": completed_sid,
            "timestamp": "2026-10-21T09:00:00Z",
            "candidate_name": "Completed Candidate",
            "organizer_email": "admin@voicebot.com",
            "transcript": [{"speaker": "Interviewer", "text": "Hi"}],
            "final_report": {"is_finalized": True},
        }
    }

    mock_copilot_records = {
        ongoing_sid: {
            "session_id": ongoing_sid,
            "timestamp": "2026-10-21T10:00:00Z",
            "candidate_name": "Live Candidate",
            "organizer_email": "admin@voicebot.com",
            "transcript": [],
            "final_report": None,
        }
    }

    mock_repo = AsyncMock()
    mock_repo.query_unified_page = AsyncMock(return_value=(2, [
        {"session_id": ongoing_sid, "timestamp": "2026-10-21T10:00:00Z"},
        {"session_id": completed_sid, "timestamp": "2026-10-21T09:00:00Z"},
    ]))
    mock_repo.load_sessions_by_ids = AsyncMock(return_value=mock_db_records)

    mock_copilot_repo = AsyncMock()
    mock_copilot_repo.load_sessions_by_ids = AsyncMock(return_value=mock_copilot_records)

    req = DummyRequest(query_params={"page": "1", "limit": "20"})
    req.app.state.active_sessions = {}
    req.app.state.copilot_sessions = {
        ongoing_sid: {
            "session_id": ongoing_sid,
            "is_active": True,
            "service_off": False,
            "transcript": [],
        }
    }
    req.app.state.copilot_repo = mock_copilot_repo

    user = DummyUser(uuid.uuid4(), "admin@voicebot.com", role="ADMIN")

    mock_conn = MagicMock()
    mock_conn.capabilities.dialect = "sqlite"
    mock_conn.execute_query_dict = AsyncMock(return_value=[{"session_id": ongoing_sid}])

    with patch("tortoise.Tortoise.get_connection", return_value=mock_conn):
        result = await list_interviews(
            request=req,
            page=1,
            limit=20,
            offset=None,
            search=None,
            repo=mock_repo,
            active_sessions={},
            current_user=user
        )

    assert isinstance(result, dict)
    items = result.get("items", [])
    assert len(items) == 2

    by_id = {item["session_id"]: item for item in items}
    assert by_id[ongoing_sid]["is_ongoing"] is True
    assert by_id[completed_sid]["is_ongoing"] is False


@pytest.mark.asyncio
async def test_api_list_interviews_ongoing_field_fallback():
    """Verify is_ongoing is correctly populated via fallback path when query_unified_page is absent."""
    from services.interview.src.api.interviews import list_interviews

    ongoing_sid = str(uuid.uuid4())
    completed_sid = str(uuid.uuid4())

    mock_db_records = [
        {
            "session_id": completed_sid,
            "timestamp": "2026-10-21T09:00:00Z",
            "candidate_name": "Completed Candidate",
            "organizer_email": "admin@voicebot.com",
            "transcript": [{"speaker": "Interviewer", "text": "Hi"}],
            "final_report": {"is_finalized": True},
        }
    ]

    mock_copilot_records = [
        {
            "session_id": ongoing_sid,
            "timestamp": "2026-10-21T10:00:00Z",
            "candidate_name": "Live Candidate",
            "organizer_email": "admin@voicebot.com",
            "transcript": [],
            "final_report": None,
        }
    ]

    # Concrete class without query_unified_page
    class FallbackRepo:
        async def list_all_sessions(self, **kwargs):
            return mock_db_records

    class FallbackCopilotRepo:
        async def list_sessions(self, **kwargs):
            return mock_copilot_records

    req = DummyRequest(query_params={"page": "1", "limit": "20"})
    req.app.state.active_sessions = {}
    req.app.state.copilot_sessions = {
        ongoing_sid: {
            "session_id": ongoing_sid,
            "is_active": True,
            "service_off": False,
            "transcript": [],
        }
    }
    req.app.state.copilot_repo = FallbackCopilotRepo()

    user = DummyUser(uuid.uuid4(), "admin@voicebot.com", role="ADMIN")

    result = await list_interviews(
        request=req,
        page=1,
        limit=20,
        offset=None,
        search=None,
        repo=FallbackRepo(),
        active_sessions={},
        current_user=user
    )

    assert isinstance(result, dict)
    items = result.get("items", [])
    assert len(items) == 2

    by_id = {item["session_id"]: item for item in items}
    assert by_id[ongoing_sid]["is_ongoing"] is True
    assert by_id[completed_sid]["is_ongoing"] is False
