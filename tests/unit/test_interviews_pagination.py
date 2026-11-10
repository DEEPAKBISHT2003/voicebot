import os
import uuid
import datetime
from datetime import timezone, timedelta
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from tortoise import Tortoise

# Ensure JWT environment variables are set for tests
os.environ["JWT_SECRET_KEY"] = "test-secret-key-for-interviews-pagination-12345"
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
async def regular_user():
    return await UserModel.create(
        email="organizer@voicebot.com",
        name="Regular Organizer",
        role="USER",
        is_active=True,
    )


def auth_headers(user: UserModel) -> dict:
    token = create_access_token({
        "sub": str(user.id),
        "email": user.email,
        "role": user.role,
        "name": user.name or "User",
    })
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_pagination_default_page_size_and_structure(admin_user):
    """Test 1: GET /api/interviews?page=1 returns default limit=20, total, total_pages, and items structure."""
    base_time = datetime.datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    # Seed 25 interview records
    for i in range(25):
        await InterviewSessionModel.create(
            session_id=uuid.uuid4(),
            timestamp=base_time + timedelta(minutes=i),
            candidate_name=f"Candidate {i}",
            organizer_email=admin_user.email,
            user_id=admin_user.id,
            jd="Python Developer",
            resume="Experienced python engineer",
            transcript=[],
        )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/interviews?page=1", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        data = resp.json()

        assert "items" in data
        assert data["page"] == 1
        assert data["limit"] == 20
        assert data["total"] == 25
        assert data["total_pages"] == 2
        assert len(data["items"]) == 20


@pytest.mark.asyncio
async def test_pagination_explicit_page_and_limit_boundaries(admin_user):
    """Test 2 & 5: Explicit page and limit parameters across first, middle, and final page boundaries."""
    base_time = datetime.datetime(2026, 10, 20, 10, 0, tzinfo=timezone.utc)
    # Seed 15 sessions with explicit descending timestamps
    created_sessions = []
    for i in range(15):
        sess = await InterviewSessionModel.create(
            session_id=uuid.uuid4(),
            timestamp=base_time + timedelta(minutes=i),
            candidate_name=f"Candidate {i:02d}",
            organizer_email=admin_user.email,
            user_id=admin_user.id,
            jd="Engineer",
            resume="Resume",
            transcript=[],
        )
        created_sessions.append(sess)

    # Sort descending as expected from API
    created_sessions.sort(key=lambda s: s.timestamp, reverse=True)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Page 1 (limit 5): records 0 to 4
        res1 = await client.get("/api/interviews?page=1&limit=5", headers=auth_headers(admin_user))
        assert res1.status_code == 200
        p1 = res1.json()
        assert p1["page"] == 1
        assert p1["limit"] == 5
        assert p1["total"] == 15
        assert p1["total_pages"] == 3
        assert len(p1["items"]) == 5
        assert p1["items"][0]["candidate_name"] == created_sessions[0].candidate_name
        assert p1["items"][4]["candidate_name"] == created_sessions[4].candidate_name

        # Page 2 (limit 5): records 5 to 9 (middle page)
        res2 = await client.get("/api/interviews?page=2&limit=5", headers=auth_headers(admin_user))
        assert res2.status_code == 200
        p2 = res2.json()
        assert p2["page"] == 2
        assert len(p2["items"]) == 5
        assert p2["items"][0]["candidate_name"] == created_sessions[5].candidate_name
        assert p2["items"][4]["candidate_name"] == created_sessions[9].candidate_name

        # Page 3 (limit 5): records 10 to 14 (final page)
        res3 = await client.get("/api/interviews?page=3&limit=5", headers=auth_headers(admin_user))
        assert res3.status_code == 200
        p3 = res3.json()
        assert p3["page"] == 3
        assert len(p3["items"]) == 5
        assert p3["items"][0]["candidate_name"] == created_sessions[10].candidate_name
        assert p3["items"][4]["candidate_name"] == created_sessions[14].candidate_name

        # Page 4 (limit 5): beyond total pages -> empty items
        res4 = await client.get("/api/interviews?page=4&limit=5", headers=auth_headers(admin_user))
        assert res4.status_code == 200
        p4 = res4.json()
        assert p4["page"] == 4
        assert p4["items"] == []
        assert p4["total"] == 15
        assert p4["total_pages"] == 3


@pytest.mark.asyncio
async def test_empty_results_returns_zero_total_pages(admin_user):
    """Test 4: Empty results return total=0 and total_pages=0."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/interviews?page=1&limit=20", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        data = resp.json()
        assert data["items"] == []
        assert data["total"] == 0
        assert data["total_pages"] == 0
        assert data["page"] == 1
        assert data["limit"] == 20


@pytest.mark.asyncio
async def test_duplicate_session_ids_across_tables(admin_user):
    """Test 8: Session IDs existing in both interview_sessions and copilot_sessions count once and merge."""
    common_sid = uuid.uuid4()
    solo_interview_sid = uuid.uuid4()
    solo_copilot_sid = uuid.uuid4()

    t1 = datetime.datetime(2026, 10, 20, 10, 0, tzinfo=timezone.utc)
    t2 = datetime.datetime(2026, 10, 20, 11, 0, tzinfo=timezone.utc)
    t3 = datetime.datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)

    # 1. Common session in both tables
    await InterviewSessionModel.create(
        session_id=common_sid,
        timestamp=t2,
        candidate_name="Shared Candidate",
        organizer_email=admin_user.email,
        jd="JD",
        resume="Resume",
        transcript=[{"speaker": "Interviewer", "text": "Hello"}],
    )
    await CopilotSessionModel.create(
        session_id=common_sid,
        timestamp=t2,
        candidate_name="Shared Candidate",
        interviewer="Jane Interviewer",
        organizer_email=admin_user.email,
        jd="JD",
        resume="Resume",
        transcript=[{"speaker": "Interviewer", "text": "Hello"}],
        final_report={"summary": "Dossier available"},
    )

    # 2. Solo interview session
    await InterviewSessionModel.create(
        session_id=solo_interview_sid,
        timestamp=t1,
        candidate_name="Interview Solo",
        organizer_email=admin_user.email,
        jd="JD",
        resume="Resume",
        transcript=[],
    )

    # 3. Solo copilot session
    await CopilotSessionModel.create(
        session_id=solo_copilot_sid,
        timestamp=t3,
        candidate_name="Copilot Solo",
        organizer_email=admin_user.email,
        jd="JD",
        resume="Resume",
        transcript=[],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/interviews?page=1&limit=20", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        data = resp.json()

        # Exactly 3 distinct sessions, NOT 4
        assert data["total"] == 3
        assert data["total_pages"] == 1
        assert len(data["items"]) == 3

        # Verify common_sid was merged cleanly
        by_id = {it["session_id"]: it for it in data["items"]}
        assert str(common_sid) in by_id
        common_rec = by_id[str(common_sid)]
        assert common_rec["candidate_name"] == "Shared Candidate"
        assert common_rec["interviewer"] == "Jane Interviewer"
        assert common_rec.get("final_report") == {"summary": "Dossier available"}


@pytest.mark.asyncio
async def test_stable_tie_breaker_when_timestamps_match(admin_user):
    """Test 9: Deterministic ordering using timestamp descending and session_id tie-breaker."""
    same_time = datetime.datetime(2026, 10, 20, 15, 0, tzinfo=timezone.utc)
    sids = [uuid.uuid4() for _ in range(5)]

    for sid in sids:
        await InterviewSessionModel.create(
            session_id=sid,
            timestamp=same_time,
            candidate_name=f"Tie Candidate {sid}",
            organizer_email=admin_user.email,
            jd="JD",
            resume="Resume",
            transcript=[],
        )

    # Expected order: sorted by (timestamp desc, session_id desc)
    expected_order = sorted([str(s) for s in sids], reverse=True)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/interviews?page=1&limit=10", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        items = resp.json()["items"]
        actual_order = [it["session_id"] for it in items]
        assert actual_order == expected_order


@pytest.mark.asyncio
async def test_search_filtering_by_fields(admin_user):
    """Test 6 & 7: Search filtering before pagination across candidate, interviewer, session_id, and organizer."""
    target_sid = uuid.uuid4()
    t = datetime.datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)

    await InterviewSessionModel.create(
        session_id=target_sid,
        timestamp=t,
        candidate_name="Deepak Bisht",
        interviewer="Sonia Sharma",
        organizer_email="deepak.organizer@appzlogic.com",
        jd="Senior Architect",
        resume="Deepak Bisht resume text with machine learning skills",
        transcript=[],
    )
    await InterviewSessionModel.create(
        session_id=uuid.uuid4(),
        timestamp=t - timedelta(minutes=5),
        candidate_name="Alice Smith",
        interviewer="Bob Brown",
        organizer_email="other@appzlogic.com",
        jd="Frontend Engineer",
        resume="React typescript developer",
        transcript=[],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Search by candidate name
        r_cand = await client.get("/api/interviews?page=1&limit=20&search=deepak", headers=auth_headers(admin_user))
        assert r_cand.status_code == 200
        d_cand = r_cand.json()
        assert d_cand["total"] == 1
        assert d_cand["items"][0]["candidate_name"] == "Deepak Bisht"

        # Search by interviewer
        r_int = await client.get("/api/interviews?page=1&limit=20&search=sonia", headers=auth_headers(admin_user))
        assert r_int.status_code == 200
        assert r_int.json()["total"] == 1
        assert r_int.json()["items"][0]["session_id"] == str(target_sid)

        # Search by organizer email
        r_org = await client.get("/api/interviews?page=1&limit=20&search=appzlogic.com", headers=auth_headers(admin_user))
        assert r_org.status_code == 200
        assert r_org.json()["total"] == 2

        # Search by exact session_id
        r_sid = await client.get(f"/api/interviews?page=1&limit=20&search={target_sid}", headers=auth_headers(admin_user))
        assert r_sid.status_code == 200
        assert r_sid.json()["total"] == 1
        assert r_sid.json()["items"][0]["session_id"] == str(target_sid)

        # Search returning no results
        r_none = await client.get("/api/interviews?page=1&limit=20&search=nonexistentkeyword12345", headers=auth_headers(admin_user))
        assert r_none.status_code == 200
        assert r_none.json()["total"] == 0
        assert r_none.json()["total_pages"] == 0
        assert r_none.json()["items"] == []


@pytest.mark.asyncio
async def test_admin_vs_non_admin_authorization(admin_user, regular_user):
    """Test 10: Admin sees all records; regular user only sees their own organized records."""
    t = datetime.datetime(2026, 10, 20, 10, 0, tzinfo=timezone.utc)

    # 1. Session owned by regular_user
    await InterviewSessionModel.create(
        session_id=uuid.uuid4(),
        timestamp=t,
        candidate_name="User Candidate",
        organizer_email=regular_user.email,
        user_id=regular_user.id,
        jd="JD",
        resume="Resume",
        transcript=[],
    )

    # 2. Session owned by someone else
    await InterviewSessionModel.create(
        session_id=uuid.uuid4(),
        timestamp=t - timedelta(minutes=10),
        candidate_name="Other Candidate",
        organizer_email="other@appzlogic.com",
        user_id=uuid.uuid4(),
        jd="JD",
        resume="Resume",
        transcript=[],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Regular user view: sees only 1 session
        r_user = await client.get("/api/interviews?page=1&limit=20", headers=auth_headers(regular_user))
        assert r_user.status_code == 200
        d_user = r_user.json()
        assert d_user["total"] == 1
        assert d_user["items"][0]["candidate_name"] == "User Candidate"

        # Admin user view: sees all 2 sessions
        r_admin = await client.get("/api/interviews?page=1&limit=20", headers=auth_headers(admin_user))
        assert r_admin.status_code == 200
        d_admin = r_admin.json()
        assert d_admin["total"] == 2


@pytest.mark.asyncio
async def test_active_in_memory_sessions_and_ongoing_status(admin_user):
    """Test 11 & 12: Active in-memory sessions are merged into page 1 with freshest transcript."""
    active_sid = str(uuid.uuid4())
    now_iso = datetime.datetime.now(timezone.utc).isoformat()

    # Place in active in-memory sessions
    app.state.active_sessions[active_sid] = {
        "session_id": active_sid,
        "timestamp": now_iso,
        "candidate_name": "Live Candidate",
        "interviewer": "Live Interviewer",
        "organizer_email": admin_user.email,
        "organizer": admin_user.email,
        "jd": "Live JD",
        "resume": "Live Resume",
        "transcript": [{"speaker": "Interviewer", "text": "Are you ready?"}],
        "is_active": True,
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/interviews?page=1&limit=20", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert len(data["items"]) == 1
        live_item = data["items"][0]
        assert live_item["session_id"] == active_sid
        assert live_item["candidate_name"] == "Live Candidate"
        assert len(live_item["transcript"]) == 1


@pytest.mark.asyncio
async def test_backward_compatibility_unpaginated_raw_array(admin_user):
    """Test 13: Calling GET /api/interviews without page returns a flat JSON array for legacy callers."""
    for i in range(3):
        await InterviewSessionModel.create(
            session_id=uuid.uuid4(),
            timestamp=datetime.datetime(2026, 10, 20, 10, i, tzinfo=timezone.utc),
            candidate_name=f"Legacy {i}",
            organizer_email=admin_user.email,
            user_id=admin_user.id,
            jd="JD",
            resume="Resume",
            transcript=[],
        )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/interviews", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        data = resp.json()

        # Verified backward compatibility: flat array is returned, NOT a dictionary envelope
        assert isinstance(data, list)
        assert len(data) == 3
        assert "session_id" in data[0]


@pytest.mark.asyncio
async def test_database_level_pagination_verification(admin_user, monkeypatch):
    """
    Test 14: Verifiable evidence that pagination happens at database level:
    load_sessions_by_ids is called with ONLY 20 IDs for page 1, NOT all 50 historical IDs.
    """
    base_time = datetime.datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    for i in range(50):
        await InterviewSessionModel.create(
            session_id=uuid.uuid4(),
            timestamp=base_time + timedelta(minutes=i),
            candidate_name=f"Candidate {i}",
            organizer_email=admin_user.email,
            user_id=admin_user.id,
            jd="JD",
            resume="Resume",
            transcript=[],
        )

    from services.interview.src.repositories.postgres_repository import PostgresInterviewRepository

    original_load = PostgresInterviewRepository.load_sessions_by_ids
    captured_load_ids = []

    async def spy_load_sessions_by_ids(self, session_ids):
        captured_load_ids.extend(session_ids)
        return await original_load(self, session_ids)

    monkeypatch.setattr(PostgresInterviewRepository, "load_sessions_by_ids", spy_load_sessions_by_ids)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/interviews?page=1&limit=20", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        # Verifiable proof: load_sessions_by_ids was asked to load ONLY 20 full payloads, not 50!
        assert len(captured_load_ids) == 20


@pytest.mark.asyncio
async def test_database_level_query_limit_and_offset(admin_user, monkeypatch):
    """
    Test 15: Verifies that query_unified_page executes SQL LIMIT and OFFSET directly in the database,
    and returns only the requested slice (e.g. limit=20, offset=80 for page 5).
    """
    base_time = datetime.datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
    for i in range(100):
        if i % 2 == 0:
            await InterviewSessionModel.create(
                session_id=uuid.uuid4(),
                timestamp=base_time + timedelta(minutes=i),
                candidate_name=f"Candidate {i}",
                organizer_email=admin_user.email,
                user_id=admin_user.id,
                jd="JD",
                resume="Resume",
                transcript=[],
            )
        else:
            await CopilotSessionModel.create(
                session_id=uuid.uuid4(),
                timestamp=base_time + timedelta(minutes=i),
                candidate_name=f"Copilot Candidate {i}",
                organizer_email=admin_user.email,
                user_id=admin_user.id,
                jd="JD",
                resume="Resume",
                transcript=[],
            )

    from services.interview.src.repositories.postgres_repository import PostgresInterviewRepository

    original_query = PostgresInterviewRepository.query_unified_page
    captured_calls = []

    async def spy_query_unified_page(self, **kwargs):
        captured_calls.append(kwargs)
        return await original_query(self, **kwargs)

    monkeypatch.setattr(PostgresInterviewRepository, "query_unified_page", spy_query_unified_page)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Request Page 5 with Limit 20 (Offset should be 80)
        resp = await client.get("/api/interviews?page=5&limit=20", headers=auth_headers(admin_user))
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 100
        assert data["page"] == 5
        assert data["limit"] == 20
        assert data["total_pages"] == 5
        assert len(data["items"]) == 20

        # Verify that query_unified_page received limit=20, offset=80
        assert len(captured_calls) >= 1
        page_call = captured_calls[0]
        assert page_call["limit"] == 20
        assert page_call["offset"] == 80

