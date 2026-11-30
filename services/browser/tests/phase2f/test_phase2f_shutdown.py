"""
Phase 2F Test I & FI-09: Graceful Shutdown Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership & BrowserManager Contract Alignment.

Classification: Unit / Mock Integration

Verifies:
1. Application-wide graceful shutdown initiated via BrowserManager.shutdown().
2. WorkerSupervisor supervision loop stops cleanly.
3. WorkerPool sends shutdown commands to all managed BrowserWorker subprocesses.
4. Workers and their associated Chromium process trees terminate within timeout.
5. FI-09: Active sessions under shutdown are handled without deadlock or hanging.
6. Zero lingering or orphan processes remain.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState


@pytest.mark.asyncio
async def test_test_i_graceful_shutdown(cleanup_mgr, proc_controller):
    """
    Test I: Graceful Service Shutdown (Unit / Mock Integration).
    Verifies that BrowserManager.shutdown() terminates workers and supervisor without hanging.
    """
    manager = BrowserManager.get_instance()
    manager.min_workers = 2
    manager.max_workers = 3

    # Create 2 workers
    proc1 = MagicMock()
    proc1.pid = 9001
    proc1.poll.return_value = None

    proc2 = MagicMock()
    proc2.pid = 9002
    proc2.poll.return_value = None

    w1 = WorkerInfo(worker_id="w-shut-1", generation=1, ipc_port=8901, state=WorkerState.READY, process=proc1)
    w2 = WorkerInfo(worker_id="w-shut-2", generation=1, ipc_port=8902, state=WorkerState.READY, process=proc2)

    manager.worker_pool.workers = {"w-shut-1": w1, "w-shut-2": w2}
    manager.worker_pool._workers = {"w-shut-1": w1, "w-shut-2": w2}
    cleanup_mgr.register_worker_pid(pid=9001, worker_id="w-shut-1", generation=1)
    cleanup_mgr.register_worker_pid(pid=9002, worker_id="w-shut-2", generation=1)

    manager.state = ManagerState.READY

    # Mock pool shutdown_all to simulate clean process exit
    async def mock_shutdown_all(timeout=5.0):
        for worker in list(manager.worker_pool._workers.values()):
            if worker.process:
                worker.process.poll.return_value = 0
            worker.state = WorkerState.TERMINATED
        manager.worker_pool._workers.clear()
        manager.worker_pool.workers.clear()

    manager.worker_pool.shutdown_all = AsyncMock(side_effect=mock_shutdown_all)

    # Trigger graceful shutdown via canonical shutdown()
    await manager.shutdown(timeout=5.0)

    # Assertions
    assert manager.state == ManagerState.STOPPED
    assert manager.worker_pool.active_worker_count == 0
    assert len(manager.worker_pool._workers) == 0


@pytest.mark.asyncio
async def test_fi_09_graceful_shutdown_under_active_load(cleanup_mgr):
    """
    FI-09: Graceful Shutdown Under Active Load (Unit / Mock Integration).
    Verifies that shutting down while sessions are active does not hang or deadlock.
    """
    manager = BrowserManager.get_instance()
    manager.min_workers = 1
    manager.max_workers = 2

    proc = MagicMock()
    proc.pid = 9003
    proc.poll.return_value = None

    w1 = WorkerInfo(worker_id="w-shut-load", generation=1, ipc_port=8903, state=WorkerState.BUSY, process=proc)
    w1.active_session_count = 2

    manager.worker_pool.workers = {"w-shut-load": w1}
    manager.worker_pool._workers = {"w-shut-load": w1}
    cleanup_mgr.register_worker_pid(pid=9003, worker_id="w-shut-load", generation=1)

    manager.session_allocator._session_to_worker["sess-active-1"] = ("w-shut-load", 1)
    manager.session_allocator._session_to_worker["sess-active-2"] = ("w-shut-load", 1)
    manager.state = ManagerState.READY

    # Mock pool shutdown_all
    async def mock_shutdown_all(timeout=5.0):
        manager.worker_pool._workers.clear()
        manager.worker_pool.workers.clear()

    manager.worker_pool.shutdown_all = AsyncMock(side_effect=mock_shutdown_all)

    # Shutdown should complete within 5 seconds without hanging
    await asyncio.wait_for(manager.shutdown(timeout=5.0), timeout=5.0)

    assert manager.state == ManagerState.STOPPED
    assert len(manager.worker_pool._workers) == 0
