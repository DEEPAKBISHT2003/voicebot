"""
Integration Verification Script for Phase 2D: BrowserManager, Worker Pool Orchestration & Lifecycle Supervision.
Exercises real OS worker subprocesses, Chromium instances, least-loaded allocation,
concurrency, crash detection, session failure marking, single recovery, and clean shutdown.
"""

import os
import sys
import time
import asyncio

# Ensure project root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from loguru import logger

from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.browser_worker import WorkerState


async def verify_browser_manager_pool():
    logger.info("================================================================================")
    logger.info("PHASE 2D INTEGRATION VERIFICATION: BROWSER MANAGER & WORKER POOL ORCHESTRATION")
    logger.info("================================================================================")

    # 1. Instantiate BrowserManager with 2 min workers and 2.0s supervisor interval for fast test
    BrowserManager.reset_instance()
    manager = BrowserManager(
        min_workers=2,
        max_workers=3,
        max_sessions_per_worker=2,
        queue_capacity=5,
        queue_timeout_seconds=10.0,
        allocation_timeout_seconds=10.0,
        supervisor_interval_seconds=2.0,
        health_timeout_seconds=3.0,
        drain_sessions=10,
        idle_ttl_seconds=30.0,
    )

    try:
        # STEP 1: Prewarming & Startup
        logger.info("\n--- STEP 1: Initializing BrowserManager & Prewarming Pool (min=2 workers) ---")
        await manager.initialize()
        assert manager.state == ManagerState.READY, f"Expected READY, got {manager.state}"

        status = manager.get_pool_status()
        logger.info(f"Pool status after prewarm: {status}")
        assert status["active_workers"] == 2, f"Expected 2 active workers, got {status['active_workers']}"
        assert status["total_capacity"] == 4, f"Expected capacity 4, got {status['total_capacity']}"
        assert status["available_slots"] == 4, f"Expected 4 available slots, got {status['available_slots']}"

        workers = manager.worker_pool.get_all_workers()
        assert len(workers) == 2
        w1, w2 = workers[0], workers[1]
        logger.info(f"Prewarmed Worker 1: {w1.worker_id} (PID: {w1.process.pid}, port: {w1.ipc_port})")
        logger.info(f"Prewarmed Worker 2: {w2.worker_id} (PID: {w2.process.pid}, port: {w2.ipc_port})")

        # STEP 2: Concurrency & Least-Loaded Placement
        logger.info("\n--- STEP 2: Allocating 3 Concurrent Sessions Across Pool ---")
        
        # Session Alpha -> should go to least-loaded (w1 or w2)
        logger.info("Allocating sess-alpha...")
        res_a = await manager.allocate_session(
            session_id="sess-alpha",
            meeting_url="https://teams.microsoft.com/l/meetup-join/test-alpha",
            bot_name="Mia - Bot Alpha",
        )
        assert res_a["status"] == "session_created"
        loc_a = manager.session_allocator.get_session_location("sess-alpha")
        logger.info(f"sess-alpha assigned to: {loc_a}")

        # Session Beta -> should go to the OTHER worker (least-loaded balancing!)
        logger.info("Allocating sess-beta...")
        res_b = await manager.allocate_session(
            session_id="sess-beta",
            meeting_url="https://teams.microsoft.com/l/meetup-join/test-beta",
            bot_name="Mia - Bot Beta",
        )
        assert res_b["status"] == "session_created"
        loc_b = manager.session_allocator.get_session_location("sess-beta")
        logger.info(f"sess-beta assigned to: {loc_b}")

        # Verify balanced distribution across the two independent workers
        assert loc_a[0] != loc_b[0], f"Expected sessions on different workers, but got {loc_a[0]} and {loc_b[0]}"

        # Session Gamma -> should go back to one of the workers (now load 2 -> FULL)
        logger.info("Allocating sess-gamma...")
        res_g = await manager.allocate_session(
            session_id="sess-gamma",
            meeting_url="https://teams.microsoft.com/l/meetup-join/test-gamma",
            bot_name="Mia - Bot Gamma",
        )
        assert res_g["status"] == "session_created"
        loc_g = manager.session_allocator.get_session_location("sess-gamma")
        logger.info(f"sess-gamma assigned to: {loc_g}")

        # Check telemetry after 3 sessions
        status_after_alloc = manager.get_pool_status()
        logger.info(f"Pool status after 3 allocations: active_sessions={status_after_alloc['active_sessions']}, available_slots={status_after_alloc['available_slots']}")
        assert status_after_alloc["active_sessions"] == 3
        assert status_after_alloc["available_slots"] == 1

        # Check session health endpoints through manager
        status_a = await manager.get_session_status("sess-alpha")
        logger.info(f"Session Alpha status from worker: {status_a}")
        assert status_a is not None
        assert status_a.get("state") in ("READY", "INITIALIZING")

        # STEP 3: Subprocess Crash Detection & Automatic Self-Healing
        logger.info("\n--- STEP 3: Simulating Hard Worker Crash & Self-Healing ---")
        # Identify the worker owning sess-beta
        target_worker_id = loc_b[0]
        crashed_worker = manager.worker_pool.get_worker(target_worker_id)
        assert crashed_worker is not None
        crashed_pid = crashed_worker.process.pid
        logger.info(f"Killing worker {target_worker_id} (PID: {crashed_pid}) to test crash detection...")

        # Forcefully terminate the subprocess
        crashed_worker.process.kill()

        # Wait up to 20 seconds for supervisor loop to detect crash, mark session FAILED, and recover
        logger.info("Waiting for supervisor loop to detect crash, mark session FAILED, and recover...")
        recovery_start = time.time()
        recovered = False
        while time.time() - recovery_start < 20.0:
            await asyncio.sleep(0.5)
            # Check if sess-beta has been evicted / marked FAILED
            if manager.session_allocator.get_session_location("sess-beta") is None:
                # Check if replacement worker has finished starting up (READY)
                replacement = manager.worker_pool.get_worker(target_worker_id)
                if replacement and replacement.generation > crashed_worker.generation and replacement.state == WorkerState.READY:
                    recovered = True
                    break

        assert recovered, "Supervisor failed to detect crash and recover pool within 20 seconds"
        logger.info(f"Supervisor successfully detected crash, marked sess-beta FAILED, and restored replacement worker {target_worker_id} (READY)!")

        # STEP 4: Session Teardown & Capacity Reclamation
        logger.info("\n--- STEP 4: Releasing Remaining Sessions ---")
        stop_a = await manager.stop_session("sess-alpha")
        logger.info(f"Stopped sess-alpha: {stop_a}")
        assert stop_a["status"] == "stopped"

        stop_g = await manager.stop_session("sess-gamma")
        logger.info(f"Stopped sess-gamma: {stop_g}")
        assert stop_g["status"] == "stopped"

        status_after_release = manager.get_pool_status()
        logger.info(f"Pool status after releases: active_sessions={status_after_release['active_sessions']}, available_slots={status_after_release['available_slots']}")
        assert status_after_release["active_sessions"] == 0

        logger.info("\n================================================================================")
        logger.info("ALL INTEGRATION VERIFICATION CHECKS PASSED SUCCESSFULLY (100%)")
        logger.info("================================================================================")

    finally:
        logger.info("\n--- STEP 5: Graceful Pool Shutdown ---")
        await manager.shutdown(timeout=5.0)
        assert manager.state == ManagerState.STOPPED
        logger.info(f"BrowserManager shut down cleanly. State: {manager.state}. Total workers remaining: {manager.worker_pool.total_workers}")


if __name__ == "__main__":
    asyncio.run(verify_browser_manager_pool())
