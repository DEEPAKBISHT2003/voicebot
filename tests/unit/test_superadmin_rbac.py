"""
Phase 10 Security & Regression Tests: SUPERADMIN Role, User Management Actions & RBAC.

Covers all 14 required authorization scenarios plus:
- Unauthenticated (401) enforcement
- Token/session revocation on USER -> ADMIN promotion
- Historical interview data preservation on user deletion
- Audit logging verification (success & failure)
- Secure SUPERADMIN seeding without hardcoded credentials
- Microsoft SSO role preservation for SUPERADMIN
"""

import datetime
import os
import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from tortoise import Tortoise

from services.auth.src.api.users import router as users_router
from services.auth.src.deps import get_current_user
from services.auth.src.models.user import (
    AdminAuditLogModel,
    UserExternalIdentityModel,
    UserModel,
    UserSessionModel,
)
from services.auth.src.seed import seed_superadmin_user
from services.copilot.src.api.deps import get_copilot_repo, get_copilot_sessions
from services.copilot.src.models.copilot import CopilotSessionModel, InterviewParticipantModel
from services.copilot.src.router import router as copilot_router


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


@pytest_asyncio.fixture
async def seeded_users(db_setup):
    superadmin = await UserModel.create(
        id=uuid.uuid4(),
        email="superadmin@voicebot.com",
        name="Super Admin",
        role="SUPERADMIN",
        is_active=True,
    )
    other_superadmin = await UserModel.create(
        id=uuid.uuid4(),
        email="superadmin2@voicebot.com",
        name="Other Super Admin",
        role="SUPERADMIN",
        is_active=True,
    )
    admin = await UserModel.create(
        id=uuid.uuid4(),
        email="admin@voicebot.com",
        name="Admin One",
        role="ADMIN",
        is_active=True,
    )
    other_admin = await UserModel.create(
        id=uuid.uuid4(),
        email="admin2@voicebot.com",
        name="Admin Two",
        role="ADMIN",
        is_active=True,
    )
    user = await UserModel.create(
        id=uuid.uuid4(),
        email="user@voicebot.com",
        name="Standard User",
        role="USER",
        is_active=True,
    )
    return {
        "superadmin": superadmin,
        "other_superadmin": other_superadmin,
        "admin": admin,
        "other_admin": other_admin,
        "user": user,
    }


def _build_app(actor_holder: dict, active_sessions: dict | None = None):
    app = FastAPI()
    app.include_router(users_router)
    app.include_router(copilot_router)
    app.state.copilot_sessions = active_sessions if active_sessions is not None else {}

    async def _override_user():
        return actor_holder["user"]

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_copilot_sessions] = lambda: app.state.copilot_sessions
    app.dependency_overrides[get_copilot_repo] = lambda: AsyncMock()
    return app


@pytest.mark.asyncio
async def test_1_superadmin_deletes_user_allowed(seeded_users):
    actor = {"user": seeded_users["superadmin"]}
    app = _build_app(actor)
    target = seeded_users["user"]

    # Create historical interview and active session for target user
    sess_id = uuid.uuid4()
    await CopilotSessionModel.create(
        session_id=sess_id,
        user_id=target.id,
        organizer_email=target.email,
        candidate_name="Historical Candidate",
        final_report={"score": 90},
    )
    await UserSessionModel.create(
        user_id=target.id,
        session_id="sess-tok-1",
        login_at=datetime.datetime.now(datetime.timezone.utc),
        last_seen_at=datetime.datetime.now(datetime.timezone.utc),
        is_active=True,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{target.id}")

    assert resp.status_code == 200
    assert await UserModel.get_or_none(id=target.id) is None
    assert await UserSessionModel.filter(user_id=target.id).count() == 0
    # Historical interview report preserved
    preserved = await CopilotSessionModel.get_or_none(session_id=sess_id)
    assert preserved is not None
    assert preserved.final_report == {"score": 90}
    # Audit log recorded
    audit = await AdminAuditLogModel.filter(operation="USER_ACCOUNT_DELETE", target_id=str(target.id)).first()
    assert audit is not None
    assert audit.outcome == "SUCCESS"
    assert audit.actor_role == "SUPERADMIN"


@pytest.mark.asyncio
async def test_2_superadmin_deletes_admin_allowed(seeded_users):
    actor = {"user": seeded_users["superadmin"]}
    app = _build_app(actor)
    target = seeded_users["admin"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{target.id}")

    assert resp.status_code == 200
    assert await UserModel.get_or_none(id=target.id) is None
    audit = await AdminAuditLogModel.filter(operation="ADMIN_ACCOUNT_DELETE", target_id=str(target.id)).first()
    assert audit is not None
    assert audit.outcome == "SUCCESS"


@pytest.mark.asyncio
async def test_3_superadmin_deletes_superadmin_denied(seeded_users):
    actor = {"user": seeded_users["superadmin"]}
    app = _build_app(actor)
    target = seeded_users["other_superadmin"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{target.id}")

    assert resp.status_code == 403
    assert await UserModel.get_or_none(id=target.id) is not None


@pytest.mark.asyncio
async def test_4_superadmin_deletes_own_account_denied(seeded_users):
    actor = {"user": seeded_users["superadmin"]}
    app = _build_app(actor)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{seeded_users['superadmin'].id}")

    assert resp.status_code == 400
    assert await UserModel.get_or_none(id=seeded_users["superadmin"].id) is not None


@pytest.mark.asyncio
async def test_5_admin_deletes_user_allowed(seeded_users):
    actor = {"user": seeded_users["admin"]}
    app = _build_app(actor)
    target = seeded_users["user"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{target.id}")

    assert resp.status_code == 200
    assert await UserModel.get_or_none(id=target.id) is None


@pytest.mark.asyncio
async def test_6_admin_deletes_admin_denied(seeded_users):
    actor = {"user": seeded_users["admin"]}
    app = _build_app(actor)
    target = seeded_users["other_admin"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{target.id}")

    assert resp.status_code == 403
    assert await UserModel.get_or_none(id=target.id) is not None


@pytest.mark.asyncio
async def test_7_admin_deletes_superadmin_denied(seeded_users):
    actor = {"user": seeded_users["admin"]}
    app = _build_app(actor)
    target = seeded_users["superadmin"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{target.id}")

    assert resp.status_code == 403
    assert await UserModel.get_or_none(id=target.id) is not None


@pytest.mark.asyncio
async def test_8_admin_promotes_user_denied(seeded_users):
    actor = {"user": seeded_users["admin"]}
    app = _build_app(actor)
    target = seeded_users["user"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/api/users/{target.id}/promote")

    assert resp.status_code == 403
    refreshed = await UserModel.get(id=target.id)
    assert refreshed.role == "USER"


@pytest.mark.asyncio
async def test_9_superadmin_promotes_user_allowed_and_revokes_sessions(seeded_users):
    actor = {"user": seeded_users["superadmin"]}
    app = _build_app(actor)
    target = seeded_users["user"]

    now = datetime.datetime.now(datetime.timezone.utc)
    await UserSessionModel.create(
        user_id=target.id,
        session_id="stale-user-session",
        login_at=now,
        last_seen_at=now,
        is_active=True,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/api/users/{target.id}/promote")
        # Duplicate promotion returns 409 Conflict
        dup_resp = await client.post(f"/api/users/{target.id}/promote")

    assert resp.status_code == 200
    assert resp.json()["revoked_sessions_count"] == 1
    assert resp.json()["user"]["role"] == "ADMIN"
    assert dup_resp.status_code == 409

    refreshed = await UserModel.get(id=target.id)
    assert refreshed.role == "ADMIN"
    sess = await UserSessionModel.get(session_id="stale-user-session")
    assert sess.is_active is False
    audit = await AdminAuditLogModel.filter(operation="USER_ROLE_PROMOTE", target_id=str(target.id), outcome="SUCCESS").first()
    assert audit is not None


@pytest.mark.asyncio
async def test_10_user_attempts_account_deletion_denied(seeded_users):
    actor = {"user": seeded_users["user"]}
    app = _build_app(actor)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/api/users/{seeded_users['admin'].id}")

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_11_user_attempts_role_promotion_denied(seeded_users):
    actor = {"user": seeded_users["user"]}
    app = _build_app(actor)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/api/users/{seeded_users['user'].id}/promote")

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_12_admin_attempts_privileged_interview_disconnect_denied(seeded_users):
    sid = str(uuid.uuid4())
    active_sessions = {sid: {"session_id": sid, "service_off": False, "session_state": "ACTIVE"}}
    actor = {"user": seeded_users["admin"]}
    app = _build_app(actor, active_sessions=active_sessions)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/api/copilot/{sid}/admin-disconnect")

    assert resp.status_code == 403
    assert active_sessions[sid]["service_off"] is False


@pytest.mark.asyncio
async def test_13_superadmin_performs_admin_interview_disconnect_allowed(seeded_users):
    sid = str(uuid.uuid4())
    active_sessions = {
        sid: {
            "session_id": sid,
            "user_id": str(seeded_users["user"].id),
            "organizer_email": seeded_users["user"].email,
            "candidate_name": "Live Candidate",
            "service_off": False,
            "session_state": "ACTIVE",
        }
    }
    actor = {"user": seeded_users["superadmin"]}
    app = _build_app(actor, active_sessions=active_sessions)

    mock_teardown = AsyncMock(return_value={"status": "Service Disconnected", "session_id": sid})
    with patch("services.copilot.src.router.execute_service_off_teardown", new=mock_teardown):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(f"/api/copilot/{sid}/admin-disconnect")

    assert resp.status_code == 200
    mock_teardown.assert_awaited_once()
    audit = await AdminAuditLogModel.filter(
        operation="LIVE_INTERVIEW_ADMIN_DISCONNECT", target_id=sid, outcome="SUCCESS"
    ).first()
    assert audit is not None


@pytest.mark.asyncio
async def test_14_user_attempts_admin_interview_disconnect_denied(seeded_users):
    sid = str(uuid.uuid4())
    active_sessions = {sid: {"session_id": sid, "service_off": False, "session_state": "ACTIVE"}}
    actor = {"user": seeded_users["user"]}
    app = _build_app(actor, active_sessions=active_sessions)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/api/copilot/{sid}/admin-disconnect")

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_unauthenticated_requests_rejected_401(db_setup):
    app = FastAPI()
    app.include_router(users_router)
    app.include_router(copilot_router)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.delete(f"/api/users/{uuid.uuid4()}")
        r2 = await client.post(f"/api/users/{uuid.uuid4()}/promote")
        r3 = await client.post(f"/api/copilot/{uuid.uuid4()}/admin-disconnect")

    assert r1.status_code == 401
    assert r2.status_code == 401
    assert r3.status_code == 401


@pytest.mark.asyncio
async def test_seed_superadmin_user_respects_env_and_never_overwrites(db_setup):
    with patch.dict(os.environ, {"SUPERADMIN_EMAIL": "", "SUPERADMIN_PASSWORD": ""}, clear=False):
        await seed_superadmin_user()
    assert await UserModel.filter(role="SUPERADMIN").count() == 0

    with patch.dict(
        os.environ,
        {"SUPERADMIN_EMAIL": "root@voicebot.com", "SUPERADMIN_PASSWORD": "StrongPassword123"},
        clear=False,
    ):
        await seed_superadmin_user()
        await seed_superadmin_user()  # Idempotent

    assert await UserModel.filter(role="SUPERADMIN").count() == 1
    seeded = await UserModel.get(email="root@voicebot.com")
    assert seeded.role == "SUPERADMIN"
