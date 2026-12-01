"""
Phase 1 Unit & Integration Tests:
- InterviewParticipantModel persistence, uniqueness, revocation, invalid role, cascade
- Centralized authorize_session_access() RBAC & legacy ownership compatibility
- WebSocketTicketManager & /ws-ticket endpoint & /api/ws/copilot/{session_id} ticket enforcement
- Session-specific endpoint authorization (prompt editing, stop, service-off, PDF report)
"""

import datetime
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from tortoise import Tortoise
from tortoise.exceptions import IntegrityError

from services.auth.src.deps import get_current_user
from services.auth.src.models.user import UserModel
from services.copilot.src.api.deps import (
    get_copilot_repo,
    get_copilot_repo_ws,
    get_copilot_sessions,
    get_copilot_sessions_ws,
)
from services.copilot.src.api.reports import router as reports_router
from services.copilot.src.auth import (
    SessionPermission,
    WebSocketTicketError,
    WebSocketTicketManager,
    authorize_session_access,
    ws_ticket_manager,
)
from services.copilot.src.models.copilot import (
    CopilotSessionModel,
    InterviewParticipantModel,
)
from services.copilot.src.router import router as copilot_router
from services.copilot.src.websocket.handler import router as copilot_ws_router


@pytest_asyncio.fixture
async def db_setup():
    await Tortoise.init(
        db_url="sqlite://:memory:",
        modules={
            "models": [
                "services.auth.src.models.user",
                "services.copilot.src.models.copilot",
                "services.interview.src.models.interview",
            ]
        },
    )
    await Tortoise.generate_schemas()
    yield
    await Tortoise.close_connections()


def _make_mock_user(user_id=None, email="user@test.com", role="USER", is_active=True):
    u = MagicMock()
    u.id = user_id or uuid.uuid4()
    u.email = email
    u.role = role
    u.is_active = is_active
    return u


# ==============================================================================
# 1. Participant Model Tests
# ==============================================================================
@pytest.mark.asyncio
async def test_participant_model_crud_uniqueness_and_cascade(db_setup):
    owner = await UserModel.create(email="owner@test.com", role="USER")
    co_user = await UserModel.create(email="co@test.com", role="USER")
    session = await CopilotSessionModel.create(
        session_id=uuid.uuid4(),
        user_id=owner.id,
        organizer_email=owner.email,
        jd="Python JD",
        resume="Python Resume",
    )

    # Create active participant
    p = await InterviewParticipantModel.create(
        session=session,
        user=co_user,
        role=InterviewParticipantModel.validate_role("CO_INTERVIEWER"),
        status=InterviewParticipantModel.validate_status("ACTIVE"),
        invited_by=owner.id,
    )
    assert p.role == "CO_INTERVIEWER"
    assert p.status == "ACTIVE"
    assert p.revoked_at is None

    # Duplicate (session, user) rejected by unique constraint
    with pytest.raises(IntegrityError):
        await InterviewParticipantModel.create(
            session=session,
            user=co_user,
            role="CO_INTERVIEWER",
            status="ACTIVE",
        )

    # Invalid role rejected
    with pytest.raises(ValueError):
        InterviewParticipantModel.validate_role("SUPERADMIN")

    # Revoke membership
    p.status = "REVOKED"
    p.revoked_at = datetime.datetime.now(datetime.timezone.utc)
    await p.save()
    reloaded = await InterviewParticipantModel.get(id=p.id)
    assert reloaded.status == "REVOKED"
    assert reloaded.revoked_at is not None

    # Cascade delete when session deleted
    await session.delete()
    assert await InterviewParticipantModel.filter(id=p.id).count() == 0


# ==============================================================================
# 2. Centralized Authorization Tests
# ==============================================================================
@pytest.mark.asyncio
async def test_authorize_session_access_matrix(db_setup):
    owner = await UserModel.create(email="owner2@test.com", role="USER")
    co_user = await UserModel.create(email="co2@test.com", role="USER")
    revoked_user = await UserModel.create(email="revoked@test.com", role="USER")
    unrelated = await UserModel.create(email="stranger@test.com", role="USER")
    admin = await UserModel.create(email="admin@test.com", role="ADMIN")

    sid = uuid.uuid4()
    session = await CopilotSessionModel.create(
        session_id=sid,
        user_id=owner.id,
        organizer_email=owner.email,
        jd="JD",
        resume="Resume",
    )

    await InterviewParticipantModel.create(
        session=session, user=co_user, role="CO_INTERVIEWER", status="ACTIVE", invited_by=owner.id
    )
    await InterviewParticipantModel.create(
        session=session,
        user=revoked_user,
        role="CO_INTERVIEWER",
        status="REVOKED",
        revoked_at=datetime.datetime.now(datetime.timezone.utc),
    )

    # Legacy owner without participant record -> all permissions
    for perm in SessionPermission:
        res = await authorize_session_access(owner, session, perm)
        assert res.effective_role == "OWNER"
        assert res.is_legacy_owner is True

    # Legacy owner via organizer_email match even if user_id differs/missing
    email_owner = _make_mock_user(user_id=uuid.uuid4(), email="OWNER2@test.com", role="USER")
    res_email = await authorize_session_access(email_owner, session, SessionPermission.EDIT_PROMPT)
    assert res_email.effective_role == "OWNER"

    # ADMIN global access on another user's session -> read/pin allowed, lifecycle/prompt/participants denied
    for perm in (
        SessionPermission.VIEW_INTERVIEW,
        SessionPermission.VIEW_TRANSCRIPT,
        SessionPermission.VIEW_SUGGESTIONS,
        SessionPermission.PIN_PERSONAL_QUESTIONS,
    ):
        res_adm = await authorize_session_access(admin, session, perm)
        assert res_adm.effective_role == "ADMIN"
        assert res_adm.is_admin is True

    for denied_perm in (
        SessionPermission.EDIT_PROMPT,
        SessionPermission.STOP_INTERVIEW,
        SessionPermission.LIFECYCLE_CONTROLS,
        SessionPermission.MANAGE_PARTICIPANTS,
    ):
        with pytest.raises(HTTPException) as exc_adm:
            await authorize_session_access(admin, session, denied_perm)
        assert exc_adm.value.status_code == 403

    # CO_INTERVIEWER -> read/pin allowed, prompt edit & lifecycle denied
    for perm in (
        SessionPermission.VIEW_INTERVIEW,
        SessionPermission.VIEW_TRANSCRIPT,
        SessionPermission.VIEW_SUGGESTIONS,
        SessionPermission.PIN_PERSONAL_QUESTIONS,
    ):
        res_co = await authorize_session_access(co_user, session, perm)
        assert res_co.effective_role == "CO_INTERVIEWER"

    for denied_perm in (
        SessionPermission.EDIT_PROMPT,
        SessionPermission.STOP_INTERVIEW,
        SessionPermission.LIFECYCLE_CONTROLS,
        SessionPermission.MANAGE_PARTICIPANTS,
    ):
        with pytest.raises(HTTPException) as exc:
            await authorize_session_access(co_user, session, denied_perm)
        assert exc.value.status_code == 403

    # Revoked participant -> 403
    with pytest.raises(HTTPException) as exc_rev:
        await authorize_session_access(revoked_user, session, SessionPermission.VIEW_INTERVIEW)
    assert exc_rev.value.status_code == 403

    # Unrelated user -> 403
    with pytest.raises(HTTPException) as exc_str:
        await authorize_session_access(unrelated, session, SessionPermission.VIEW_INTERVIEW)
    assert exc_str.value.status_code == 403


# ==============================================================================
# 3. WebSocket Ticket Manager Unit Tests
# ==============================================================================
def test_ws_ticket_lifecycle_security():
    mgr = WebSocketTicketManager(default_ttl_seconds=30)
    uid = str(uuid.uuid4())
    sid = str(uuid.uuid4())

    # Valid issuance and single-use consumption
    ticket, ttl = mgr.issue_ticket(uid, sid, "CO_INTERVIEWER")
    assert ttl == 30
    claims = mgr.consume_ticket(ticket, sid, expected_user_id=uid)
    assert claims["user_id"] == uid
    assert claims["session_id"] == sid
    assert claims["effective_role"] == "CO_INTERVIEWER"

    # Replay rejected
    with pytest.raises(WebSocketTicketError):
        mgr.consume_ticket(ticket, sid)

    # Expired ticket rejected
    exp_ticket, _ = mgr.issue_ticket(uid, sid, "OWNER", ttl_seconds=-1)
    with pytest.raises(WebSocketTicketError):
        mgr.consume_ticket(exp_ticket, sid)

    # Session mismatch rejected
    t_sess, _ = mgr.issue_ticket(uid, sid, "OWNER")
    with pytest.raises(WebSocketTicketError):
        mgr.consume_ticket(t_sess, str(uuid.uuid4()))

    # User mismatch rejected
    t_usr, _ = mgr.issue_ticket(uid, sid, "OWNER")
    with pytest.raises(WebSocketTicketError):
        mgr.consume_ticket(t_usr, sid, expected_user_id=str(uuid.uuid4()))


# ==============================================================================
# 4. Endpoint & WebSocket Integration Tests
# ==============================================================================
def _build_api_test_app(session_dict: dict, current_user_holder: dict):
    app = FastAPI()
    app.include_router(copilot_router, prefix="/api/copilot")
    app.include_router(copilot_ws_router)
    app.include_router(reports_router, prefix="/api")

    sid = session_dict["session_id"]
    active_sessions = {sid: session_dict}
    mock_repo = MagicMock()
    mock_repo.load_session = AsyncMock(return_value=dict(session_dict))
    mock_repo.save_session = AsyncMock()
    mock_repo.finalize_meeting_duration = AsyncMock()

    app.dependency_overrides[get_copilot_sessions] = lambda: active_sessions
    app.dependency_overrides[get_copilot_repo] = lambda: mock_repo
    app.dependency_overrides[get_copilot_sessions_ws] = lambda: active_sessions
    app.dependency_overrides[get_copilot_repo_ws] = lambda: mock_repo
    app.dependency_overrides[get_current_user] = lambda: current_user_holder["user"]
    return app


def test_endpoint_rbac_and_ws_ticket_enforcement():
    ws_ticket_manager.clear()
    owner = _make_mock_user(email="owner@voicebot.com", role="USER")
    co_user = _make_mock_user(email="co@voicebot.com", role="USER")
    stranger = _make_mock_user(email="stranger@voicebot.com", role="USER")
    admin = _make_mock_user(email="admin@voicebot.com", role="ADMIN")

    sid = str(uuid.uuid4())
    sess_dict = {
        "session_id": sid,
        "user_id": str(owner.id),
        "organizer_email": owner.email,
        "is_active": True,
        "service_off": False,
        "status": "Ready",
        "transcript": [],
        "custom_prompt": "",
        "final_report": {"is_finalized": False, "summary": "Draft"},
        "dashboard_websockets": set(),
    }
    holder = {"user": owner}
    app = _build_api_test_app(sess_dict, holder)
    client = TestClient(app)

    # 1. Stranger denied /ws-ticket, /status, /prompt, /pdf
    holder["user"] = stranger
    with patch("services.copilot.src.auth.session_auth._find_active_participant", new=AsyncMock(return_value=None)):
        assert client.post(f"/api/copilot/{sid}/ws-ticket").status_code == 403
        assert client.get(f"/api/copilot/{sid}/status").status_code == 403
        assert client.patch(f"/api/copilot/{sid}/prompt", json={"custom_prompt": "x"}).status_code == 403
        assert client.get(f"/api/reports/{sid}/pdf").status_code == 403

    # 2. CO_INTERVIEWER can get /ws-ticket, /status, /pdf, but CANNOT edit prompt or stop/service-off
    co_participant = MagicMock(role="CO_INTERVIEWER", status="ACTIVE", revoked_at=None)
    holder["user"] = co_user
    with patch("services.copilot.src.auth.session_auth._find_active_participant", new=AsyncMock(return_value=co_participant)):
        t_resp = client.post(f"/api/copilot/{sid}/ws-ticket")
        assert t_resp.status_code == 200
        ticket = t_resp.json()["ticket"]
        assert t_resp.json()["role"] == "CO_INTERVIEWER"

        assert client.get(f"/api/copilot/{sid}/status").status_code == 200
        assert client.patch(f"/api/copilot/{sid}/prompt", json={"custom_prompt": "hack"}).status_code == 403
        assert client.post(f"/api/copilot/{sid}/stop").status_code == 403
        assert client.post(f"/api/copilot/{sid}/service-off").status_code == 403

        # PDF report allowed for active CO_INTERVIEWER
        with patch("services.copilot.src.api.reports.generate_report_pdf", return_value=b"%PDF-1.4"):
            pdf_resp = client.get(f"/api/reports/{sid}/pdf")
            assert pdf_resp.status_code == 200

    # 3. Dashboard WS rejects missing ticket and accepts valid single-use ticket, then rejects replay
    with pytest.raises(WebSocketDisconnect) as ws_err:
        with client.websocket_connect(f"/api/ws/copilot/{sid}"):
            pass
    assert ws_err.value.code == 1008

    with client.websocket_connect(f"/api/ws/copilot/{sid}?ticket={ticket}") as ws:
        frame = ws.receive_json()
        assert frame["type"] == "copilot_update"
        assert frame["session_id"] == sid

    # Replay of same ticket rejected
    with pytest.raises(WebSocketDisconnect) as ws_replay:
        with client.websocket_connect(f"/api/ws/copilot/{sid}?ticket={ticket}"):
            pass
    assert ws_replay.value.code == 1008

    # 4. OWNER can edit prompt; observing ADMIN gets 403 on prompt edit (retains /ws-ticket)
    holder["user"] = owner
    assert client.patch(f"/api/copilot/{sid}/prompt", json={"custom_prompt": "owner prompt"}).status_code == 200

    holder["user"] = admin
    assert client.patch(f"/api/copilot/{sid}/prompt", json={"custom_prompt": "admin prompt"}).status_code == 403
    assert client.post(f"/api/copilot/{sid}/ws-ticket").status_code == 200
