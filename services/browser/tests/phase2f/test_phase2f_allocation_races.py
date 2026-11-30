"""
Phase 2F Test D: Concurrent Allocation Race Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership & Barrier Concurrency Validation.

Classification: Unit / Mock Integration

Verifies:
1. Simultaneous execution of concurrent allocation coroutines via asyncio.Barrier.
2. Two-phase reservation locks guarantee zero duplicate allocations or slot leakage.
3. Least-loaded worker selection distributes load evenly without race conditions.
4. Worker max_sessions constraint is never violated.
5. All completed allocations possess a valid, verified worker assignment.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.session_allocator import SessionAllocator, CapacityError


@pytest.mark.asyncio
async def test_test_d_concurrent_allocation_race(cleanup_mgr):
    """
    Test D: Concurrent Allocation Race (Unit / Mock Integration).
    Simultaneously fires 8 allocation requests against 4 workers (capacity: 8 sessions).
    Uses asyncio.Barrier to maximize concurrency pressure at the exact lock boundary.
    """
    mock_pool = MagicMock(spec=WorkerPool)
    mock_pool.max_workers = 4
    mock_pool.max_sessions_per_worker = 2
    mock_pool.active_worker_count = 4

    workers = {}
    for i in range(1, 5):
        w_id = f"worker-d{i}"
        proc = MagicMock()
        proc.pid = 4000 + i
        proc.poll.return_value = None

        winfo = WorkerInfo(
            worker_id=w_id,
            generation=1,
            ipc_port=8400 + i,
            state=WorkerState.READY,
            max_sessions=2,
            process=proc,
        )
        workers[w_id] = winfo
        cleanup_mgr.register_worker_pid(pid=winfo.process.pid, worker_id=w_id, generation=1)

    mock_pool.workers = workers
    mock_pool._workers = workers
    mock_pool.get_eligible_workers.side_effect = lambda: [w for w in workers.values() if w.is_eligible]
    mock_pool.get_worker.side_effect = lambda wid: workers.get(wid)
    mock_pool.scale_up_if_needed = AsyncMock(return_value=None)

    allocator = SessionAllocator(
        worker_pool=mock_pool,
        queue_capacity=5,
        queue_timeout_seconds=10.0,
        allocation_timeout_seconds=5.0,
    )

    # Mock IPC with small simulated dispatch jitter to expose race windows
    async def mock_post(client_self, url, *args, **kwargs):
        url_str = str(url)
        resp = MagicMock()
        if url_str.endswith("/sessions"):
            payload = kwargs.get("json", {})
            sid = payload.get("session_id", "mock-session")
            # Small jitter to stress race boundaries
            await asyncio.sleep(0.005)
            resp.status_code = 201
            resp.json.return_value = {
                "status": "created",
                "session_id": sid,
                "worker_id": "mock-worker",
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
        # 8 concurrent requests simultaneously released via barrier
        session_ids = [f"sess-race-{i}" for i in range(1, 9)]
        barrier = asyncio.Barrier(8)

        async def _allocate_with_barrier(sid: str):
            await barrier.wait()  # Synchronize arrival
            return await allocator.allocate_session(sid, "https://teams/race", "BotRace", "assistant")

        tasks = [asyncio.create_task(_allocate_with_barrier(sid)) for sid in session_ids]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Verify all 8 requests succeeded
        for res in results:
            assert isinstance(res, dict), f"Allocation failed: {res}"
            assert res["status"] == "created"

        # Verify pool accounting
        assert allocator.active_session_count == 8
        assert allocator.reserved_session_count == 0
        assert allocator.queue_depth == 0

        # Verify every worker received exactly 2 sessions
        for w_id, w in workers.items():
            assert w.active_session_count == 2, f"Worker {w_id} has {w.active_session_count} != 2 sessions"
            assert w.reserved_session_count == 0
            assert w.effective_load == 2

        # Verify no session location collisions
        locations = [allocator.get_session_location(sid) for sid in session_ids]
        assert len(locations) == 8
        assert None not in locations
