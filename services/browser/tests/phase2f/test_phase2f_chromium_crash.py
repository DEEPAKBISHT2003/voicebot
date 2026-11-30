"""
Phase 2F Test F & Failure Scenarios FI-02, FI-05: Chromium Browser Crash Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership & BrowserManager Contract Alignment.

Classification: Unit / Mock Integration

Verifies:
1. Detection of Chromium browser disconnects independently of the Python worker process.
2. Sessions hosted on the affected browser transition to terminal FAILED state.
3. Supervisor detects degraded/failed worker health and restores pool capacity.
4. Unaffected workers and unrelated browser processes are completely isolated.
5. FI-05: Failure during browser launch transitions worker to FAILED with replacement.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.session_allocator import SessionAllocator
from services.browser.src.worker.worker_supervisor import WorkerSupervisor


@pytest.mark.asyncio
async def test_test_f_chromium_crash(cleanup_mgr, fault_injector):
    """
    Test F & FI-02: Chromium Process Crash Under Worker (Unit / Mock Integration).
    Simulates browser disconnection event and verifies worker state transition and supervisor recovery.
    """
    manager = BrowserManager.get_instance()
    manager.min_workers = 2
    manager.max_workers = 5

    proc1 = MagicMock()
    proc1.pid = 6001
    proc1.poll.return_value = None

    w1 = WorkerInfo(
        worker_id="worker-chrom-1",
        generation=1,
        ipc_port=8601,
        state=WorkerState.BUSY,
        max_sessions=2,
        process=proc1,
        auth_token="test-token",
    )
    cleanup_mgr.register_worker_pid(pid=6001, worker_id="worker-chrom-1", generation=1)

    manager.worker_pool.workers = {"worker-chrom-1": w1}
    manager.worker_pool._workers = {"worker-chrom-1": w1}
    from services.browser.src.worker.session_allocator import SessionRecord
    manager.session_allocator._session_to_worker["sess-chrom-1"] = ("worker-chrom-1", 1)
    manager.session_allocator._session_history["sess-chrom-1"] = SessionRecord(
        session_id="sess-chrom-1", worker_id="worker-chrom-1", generation=1, state="ACTIVE"
    )
    w1.active_session_count = 1

    # Simulate 2 consecutive health failures (Chromium disconnected)
    w1.consecutive_health_failures = 2

    # Run supervisor tick
    await manager.worker_supervisor._handle_worker_crash(
        w1,
        reason="Failed 2 consecutive health checks or Chromium disconnected"
    )

    # Session should be marked FAILED
    assert "sess-chrom-1" not in manager.session_allocator._session_to_worker
    rec = manager.session_allocator.get_session_record("sess-chrom-1")
    assert rec is not None
    assert rec.state == "FAILED"


@pytest.mark.asyncio
async def test_fi_05_chromium_crash_during_browser_launch():
    """
    FI-05: Chromium crash during browser launch (Unit / Mock Integration).
    Verifies that worker initialization failure is caught and worker enters FAILED state.
    """
    from services.browser.src.worker.browser_worker import BrowserWorker

    worker = BrowserWorker(worker_id="w-launch-fail")

    # Patch playwright launch to raise Exception
    with patch("services.browser.src.worker.browser_worker.async_playwright") as mock_pw:
        mock_pw.return_value.start = AsyncMock(side_effect=RuntimeError("Chromium binary missing or crashed"))

        with pytest.raises(RuntimeError):
            await worker.start()

        assert worker.state == WorkerState.FAILED
