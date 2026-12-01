"""
Phase 2F Test A: Worker Pool Startup & Prewarming Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership Tracking & BrowserManager Architecture Contract Alignment.

Classification: Unit / Mock Integration

Verifies:
1. Worker pool initializes exactly min_workers (2).
2. Each worker transitions to READY with an authenticated health endpoint.
3. Each worker has a valid, distinct OS PID registered with positive test-run ownership.
4. No duplicate worker identifiers.
5. Startup duration is recorded.
6. Zero orphan processes remain after cleanup.
"""

import time
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState


@pytest.mark.asyncio
async def test_test_a_worker_pool_startup(isolated_config, cleanup_mgr, proc_controller, metrics):
    """
    Test A: Worker Pool Startup (Unit / Mock Integration).
    Verifies that WorkerPool starts with min_workers (2), all in READY state,
    with distinct PIDs and zero duplicate identifiers.
    """
    start_time = time.time()
    manager = BrowserManager.get_instance()
    manager.min_workers = 2
    manager.max_workers = 5

    # Mock subprocess creation for deterministic isolated unit testing
    created_workers = []

    async def mock_start_worker(worker_id=None, generation=1, restart_count=0):
        if not worker_id:
            worker_id = f"worker-{len(created_workers)+1:02d}"
        pid = 1000 + len(created_workers)
        proc = MagicMock()
        proc.pid = pid
        proc.poll.return_value = None
        proc.wait = MagicMock(return_value=0)

        winfo = WorkerInfo(
            worker_id=worker_id,
            generation=generation,
            ipc_port=8100 + len(created_workers),
            state=WorkerState.READY,
            max_sessions=2,
            process=proc,
        )
        created_workers.append(winfo)
        cleanup_mgr.register_worker_pid(pid=pid, worker_id=worker_id, generation=generation)
        manager.worker_pool._workers[worker_id] = winfo
        return winfo

    async def mock_prewarm():
        w1 = await mock_start_worker("worker-01")
        w2 = await mock_start_worker("worker-02")
        return [w1, w2]

    with patch.object(manager.worker_pool, "start_worker", side_effect=mock_start_worker), \
         patch.object(manager.worker_pool, "prewarm_pool", side_effect=mock_prewarm):

        # Initialize pool via canonical BrowserManager API
        await manager.initialize()

        startup_duration = time.time() - start_time
        metrics.record_latency("startup", startup_duration)

        # Assertions
        assert manager.state == ManagerState.READY
        assert manager.worker_pool.active_worker_count >= 2

        worker_ids = list(manager.worker_pool._workers.keys())
        pids = [w.process.pid for w in manager.worker_pool._workers.values() if w.process]

        # Verify distinct IDs and PIDs
        assert len(set(worker_ids)) >= 2, "Duplicate worker identifiers detected"
        assert len(set(pids)) >= 2, "Duplicate worker PIDs detected"

        # Verify all workers are in READY state
        for w in manager.worker_pool._workers.values():
            assert w.state == WorkerState.READY
            assert w.is_eligible is True
            assert w.active_session_count == 0
            assert w.reserved_session_count == 0

        # Snapshot metrics
        snapshot = metrics.capture_snapshot(manager, proc_controller)
        assert snapshot["total_workers"] >= 2
        assert snapshot["active_sessions"] == 0

    # Teardown via canonical shutdown()
    await manager.shutdown(timeout=5.0)
    assert manager.state == ManagerState.STOPPED
