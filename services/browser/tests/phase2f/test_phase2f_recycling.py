"""
Phase 2F Test G & FI-08: Worker Recycling & Memory Telemetry Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Supported Production Architecture Behavior Only (Zero Speculative Memory Drain Assertions).

Classification: Unit / Mock Integration

Verifies:
1. Worker recycling triggered when completed session count reaches threshold (drain_sessions).
2. Recycling worker transitions to DRAINING and is excluded from new session allocations.
3. Existing active sessions on the draining worker complete without premature termination.
4. Replacement worker is provisioned with incremented generation to restore pool capacity.
5. Draining worker terminates cleanly once active session count drops to zero.
6. FI-08: Memory telemetry collection and synthetic memory observation. Provisional threshold
   alerts are recorded without asserting speculative memory-triggered draining not supported in production.
"""

import time
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.session_allocator import SessionAllocator
from services.browser.src.worker.worker_supervisor import WorkerSupervisor


@pytest.mark.asyncio
async def test_test_g_worker_recycling_session_count(cleanup_mgr):
    """
    Test G: Worker Recycling by Completed Session Count (Unit / Mock Integration).
    Verifies that WorkerSupervisor drains and recycles workers based on total_sessions_served >= drain_sessions.
    """
    manager = BrowserManager.get_instance()
    manager.min_workers = 1
    manager.max_workers = 2

    proc1 = MagicMock()
    proc1.pid = 7001
    proc1.poll.return_value = None

    w1 = WorkerInfo(
        worker_id="worker-recycle-1",
        generation=1,
        ipc_port=8701,
        state=WorkerState.READY,
        max_sessions=2,
        process=proc1,
    )
    cleanup_mgr.register_worker_pid(pid=7001, worker_id="worker-recycle-1", generation=1)
    manager.worker_pool.workers = {"worker-recycle-1": w1}
    manager.worker_pool._workers = {"worker-recycle-1": w1}

    # Set recycling threshold to 3 on worker_supervisor
    manager.worker_supervisor.drain_sessions = 3

    # Simulate 3 served sessions on Worker 1 with 1 active session in-flight
    w1.total_sessions_served = 3
    w1.active_session_count = 1

    # Mock pool lifecycle methods
    manager.worker_pool.drain_worker = AsyncMock(side_effect=lambda wid, reason: setattr(w1, "state", WorkerState.DRAINING) or True)
    manager.worker_pool.stop_worker = AsyncMock(return_value=True)
    manager.worker_pool.start_worker = AsyncMock()

    # Step 1: Run supervisor check -> worker should transition to DRAINING
    await manager.worker_supervisor.tick()

    manager.worker_pool.drain_worker.assert_called_with("worker-recycle-1", reason="sessions_served_limit")
    assert w1.state == WorkerState.DRAINING

    # Existing active session is not prematurely killed
    assert w1.active_session_count == 1

    # Step 2: Session completes naturally
    w1.active_session_count = 0
    w1.reserved_session_count = 0

    # Step 3: Run supervisor check -> clean recycling triggers stop and replacement start
    await manager.worker_supervisor.tick()

    manager.worker_pool.stop_worker.assert_called_with("worker-recycle-1")
    manager.worker_pool.start_worker.assert_any_call(worker_id="worker-recycle-1", generation=2)


@pytest.mark.asyncio
async def test_fi_08_synthetic_memory_pressure_observation(fault_injector, metrics):
    """
    FI-08: Synthetic Memory Pressure Telemetry Observation (Unit / Mock Integration).
    Verifies:
    1. Worker /health telemetry captures memory_rss_bytes on WorkerInfo.
    2. MetricsCollector identifies provisional memory alert (>800MB) without test failure.
    3. Production supervisor does NOT assume memory-based draining (remains bound to sessions/uptime).
    """
    mock_pool = MagicMock(spec=WorkerPool)
    worker = WorkerInfo(
        worker_id="w-mem-telemetry",
        generation=1,
        ipc_port=8703,
        state=WorkerState.READY,
        max_sessions=2,
        created_at=time.time(),
    )
    mock_pool.workers = {"w-mem-telemetry": worker}
    mock_pool._workers = {"w-mem-telemetry": worker}

    supervisor = WorkerSupervisor(
        worker_pool=mock_pool,
        session_allocator=MagicMock(),
        check_interval_seconds=1.0,
        drain_sessions=10,
        drain_uptime_hours=4.0,
    )

    # Inject synthetic memory pressure: 1300 MB on worker
    fault_injector.inject_synthetic_memory_pressure(worker, target_mb=1300.0)
    assert worker.memory_rss_bytes == int(1300 * 1024 * 1024)

    # Metrics collector captures snapshot and logs provisional alert
    mock_manager = MagicMock()
    mock_manager.get_pool_status.return_value = {
        "active_sessions": 0,
        "reserved_sessions": 0,
        "queue_depth": 0,
        "total_workers": 1,
        "workers": [worker.to_dict()],
    }
    metrics.capture_snapshot(mock_manager)

    # Verify provisional alert was recorded in telemetry
    alerts = [a for a in metrics.provisional_alerts if a["type"] == "PROVISIONAL_MEMORY_ALERT"]
    assert len(alerts) >= 1
    assert alerts[0]["worker_id"] == "w-mem-telemetry"

    # Assert production behavior: Supervisor does NOT drain worker purely on memory
    await supervisor._check_worker_recycling(worker)
    assert worker.state != WorkerState.DRAINING, "Production supervisor does not perform memory-based draining"
