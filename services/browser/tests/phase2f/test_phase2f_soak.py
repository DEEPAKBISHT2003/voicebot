"""
Phase 2F Test H: Soak Test Harness & Resource Metric Collector.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Ownership & Provisional Threshold Decoupling.

Classification: In-Process Integration

Configurable duration:
- Default test harness run: 5-10 seconds for deterministic CI/unit validation.
- Full production-readiness soak: 1800 seconds (30 minutes) via PHASE_2F_SOAK_DURATION_SECONDS.

Decouples provisional thresholds:
- Breaches of 800 MB alert, 1.2 GB drain, 2 GB host RAM floor, 5 MB/min growth,
  and latency targets are recorded as provisional telemetry alerts, NOT test assertion failures.
"""

import os
import time
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.session_allocator import SessionAllocator


@pytest.mark.asyncio
async def test_test_h_soak_test_harness(cleanup_mgr, proc_controller, metrics):
    """
    Test H: Sustained Load & Resource Soak Test Harness (In-Process Integration).
    Executes session churn over duration, samples memory/latency telemetry,
    and produces structured empirical report without hard assertions on provisional limits.
    """
    duration = float(os.getenv("PHASE_2F_SOAK_DURATION_SECONDS", "5.0"))
    sampling_interval = 1.0

    manager = BrowserManager.get_instance()
    manager.min_workers = 2
    manager.max_workers = 5
    manager.max_sessions_per_worker = 2

    # Populate 2 mock workers
    for i in range(1, 3):
        w_id = f"worker-soak-{i}"
        proc = MagicMock()
        proc.pid = 8000 + i
        proc.poll.return_value = None

        winfo = WorkerInfo(
            worker_id=w_id,
            generation=1,
            ipc_port=8800 + i,
            state=WorkerState.READY,
            max_sessions=2,
            process=proc,
        )
        manager.worker_pool._workers[w_id] = winfo
        cleanup_mgr.register_worker_pid(pid=winfo.process.pid, worker_id=w_id, generation=1)

    manager.state = ManagerState.READY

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
                "worker_id": "worker-soak-1",
            }
            return resp
        elif "/stop" in url_str:
            resp.status_code = 200
            resp.json.return_value = {"status": "stopped", "session_id": "mock-session"}
            return resp
        resp.status_code = 200
        resp.json.return_value = {}
        return resp

    start_time = time.time()
    iteration = 0

    with patch("httpx.AsyncClient.post", new=mock_post):
        # Churn loop
        while time.time() - start_time < duration:
            iteration += 1
            sid = f"sess-soak-{iteration}"

            # Measure warm latency
            t0 = time.time()
            await manager.session_allocator.allocate_session(sid, "https://teams/soak", "BotSoak", "assistant")
            lat = time.time() - t0
            metrics.record_latency("warm", lat)

            # Sample metrics
            metrics.capture_snapshot(manager, proc_controller)

            # Release session
            await manager.session_allocator.release_session(sid)

            await asyncio.sleep(min(sampling_interval, 0.1))

    # Generate summary report
    summary = metrics.generate_summary()
    assert summary["sample_count"] >= 1
    assert "warm_latency_stats" in summary
    assert "memory_growth_slope_mb_per_min" in summary

    # Export machine-readable report
    report_path = os.path.join(
        os.path.dirname(__file__), "reports", "test_h_soak_report.json"
    )
    metrics.save_json_report(report_path)
    assert os.path.exists(report_path)
