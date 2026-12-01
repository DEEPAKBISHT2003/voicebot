"""
Focused security & lifecycle tests for Admin lifecycle permission restrictions:
- Test 1: ADMIN cannot stop another user's interview via /service-off (403, resources untouched)
- Test 2: ADMIN cannot call alternative /stop endpoint on another user's interview (403)
- Test 3: OWNER can still stop their interview via /service-off (200, teardown + finalization)
- Test 4: ADMIN who actually owns the interview retains OWNER lifecycle privileges
- Test 5: CO_INTERVIEWER cannot stop the interview (403, resources untouched)
- Test 6: Unknown session ID on /service-off and /stop returns 404 with zero teardown
- Test 7: ADMIN can still join another user's interview (ticket, WS, live updates, single engine)
"""

import os
import shutil
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tortoise import Tortoise

from services.auth.src.deps import get_current_user
from services.auth.src.models.user import UserModel
from services.copilot.src.api.deps import (
    get_copilot_repo,
    get_copilot_repo_ws,
    get_copilot_sessions,
    get_copilot_sessions_ws,
)
from services.copilot.src.auth import ws_ticket_manager
from services.copilot.src.engine.session import CopilotSessionEngine
from services.copilot.src.models.copilot import CopilotSessionModel, InterviewParticipantModel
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


def _make_runtime_session(sid: str, owner_user: UserModel, repo: MagicMock):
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
        "user_id": str(owner_user.id),
        "organizer_email": owner_user.email,
        "engine": engine,
        "repo": repo,
        "is_active": True,
        "service_off": False,
        "status": "Connected",
        "session_state": "CONNECTED",
        "transcript": [],
        "dashboard_websockets": {owner_ws},
        "dashboard_principals": {owner_ws: {"user_id": str(owner_user.id), "role": "OWNER"}},
        "audio_websocket": audio_ws,
        "worker": worker,
    }
    return sess, engine, audio_ws, worker, owner_ws


def _make_app(active_sessions: dict, repo: MagicMock, user_holder: dict) -> FastAPI:
    app = FastAPI()
    app.include_router(copilot_router, prefix="/api/copilot")
    app.include_router(copilot_ws_router)
    app.dependency_overrides[get_current_user] = lambda: user_holder["user"]
    app.dependency_overrides[get_copilot_sessions] = lambda: active_sessions
    app.dependency_overrides[get_copilot_repo] = lambda: repo
    app.dependency_overrides[get_copilot_sessions_ws] = lambda: active_sessions
    app.dependency_overrides[get_copilot_repo_ws] = lambda: repo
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
            resp = MagicMock()
            resp.status_code = 200
            return resp

    return _TrackerClient


@pytest.mark.asyncio
async def test_1_and_2_admin_cannot_stop_another_users_interview(db_setup):
    owner = await UserModel.create(email="owner_t1@test.com", role="USER", is_active=True)
    admin = await UserModel.create(email="admin_t1@test.com", role="ADMIN", is_active=True)
    sid = str(uuid.uuid4())

    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "transcript": []})
    repo.save_session = AsyncMock()
    repo.finalize_duration = AsyncMock()

    sess, _eng, audio_ws, worker, owner_ws = _make_runtime_session(sid, owner, repo)
    sessions = {sid: sess}
    holder = {"user": admin}
    app = _make_app(sessions, repo, holder)

    browser_calls = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        with patch("httpx.AsyncClient", _mock_browser_http_tracker(browser_calls)):
            # Test 1: /service-off -> 403
            r_off = await client.post(f"/api/copilot/{sid}/service-off")
            assert r_off.status_code == 403

            # Test 2: /stop -> 403
            r_stop = await client.post(f"/api/copilot/{sid}/stop")
            assert r_stop.status_code == 403

    assert sess["is_active"] is True
    assert sess["service_off"] is False
    assert browser_calls == []
    assert audio_ws.close.called is False
    assert worker.cancel.called is False
    assert owner_ws in sess["dashboard_websockets"]


@pytest.mark.asyncio
async def test_3_owner_can_still_stop_their_interview(db_setup):
    owner = await UserModel.create(email="owner_t3@test.com", role="USER", is_active=True)
    sid = str(uuid.uuid4())

    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "transcript": []})
    repo.save_session = AsyncMock()
    repo.finalize_duration = AsyncMock()

    sess, _eng, audio_ws, worker, _owner_ws = _make_runtime_session(sid, owner, repo)
    sessions = {sid: sess}
    holder = {"user": owner}
    app = _make_app(sessions, repo, holder)

    browser_calls = []
    finalization_mock = AsyncMock()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with patch("httpx.AsyncClient", _mock_browser_http_tracker(browser_calls)), \
                 patch("services.copilot.src.router._execute_service_off_finalization", finalization_mock):
                r_off = await client.post(f"/api/copilot/{sid}/service-off")
                assert r_off.status_code == 200
                body = r_off.json()
                assert body["session_state"] == "DISCONNECT_REQUESTED"

        assert sess["is_active"] is False
        assert sess["service_off"] is True
        assert len(browser_calls) == 1
        assert browser_calls[0][0].endswith("/service-off")
        assert audio_ws.close.called is True
        assert worker.cancel.called is True
        assert finalization_mock.called is True
    finally:
        shutil.rmtree(os.path.join("interviews", sid), ignore_errors=True)


@pytest.mark.asyncio
async def test_4_admin_who_owns_interview_retains_lifecycle_privileges(db_setup):
    admin_owner = await UserModel.create(email="admin_own@test.com", role="ADMIN", is_active=True)
    sid = str(uuid.uuid4())

    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(admin_owner.id), "transcript": []})
    repo.save_session = AsyncMock()
    repo.finalize_duration = AsyncMock()

    sess, _eng, audio_ws, worker, _owner_ws = _make_runtime_session(sid, admin_owner, repo)
    sessions = {sid: sess}
    holder = {"user": admin_owner}
    app = _make_app(sessions, repo, holder)

    browser_calls = []
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with patch("httpx.AsyncClient", _mock_browser_http_tracker(browser_calls)), \
                 patch("services.copilot.src.router._execute_service_off_finalization", AsyncMock()):
                status_resp = await client.get(f"/api/copilot/{sid}/status")
                assert status_resp.status_code == 200
                assert status_resp.json()["access_role"] == "OWNER"

                r_off = await client.post(f"/api/copilot/{sid}/service-off")
                assert r_off.status_code == 200
        assert sess["service_off"] is True
        assert audio_ws.close.called is True
        assert worker.cancel.called is True
    finally:
        shutil.rmtree(os.path.join("interviews", sid), ignore_errors=True)


@pytest.mark.asyncio
async def test_5_co_interviewer_cannot_stop_interview(db_setup):
    owner = await UserModel.create(email="owner_t5@test.com", role="USER", is_active=True)
    co = await UserModel.create(email="co_t5@test.com", role="USER", is_active=True)
    sid = str(uuid.uuid4())
    await CopilotSessionModel.create(
        session_id=uuid.UUID(sid), user_id=owner.id, organizer_email=owner.email, jd="JD", resume="R"
    )
    await InterviewParticipantModel.create(
        session_id=uuid.UUID(sid), user_id=co.id, email=co.email, role="CO_INTERVIEWER", status="ACTIVE"
    )

    repo = MagicMock()
    repo.load_session = AsyncMock(return_value={"session_id": sid, "user_id": str(owner.id), "transcript": []})
    repo.save_session = AsyncMock()

    sess, _eng, audio_ws, worker, owner_ws = _make_runtime_session(sid, owner, repo)
    sessions = {sid: sess}
    holder = {"user": co}
    app = _make_app(sessions, repo, holder)

    browser_calls = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        with patch("httpx.AsyncClient", _mock_browser_http_tracker(browser_calls)):
            assert (await client.post(f"/api/copilot/{sid}/service-off")).status_code == 403
            assert (await client.post(f"/api/copilot/{sid}/stop")).status_code == 403

    assert sess["is_active"] is True
    assert sess["service_off"] is False
    assert browser_calls == []
    assert audio_ws.close.called is False
    assert worker.cancel.called is False
    assert owner_ws in sess["dashboard_websockets"]


@pytest.mark.asyncio
async def test_6_unknown_session_id_returns_404_with_no_teardown(db_setup):
    owner = await UserModel.create(email="owner_t6@test.com", role="USER", is_active=True)
    admin = await UserModel.create(email="admin_t6@test.com", role="ADMIN", is_active=True)
    unknown_sid = str(uuid.uuid4())

    repo = MagicMock()
    repo.load_session = AsyncMock(side_effect=FileNotFoundError())
    repo.save_session = AsyncMock()
    repo.finalize_duration = AsyncMock()

    sessions = {}
    holder = {"user": owner}
    app = _make_app(sessions, repo, holder)

    browser_calls = []
    finalization_mock = AsyncMock()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        with patch("httpx.AsyncClient", _mock_browser_http_tracker(browser_calls)), \
             patch("services.copilot.src.router._execute_service_off_finalization", finalization_mock):
            for actor in (owner, admin):
                holder["user"] = actor
                assert (await client.post(f"/api/copilot/{unknown_sid}/service-off")).status_code == 404
                assert (await client.post(f"/api/copilot/{unknown_sid}/stop")).status_code == 404

    assert browser_calls == []
    assert finalization_mock.called is False
    assert repo.save_session.called is False
    assert repo.finalize_duration.called is False
    assert sessions == {}


def test_7_admin_can_still_join_and_receive_live_updates():
    ws_ticket_manager.clear()
    owner = MagicMock(id=uuid.uuid4(), email="owner_t7@test.com", role="USER", is_active=True)
    admin = MagicMock(id=uuid.uuid4(), email="admin_t7@test.com", role="ADMIN", is_active=True)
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
    holder = {"user": admin}
    app = _make_app(sessions, repo, holder)

    with TestClient(app) as client:
        status_resp = client.get(f"/api/copilot/{sid}/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["access_role"] == "ADMIN"

        ticket_resp = client.post(f"/api/copilot/{sid}/ws-ticket")
        assert ticket_resp.status_code == 200
        ticket = ticket_resp.json()["ticket"]

        with client.websocket_connect(f"/api/ws/copilot/{sid}?ticket={ticket}") as ws_adm:
            snap = ws_adm.receive_json()
            assert snap["type"] == "copilot_update"
            assert snap["session_id"] == sid

            turn = {
                "id": f"{sid}-turn-1",
                "turn_id": 1,
                "speaker": "Candidate",
                "speaker_role": "candidate",
                "text": "Live observation check",
                "timestamp": "2026-11-30T16:16:00+05:30",
                "source": "teams_native",
                "is_final": True,
            }
            engine.transcript.append(turn)
            ws_adm.portal.call(engine.on_update_callback, turn, True)
            frames = [ws_adm.receive_json(), ws_adm.receive_json()]
            assert {f["type"] for f in frames} == {"copilot_update", "transcript"}

    assert sessions[sid]["engine"] is engine
    assert sessions[sid]["is_active"] is True
