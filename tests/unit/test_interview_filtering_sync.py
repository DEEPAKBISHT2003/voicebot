import os
import uuid
import datetime
from datetime import timezone, timedelta
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from tortoise import Tortoise

# Ensure JWT environment variables are set for tests
os.environ["JWT_SECRET_KEY"] = "test-secret-key-for-interviews-filtering-sync-12345"
os.environ["JWT_ALGORITHM"] = "HS256"

from services.main import app
from services.auth.src.models.user import UserModel
from services.interview.src.models.interview import InterviewSessionModel
from services.copilot.src.models.copilot import CopilotSessionModel
from services.auth.src.security import create_access_token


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
    # Reset in-memory active states
    app.state.active_sessions = {}
    app.state.copilot_sessions = {}
    yield
    await Tortoise.close_connections()


@pytest_asyncio.fixture
async def admin_user():
    return await UserModel.create(
        email="admin@voicebot.com",
        name="Admin User",
        role="ADMIN",
        is_active=True,
    )


@pytest_asyncio.fixture
async def user_alice():
    return await UserModel.create(
        email="alice@voicebot.com",
        name="Alice Developer",
        role="USER",
        is_active=True,
    )


@pytest_asyncio.fixture
async def user_bob():
    return await UserModel.create(
        email="bob@voicebot.com",
        name="Bob Developer",
        role="USER",
        is_active=True,
    )


def auth_headers(user: UserModel) -> dict:
    token = create_access_token({"sub": str(user.id), "email": user.email, "role": user.role})
    return {"Authorization": f"Bearer {token}"}


async def create_test_session(**kwargs) -> CopilotSessionModel:
    defaults = {
        "session_id": uuid.uuid4(),
        "jd": "Software Engineer JD",
        "resume": "Candidate Resume",
        "candidate_name": "Test Candidate",
        "interviewer": "Interviewer Dave",
        "meeting_duration_seconds": 300,
    }
    defaults.update(kwargs)
    return await CopilotSessionModel.create(**defaults)


@pytest.mark.asyncio
async def test_track_for_user_filtering(admin_user, user_alice, user_bob):
    """Admin can filter directory table by specific user_id or query all users."""
    await create_test_session(
        user_id=user_alice.id,
        organizer_email=user_alice.email,
        candidate_name="Alice Candidate",
        meeting_duration_seconds=300,
        timestamp=datetime.datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
    )
    await create_test_session(
        user_id=user_bob.id,
        organizer_email=user_bob.email,
        candidate_name="Bob Candidate",
        meeting_duration_seconds=450,
        timestamp=datetime.datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc),
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Admin queries All Users (default)
        res_all = await client.get("/api/interviews?page=1&limit=20&user_id=all", headers=auth_headers(admin_user))
        assert res_all.status_code == 200
        data_all = res_all.json()
        assert data_all["total"] == 2
        cands = [item["candidate_name"] for item in data_all["items"]]
        assert "Alice Candidate" in cands and "Bob Candidate" in cands

        # 2. Admin filters by Alice
        res_alice = await client.get(f"/api/interviews?page=1&limit=20&user_id={user_alice.id}", headers=auth_headers(admin_user))
        assert res_alice.status_code == 200
        data_alice = res_alice.json()
        assert data_alice["total"] == 1
        assert data_alice["items"][0]["candidate_name"] == "Alice Candidate"

        # 3. Admin filters by Bob
        res_bob = await client.get(f"/api/interviews?page=1&limit=20&user_id={user_bob.id}", headers=auth_headers(admin_user))
        assert res_bob.status_code == 200
        data_bob = res_bob.json()
        assert data_bob["total"] == 1
        assert data_bob["items"][0]["candidate_name"] == "Bob Candidate"


@pytest.mark.asyncio
async def test_non_admin_rbac_isolation(user_alice, user_bob):
    """Non-admin user can only access their own records and cannot query other users."""
    await create_test_session(
        user_id=user_alice.id,
        organizer_email=user_alice.email,
        candidate_name="Alice Candidate",
        meeting_duration_seconds=300,
        timestamp=datetime.datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
    )
    await create_test_session(
        user_id=user_bob.id,
        organizer_email=user_bob.email,
        candidate_name="Bob Candidate",
        meeting_duration_seconds=450,
        timestamp=datetime.datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc),
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Alice queries her own directory
        res = await client.get("/api/interviews?page=1&limit=20", headers=auth_headers(user_alice))
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 1
        assert data["items"][0]["candidate_name"] == "Alice Candidate"

        # Alice attempts to query Bob's data -> 403 Forbidden
        res_forbidden = await client.get(f"/api/interviews?page=1&limit=20&user_id={user_bob.id}", headers=auth_headers(user_alice))
        assert res_forbidden.status_code == 403
        assert "Access denied" in res_forbidden.json()["detail"]


@pytest.mark.asyncio
async def test_date_range_filtering_today_and_yesterday(admin_user):
    """Verifies that date range presets (today, yesterday, all_time) filter the directory table accurately."""
    ist_tz = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.datetime.now(ist_tz)
    today_mid_utc = datetime.datetime.combine(now_ist.date(), datetime.time(10, 0), tzinfo=ist_tz).astimezone(timezone.utc)
    yesterday_mid_utc = today_mid_utc - timedelta(days=1)
    two_weeks_ago_utc = today_mid_utc - timedelta(days=14)

    # 1. Today session
    await create_test_session(
        candidate_name="Today Candidate",
        meeting_started_at=today_mid_utc,
        timestamp=today_mid_utc,
        meeting_duration_seconds=600,
    )
    # 2. Yesterday session
    await create_test_session(
        candidate_name="Yesterday Candidate",
        meeting_started_at=yesterday_mid_utc,
        timestamp=yesterday_mid_utc,
        meeting_duration_seconds=400,
    )
    # 3. Two weeks ago session
    await create_test_session(
        candidate_name="Old Candidate",
        meeting_started_at=two_weeks_ago_utc,
        timestamp=two_weeks_ago_utc,
        meeting_duration_seconds=500,
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # All time -> 3 records
        res_all = await client.get("/api/interviews?page=1&limit=20&preset=all_time", headers=auth_headers(admin_user))
        assert res_all.status_code == 200
        assert res_all.json()["total"] == 3

        # Today -> 1 record
        res_today = await client.get("/api/interviews?page=1&limit=20&preset=today&timezone=Asia/Kolkata", headers=auth_headers(admin_user))
        assert res_today.status_code == 200
        data_today = res_today.json()
        assert data_today["total"] == 1
        assert data_today["items"][0]["candidate_name"] == "Today Candidate"

        # Yesterday -> 1 record
        res_yest = await client.get("/api/interviews?page=1&limit=20&preset=yesterday&timezone=Asia/Kolkata", headers=auth_headers(admin_user))
        assert res_yest.status_code == 200
        data_yest = res_yest.json()
        assert data_yest["total"] == 1
        assert data_yest["items"][0]["candidate_name"] == "Yesterday Candidate"


@pytest.mark.asyncio
async def test_custom_date_range_inclusive_boundaries(admin_user):
    """Custom date range [start_date, end_date] inclusively captures calendar days."""
    ist_tz = timezone(timedelta(hours=5, minutes=30))
    d1 = datetime.datetime(2026, 11, 10, 0, 15, tzinfo=ist_tz).astimezone(timezone.utc)
    d2 = datetime.datetime(2026, 11, 12, 23, 45, tzinfo=ist_tz).astimezone(timezone.utc)
    d_out = datetime.datetime(2026, 11, 13, 0, 1, tzinfo=ist_tz).astimezone(timezone.utc)

    await create_test_session(
        candidate_name="Cand Early 10th",
        timestamp=d1,
        meeting_started_at=d1,
        meeting_duration_seconds=300,
    )
    await create_test_session(
        candidate_name="Cand Late 12th",
        timestamp=d2,
        meeting_started_at=d2,
        meeting_duration_seconds=300,
    )
    await create_test_session(
        candidate_name="Cand 13th Out",
        timestamp=d_out,
        meeting_started_at=d_out,
        meeting_duration_seconds=300,
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Custom range 2026-11-10 to 2026-11-12
        url = "/api/interviews?page=1&limit=20&preset=custom&start_date=2026-11-10&end_date=2026-11-12&timezone=Asia/Kolkata"
        res = await client.get(url, headers=auth_headers(admin_user))
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 2
        cands = [item["candidate_name"] for item in data["items"]]
        assert "Cand Early 10th" in cands and "Cand Late 12th" in cands
        assert "Cand 13th Out" not in cands


@pytest.mark.asyncio
async def test_combined_track_for_and_date_range(admin_user, user_alice, user_bob):
    """Intersection of Track For (user) and Date Range filters."""
    ist_tz = timezone(timedelta(hours=5, minutes=30))
    d_nov10 = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=ist_tz).astimezone(timezone.utc)
    d_nov15 = datetime.datetime(2026, 11, 15, 12, 0, tzinfo=ist_tz).astimezone(timezone.utc)

    # Alice on Nov 10
    await create_test_session(
        user_id=user_alice.id,
        organizer_email=user_alice.email,
        candidate_name="Alice Nov 10",
        timestamp=d_nov10,
        meeting_started_at=d_nov10,
        meeting_duration_seconds=300,
    )
    # Alice on Nov 15
    await create_test_session(
        user_id=user_alice.id,
        organizer_email=user_alice.email,
        candidate_name="Alice Nov 15",
        timestamp=d_nov15,
        meeting_started_at=d_nov15,
        meeting_duration_seconds=300,
    )
    # Bob on Nov 10
    await create_test_session(
        user_id=user_bob.id,
        organizer_email=user_bob.email,
        candidate_name="Bob Nov 10",
        timestamp=d_nov10,
        meeting_started_at=d_nov10,
        meeting_duration_seconds=300,
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Filter: Alice + Custom range Nov 09 to Nov 11 -> Only "Alice Nov 10"
        url = f"/api/interviews?page=1&limit=20&user_id={user_alice.id}&preset=custom&start_date=2026-11-09&end_date=2026-11-11&timezone=Asia/Kolkata"
        res = await client.get(url, headers=auth_headers(admin_user))
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 1
        assert data["items"][0]["candidate_name"] == "Alice Nov 10"


@pytest.mark.asyncio
async def test_pagination_with_active_filter(admin_user):
    """Pagination correctly calculates total, total_pages, and slices filtered dataset."""
    ist_tz = timezone(timedelta(hours=5, minutes=30))
    d_target = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=ist_tz).astimezone(timezone.utc)
    d_other = datetime.datetime(2026, 11, 25, 12, 0, tzinfo=ist_tz).astimezone(timezone.utc)

    # Create 25 matching records on Nov 10
    for i in range(25):
        await create_test_session(
            candidate_name=f"Matching Candidate {i:02d}",
            timestamp=d_target + timedelta(minutes=i),
            meeting_started_at=d_target + timedelta(minutes=i),
            meeting_duration_seconds=300,
        )
    # Create 10 non-matching records on Nov 25
    for i in range(10):
        await create_test_session(
            candidate_name=f"Other Candidate {i:02d}",
            timestamp=d_other + timedelta(minutes=i),
            meeting_started_at=d_other + timedelta(minutes=i),
            meeting_duration_seconds=300,
        )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Page 1 with limit 10
        url_p1 = "/api/interviews?page=1&limit=10&preset=custom&start_date=2026-11-09&end_date=2026-11-11&timezone=Asia/Kolkata"
        res_p1 = await client.get(url_p1, headers=auth_headers(admin_user))
        assert res_p1.status_code == 200
        d1 = res_p1.json()
        assert d1["total"] == 25
        assert d1["total_pages"] == 3
        assert len(d1["items"]) == 10

        # Page 3 with limit 10 (should have remaining 5 items)
        url_p3 = "/api/interviews?page=3&limit=10&preset=custom&start_date=2026-11-09&end_date=2026-11-11&timezone=Asia/Kolkata"
        res_p3 = await client.get(url_p3, headers=auth_headers(admin_user))
        assert res_p3.status_code == 200
        d3 = res_p3.json()
        assert d3["total"] == 25
        assert len(d3["items"]) == 5


@pytest.mark.asyncio
async def test_active_in_memory_ongoing_session_date_filtering(admin_user):
    """Active in-memory sessions are included if within date range and retain is_ongoing=True."""
    ist_tz = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.datetime.now(ist_tz)
    today_iso = now_ist.isoformat()
    ongoing_sid = str(uuid.uuid4())

    # Active session occurring today
    app.state.copilot_sessions = {
        ongoing_sid: {
            "session_id": ongoing_sid,
            "candidate_name": "Live Today Candidate",
            "timestamp": today_iso,
            "meeting_started_at": today_iso,
            "transcript": [{"role": "assistant", "text": "Live meeting ongoing"}],
            "is_active": True,
        }
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Today preset includes the ongoing session
        res_today = await client.get("/api/interviews?page=1&limit=20&preset=today&timezone=Asia/Kolkata", headers=auth_headers(admin_user))
        assert res_today.status_code == 200
        data_today = res_today.json()
        assert data_today["total"] == 1
        item = data_today["items"][0]
        assert item["session_id"] == ongoing_sid
        assert item["is_ongoing"] is True
        assert item["candidate_name"] == "Live Today Candidate"

        # Yesterday preset excludes the ongoing session that started today
        res_yest = await client.get("/api/interviews?page=1&limit=20&preset=yesterday&timezone=Asia/Kolkata", headers=auth_headers(admin_user))
        assert res_yest.status_code == 200
        data_yest = res_yest.json()
        assert data_yest["total"] == 0
        assert len(data_yest["items"]) == 0
