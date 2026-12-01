"""
Phase 7 Security & Authorization Tests: Allowing OWNER to Invite ADMIN as CO_INTERVIEWER
Covers Tests 1–12 plus WebSocket ticket & multi-viewer broadcast verification:
- Test 1: OWNER sees active USER & ADMIN accounts in directory (inactive & self excluded)
- Test 2: OWNER invites ADMIN -> role=CO_INTERVIEWER, status=ACTIVE
- Test 3: Invited ADMIN receives effective_role=CO_INTERVIEWER & CO_INTERVIEWER_PERMISSIONS
- Test 4: Invited ADMIN cannot terminate interview (/service-off, /stop -> 403, resources intact)
- Test 5: Invited ADMIN cannot manage participants (invite/revoke -> 403)
- Test 6: Invited ADMIN cannot edit prompts (PATCH /prompt -> 403)
- Test 7: Non-invited ADMIN retains global ADMIN observer access (403 on lifecycle/prompt/participants)
- Test 8: ADMIN who owns an interview retains OWNER permissions
- Test 9: Revoked ADMIN participant -> REVOKED, WS closed (1008), falls back to ADMIN observer
- Test 10: Re-invite revoked ADMIN -> existing row restored, effective_role=CO_INTERVIEWER again
- Test 11: Invalid invitation targets (nonexistent, inactive, session OWNER, duplicate active)
- Test 12: Non-owner (CO_INTERVIEWER, unrelated USER) cannot invite ADMIN (403)
- WS E2E: Invited ADMIN obtains CO_INTERVIEWER WS ticket, connects to shared engine, receives broadcasts
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from tortoise import Tortoise

from services.auth.src.api.users import router as users_router
from services.auth.src.deps import get_current_user
from services.auth.src.models.user import UserModel
from services.copilot.src.api.deps import (
    get_copilot_repo,
    get_copilot_repo_ws,
    get_copilot_sessions,
    get_copilot_sessions_ws,
)
from services.copilot.src.auth import (
    SessionPermission,
    authorize_session_access,
    ws_ticket_manager,
)
from services.copilot.src.engine.session import CopilotSessionEngine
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


def _make_runtime_session(sid: str, owner: UserModel, repo: MagicMock):
    engine = CopilotSessionEngine(sid, repo, [], jd="JD", resume="Resume")
    engine.static_questions_generated = True
    audio_ws = MagicMock()
    audio_ws.close = AsyncMock()
    worker = MagicMock()
    worker.cancel = AsyncMock()
    owner_ws = MagicMock()
    owner_ws.send_json = AsyncMock()
    owner_ws.send_text = AsyncMock()

    sess = {
        "session_id": sid,
        "user_id": str(owner.id),
        "organizer_email": owner.email,
        "engine": engine,
        "repo": repo,
        "is_active": True,
        "service_off": False,
        "status": "Connected",
        "session_state": "CONNECTED",
        "transcript": [],
        "custom_prompt": "",
        "dashboard_websockets": {owner_ws},
        "dashboard_principals": {owner_ws: {"user_id": str(owner.id), "role": "OWNER"}},
        "audio_websocket": audio_ws,
        "worker": worker,
    }
    return sess, engine, audio_ws, worker, owner_ws


def _make_app(active_sessions: dict, repo: MagicMock, user_holder: dict) -> FastAPI:
    app = FastAPI()
    app.include_router(users_router)
    app.include_router(copilot_router, prefix="/api/copilot")
    app.include_router(copilot_ws_router)
    app.dependency_overrides[get_current_user] = lambda: user_holder["user"]
    app.dependency_overrides[get_copilot_sessions] = lambda: active_sessions
    app.dependency_overrides[get_copilot_repo] = lambda: repo
    app.dependency_overrides[get_copilot_sessions_ws] = lambda: active_sessions
    app.dependency_overrides[get_copilot_repo_ws] = lambda: repo
    app.state.copilot_sessions = active_sessions
    app.state.copilot_repo = repo
    return app


def _mock_browser_http_tracker(calls: list):
    class _TrackerClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, json=None):
            calls.append((url, json))
            r = MagicMock()
            r.status_code = 200
            return r

    return _TrackerClient


@pytest.mark.asyncio
async def test_1_owner_directory_includes_active_admin_excludes_inactive_and_self(db_setup):
    owner = await UserModel.create(email="own_dir@acp.com", name="Owner", role="USER", is_active=True)
    active_user = await UserModel.create(email="usr_dir@acp.com", name="User One", role="USER", is_active=True)
    active_admin = await UserModel.create(email="adm_dir@acp.com", name="Admin One", role="ADMIN", is_active=True)
    inactive_admin = await UserModel.create(email="off_adm@acp.com", name="Off Admin", role="ADMIN", is_active=False)

    sid = str(uuid.uuid4())
    await CopilotSessionModel.create(
        session_id=uuid.UUID(sid), user_id=owner.id, organizer_email=owner.email, jd="JD", resume="R"
    )
    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "organizer_email": owner.email})
    app = _make_app({}, repo, {"user": owner})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/users/directory?session_id={sid}")
        assert resp.status_code == 200
        by_id = {u["id"]: u for u in resp.json()}
        assert str(active_user.id) in by_id
        assert str(active_admin.id) in by_id
        assert by_id[str(active_admin.id)]["role"] == "ADMIN"
        assert by_id[str(active_user.id)]["role"] == "USER"
        assert str(inactive_admin.id) not in by_id
        assert str(owner.id) not in by_id
        for entry in resp.json():
            assert set(entry.keys()) == {"id", "email", "name", "role"}


@pytest.mark.asyncio
async def test_2_to_6_invited_admin_receives_co_interviewer_role_and_restrictions(db_setup):
    owner = await UserModel.create(email="own_inv@acp.com", name="Owner", role="USER", is_active=True)
    admin_c = await UserModel.create(email="admc@acp.com", name="Admin C", role="ADMIN", is_active=True)
    other_user = await UserModel.create(email="other@acp.com", name="Other", role="USER", is_active=True)

    sid = str(uuid.uuid4())
    await CopilotSessionModel.create(
        session_id=uuid.UUID(sid), user_id=owner.id, organizer_email=owner.email, jd="JD", resume="R"
    )
    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "organizer_email": owner.email, "transcript": []})
    repo.save_session = AsyncMock()
    sess, _eng, audio_ws, worker, owner_ws = _make_runtime_session(sid, owner, repo)
    sessions = {sid: sess}
    holder = {"user": owner}
    app = _make_app(sessions, repo, holder)

    browser_calls = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Test 2: OWNER invites Admin C -> role=CO_INTERVIEWER, status=ACTIVE
        inv_resp = await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(admin_c.id)})
        assert inv_resp.status_code == 200
        body = inv_resp.json()
        assert body["user_id"] == str(admin_c.id)
        assert body["role"] == "CO_INTERVIEWER"
        assert body["global_role"] == "ADMIN"
        assert body["status"] == "ACTIVE"
        part_id = body["id"]

        # Test 3: Invited ADMIN resolves effective_role=CO_INTERVIEWER & CO_INTERVIEWER_PERMISSIONS
        for perm in (
            SessionPermission.VIEW_INTERVIEW,
            SessionPermission.VIEW_TRANSCRIPT,
            SessionPermission.VIEW_SUGGESTIONS,
            SessionPermission.PIN_PERSONAL_QUESTIONS,
        ):
            acc = await authorize_session_access(admin_c, sess, perm, session_id=sid)
            assert acc.effective_role == "CO_INTERVIEWER"
            assert acc.is_admin is True

        holder["user"] = admin_c
        status_resp = await client.get(f"/api/copilot/{sid}/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["access_role"] == "CO_INTERVIEWER"

        # Test 4: Invited ADMIN cannot terminate interview (/service-off, /stop -> 403)
        with patch("httpx.AsyncClient", _mock_browser_http_tracker(browser_calls)):
            assert (await client.post(f"/api/copilot/{sid}/service-off")).status_code == 403
            assert (await client.post(f"/api/copilot/{sid}/stop")).status_code == 403

        assert sess["is_active"] is True
        assert sess["service_off"] is False
        assert browser_calls == []
        assert audio_ws.close.called is False
        assert worker.cancel.called is False
        assert owner_ws in sess["dashboard_websockets"]

        # Test 5: Invited ADMIN cannot manage participants (invite / revoke -> 403)
        assert (await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(other_user.id)})).status_code == 403
        assert (await client.delete(f"/api/copilot/{sid}/participants/{part_id}")).status_code == 403

        # Test 6: Invited ADMIN cannot edit prompts (PATCH /prompt -> 403)
        assert (await client.patch(f"/api/copilot/{sid}/prompt", json={"custom_prompt": "override"})).status_code == 403


@pytest.mark.asyncio
async def test_7_and_8_non_invited_admin_observer_vs_admin_owner(db_setup):
    owner = await UserModel.create(email="own_7@acp.com", role="USER", is_active=True)
    admin_d = await UserModel.create(email="admd@acp.com", role="ADMIN", is_active=True)

    sid_a = str(uuid.uuid4())
    sess_a = {"session_id": sid_a, "user_id": str(owner.id), "organizer_email": owner.email}

    # Test 7: Non-invited Admin D on User A's session -> ADMIN observer
    acc_obs = await authorize_session_access(admin_d, sess_a, SessionPermission.VIEW_INTERVIEW, session_id=sid_a)
    assert acc_obs.effective_role == "ADMIN"
    for denied in (
        SessionPermission.LIFECYCLE_CONTROLS,
        SessionPermission.STOP_INTERVIEW,
        SessionPermission.EDIT_PROMPT,
        SessionPermission.MANAGE_PARTICIPANTS,
    ):
        with pytest.raises(Exception) as exc:
            await authorize_session_access(admin_d, sess_a, denied, session_id=sid_a)
        assert exc.value.status_code == 403

    # Test 8: Admin D on their own session -> OWNER
    sid_d = str(uuid.uuid4())
    sess_d = {"session_id": sid_d, "user_id": str(admin_d.id), "organizer_email": admin_d.email}
    for perm in SessionPermission:
        acc_own = await authorize_session_access(admin_d, sess_d, perm, session_id=sid_d)
        assert acc_own.effective_role == "OWNER"
        assert acc_own.is_admin is True


@pytest.mark.asyncio
async def test_9_and_10_revoked_and_reinvited_admin_participant(db_setup):
    owner = await UserModel.create(email="own_9@acp.com", role="USER", is_active=True)
    admin_c = await UserModel.create(email="admc_9@acp.com", role="ADMIN", is_active=True)

    sid = str(uuid.uuid4())
    await CopilotSessionModel.create(
        session_id=uuid.UUID(sid), user_id=owner.id, organizer_email=owner.email, jd="JD", resume="R"
    )
    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "organizer_email": owner.email, "transcript": []})
    sess, _eng, _aws, _wrk, _ows = _make_runtime_session(sid, owner, repo)
    sessions = {sid: sess}
    holder = {"user": owner}
    app = _make_app(sessions, repo, holder)

    # Track a live socket belonging to admin_c
    admin_ws = MagicMock()
    admin_ws.close = AsyncMock()
    sess["dashboard_websockets"].add(admin_ws)
    sess["dashboard_principals"][admin_ws] = {"user_id": str(admin_c.id), "role": "CO_INTERVIEWER"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        inv = await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(admin_c.id)})
        assert inv.status_code == 200
        part_id = inv.json()["id"]
        orig_created_at = inv.json()["created_at"]

        # Test 9: Revoke Admin C -> REVOKED, targeted WS close 1008, falls back to ADMIN observer
        rev = await client.delete(f"/api/copilot/{sid}/participants/{part_id}")
        assert rev.status_code == 200
        assert rev.json()["status"] == "REVOKED"
        admin_ws.close.assert_awaited_once_with(code=1008, reason="Access revoked")

        acc_after_rev = await authorize_session_access(admin_c, sess, SessionPermission.VIEW_INTERVIEW, session_id=sid)
        assert acc_after_rev.effective_role == "ADMIN"
        with pytest.raises(Exception) as exc:
            await authorize_session_access(admin_c, sess, SessionPermission.LIFECYCLE_CONTROLS, session_id=sid)
        assert exc.value.status_code == 403

        # Test 10: Re-invite revoked Admin C -> existing row restored, effective_role=CO_INTERVIEWER again
        reinv = await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(admin_c.id)})
        assert reinv.status_code == 200
        rb = reinv.json()
        assert rb["id"] == part_id
        assert rb["created_at"] == orig_created_at
        assert rb["status"] == "ACTIVE"
        assert rb["role"] == "CO_INTERVIEWER"

        acc_reinv = await authorize_session_access(admin_c, sess, SessionPermission.VIEW_INTERVIEW, session_id=sid)
        assert acc_reinv.effective_role == "CO_INTERVIEWER"


@pytest.mark.asyncio
async def test_11_and_12_invalid_targets_and_non_owner_cannot_invite_admin(db_setup):
    owner = await UserModel.create(email="own_11@acp.com", role="USER", is_active=True)
    co = await UserModel.create(email="co_11@acp.com", role="USER", is_active=True)
    stranger = await UserModel.create(email="str_11@acp.com", role="USER", is_active=True)
    admin_target = await UserModel.create(email="adm_t@acp.com", role="ADMIN", is_active=True)
    inactive_admin = await UserModel.create(email="adm_off@acp.com", role="ADMIN", is_active=False)

    sid = str(uuid.uuid4())
    await CopilotSessionModel.create(
        session_id=uuid.UUID(sid), user_id=owner.id, organizer_email=owner.email, jd="JD", resume="R"
    )
    await InterviewParticipantModel.create(
        session_id=uuid.UUID(sid), user_id=co.id, email=co.email, role="CO_INTERVIEWER", status="ACTIVE"
    )
    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "organizer_email": owner.email})
    holder = {"user": owner}
    app = _make_app({}, repo, holder)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Test 11: Invalid targets
        assert (await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(uuid.uuid4())})).status_code == 404
        assert (await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(inactive_admin.id)})).status_code == 404
        assert (await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(owner.id)})).status_code == 409
        assert (await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(admin_target.id)})).status_code == 200
        assert (await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(admin_target.id)})).status_code == 409

        # Test 12: Non-owner cannot invite ADMIN
        for non_owner in (co, stranger):
            holder["user"] = non_owner
            assert (await client.post(f"/api/copilot/{sid}/participants", json={"user_id": str(admin_target.id)})).status_code == 403


def test_invited_admin_ws_ticket_and_shared_engine_broadcast():
    ws_ticket_manager.clear()
    owner = MagicMock(id=uuid.uuid4(), email="own_ws@acp.com", role="USER", is_active=True)
    admin_c = MagicMock(id=uuid.uuid4(), email="admc_ws@acp.com", role="ADMIN", is_active=True)
    sid = str(uuid.uuid4())

    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "transcript": []})
    repo.save_session = AsyncMock()
    engine = CopilotSessionEngine(sid, repo, [], jd="JD", resume="R")
    engine.static_questions_generated = True
    sessions = {
        sid: {
            "session_id": sid,
            "user_id": str(owner.id),
            "organizer_email": owner.email,
            "engine": engine,
            "repo": repo,
            "is_active": True,
            "service_off": False,
            "status": "Connected",
            "session_state": "CONNECTED",
            "transcript": [],
            "dashboard_websockets": set(),
            "dashboard_principals": {},
        }
    }
    holder = {"user": admin_c}
    app = _make_app(sessions, repo, holder)

    co_part = MagicMock(role="CO_INTERVIEWER", status="ACTIVE", revoked_at=None)
    with patch("services.copilot.src.auth.session_auth._find_active_participant", new=AsyncMock(return_value=co_part)):
        with TestClient(app) as client:
            t_resp = client.post(f"/api/copilot/{sid}/ws-ticket")
            assert t_resp.status_code == 200
            assert t_resp.json()["role"] == "CO_INTERVIEWER"
            ticket = t_resp.json()["ticket"]

            with client.websocket_connect(f"/api/ws/copilot/{sid}?ticket={ticket}") as ws_adm:
                snap = ws_adm.receive_json()
                assert snap["type"] == "copilot_update"
                assert snap["session_id"] == sid

                principals = list(sessions[sid]["dashboard_principals"].values())
                assert principals == [{"user_id": str(admin_c.id), "role": "CO_INTERVIEWER"}]

                turn = {
                    "id": f"{sid}-turn-1",
                    "turn_id": 1,
                    "speaker": "Candidate",
                    "speaker_role": "candidate",
                    "text": "Invited admin broadcast test",
                    "timestamp": "2026-12-01T14:12:00+05:30",
                    "source": "teams_native",
                    "is_final": True,
                }
                engine.transcript.append(turn)
                ws_adm.portal.call(engine.on_update_callback, turn, True)
                frames = [ws_adm.receive_json(), ws_adm.receive_json()]
                assert {f["type"] for f in frames} == {"copilot_update", "transcript"}

    assert sessions[sid]["engine"] is engine
