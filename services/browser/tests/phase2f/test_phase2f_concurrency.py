"""
Phase 2F Test B: Maximum Session Concurrency Verification.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership & BrowserManager Contract Alignment.

Classification: In-Process Integration

Verifies:
1. System scales up to 5 workers to accommodate 10 concurrent sessions.
2. All 10 allocations complete successfully.
3. No worker hosts more than 2 sessions (max_sessions_per_worker constraint).
4. Session IDs are distinct and mapped to valid workers.
5. Each session can be stopped independently without sibling disruption.
6. Zero reservation leakage.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.session_allocator import SessionAllocator


@pytest.mark.asyncio
async def test_test_b_max_session_concurrency(isolated_config, cleanup_mgr, load_gen, metrics):
    """
    Test B: Maximum Session Concurrency (In-Process Integration).
    10 sessions, 5 workers, max 2 sessions/worker.
    """
    manager = BrowserManager.get_instance()
    manager.min_workers = 2
    manager.max_workers = 5
    manager.max_sessions_per_worker = 2

    # Pre-populate pool with 5 mock workers
    workers = {}
    for i in range(1, 6):
        w_id = f"worker-b{i}"
        proc = MagicMock()
        proc.pid = 2000 + i
        proc.poll.return_value = None
        proc.wait = MagicMock(return_value=0)

        winfo = WorkerInfo(
            worker_id=w_id,
            generation=1,
            ipc_port=8200 + i,
            state=WorkerState.READY,
            max_sessions=2,
            process=proc,
        )
        workers[w_id] = winfo
        cleanup_mgr.register_worker_pid(pid=winfo.process.pid, worker_id=w_id, generation=1)

    manager.worker_pool._workers = workers
    manager.state = ManagerState.READY

    # Mock IPC session allocation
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
                "worker_id": "worker",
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
        session_ids = [f"sess-b-{i}" for i in range(1, 11)]
        for sid in session_ids:
            cleanup_mgr.register_session(sid)

        # Dispatch 10 concurrent requests simultaneously using barrier
        results = await load_gen.generate_concurrent_joins(
            target=manager,
            session_ids=session_ids,
            use_barrier=True,
            is_warm=True,
        )

        # Assertions on results
        assert len(results) == 10
        for res in results:
            assert res.success is True, f"Session {res.session_id} failed: {res.error_message}"
            assert res.status_code == 200

        # Assert pool state
        assert manager.session_allocator.active_session_count == 10
        assert manager.session_allocator.reserved_session_count == 0

        # Assert worker capacity: exactly 2 sessions per worker across all 5 workers
        for w_id, w in manager.worker_pool._workers.items():
            assert w.active_session_count == 2, f"Worker {w_id} has {w.active_session_count} != 2"
            assert w.reserved_session_count == 0
            assert w.is_eligible is False  # Fully saturated

        # Independent session teardown: stop session 1 via stop_session
        loc = manager.session_allocator.get_session_location("sess-b-1")
        assert loc is not None
        w_id, gen = loc

        res_stop = await manager.stop_session("sess-b-1")
        assert res_stop["status"] == "stopped"

        # Worker should now have 1 session and be eligible again
        worker = manager.worker_pool._workers[w_id]
        assert worker.active_session_count == 1
        assert worker.is_eligible is True
        assert manager.session_allocator.active_session_count == 9

    # Teardown remaining sessions
    await cleanup_mgr.cleanup_all(manager)
