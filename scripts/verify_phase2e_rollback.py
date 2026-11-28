"""
Phase 2E Verification Script: Startup-Bound Rollback Procedure.

Verifies:
1. Service starts with ENABLE_BROWSER_WORKER_POOL=true.
2. Pool prewarms and routes sessions to BrowserWorker subprocesses.
3. Sessions complete and service executes clean shutdown.
4. Feature flag changed to ENABLE_BROWSER_WORKER_POOL=false.
5. Service restarts in Phase 1 mode.
6. GET /health reflects Phase 1 schema without worker pool telemetry.
7. POST /join-meeting routes to legacy teams_bot.py process tracked in active_bots.
8. No worker pool subprocesses or state persist.
9. Zero cross-architecture state leakage.
10. Zero orphan processes remain.
"""

import asyncio
import os
import sys
import time

# Ensure project root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from httpx import ASGITransport, AsyncClient
from loguru import logger

from services.browser.src.config import config
from services.browser.src.main import (
    app,
    active_bots,
    get_browser_manager,
    start_browser_service,
    shutdown_browser_service,
)
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState


async def verify_startup_bound_rollback():
    logger.info("================================================================================")
    logger.info("PHASE 2E VERIFICATION: STARTUP-BOUND FEATURE-FLAG ROLLBACK PROCEDURE")
    logger.info("================================================================================")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as client:

        # =========================================================================
        # PART 1: Worker Pool Architecture (ENABLE_BROWSER_WORKER_POOL=True)
        # =========================================================================
        logger.info("\n--- PART 1: Booting Browser Service in Worker Pool Mode ---")
        config.ENABLE_BROWSER_WORKER_POOL = True
        config.BROWSER_MIN_WORKERS = 2
        config.BROWSER_MAX_WORKERS = 3
        config.BROWSER_SUPERVISOR_INTERVAL_SECONDS = 2.0
        BrowserManager.reset_instance()

        await start_browser_service()
        manager = get_browser_manager()
        assert manager.state == ManagerState.READY

        # Verify /health returns pool telemetry
        health_pool = await client.get("/health")
        assert health_pool.status_code == 200
        health_pool_data = health_pool.json()
        logger.info(f"Worker Pool Health: {health_pool_data}")
        assert health_pool_data["routing_mode"] == "worker_pool"
        assert "pool" in health_pool_data
        assert health_pool_data["pool"]["active_workers"] == 2

        # Create session in pool
        logger.info("Allocating session in Worker Pool...")
        join_pool_resp = await client.post("/join-meeting", json={
            "session_id": "rollback-test-pool",
            "meeting_url": "https://teams.microsoft.com/l/meetup-join/test-rollback",
        })
        assert join_pool_resp.status_code == 200
        join_pool_data = join_pool_resp.json()
        logger.info(f"Pool join response: {join_pool_data}")
        assert join_pool_data["status"] == "bot_spawned"
        assert "worker_id" in join_pool_data
        pool_worker_id = join_pool_data["worker_id"]

        # Stop session in pool
        stop_pool_resp = await client.post("/stop-meeting", json={"session_id": "rollback-test-pool"})
        assert stop_pool_resp.status_code == 200

        # Graceful shutdown of Worker Pool
        logger.info("\nExecuting graceful shutdown of Worker Pool architecture...")
        workers = list(manager.worker_pool.get_all_workers())
        await shutdown_browser_service()
        assert manager.state == ManagerState.STOPPED
        logger.info("Worker Pool shut down cleanly.")

        # Confirm all worker pool subprocesses terminated
        for w in workers:
            if w.process:
                assert w.process.poll() is not None, f"Worker {w.worker_id} remained alive after shutdown!"
        logger.info("All worker subprocesses verified terminated.")

        # =========================================================================
        # PART 2: Rollback to Phase 1 Architecture (ENABLE_BROWSER_WORKER_POOL=False)
        # =========================================================================
        logger.info("\n--- PART 2: Rolling Back to Phase 1 Single-Meeting Architecture ---")
        config.ENABLE_BROWSER_WORKER_POOL = False
        BrowserManager.reset_instance()

        # Restart service in Phase 1 mode
        await start_browser_service()

        # Verify /health returns Phase 1 schema without worker pool fields
        health_legacy = await client.get("/health")
        assert health_legacy.status_code == 200
        health_legacy_data = health_legacy.json()
        logger.info(f"Phase 1 Fallback Health: {health_legacy_data}")
        assert "routing_mode" not in health_legacy_data
        assert "pool" not in health_legacy_data
        assert health_legacy_data["status"] == "ok"
        assert health_legacy_data["service"] == "browser-service"
        assert health_legacy_data["active_bots"] == 0

        # Verify POST /join-meeting spawns legacy process in active_bots
        logger.info("Calling POST /join-meeting under Phase 1 fallback...")
        join_legacy_resp = await client.post("/join-meeting", json={
            "session_id": "rollback-test-legacy",
            "meeting_url": "https://teams.microsoft.com/l/meetup-join/test-legacy",
        })
        assert join_legacy_resp.status_code == 200
        join_legacy_data = join_legacy_resp.json()
        logger.info(f"Phase 1 join response: {join_legacy_data}")
        assert join_legacy_data["status"] == "bot_spawned"
        assert join_legacy_data["session_id"] == "rollback-test-legacy"
        # Phase 1 response does NOT include worker_id or generation!
        assert "worker_id" not in join_legacy_data
        assert "generation" not in join_legacy_data
        assert "rollback-test-legacy" in active_bots
        legacy_pid = join_legacy_data["pid"]
        logger.info(f"Phase 1 bot spawned with PID: {legacy_pid} (tracked in active_bots)")

        # Verify POST /stop-meeting cleans up legacy process
        logger.info("Calling POST /stop-meeting under Phase 1 fallback...")
        stop_legacy_resp = await client.post("/stop-meeting", json={"session_id": "rollback-test-legacy"})
        assert stop_legacy_resp.status_code == 200
        stop_legacy_data = stop_legacy_resp.json()
        logger.info(f"Phase 1 stop response: {stop_legacy_data}")
        assert stop_legacy_data["status"] == "stopped"
        assert "rollback-test-legacy" not in active_bots

        # Shutdown Phase 1 service
        await shutdown_browser_service()
        assert len(active_bots) == 0

        logger.info("\n================================================================================")
        logger.info("STARTUP-BOUND FEATURE-FLAG ROLLBACK VERIFIED SUCCESSFULLY (100%)")
        logger.info("================================================================================")


if __name__ == "__main__":
    asyncio.run(verify_startup_bound_rollback())
