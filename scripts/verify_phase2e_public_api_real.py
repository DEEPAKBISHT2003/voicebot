"""
Phase 2E Real-Process Integration Verification Script.
Public API Cutover & Backward Compatibility Verification.

Exercises real OS worker subprocesses, Chromium instances, and FastAPI public endpoints:
- GET /health (Worker pool telemetry)
- POST /join-meeting (Initial allocation, Worker PID return, Duplicate protection)
- POST /stop-meeting (Targeted session stop, Sibling session isolation, Idempotency)
- POST /service-off (Dedicated session departure, Flag generation, Worker process survival)
- Clean FastAPI shutdown & zero orphan process verification
"""

import asyncio
import os
import subprocess
import sys
import time
from typing import Any, Dict

# Ensure project root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from httpx import ASGITransport, AsyncClient
from loguru import logger

from services.browser.src.config import config
from services.browser.src.main import app, get_browser_manager, start_browser_service, shutdown_browser_service
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState


async def verify_phase2e_public_api_real():
    logger.info("================================================================================")
    logger.info("PHASE 2E REAL-PROCESS INTEGRATION VERIFICATION: PUBLIC API CUTOVER")
    logger.info("================================================================================")

    # 1. Configure for Worker Pool Mode
    config.ENABLE_BROWSER_WORKER_POOL = True
    config.BROWSER_WORKER_POOL_MIN_WORKERS = 2
    config.BROWSER_WORKER_POOL_MAX_WORKERS = 3
    config.BROWSER_WORKER_POOL_MAX_SESSIONS_PER_WORKER = 2
    config.BROWSER_SUPERVISOR_INTERVAL_SECONDS = 2.0

    BrowserManager.reset_instance()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as client:
        try:
            # STEP 1: FastAPI Startup Lifecycle
            logger.info("\n--- STEP 1: Starting FastAPI Lifespan & Prewarming Browser Worker Pool ---")
            await start_browser_service()
            manager = get_browser_manager()
            assert manager.state == ManagerState.READY, f"Expected READY, got {manager.state}"
            logger.info(f"BrowserManager prewarmed successfully in state {manager.state}.")

            # STEP 2: GET /health Telemetry
            logger.info("\n--- STEP 2: Testing GET /health Endpoint ---")
            health_resp = await client.get("/health")
            assert health_resp.status_code == 200, f"Health returned {health_resp.status_code}: {health_resp.text}"
            health_data = health_resp.json()
            logger.info(f"GET /health response: {health_data}")
            assert health_data["status"] == "ok"
            assert health_data["routing_mode"] == "worker_pool"
            assert health_data["pool"]["active_workers"] == 2
            assert health_data["pool"]["total_capacity"] == 4
            assert health_data["pool"]["available_slots"] == 4

            # STEP 3: POST /join-meeting (First Session: sess-alpha)
            logger.info("\n--- STEP 3: Testing POST /join-meeting (sess-alpha) ---")
            join_payload_a = {
                "session_id": "sess-alpha",
                "meeting_url": "https://teams.microsoft.com/l/meetup-join/test-alpha",
                "bot_name": "Mia - Bot Alpha",
            }
            join_resp_a = await client.post("/join-meeting", json=join_payload_a)
            assert join_resp_a.status_code == 200, f"Join A failed: {join_resp_a.status_code} {join_resp_a.text}"
            join_data_a = join_resp_a.json()
            logger.info(f"POST /join-meeting (sess-alpha) response: {join_data_a}")
            assert join_data_a["status"] == "bot_spawned"
            assert join_data_a["session_id"] == "sess-alpha"
            assert isinstance(join_data_a["pid"], int) and join_data_a["pid"] > 0
            pid_a = join_data_a["pid"]
            logger.info(f"Session sess-alpha running on Worker PID: {pid_a}")

            # STEP 4: Duplicate Join Check (sess-alpha duplicate request)
            logger.info("\n--- STEP 4: Testing Duplicate POST /join-meeting (sess-alpha) ---")
            dup_resp_a = await client.post("/join-meeting", json=join_payload_a)
            assert dup_resp_a.status_code == 200, f"Duplicate join unexpected status: {dup_resp_a.status_code}"
            dup_data_a = dup_resp_a.json()
            logger.info(f"Duplicate POST /join-meeting response: {dup_data_a}")
            assert dup_data_a["status"] == "already_running"
            assert dup_data_a["session_id"] == "sess-alpha"

            # STEP 5: POST /join-meeting (Second Session: sess-beta)
            logger.info("\n--- STEP 5: Testing POST /join-meeting (sess-beta) ---")
            join_payload_b = {
                "session_id": "sess-beta",
                "meeting_url": "https://teams.microsoft.com/l/meetup-join/test-beta",
                "bot_name": "Mia - Bot Beta",
            }
            join_resp_b = await client.post("/join-meeting", json=join_payload_b)
            assert join_resp_b.status_code == 200, f"Join B failed: {join_resp_b.status_code} {join_resp_b.text}"
            join_data_b = join_resp_b.json()
            logger.info(f"POST /join-meeting (sess-beta) response: {join_data_b}")
            assert join_data_b["status"] == "bot_spawned"
            assert join_data_b["session_id"] == "sess-beta"
            assert isinstance(join_data_b["pid"], int) and join_data_b["pid"] > 0
            pid_b = join_data_b["pid"]
            logger.info(f"Session sess-beta running on Worker PID: {pid_b}")

            # STEP 6: Telemetry Verification
            logger.info("\n--- STEP 6: Verifying Pool Telemetry With 2 Active Sessions ---")
            health_resp2 = await client.get("/health")
            health_data2 = health_resp2.json()
            logger.info(f"Pool state: active_sessions={health_data2['pool']['active_sessions']}, available_slots={health_data2['pool']['available_slots']}")
            assert health_data2["pool"]["active_sessions"] == 2
            assert health_data2["pool"]["available_slots"] == 2

            # STEP 7: POST /stop-meeting on sess-alpha (Session Teardown Isolation)
            logger.info("\n--- STEP 7: Testing POST /stop-meeting on sess-alpha ---")
            stop_resp_a = await client.post("/stop-meeting", json={"session_id": "sess-alpha"})
            assert stop_resp_a.status_code == 200, f"Stop A failed: {stop_resp_a.status_code} {stop_resp_a.text}"
            stop_data_a = stop_resp_a.json()
            logger.info(f"POST /stop-meeting (sess-alpha) response: {stop_data_a}")
            assert stop_data_a["status"] == "stopped"
            assert stop_data_a["session_id"] == "sess-alpha"

            # Verify sess-beta is STILL ACTIVE and healthy
            status_beta = await manager.get_session_status("sess-beta")
            logger.info(f"Status of sess-beta after sess-alpha stopped: {status_beta}")
            assert status_beta is not None
            assert status_beta.get("session_id") == "sess-beta"
            assert status_beta.get("state") in ("READY", "JOINING", "ACTIVE")

            # STEP 8: POST /service-off on sess-beta (Graceful Session Departure)
            logger.info("\n--- STEP 8: Testing POST /service-off on sess-beta ---")
            soff_resp_b = await client.post("/service-off", json={"session_id": "sess-beta"})
            assert soff_resp_b.status_code == 200, f"Service-off failed: {soff_resp_b.status_code} {soff_resp_b.text}"
            soff_data_b = soff_resp_b.json()
            logger.info(f"POST /service-off (sess-beta) response: {soff_data_b}")
            assert soff_data_b["status"] == "service_off_completed"
            assert soff_data_b["session_id"] == "sess-beta"

            # Verify flag file was created
            flag_path = os.path.join("interviews", "sess-beta", "service_off.flag")
            assert os.path.exists(flag_path), f"Expected flag file at {flag_path}"
            logger.info(f"Verified service_off.flag exists at {flag_path}")

            # Verify pool capacity returned to 0 active sessions and workers are still alive!
            health_resp3 = await client.get("/health")
            health_data3 = health_resp3.json()
            logger.info(f"Pool state after service-off: active_sessions={health_data3['pool']['active_sessions']}, available_slots={health_data3['pool']['available_slots']}")
            assert health_data3["pool"]["active_sessions"] == 0
            assert health_data3["pool"]["active_workers"] == 2

            # STEP 9: Idempotent POST /stop-meeting on Unknown Session
            logger.info("\n--- STEP 9: Testing Idempotent POST /stop-meeting on Unknown Session ---")
            stop_resp_unknown = await client.post("/stop-meeting", json={"session_id": "sess-unknown"})
            assert stop_resp_unknown.status_code == 200
            stop_data_unknown = stop_resp_unknown.json()
            logger.info(f"POST /stop-meeting (unknown) response: {stop_data_unknown}")
            assert stop_data_unknown["status"] == "stopped"
            assert stop_data_unknown["session_id"] == "sess-unknown"
            assert stop_data_unknown["detail"] == "not_active"

            logger.info("\n================================================================================")
            logger.info("PHASE 2E PUBLIC API REAL-PROCESS INTEGRATION TESTS PASSED (100%)")
            logger.info("================================================================================")

        finally:
            # STEP 10: Graceful Shutdown Lifecycle
            logger.info("\n--- STEP 10: Graceful Shutdown of FastAPI & BrowserManager ---")
            workers = list(manager.worker_pool.get_all_workers())
            worker_pids = [w.process.pid for w in workers if w.process]
            logger.info(f"Workers to shut down: {worker_pids}")

            await shutdown_browser_service()
            assert manager.state == ManagerState.STOPPED
            logger.info(f"BrowserManager shut down cleanly. State: {manager.state}")

            # Reset config default
            config.ENABLE_BROWSER_WORKER_POOL = False

            # Verify each worker subprocess exited cleanly
            for w in workers:
                if w.process:
                    exit_code = w.process.poll()
                    logger.info(f"Worker {w.worker_id} (PID {w.process.pid}) exit code: {exit_code}")
                    assert exit_code is not None, f"Worker {w.worker_id} did not terminate!"

            logger.info("Zero orphan worker processes verified.")


if __name__ == "__main__":
    asyncio.run(verify_phase2e_public_api_real())
