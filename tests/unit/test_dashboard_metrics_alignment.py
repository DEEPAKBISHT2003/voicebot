"""
Unit Test Suite for Phase 3: Dashboard Consumption, Token, and Call Metrics Alignment.
======================================================================================
Tests:
1. Multiple-provider total consumption:
   - DeepSeek cost: $0.50, Groq cost: $0.20 -> Total estimated: $0.70.
   - DeepSeek consumption ($0.50) and Groq consumption ($0.20) exposed and reconciled.
   - Legacy balance_consumed_usd preserved for API compatibility ($0.50).
2. Token aggregation across multiple providers:
   - Tokens sum across providers without double-counting cached tokens.
3. Call counts across providers:
   - Total LLM calls include all providers, DeepSeek/Groq calls are provider-specific.
   - Sessions are not conflated with calls.
4. Consistent date range scoping:
   - Records outside date range are excluded from total cost, tokens, and call counts.
5. Empty reporting scope:
   - Returns zero-valued metrics gracefully.
6. No double counting:
   - Records contribute to totals exactly once.
7. API Compatibility:
   - Response retains expected schema and types for all consumers.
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
    """Initializes in-memory SQLite Tortoise ORM for Phase 3 tests."""
    await Tortoise.init(
        db_url="sqlite://:memory:",
        modules={"models": ["services.copilot.src.models.copilot"]},
    )
    await Tortoise.generate_schemas()
    yield
    await Tortoise.close_connections()


# ---------------------------------------------------------------------------
# Test 1: Multiple-provider total consumption & reconciliation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_01_multiple_provider_total_consumption(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await CopilotSessionModel.create(
        session_id=sid,
        jd="Backend Lead",
        resume="Python Expert",
        meeting_started_at=now - timedelta(minutes=30),
        meeting_duration_seconds=1800,
    )

    # DeepSeek call: $0.50
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="unified_qa",
        model="deepseek-v4-flash",
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
        cache_hit_tokens=600,
        cache_miss_tokens=400,
        cost_usd=Decimal("0.500000"),
        created_at=now,
    )

    # Groq call: $0.20
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="role_identifier",
        model="llama-3.3-70b-versatile",
        prompt_tokens=800,
        completion_tokens=300,
        total_tokens=1100,
        cache_hit_tokens=0,
        cache_miss_tokens=800,
        cost_usd=Decimal("0.200000"),
        created_at=now,
    )

    summary = await service.get_usage_summary(preset="today")

    # A. Total consumption sums all providers: 0.50 + 0.20 = 0.70
    assert summary["total_cost_usd"] == pytest.approx(0.70, rel=1e-6)

    # B. DeepSeek consumption isolates DeepSeek: 0.50
    assert summary["deepseek_cost_usd"] == pytest.approx(0.50, rel=1e-6)

    # C. Backward compatibility: balance_consumed_usd matches DeepSeek cost
    assert summary["balance_consumed_usd"] == pytest.approx(0.50, rel=1e-6)

    # D. Groq consumption isolates Groq: 0.20
    assert summary["groq_cost_usd"] == pytest.approx(0.20, rel=1e-6)

    # E. Reconciliation: provider subtotals sum to total
    subtotal = summary["deepseek_cost_usd"] + summary["groq_cost_usd"] + summary["other_cost_usd"]
    assert subtotal == pytest.approx(summary["total_cost_usd"], rel=1e-6)


# ---------------------------------------------------------------------------
# Test 2: Token aggregation across providers without double-counting
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_02_token_aggregation_across_providers(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    # DeepSeek: 1000 prompt (600 hit, 400 miss), 200 completion, 1200 total
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="assistance",
        model="deepseek-chat",
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
        cache_hit_tokens=600,
        cache_miss_tokens=400,
        cost_usd=Decimal("0.050000"),
        created_at=now,
    )

    # Groq: 800 prompt, 300 completion, 1100 total
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="role_identifier",
        model="llama-3.1-8b-instant",
        prompt_tokens=800,
        completion_tokens=300,
        total_tokens=1100,
        cache_hit_tokens=0,
        cache_miss_tokens=800,
        cost_usd=Decimal("0.010000"),
        created_at=now,
    )

    summary = await service.get_usage_summary(preset="today")

    # All-provider tokens
    assert summary["total_tokens"] == 2300  # 1200 + 1100
    assert summary["prompt_tokens"] == 1800  # 1000 + 800
    assert summary["completion_tokens"] == 500  # 200 + 300
    assert summary["cache_hit_tokens"] == 600
    assert summary["cache_miss_tokens"] == 1200  # 400 + 800

    # DeepSeek provider tokens
    assert summary["deepseek_prompt_tokens"] == 1000
    assert summary["deepseek_completion_tokens"] == 200
    assert summary["deepseek_cache_hit_tokens"] == 600
    assert summary["deepseek_cache_miss_tokens"] == 400

    # Groq provider tokens
    assert summary["groq_prompt_tokens"] == 800
    assert summary["groq_completion_tokens"] == 300
    assert summary["groq_total_tokens"] == 1100


# ---------------------------------------------------------------------------
# Test 3: LLM call counts distinguish total vs provider-specific
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_03_llm_call_counts_distinction(db_session):
    service = CopilotDashboardUsageService()
    sid1 = uuid.uuid4()
    sid2 = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await CopilotSessionModel.create(session_id=sid1, jd="JD1", resume="R1", meeting_started_at=now)
    await CopilotSessionModel.create(session_id=sid2, jd="JD2", resume="R2", meeting_started_at=now)

    # 3 DeepSeek calls
    for i in range(3):
        await CopilotLLMUsageRecordModel.create(
            session_id=sid1,
            stage=f"stage_ds_{i}",
            model="deepseek-v4-flash",
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            cost_usd=Decimal("0.001000"),
            created_at=now,
        )

    # 2 Groq calls
    for i in range(2):
        await CopilotLLMUsageRecordModel.create(
            session_id=sid2,
            stage=f"stage_groq_{i}",
            model="llama-3.3-70b-versatile",
            prompt_tokens=200,
            completion_tokens=80,
            total_tokens=280,
            cost_usd=Decimal("0.002000"),
            created_at=now,
        )

    summary = await service.get_usage_summary(preset="today")

    # Calls vs Sessions distinction
    assert summary["total_llm_calls"] == 5
    assert summary["deepseek_llm_calls"] == 3
    assert summary["groq_llm_calls"] == 2
    assert summary["total_sessions"] == 2
    assert summary["sessions_with_usage"] == 2


# ---------------------------------------------------------------------------
# Test 4: Consistent date range scoping
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_04_consistent_date_range_scoping(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    # Record 1: Inside today's date range
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="unified_qa",
        model="deepseek-v4-flash",
        prompt_tokens=500,
        completion_tokens=100,
        total_tokens=600,
        cost_usd=Decimal("0.300000"),
        created_at=now,
    )

    # Record 2: 10 days ago (outside today or last_7_days)
    old_time = now - timedelta(days=10)
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="unified_qa",
        model="llama-3.3-70b-versatile",
        prompt_tokens=1500,
        completion_tokens=300,
        total_tokens=1800,
        cost_usd=Decimal("0.800000"),
        created_at=old_time,
    )

    # Query with preset "last_7_days"
    summary_7d = await service.get_usage_summary(preset="last_7_days")
    assert summary_7d["total_cost_usd"] == pytest.approx(0.30, rel=1e-6)
    assert summary_7d["total_tokens"] == 600
    assert summary_7d["total_llm_calls"] == 1

    # Query with preset "all_time"
    summary_all = await service.get_usage_summary(preset="all_time")
    assert summary_all["total_cost_usd"] == pytest.approx(1.10, rel=1e-6)
    assert summary_all["total_tokens"] == 2400
    assert summary_all["total_llm_calls"] == 2


# ---------------------------------------------------------------------------
# Test 5: Empty usage records return safe zero values
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_05_empty_usage_records_return_zero_values(db_session):
    service = CopilotDashboardUsageService()
    summary = await service.get_usage_summary(preset="today")

    assert summary["total_cost_usd"] == 0.0
    assert summary["balance_consumed_usd"] == 0.0
    assert summary["deepseek_cost_usd"] == 0.0
    assert summary["groq_cost_usd"] == 0.0
    assert summary["other_cost_usd"] == 0.0
    assert summary["total_tokens"] == 0
    assert summary["prompt_tokens"] == 0
    assert summary["completion_tokens"] == 0
    assert summary["total_llm_calls"] == 0
    assert summary["deepseek_llm_calls"] == 0
    assert summary["groq_llm_calls"] == 0
    assert summary["stage_breakdown"] == []


# ---------------------------------------------------------------------------
# Test 6: No double counting from session joins
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_06_no_double_counting(db_session):
    service = CopilotDashboardUsageService()
    sid = uuid.uuid4()
    now = datetime.now(timezone.utc)

    session = await CopilotSessionModel.create(
        session_id=sid,
        jd="JD",
        resume="Resume",
        meeting_started_at=now,
        meeting_duration_seconds=900,
    )

    # Two distinct calls in same session
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="call_1",
        model="deepseek-v4-flash",
        prompt_tokens=400,
        completion_tokens=100,
        total_tokens=500,
        cost_usd=Decimal("0.100000"),
        created_at=now,
    )
    await CopilotLLMUsageRecordModel.create(
        session_id=sid,
        stage="call_2",
        model="deepseek-v4-flash",
        prompt_tokens=600,
        completion_tokens=200,
        total_tokens=800,
        cost_usd=Decimal("0.150000"),
        created_at=now,
    )

    # 1. Check summary
    summary = await service.get_usage_summary(preset="all_time")
    assert summary["total_cost_usd"] == pytest.approx(0.25, rel=1e-6)
    assert summary["total_tokens"] == 1300
    assert summary["total_llm_calls"] == 2
    assert summary["total_sessions"] == 1

    # 2. Check session list rollup matches exactly
    session_list = await service.get_session_usage_list(preset="all_time")
    assert session_list["total"] == 1
    item = session_list["items"][0]
    assert item["total_cost_usd"] == pytest.approx(0.25, rel=1e-6)
    assert item["total_tokens"] == 1300
    assert item["llm_call_count"] == 2


# ---------------------------------------------------------------------------
# Test 7: API response compatibility
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_07_api_compatibility_fields(db_session):
    service = CopilotDashboardUsageService()
    summary = await service.get_usage_summary()

    expected_keys = [
        "total_cost_usd",
        "balance_consumed_usd",
        "deepseek_cost_usd",
        "groq_cost_usd",
        "other_cost_usd",
        "total_tokens",
        "prompt_tokens",
        "completion_tokens",
        "cache_hit_tokens",
        "cache_miss_tokens",
        "total_llm_calls",
        "deepseek_llm_calls",
        "groq_llm_calls",
        "total_meeting_duration_seconds",
        "total_meeting_duration_minutes",
        "total_sessions",
        "sessions_with_usage",
        "stage_breakdown",
        "cost_accounting_status",
    ]
    for key in expected_keys:
        assert key in summary, f"Expected key '{key}' missing from summary response"
        assert isinstance(summary[key], (int, float, str, list))
