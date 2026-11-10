import os
import uuid
from datetime import datetime, date, timedelta, timezone
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from tortoise import Tortoise

# Ensure JWT secret is set for tests
os.environ["JWT_SECRET_KEY"] = "test-secret-key-for-interview-analytics-dashboard-12345"
os.environ["JWT_ALGORITHM"] = "HS256"

from services.main import app
from services.auth.src.models.user import UserModel, UserSessionModel
from services.copilot.src.models.copilot import CopilotSessionModel
from services.interview.src.models.interview import InterviewSessionModel
from services.auth.src.security import hash_password, create_access_token
from services.interview.src.api.analytics import (
    parse_analytics_date_boundaries,
    format_duration_hh_mm,
    get_resolved_timezone,
)


@pytest_asyncio.fixture(autouse=True)
async def setup_db():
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
async def admin_user():
    return await UserModel.create(
        email="admin@appzlogic.com",
        name="Admin User",
        password_hash=hash_password("AdminPass123"),
        role="ADMIN",
        is_active=True,
    )


@pytest_asyncio.fixture
async def other_admin():
    return await UserModel.create(
        email="admin2@appzlogic.com",
        name="Second Admin",
        password_hash=hash_password("AdminPass456"),
        role="ADMIN",
        is_active=True,
    )


@pytest_asyncio.fixture
async def regular_user():
    return await UserModel.create(
        email="john@appzlogic.com",
        name="John Doe",
        password_hash=hash_password("UserPass123"),
        role="USER",
        is_active=True,
    )


@pytest_asyncio.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def auth_header_for(user: UserModel) -> dict:
    session_id = str(uuid.uuid4())
    token = create_access_token({
        "sub": str(user.id),
        "email": user.email,
        "role": user.role,
        "session_id": session_id,
    })
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Unit Tests: Duration Formatting (HH:MM)
# ---------------------------------------------------------------------------

def test_format_duration_hh_mm():
    """Requirement: Verify HH:MM formatting, two-digit minutes, hours > 24, and zero duration."""
    assert format_duration_hh_mm(0) == "00:00"
    assert format_duration_hh_mm(-10) == "00:00"

    # Under 1 hour
    assert format_duration_hh_mm(5 * 60) == "00:05"
    assert format_duration_hh_mm(59 * 60 + 59) == "00:59"

    # 1 hour 30 minutes -> 01:30
    assert format_duration_hh_mm(90 * 60) == "01:30"

    # 12 hours 5 minutes -> 12:05
    assert format_duration_hh_mm((12 * 60 + 5) * 60) == "12:05"

    # 24 hours -> 24:00 (hours must not reset)
    assert format_duration_hh_mm(24 * 3600) == "24:00"

    # 125 hours 45 minutes -> 125:45
    assert format_duration_hh_mm((125 * 60 + 45) * 60) == "125:45"


# ---------------------------------------------------------------------------
# Unit Tests: Date Range Boundaries & Presets
# ---------------------------------------------------------------------------

def test_parse_analytics_date_boundaries_presets():
    """Requirement: Verify all presets (today, yesterday, this_week, this_month, all_time)."""
    tz_str = "Asia/Kolkata"
    tz, _ = get_resolved_timezone(tz_str)
    now_local = datetime.now(tz)
    today_d = now_local.date()

    # 1. Today
    start_utc, end_utc, preset, r_tz, s_disp, e_disp = parse_analytics_date_boundaries(
        preset="today", timezone_str=tz_str
    )
    assert preset == "today"
    assert s_disp == today_d.isoformat()
    assert e_disp == today_d.isoformat()
    expected_start = datetime.combine(today_d, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    expected_end = datetime.combine(today_d + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    assert start_utc == expected_start
    assert end_utc == expected_end

    # 2. Yesterday
    yest_d = today_d - timedelta(days=1)
    start_utc, end_utc, preset, _, s_disp, e_disp = parse_analytics_date_boundaries(
        preset="yesterday", timezone_str=tz_str
    )
    assert preset == "yesterday"
    assert s_disp == yest_d.isoformat()
    assert e_disp == yest_d.isoformat()
    assert start_utc == datetime.combine(yest_d, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    assert end_utc == expected_start

    # 3. This Week (Monday to Sunday)
    monday_d = today_d - timedelta(days=today_d.weekday())
    sunday_d = monday_d + timedelta(days=6)
    next_monday_d = monday_d + timedelta(days=7)
    start_utc, end_utc, preset, _, s_disp, e_disp = parse_analytics_date_boundaries(
        preset="this_week", timezone_str=tz_str
    )
    assert preset == "this_week"
    assert s_disp == monday_d.isoformat()
    assert e_disp == sunday_d.isoformat()
    assert start_utc == datetime.combine(monday_d, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    assert end_utc == datetime.combine(next_monday_d, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)

    # 4. This Month (First day to last day of current month)
    first_d = date(today_d.year, today_d.month, 1)
    next_m_d = date(today_d.year + 1, 1, 1) if today_d.month == 12 else date(today_d.year, today_d.month + 1, 1)
    last_d = next_m_d - timedelta(days=1)
    start_utc, end_utc, preset, _, s_disp, e_disp = parse_analytics_date_boundaries(
        preset="this_month", timezone_str=tz_str
    )
    assert preset == "this_month"
    assert s_disp == first_d.isoformat()
    assert e_disp == last_d.isoformat()
    assert start_utc == datetime.combine(first_d, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    assert end_utc == datetime.combine(next_m_d, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)

    # 5. All Time
    start_utc, end_utc, preset, _, s_disp, e_disp = parse_analytics_date_boundaries(
        preset="all_time", timezone_str=tz_str
    )
    assert preset == "all_time"
    assert start_utc is None
    assert end_utc is None
    assert s_disp is None
    assert e_disp is None


def test_parse_analytics_date_boundaries_custom_validation():
    """Verify custom date range validation: valid, start > end, future dates, invalid format."""
    from fastapi import HTTPException

    tz_str = "Asia/Kolkata"
    tz, _ = get_resolved_timezone(tz_str)
    now_local = datetime.now(tz)
    today_d = now_local.date()

    start_str = (today_d - timedelta(days=10)).isoformat()
    end_str = (today_d - timedelta(days=2)).isoformat()

    # Valid custom
    start_utc, end_utc, preset, _, s_disp, e_disp = parse_analytics_date_boundaries(
        start_date=start_str,
        end_date=end_str,
        timezone_str=tz_str,
    )
    assert preset == "custom"
    assert s_disp == start_str
    assert e_disp == end_str

    # Error: start > end
    with pytest.raises(HTTPException) as exc1:
        parse_analytics_date_boundaries(start_date="2026-11-05", end_date="2026-11-01")
    assert exc1.value.status_code == 400
    assert "start_date" in exc1.value.detail

    # Error: future dates
    future_date = (date.today() + timedelta(days=5)).isoformat()
    with pytest.raises(HTTPException) as exc2:
        parse_analytics_date_boundaries(start_date="2026-01-01", end_date=future_date)
    assert exc2.value.status_code == 400
    assert "Future dates" in exc2.value.detail

    # Error: invalid format
    with pytest.raises(HTTPException) as exc3:
        parse_analytics_date_boundaries(start_date="not-a-date", end_date="2026-11-01")
    assert exc3.value.status_code == 400


# ---------------------------------------------------------------------------
# API Integration Tests: Authentication, RBAC, Aggregation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_analytics_api_unauthenticated(client):
    """Unauthenticated call to analytics returns 401 Unauthorized."""
    resp = await client.get("/api/v1/analytics/interview-summary")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_analytics_api_regular_user_rbacs(client, regular_user, admin_user):
    """
    RBAC: Regular user can access their own analytics (200),
    cannot access another user's analytics (403),
    even if that other user is an admin.
    """
    # Create active session for regular user
    await UserSessionModel.create(
        user=regular_user,
        session_id="reg_sess_1",
        login_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
        is_active=True,
    )
    headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(regular_user.id), 'email': regular_user.email, 'role': regular_user.role, 'session_id': 'reg_sess_1'})}"
    }

    # 1. Own analytics without user_id -> 200 OK
    resp_own = await client.get("/api/v1/analytics/interview-summary?preset=all_time", headers=headers)
    assert resp_own.status_code == 200
    assert resp_own.json()["success"] is True
    assert resp_own.json()["data"]["user"]["id"] == str(regular_user.id)

    # 2. Own analytics with explicit user_id -> 200 OK
    resp_own_param = await client.get(
        f"/api/v1/analytics/interview-summary?preset=all_time&user_id={regular_user.id}", headers=headers
    )
    assert resp_own_param.status_code == 200

    # 3. Attempting to query another user's analytics -> 403 Forbidden
    resp_forbidden = await client.get(
        f"/api/v1/analytics/interview-summary?preset=all_time&user_id={admin_user.id}", headers=headers
    )
    assert resp_forbidden.status_code == 403
    assert "Access denied" in resp_forbidden.json()["detail"]


@pytest.mark.asyncio
async def test_analytics_api_admin_can_query_anyone(client, admin_user, other_admin, regular_user):
    """
    Admin user can query:
      1. All Users (user_id="all" or omitted)
      2. Themselves
      3. Another admin
      4. A regular user
      5. Non-existent user -> 404
    """
    await UserSessionModel.create(
        user=admin_user,
        session_id="adm_sess_1",
        login_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
        is_active=True,
    )
    headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin_user.id), 'email': admin_user.email, 'role': admin_user.role, 'session_id': 'adm_sess_1'})}"
    }

    # 1. All Users (omitted user_id)
    r1 = await client.get("/api/v1/analytics/interview-summary?preset=all_time", headers=headers)
    assert r1.status_code == 200
    assert r1.json()["data"]["user"] is None

    # 2. All Users (user_id="all")
    r2 = await client.get("/api/v1/analytics/interview-summary?preset=all_time&user_id=all", headers=headers)
    assert r2.status_code == 200
    assert r2.json()["data"]["user"] is None

    # 3. Themselves
    r3 = await client.get(f"/api/v1/analytics/interview-summary?preset=all_time&user_id={admin_user.id}", headers=headers)
    assert r3.status_code == 200
    assert r3.json()["data"]["user"]["id"] == str(admin_user.id)

    # 4. Another admin
    r4 = await client.get(f"/api/v1/analytics/interview-summary?preset=all_time&user_id={other_admin.id}", headers=headers)
    assert r4.status_code == 200
    assert r4.json()["data"]["user"]["id"] == str(other_admin.id)

    # 5. Regular user
    r5 = await client.get(f"/api/v1/analytics/interview-summary?preset=all_time&user_id={regular_user.id}", headers=headers)
    assert r5.status_code == 200
    assert r5.json()["data"]["user"]["id"] == str(regular_user.id)

    # 6. Non-existent user -> 404
    r6 = await client.get(f"/api/v1/analytics/interview-summary?preset=all_time&user_id={uuid.uuid4()}", headers=headers)
    assert r6.status_code == 404


@pytest.mark.asyncio
async def test_analytics_aggregation_and_exclusion_of_incomplete_sessions(client, admin_user, regular_user):
    """
    Test exact aggregation logic and exclusion rules:
      - Count only conducted interviews (started_at NOT NULL, ended_at NOT NULL, ended_at >= started_at, duration > 0)
      - Exclude incomplete/abandoned (no start, no end, or negative duration)
      - Verify total_interviews, total_duration_minutes, and formatted_duration
    """
    await UserSessionModel.create(
        user=admin_user,
        session_id="adm_sess_agg",
        login_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
        is_active=True,
    )
    headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin_user.id), 'email': admin_user.email, 'role': admin_user.role, 'session_id': 'adm_sess_agg'})}"
    }

    now = datetime.now(timezone.utc)
    t1_start = now - timedelta(hours=3)
    t1_end = t1_start + timedelta(minutes=45)  # 45 mins = 2700s

    t2_start = now - timedelta(hours=2)
    t2_end = t2_start + timedelta(minutes=50)  # 50 mins = 3000s

    # 1. Qualifying conducted session for regular_user (45 mins)
    await CopilotSessionModel.create(
        session_id=uuid.uuid4(),
        user_id=regular_user.id,
        organizer_email=regular_user.email,
        jd="JD 1",
        resume="Resume 1",
        meeting_started_at=t1_start,
        meeting_ended_at=t1_end,
        meeting_duration_seconds=2700,
    )

    # 2. Qualifying conducted session for admin_user (50 mins)
    await CopilotSessionModel.create(
        session_id=uuid.uuid4(),
        user_id=admin_user.id,
        organizer_email=admin_user.email,
        jd="JD 2",
        resume="Resume 2",
        meeting_started_at=t2_start,
        meeting_ended_at=t2_end,
        meeting_duration_seconds=3000,
    )

    # 3. Incomplete: created but never started (start=None, end=None, duration=None)
    await CopilotSessionModel.create(
        session_id=uuid.uuid4(),
        user_id=regular_user.id,
        organizer_email=regular_user.email,
        jd="JD 3",
        resume="Resume 3",
        meeting_started_at=None,
        meeting_ended_at=None,
        meeting_duration_seconds=None,
    )

    # 4. Incomplete: ended without starting (anomaly: start=None, end=set)
    await CopilotSessionModel.create(
        session_id=uuid.uuid4(),
        user_id=regular_user.id,
        organizer_email=regular_user.email,
        jd="JD 4",
        resume="Resume 4",
        meeting_started_at=None,
        meeting_ended_at=now,
        meeting_duration_seconds=None,
    )

    # 5. Incomplete: start set, but never ended (ongoing / abandoned: end=None)
    await CopilotSessionModel.create(
        session_id=uuid.uuid4(),
        user_id=regular_user.id,
        organizer_email=regular_user.email,
        jd="JD 5",
        resume="Resume 5",
        meeting_started_at=now - timedelta(minutes=10),
        meeting_ended_at=None,
        meeting_duration_seconds=None,
    )

    # 6. Incomplete: negative duration (ended before start)
    await CopilotSessionModel.create(
        session_id=uuid.uuid4(),
        user_id=regular_user.id,
        organizer_email=regular_user.email,
        jd="JD 6",
        resume="Resume 6",
        meeting_started_at=now,
        meeting_ended_at=now - timedelta(minutes=10),
        meeting_duration_seconds=None,
    )

    # Query for regular_user: should have EXACTLY 1 interview, 45 minutes (2700s) -> "00:45"
    r_user = await client.get(
        f"/api/v1/analytics/interview-summary?preset=all_time&user_id={regular_user.id}", headers=headers
    )
    assert r_user.status_code == 200
    d_user = r_user.json()["data"]
    assert d_user["total_interviews"] == 1
    assert d_user["total_duration_seconds"] == 2700
    assert d_user["total_duration_minutes"] == 45
    assert d_user["formatted_duration"] == "00:45"

    # Query for all users: should have EXACTLY 2 interviews (regular_user + admin_user)
    # Total duration = 2700 + 3000 = 5700s = 95 minutes = 1 hour 35 mins -> "01:35"
    r_all = await client.get("/api/v1/analytics/interview-summary?preset=all_time&user_id=all", headers=headers)
    assert r_all.status_code == 200
    d_all = r_all.json()["data"]
    assert d_all["total_interviews"] == 2
    assert d_all["total_duration_seconds"] == 5700
    assert d_all["total_duration_minutes"] == 95
    assert d_all["formatted_duration"] == "01:35"


@pytest.mark.asyncio
async def test_analytics_deduplication_across_tables(client, admin_user, regular_user):
    """
    Test deduplication: If a session with identical session_id exists in both
    copilot_sessions and interview_sessions, it MUST NOT be counted twice.
    """
    await UserSessionModel.create(
        user=admin_user,
        session_id="adm_sess_dedup",
        login_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
        is_active=True,
    )
    headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin_user.id), 'email': admin_user.email, 'role': admin_user.role, 'session_id': 'adm_sess_dedup'})}"
    }

    shared_sid = uuid.uuid4()
    now = datetime.now(timezone.utc)
    st = now - timedelta(hours=1)
    et = st + timedelta(minutes=30)  # 30 mins = 1800s

    # Insert into copilot_sessions
    await CopilotSessionModel.create(
        session_id=shared_sid,
        user_id=regular_user.id,
        organizer_email=regular_user.email,
        jd="JD",
        resume="Resume",
        meeting_started_at=st,
        meeting_ended_at=et,
        meeting_duration_seconds=1800,
    )

    # Insert identical session_id into interview_sessions
    await InterviewSessionModel.create(
        session_id=shared_sid,
        user_id=regular_user.id,
        organizer_email=regular_user.email,
        jd="JD",
        resume="Resume",
        meeting_started_at=st,
        meeting_ended_at=et,
        meeting_duration_seconds=1800,
    )

    # Query analytics: should count as EXACTLY 1 interview, duration 1800s (30m) -> "00:30"
    resp = await client.get(
        f"/api/v1/analytics/interview-summary?preset=all_time&user_id={regular_user.id}", headers=headers
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["total_interviews"] == 1
    assert data["total_duration_seconds"] == 1800
    assert data["total_duration_minutes"] == 30
    assert data["formatted_duration"] == "00:30"
