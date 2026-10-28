"""
Unit Test Suite: Total Cost Per Meeting and Period Consumption Alignment
=========================================================================
Covers:
1. Basic meeting cost accumulation.
2. Meeting spanning a date boundary (lifetime meeting cost vs. period cost).
3. Isolation across separate meetings.
4. Repeated calls and retries for the same stage counted cleanly.
5. Empty meeting returns zero without fabrication.
6. Small positive costs survive aggregation and serialization.
7. Summary versus meeting totals reconciliation and semantics.
8. Regression coverage for pagination and detail consistency.
"""

import uuid
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import pytest
import pytest_asyncio
from tortoise import Tortoise

from services.copilot.src.models.copilot import (
    CopilotSessionModel,
    CopilotLLMUsageRecordModel,
)
from services.copilot.src.services.dashboard_service import CopilotDashboardUsageService


@pytest_asyncio.fixture
async def db_session():
    """Initializes in-memory SQLite Tortoise ORM for meeting cost tests."""
    await Tortoise.init(
        db_url="sqlite://:memory:",
        modules={"models": ["services.copilot.src.models.copilot"]},
    )
    await Tortoise.generate_schemas()
    yield
    await Tortoise.close_connections()


# ---------------------------------------------------------------------------
# Test 1: Basic meeting cost
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_01_basic_meeting_cost(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await CopilotSessionModel.create(
        session_id=sid,
        jd="Software Engineer",
        resume="Sample Resume",
        timestamp=now,
        meeting_started_at=now,
        meeting_duration_seconds=600,
    )

    # Three usage records: $0.001000, $0.002000, $0.003000
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="unified_qa",
        model="deepseek-chat",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        cost_usd=Decimal("0.001000"),
        created_at=now,
    )
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="role_identifier",
        model="deepseek-chat",
        prompt_tokens=200,
        completion_tokens=100,
        total_tokens=300,
        cost_usd=Decimal("0.002000"),
        created_at=now,
    )
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="final_evaluation",
        model="deepseek-chat",
        prompt_tokens=300,
        completion_tokens=150,
        total_tokens=450,
        cost_usd=Decimal("0.003000"),
        created_at=now,
    )

    result = await service.get_session_usage_list(preset="all_time")
    assert result["total"] == 1
    item = result["items"][0]

    # Expected lifetime meeting cost: $0.006000
    assert item["total_meeting_cost_usd"] == pytest.approx(0.006000, rel=1e-6)
    assert item["total_cost_usd"] == pytest.approx(0.006000, rel=1e-6)
    assert item["period_cost_usd"] == pytest.approx(0.006000, rel=1e-6)
    assert item["total_tokens"] == 900
    assert item["llm_call_count"] == 3


# ---------------------------------------------------------------------------
# Test 2: Meeting spanning a date boundary
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_02_meeting_spanning_date_boundary(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()

    dt_oct_20 = datetime(2026, 10, 20, 23, 45, tzinfo=timezone.utc)
    dt_oct_21 = datetime(2026, 10, 21, 0, 15, tzinfo=timezone.utc)

    await CopilotSessionModel.create(
        session_id=sid,
        jd="JD Text",
        resume="Resume Text",
        timestamp=dt_oct_20,
        meeting_started_at=dt_oct_20,
        meeting_duration_seconds=2400,
    )

    # Oct 20: $0.004000
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="precompiler",
        model="deepseek-chat",
        prompt_tokens=400,
        completion_tokens=100,
        total_tokens=500,
        cost_usd=Decimal("0.004000"),
        created_at=dt_oct_20,
    )

    # Oct 21: $0.006000
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="final_evaluation",
        model="deepseek-chat",
        prompt_tokens=600,
        completion_tokens=200,
        total_tokens=800,
        cost_usd=Decimal("0.006000"),
        created_at=dt_oct_21,
    )

    # Query filtered specifically to Oct 21
    result_oct_21 = await service.get_session_usage_list(
        start_date="2026-10-21",
        end_date="2026-10-21",
        timezone_str="UTC",
    )

    assert result_oct_21["total"] == 1
    item = result_oct_21["items"][0]

    # Lifetime meeting cost must be $0.010000
    assert item["total_meeting_cost_usd"] == pytest.approx(0.010000, rel=1e-6)
    assert item["total_cost_usd"] == pytest.approx(0.010000, rel=1e-6)

    # Consumption during Oct 21 must be $0.006000
    assert item["period_cost_usd"] == pytest.approx(0.006000, rel=1e-6)
    assert item["period_tokens"] == 800
    assert item["period_llm_call_count"] == 1


# ---------------------------------------------------------------------------
# Test 3: Separate meetings isolation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_03_separate_meetings(db_session):
    service = CopilotDashboardUsageService()
    sid1 = uuid.uuid4()
    sid2 = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await CopilotSessionModel.create(session_id=sid1, jd="JD 1", resume="Resume 1", timestamp=now)
    await CopilotSessionModel.create(session_id=sid2, jd="JD 2", resume="Resume 2", timestamp=now + timedelta(minutes=1))

    # Meeting 1: $0.050000
    await CopilotLLMUsageRecordModel.create(
        session_id=sid1,
        stage="unified_qa",
        model="deepseek-chat",
        total_tokens=500,
        cost_usd=Decimal("0.050000"),
        created_at=now,
    )

    # Meeting 2: $0.020000
    await CopilotLLMUsageRecordModel.create(
        session_id=sid2,
        stage="unified_qa",
        model="llama-3.3-70b-versatile",
        total_tokens=200,
        cost_usd=Decimal("0.020000"),
        created_at=now,
    )

    result = await service.get_session_usage_list(preset="all_time")
    items_by_id = {it["session_id"]: it for it in result["items"]}

    assert items_by_id[str(sid1)]["total_meeting_cost_usd"] == pytest.approx(0.050000, rel=1e-6)
    assert items_by_id[str(sid2)]["total_meeting_cost_usd"] == pytest.approx(0.020000, rel=1e-6)


# ---------------------------------------------------------------------------
# Test 4: Repeated calls and retries for same stage
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_04_repeated_calls_and_retries(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await CopilotSessionModel.create(session_id=sid, jd="JD Retries", resume="Resume Retries", timestamp=now)

    # 3 distinct retry calls for the assistance stage
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="assistance",
        call_identifier="attempt_1",
        model="llama-3.1-8b-instant",
        total_tokens=100,
        cost_usd=Decimal("0.000050"),
        created_at=now,
    )
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="assistance",
        call_identifier="attempt_2",
        model="llama-3.1-8b-instant",
        total_tokens=100,
        cost_usd=Decimal("0.000050"),
        created_at=now + timedelta(seconds=1),
    )
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="assistance",
        call_identifier="attempt_3",
        model="llama-3.1-8b-instant",
        total_tokens=120,
        cost_usd=Decimal("0.000060"),
        created_at=now + timedelta(seconds=2),
    )

    result = await service.get_session_usage_list(preset="all_time")
    item = result["items"][0]

    assert item["llm_call_count"] == 3
    assert item["total_tokens"] == 320
    assert item["total_meeting_cost_usd"] == pytest.approx(0.000160, rel=1e-6)


# ---------------------------------------------------------------------------
# Test 5: Empty meeting
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_05_empty_meeting(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await CopilotSessionModel.create(
        session_id=sid,
        jd="JD Empty",
        resume="Resume Empty",
        timestamp=now,
        meeting_started_at=now,
        meeting_duration_seconds=120,
    )

    result = await service.get_session_usage_list(preset="all_time")
    assert result["total"] == 1
    item = result["items"][0]

    assert item["total_meeting_cost_usd"] == 0.0
    assert item["total_cost_usd"] == 0.0
    assert item["period_cost_usd"] == 0.0
    assert item["total_tokens"] == 0
    assert item["llm_call_count"] == 0


# ---------------------------------------------------------------------------
# Test 6: Small costs
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_06_small_costs(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await CopilotSessionModel.create(session_id=sid, jd="JD Small", resume="Resume Small", timestamp=now)

    # 1 microdollar cost ($0.000001)
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="unified_qa",
        model="deepseek-flash",
        total_tokens=15,
        cost_usd=Decimal("0.000001"),
        created_at=now,
    )

    result = await service.get_session_usage_list(preset="all_time")
    item = result["items"][0]

    assert item["total_meeting_cost_usd"] == 0.000001
    assert item["total_cost_usd"] == 0.000001


# ---------------------------------------------------------------------------
# Test 7: Summary versus meeting totals
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_07_summary_versus_meeting_totals(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()

    t_past = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
    t_recent = datetime(2026, 10, 27, 10, 0, tzinfo=timezone.utc)

    await CopilotSessionModel.create(session_id=sid, jd="JD Past", resume="Resume Past", timestamp=t_recent)

    # Old call on Sept 1: $1.00
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="role_identifier",
        model="deepseek-chat",
        total_tokens=1000,
        cost_usd=Decimal("1.000000"),
        created_at=t_past,
    )

    # Recent call on Oct 27: $0.25
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="final_evaluation",
        model="deepseek-chat",
        total_tokens=250,
        cost_usd=Decimal("0.250000"),
        created_at=t_recent,
    )

    # Query for today only (Oct 27)
    summary_today = await service.get_usage_summary(
        start_date="2026-10-27",
        end_date="2026-10-27",
        timezone_str="UTC",
    )
    session_list_today = await service.get_session_usage_list(
        start_date="2026-10-27",
        end_date="2026-10-27",
        timezone_str="UTC",
    )

    # Period aggregate consumption represents ONLY the selected window ($0.25)
    assert summary_today["total_cost_usd"] == pytest.approx(0.25, rel=1e-6)

    # The meeting row displays its true lifetime cost ($1.25) and its period consumption ($0.25)
    meeting_row = session_list_today["items"][0]
    assert meeting_row["total_meeting_cost_usd"] == pytest.approx(1.25, rel=1e-6)
    assert meeting_row["period_cost_usd"] == pytest.approx(0.25, rel=1e-6)


# ---------------------------------------------------------------------------
# Test 8: Regression (Pagination & Detail Reconciliation)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_08_regression_pagination_and_detail(db_session):
    service = CopilotDashboardUsageService()
    now = datetime.now(timezone.utc)

    # Create 3 sessions
    sids = [uuid.uuid4() for _ in range(3)]
    for idx, sid in enumerate(sids):
        await CopilotSessionModel.create(
            session_id=sid,
            jd=f"JD {idx}",
            resume=f"Resume {idx}",
            timestamp=now - timedelta(minutes=idx),
        )
        await CopilotLLMUsageRecordModel.create(
            session_id=sid,
            stage="precompiler",
            model="deepseek-chat",
            total_tokens=100 * (idx + 1),
            cost_usd=Decimal(f"0.0{idx + 1}0000"),
            created_at=now,
        )

    # Check pagination: page 1 with limit 2
    p1 = await service.get_session_usage_list(page=1, limit=2, preset="all_time")
    assert p1["total"] == 3
    assert p1["total_pages"] == 2
    assert len(p1["items"]) == 2

    # Check session detail matches row
    detail = await service.get_session_usage_detail(sids[0])
    assert detail is not None
    assert detail["session_id"] == str(sids[0])
    assert detail["total_meeting_cost_usd"] == pytest.approx(0.010000, rel=1e-6)
    assert detail["total_cost_usd"] == pytest.approx(0.010000, rel=1e-6)
    assert detail["total_tokens"] == 100
    assert len(detail["calls"]) == 1
