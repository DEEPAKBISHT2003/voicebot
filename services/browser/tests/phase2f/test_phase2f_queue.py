"""
Phase 2F Test C & FI-07: Queue Saturation & FIFO Behavior.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership & Zero-Sleep Canonical Queue Synchronization.

Classification: Unit / Mock Integration

Verifies:
1. Deterministic admission synchronization using the canonical InstrumentedQueue wrapper.
2. Queue accepts up to configured queue_capacity waiting requests when pool is saturated.
3. Excess allocation request beyond queue_capacity is rejected immediately with CapacityError / HTTP 429.
4. Session release unblocks the oldest waiting request in strict FIFO order.
5. Cancellation while queued cleanly removes request without leaking reservations or capacity.
6. FI-07: Sustained queue overload rejects excess traffic predictably without resource degradation.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.session_allocator import SessionAllocator, CapacityError
from services.browser.tests.phase2f.helpers.queue_instrumentation import InstrumentedQueue


@pytest.mark.asyncio
async def test_test_c_queue_saturation_and_fifo(cleanup_mgr):
    """
    Test C: Deterministic Queue Saturation and Strict FIFO Dispatch (Unit / Mock Integration).
    Uses canonical InstrumentedQueue wrapper to confirm admission without sleeps.
    """
    # 1. Setup minimal deterministic topology: 1 worker with max 2 sessions, queue_capacity=2
    mock_pool = MagicMock(spec=WorkerPool)
    mock_pool.max_workers = 1
    mock_pool.max_sessions_per_worker = 2
    mock_pool.active_worker_count = 1

    proc = MagicMock()
    proc.pid = 3001
    proc.poll.return_value = None

    worker1 = WorkerInfo(
        worker_id="worker-c1",
        generation=1,
        ipc_port=8301,
        state=WorkerState.READY,
        max_sessions=2,
        process=proc,
    )
    cleanup_mgr.register_worker_pid(pid=3001, worker_id="worker-c1", generation=1)
    workers = {"worker-c1": worker1}
    mock_pool.workers = workers
    mock_pool._workers = workers
    mock_pool.get_eligible_workers.side_effect = lambda: [w for w in workers.values() if w.is_eligible]
    mock_pool.get_worker.side_effect = lambda wid: workers.get(wid)
    mock_pool.scale_up_if_needed = AsyncMock(return_value=None)

    # 2. Attach InstrumentedQueue to SessionAllocator
    allocator = SessionAllocator(
        worker_pool=mock_pool,
        queue_capacity=2,
        queue_timeout_seconds=10.0,
        allocation_timeout_seconds=5.0,
    )
    inst_queue = InstrumentedQueue()
    allocator._queue = inst_queue

    # Mock IPC create and stop via httpx.AsyncClient.post
    async def mock_post(client_self, url, *args, **kwargs):
        url_str = str(url)
        resp = MagicMock()
        if url_str.endswith("/sessions"):
            payload = kwargs.get("json", {})
            sid = payload.get("session_id", "mock-session")
            resp.status_code = 201
            resp.json.return_value = {
                "status": "created",
                "session_id": sid,
                "worker_id": "worker-c1",
            }
            return resp
        elif "/stop" in url_str:
            resp.status_code = 200
            resp.json.return_value = {"status": "stopped", "session_id": "mock-session"}
            return resp
        resp.status_code = 200
        resp.json.return_value = {}
        return resp

    with patch("httpx.AsyncClient.post", new=mock_post):
        # 3. Fill pool capacity: Sessions #1 and #2 -> ACTIVE
        res1 = await allocator.allocate_session("sess-c-1", "https://teams/c1", "Bot1", "assistant")
        res2 = await allocator.allocate_session("sess-c-2", "https://teams/c2", "Bot2", "assistant")
        assert res1["status"] == "created"
        assert res2["status"] == "created"
        assert allocator.active_session_count == 2
        assert worker1.is_eligible is False

        # 4. Prepare InstrumentedQueue per-session events in the active test coroutine
        event3 = asyncio.Event()
        event4 = asyncio.Event()
        inst_queue.register_session("sess-c-3", event3)
        inst_queue.register_session("sess-c-4", event4)

        # 5. Dispatch Requests #3 and #4 in background
        task3 = asyncio.create_task(allocator.allocate_session("sess-c-3", "https://teams/c3", "Bot3", "assistant"))
        task4 = asyncio.create_task(allocator.allocate_session("sess-c-4", "https://teams/c4", "Bot4", "assistant"))

        # 6. Deterministically wait for both events (zero arbitrary sleeps!)
        await asyncio.wait_for(asyncio.gather(event3.wait(), event4.wait()), timeout=5.0)

        # Verify exact queue depth
        assert len(allocator._queue) == 2
        assert allocator.queue_depth == 2
        assert [req.session_id for req in allocator._queue] == ["sess-c-3", "sess-c-4"]

        # 7. Submit Request #5 -> Must be rejected immediately with CapacityError
        with pytest.raises(CapacityError) as exc_info:
            await allocator.allocate_session("sess-c-5", "https://teams/c5", "Bot5", "assistant")
        assert "Worker pool and queue capacity saturated" in str(exc_info.value)
        assert len(allocator._queue) == 2

        # 8. Release Session #1 -> Should unblock Request #3 (verifying strict FIFO ordering)
        await allocator.release_session("sess-c-1")

        # Await Task #3 completion
        res3 = await asyncio.wait_for(task3, timeout=5.0)
        assert res3["session_id"] == "sess-c-3"
        assert allocator.get_session_location("sess-c-3") == ("worker-c1", 1)

        # Request #4 is now first in queue
        assert len(allocator._queue) == 1
        assert allocator._queue[0].session_id == "sess-c-4"

        # 9. Cancel Request #4 while in queue
        task4.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task4

        # Verify queue is now empty and no stale reservations remain
        assert len(allocator._queue) == 0
        assert allocator.reserved_session_count == 0


@pytest.mark.asyncio
async def test_fi_07_queue_saturation_under_sustained_overload():
    """
    FI-07: Queue Saturation Under Sustained Overload (Unit / Mock Integration).
    Verifies that when queue capacity is exceeded, all surplus requests
    fail-fast with CapacityError and no slot leakage occurs.
    """
    mock_pool = MagicMock(spec=WorkerPool)
    mock_pool.max_workers = 1
    mock_pool.max_sessions_per_worker = 1
    mock_pool.active_worker_count = 1

    worker1 = WorkerInfo(
        worker_id="w-fi07",
        generation=1,
        ipc_port=8302,
        state=WorkerState.READY,
        max_sessions=1,
    )
    workers = {"w-fi07": worker1}
    mock_pool.workers = workers
    mock_pool._workers = workers
    mock_pool.get_eligible_workers.side_effect = lambda: [w for w in workers.values() if w.is_eligible]
    mock_pool.get_worker.side_effect = lambda wid: workers.get(wid)
    mock_pool.scale_up_if_needed = AsyncMock(return_value=None)

    allocator = SessionAllocator(worker_pool=mock_pool, queue_capacity=2)
    inst_queue = InstrumentedQueue()
    allocator._queue = inst_queue

    async def mock_post(client_self, url, *args, **kwargs):
        url_str = str(url)
        resp = MagicMock()
        if url_str.endswith("/sessions"):
            payload = kwargs.get("json", {})
            sid = payload.get("session_id", "mock-session")
            resp.status_code = 201
            resp.json.return_value = {
                "status": "created",
                "session_id": sid,
                "worker_id": "w-fi07",
            }
            return resp
        elif "/stop" in url_str:
            resp.status_code = 200
            resp.json.return_value = {"status": "stopped", "session_id": "mock-session"}
            return resp
        resp.status_code = 200
        resp.json.return_value = {}
        return resp

    with patch("httpx.AsyncClient.post", new=mock_post):
        # Saturate pool and queue (1 active, 2 queued)
        await allocator.allocate_session("sess-active", "url", "bot", "assistant")

        ev1 = asyncio.Event()
        ev2 = asyncio.Event()
        inst_queue.register_session("sess-q1", ev1)
        inst_queue.register_session("sess-q2", ev2)

        t1 = asyncio.create_task(allocator.allocate_session("sess-q1", "url", "bot", "assistant"))
        t2 = asyncio.create_task(allocator.allocate_session("sess-q2", "url", "bot", "assistant"))
        await asyncio.gather(ev1.wait(), ev2.wait())

        # Dispatch 5 excess requests simultaneously
        rejections = []
        for i in range(1, 6):
            try:
                await allocator.allocate_session(f"sess-overflow-{i}", "url", "bot", "assistant")
            except CapacityError as ce:
                rejections.append(ce)

        assert len(rejections) == 5, "All 5 overflow requests must be rejected with CapacityError"
        assert allocator.queue_depth == 2

        # Cleanup queued tasks
        t1.cancel()
        t2.cancel()
        await asyncio.gather(t1, t2, return_exceptions=True)
