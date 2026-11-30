"""
Phase 2F Test E & Failure Scenarios FI-01, FI-04, FI-06: Worker Process Crash Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership Tracking & Architecture Contract Alignment.

Classification: Unit / Mock Integration

Verifies:
1. Fail-fast detection when a worker subprocess exits unexpectedly.
2. Sessions hosted on the crashed worker transition immediately to terminal FAILED state.
3. Sibling sessions on unaffected workers continue operating without interruption.
4. WorkerSupervisor restores capacity by spawning a replacement worker with incremented generation.
5. Crashed sessions are NEVER automatically resurrected on the replacement worker.
6. FI-04: Worker crash during in-flight allocation reservation rolls back atomically.
7. FI-06: Rapid sequential crashes trigger supervisor backoff / max_restarts_per_worker threshold.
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
async def test_test_e_worker_process_crash(cleanup_mgr, fault_injector):
    """
    Test E & FI-01: Worker Subprocess Crash During Active Sessions (Unit / Mock Integration).
    """
    manager = BrowserManager.get_instance()
    manager.min_workers = 2
    manager.max_workers = 5
    manager.max_sessions_per_worker = 2

    # Create Worker 1 (to be crashed) and Worker 2 (unaffected sibling)
    proc1 = MagicMock()
    proc1.pid = 5001
    proc1.poll.return_value = None

    proc2 = MagicMock()
    proc2.pid = 5002
    proc2.poll.return_value = None

    w1 = WorkerInfo(
        worker_id="worker-crash-1",
        generation=1,
        ipc_port=8501,
        state=WorkerState.READY,
        max_sessions=2,
        process=proc1,
    )
    w2 = WorkerInfo(
        worker_id="worker-sibling-2",
        generation=1,
        ipc_port=8502,
        state=WorkerState.READY,
        max_sessions=2,
        process=proc2,
    )

    manager.worker_pool.workers = {"worker-crash-1": w1, "worker-sibling-2": w2}
    manager.worker_pool._workers = {"worker-crash-1": w1, "worker-sibling-2": w2}
    cleanup_mgr.register_worker_pid(pid=5001, worker_id="worker-crash-1", generation=1)
    cleanup_mgr.register_worker_pid(pid=5002, worker_id="worker-sibling-2", generation=1)

    # Establish 2 sessions on Worker 1 and 1 session on Worker 2
    from services.browser.src.worker.session_allocator import SessionRecord
    manager.session_allocator._session_to_worker["sess-crash-a"] = ("worker-crash-1", 1)
    manager.session_allocator._session_to_worker["sess-crash-b"] = ("worker-crash-1", 1)
    manager.session_allocator._session_history["sess-crash-a"] = SessionRecord(
        session_id="sess-crash-a", worker_id="worker-crash-1", generation=1, state="ACTIVE"
    )
    manager.session_allocator._session_history["sess-crash-b"] = SessionRecord(
        session_id="sess-crash-b", worker_id="worker-crash-1", generation=1, state="ACTIVE"
    )
    w1.active_session_count = 2
    w1.state = WorkerState.BUSY

    manager.session_allocator._session_to_worker["sess-safe-c"] = ("worker-sibling-2", 1)
    manager.session_allocator._session_history["sess-safe-c"] = SessionRecord(
        session_id="sess-safe-c", worker_id="worker-sibling-2", generation=1, state="ACTIVE"
    )
    w2.active_session_count = 1
    w2.state = WorkerState.BUSY

    # Simulate Worker 1 crash: poll returns exit code 1
    proc1.poll.return_value = 1

    # Mock start_worker for replacement worker
    async def mock_start_worker(worker_id=None, generation=1, restart_count=0):
        target_id = worker_id or "worker-replacement-fresh"
        proc_rep = MagicMock()
        proc_rep.pid = 5003
        proc_rep.poll.return_value = None
        w_rep = WorkerInfo(
            worker_id=target_id,
            generation=generation,
            ipc_port=8503,
            state=WorkerState.READY,
            max_sessions=2,
            process=proc_rep,
        )
        cleanup_mgr.register_worker_pid(pid=5003, worker_id=target_id, generation=generation)
        manager.worker_pool.workers[target_id] = w_rep
        manager.worker_pool._workers[target_id] = w_rep
        return w_rep

    manager.worker_pool.start_worker = AsyncMock(side_effect=mock_start_worker)
    manager.worker_pool.stop_worker = AsyncMock(return_value=True)

    # Run supervisor check cycle
    await manager.worker_supervisor.tick()

    # Allow spawned recovery task to complete
    await asyncio.sleep(0.1)

    # Assertions:
    # 1. Worker 1 sessions removed from active registry
    assert "sess-crash-a" not in manager.session_allocator._session_to_worker
    assert "sess-crash-b" not in manager.session_allocator._session_to_worker

    # 2. Worker 1 sessions marked as FAILED in session history
    rec_a = manager.session_allocator.get_session_record("sess-crash-a")
    assert rec_a is not None
    assert rec_a.state == "FAILED"
    assert "Subprocess terminated" in str(rec_a.failure_reason)

    # 3. Unaffected sibling session on Worker 2 is completely intact
    assert manager.session_allocator.get_session_location("sess-safe-c") == ("worker-sibling-2", 1)
    assert w2.active_session_count == 1
    assert w2.state == WorkerState.BUSY

    # 4. Replacement worker was spawned with incremented generation
    assert "worker-crash-1" in manager.worker_pool._workers
    new_w1 = manager.worker_pool._workers["worker-crash-1"]
    assert new_w1.generation == 2
    assert new_w1.state == WorkerState.READY

    # 5. No session resurrection: replacement worker must have 0 sessions
    assert new_w1.active_session_count == 0


@pytest.mark.asyncio
async def test_fi_04_worker_crash_during_session_allocation():
    """
    FI-04: Worker crash during in-flight allocation reservation (Unit / Mock Integration).
    Verifies reservation rollback and capacity restoration.
    """
    mock_pool = MagicMock(spec=WorkerPool)
    worker = WorkerInfo(worker_id="w-alloc-crash", generation=1, ipc_port=8504, state=WorkerState.READY)
    mock_pool.workers = {"w-alloc-crash": worker}
    mock_pool._workers = {"w-alloc-crash": worker}
    mock_pool.get_eligible_workers.side_effect = lambda: [worker] if worker.is_eligible else []
    mock_pool.get_worker.side_effect = lambda wid: worker if wid == "w-alloc-crash" else None
    mock_pool.scale_up_if_needed = AsyncMock(return_value=None)

    allocator = SessionAllocator(worker_pool=mock_pool)

    # IPC call fails because worker crashes
    with patch("httpx.AsyncClient.post", side_effect=ConnectionResetError("Worker crashed")):
        with pytest.raises(ConnectionResetError):
            await allocator.allocate_session("sess-fail-flight", "url", "bot", "assistant")

    # Reservation rolled back
    assert allocator.reserved_session_count == 0
    assert allocator.active_session_count == 0
    assert worker.reserved_session_count == 0
    assert worker.active_session_count == 0


@pytest.mark.asyncio
async def test_fi_06_rapid_sequential_worker_crashes():
    """
    FI-06: Rapid Sequential Crashes & Supervisor Backoff (Unit / Mock Integration).
    Verifies that supervisor respects max_restarts_per_worker (3) and spawns fresh worker
    rather than entering an unbounded spawn loop on the same worker ID.
    """
    mock_pool = MagicMock(spec=WorkerPool)
    mock_pool.stop_worker = AsyncMock(return_value=True)
    mock_pool.start_worker = AsyncMock()

    supervisor = WorkerSupervisor(
        worker_pool=mock_pool,
        session_allocator=MagicMock(),
        check_interval_seconds=1.0,
        max_restarts_per_worker=3,
    )

    flapping_worker = WorkerInfo(
        worker_id="worker-flapping",
        generation=3,
        ipc_port=8505,
        state=WorkerState.BUSY,
        restart_count=3,  # Already at limit
    )

    # Trigger recovery on worker that has reached max_restarts_per_worker
    recovery_key = ("worker-flapping", 3)
    await supervisor._recover_crashed_worker(flapping_worker, recovery_key)

    # Assert that crashed flapping worker was stopped and fresh worker was started without worker_id
    mock_pool.stop_worker.assert_called_with("worker-flapping", timeout=1.0)
    mock_pool.start_worker.assert_called_with()  # Spawns fresh worker with new ID
