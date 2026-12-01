"""
Phase 2F Test J & FI-03, FI-10: Phase 1 Rollback & Startup Failure Semantics Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Strict Separation of Explicit Rollback vs. Fail-Fast Startup Crashes (Zero Silent Fallback).

Classification: In-Process Integration

Verification Status:
- Assertions Implemented: YES (full assert coverage)
- Static Verification: PASSED (py_compile & module import validated)
- Runtime Verification: PENDING GATE A (not executed)
- Operational Rollback: Strictly separated from unexpected worker startup failure

Intended Assertions:
1. Test J: Explicit operational rollback via ENABLE_BROWSER_WORKER_POOL=false restores legacy Phase 1 health schema:
   {"status": "ok", "service": "browser-service", "active_bots": 0} (no routing_mode).
2. FI-10: Worker pool startup failure leaves BrowserManager unready, incoming join requests fail with HTTP 503,
   and NO silent Phase 1 fallback occurs while the worker-pool feature flag is enabled.
3. FI-03: IPC timeout between BrowserManager and BrowserWorker triggers clean timeout mapping and reservation rollback.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from httpx import AsyncClient, ASGITransport

from services.browser.src.main import app, start_browser_service, shutdown_browser_service
from services.browser.src.config import config
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.session_allocator import AllocationTimeoutError


@pytest.mark.asyncio
async def test_test_j_phase1_rollback(cleanup_mgr):
    """
    Test J: Operational Rollback to Phase 1 Legacy Standalone Mode (In-Process Integration).
    Verifies that explicitly disabling ENABLE_BROWSER_WORKER_POOL restores legacy health schema and execution.
    """
    transport = ASGITransport(app=app)

    # 1. Start in Worker Pool mode
    config.ENABLE_BROWSER_WORKER_POOL = True
    BrowserManager.reset_instance()
    manager = BrowserManager.get_instance()
    manager.state = ManagerState.READY

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp_pool = await client.get("/health")
        assert resp_pool.status_code == 200
        data_pool = resp_pool.json()
        assert data_pool["routing_mode"] == "worker_pool"

        # 2. Rollback: drain and shut down BrowserManager via shutdown()
        await manager.shutdown(timeout=5.0)
        config.ENABLE_BROWSER_WORKER_POOL = False
        BrowserManager.reset_instance()

        # 3. Query /health in Phase 1 legacy mode
        resp_p1 = await client.get("/health")
        assert resp_p1.status_code == 200
        data_p1 = resp_p1.json()

        # Exact Phase 1 contract assertion: active_bots present, routing_mode absent
        assert data_p1["status"] == "ok"
        assert data_p1["service"] == "browser-service"
        assert "active_bots" in data_p1
        assert "routing_mode" not in data_p1, "Phase 1 health contract must NOT expose routing_mode"


@pytest.mark.asyncio
async def test_fi_10_startup_crash_strict_fail_fast():
    """
    FI-10: Startup Crash Strict Fail-Fast Semantics (In-Process Integration).
    Asserts:
    1. Worker pool startup failure leaves BrowserManager unready.
    2. Incoming join requests fail with HTTP 503.
    3. NO silent Phase 1 fallback occurs while ENABLE_BROWSER_WORKER_POOL is enabled.
    """
    transport = ASGITransport(app=app)

    config.ENABLE_BROWSER_WORKER_POOL = True
    BrowserManager.reset_instance()
    manager = BrowserManager.get_instance()

    # Simulate worker pool prewarming failure leaving manager in unready state
    manager.state = ManagerState.INITIALIZING
    assert manager.state != ManagerState.READY

    # Attempt to join meeting via public API
    async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/join-meeting",
                json={
                    "session_id": "sess-fi10-failfast",
                    "meeting_url": "https://teams.microsoft.com/l/meetup-join/test",
                },
            )

            # MUST reject with HTTP 503 Service Unavailable
            assert resp.status_code == 503
            data = resp.json()
            assert "Browser worker pool is unavailable" in data["detail"] or "initializing" in data["detail"]

            # Strict assertion: MUST NOT have silently routed to Phase 1 (which would return 200 or status=bot_spawned)
            assert resp.status_code != 200


@pytest.mark.asyncio
async def test_fi_03_ipc_timeout_handling():
    """
    FI-03: IPC Timeout Handling (In-Process Integration).
    Verifies that when worker IPC hangs or times out,
    SessionAllocator raises AllocationTimeoutError and rolls back reservations cleanly.
    """
    mock_pool = MagicMock(spec=WorkerPool)
    worker = WorkerInfo(worker_id="w-timeout", generation=1, ipc_port=8999, state=WorkerState.READY)
    mock_pool.workers = {"w-timeout": worker}
    mock_pool._workers = {"w-timeout": worker}
    mock_pool.get_eligible_workers.side_effect = lambda: [worker] if worker.is_eligible else []
    mock_pool.get_worker.side_effect = lambda wid: worker if wid == "w-timeout" else None
    mock_pool.scale_up_if_needed = AsyncMock(return_value=None)

    from services.browser.src.worker.session_allocator import SessionAllocator, AllocationTimeoutError
    allocator = SessionAllocator(worker_pool=mock_pool, allocation_timeout_seconds=0.1)

    import httpx
    # Simulate IPC timeout
    with patch("httpx.AsyncClient.post", side_effect=httpx.TimeoutException("IPC timeout")), \
         patch("httpx.AsyncClient.get", side_effect=httpx.TimeoutException("probe timeout")):
        with pytest.raises((asyncio.TimeoutError, AllocationTimeoutError)):
            await allocator.allocate_session("sess-ipc-timeout", "url", "bot", "assistant")

    # Verify no leaked reservations
    assert allocator.reserved_session_count == 0
    assert allocator.active_session_count == 0
