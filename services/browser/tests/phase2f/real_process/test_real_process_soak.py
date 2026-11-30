"""
Real-Process Soak Test Module for Phase 2F Gate A Remediation.
Standardized in PHASE_2F_REAL_PROCESS_SOAK_HARNESS_DESIGN.md.

Validates the Browser Worker Pool architecture under genuine real-process conditions:
- Spawns real Python worker subprocesses (services.browser.src.worker.worker_server).
- Communicates via actual loopback HTTP IPC over ephemeral kernel ports.
- Launches real Chromium browser instances via Playwright.
- Creates and destroys real BrowserContext and Page instances.
- Exercises local loopback page navigation and DOM interaction.
- Profiles true process tree RSS, private committed bytes, host memory, and CPU.
- Enforces strict process ownership validation to eliminate PID reuse hazards.

SAFETY GUARD: Skipped by default. Requires explicit PHASE_2F_ENABLE_REAL_PROCESS_SOAK=true.
"""

import os
import sys
import time
import uuid
import asyncio
import pytest
from loguru import logger

from .test_environment import RealProcessTestEnvironment
from .process_registry import ProcessRegistry
from .resource_sampler import ResourceSampler
from .session_churn import SessionChurnController
from .soak_controller import SoakController


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("PHASE_2F_ENABLE_REAL_PROCESS_SOAK", "false").lower() != "true",
    reason="Real-process 30-minute soak test requires explicit Stage 2 authorization (PHASE_2F_ENABLE_REAL_PROCESS_SOAK=true)",
)
async def test_real_process_30min_soak():
    """
    Genuine 30-minute (1,800-second) wall-clock soak test executing real worker subprocesses
    and real Chromium instances.
    """
    test_run_id = f"real-soak-{uuid.uuid4().hex[:8]}"
    duration_seconds = float(os.getenv("PHASE_2F_SOAK_DURATION_SECONDS", "1800.0"))
    sampling_interval = float(os.getenv("PHASE_2F_SAMPLING_INTERVAL_SECONDS", "15.0"))

    logger.info(f"[RealProcessSoak] Initializing 30-minute real-process soak test (run_id: {test_run_id}, duration: {duration_seconds}s)...")

    # 1. Initialize environment & local test server
    env = RealProcessTestEnvironment(
        min_workers=2,
        max_workers=5,
        max_sessions_per_worker=2,
        queue_capacity=5,
    )
    env.start_test_server()

    # 2. Initialize registries and telemetry
    registry = ProcessRegistry(test_run_id=test_run_id)
    sampler = ResourceSampler(
        test_run_id=test_run_id,
        process_registry=registry,
        sampling_interval_seconds=sampling_interval,
    )

    manager = env.create_manager()

    churn = SessionChurnController(
        manager=manager,
        sampler=sampler,
        test_page_url_generator=env.get_test_page_url,
        max_concurrent_sessions=8,
        default_session_lifetime_seconds=30.0,
    )

    controller = SoakController(
        manager=manager,
        registry=registry,
        sampler=sampler,
        churn=churn,
        target_duration_seconds=duration_seconds,
    )

    try:
        # 3. Initialize Manager & prewarm workers
        logger.info("[RealProcessSoak] Prewarming worker pool with real subprocesses...")
        await manager.initialize()

        # Register worker subprocesses in ProcessRegistry
        for worker in manager.worker_pool.get_all_workers():
            if worker.process and worker.process.pid:
                registry.register_process(
                    pid=worker.process.pid,
                    parent_pid=os.getpid(),
                    worker_id=worker.worker_id,
                    worker_generation=worker.generation,
                    role="worker_server",
                )

        assert manager.worker_pool.active_worker_count >= 2

        # 4. Start background telemetry sampling
        controller._running = True
        await controller.start_sampling_loop()

        # 5. Workload Churn Loop
        start_time = time.monotonic()
        iteration = 0

        logger.info(f"[RealProcessSoak] Starting sustained session churn loop for {duration_seconds}s...")

        while time.monotonic() - start_time < duration_seconds:
            iteration += 1

            # Check if any hard stop triggered
            if controller._hard_stop_triggered:
                logger.critical(f"[RealProcessSoak] ABORTING: {controller._hard_stop_reason}")
                break

            # Create session if below concurrency target
            if churn.active_session_count < 6:
                try:
                    await churn.create_and_verify_session()
                except Exception as e:
                    logger.warning(f"[RealProcessSoak] Session creation error: {e}")

            # Churn oldest session if held for > 30s
            now_m = time.time()
            async with churn._lock:
                to_release = [
                    sid for sid, rec in churn._active_sessions.items()
                    if now_m - rec["created_at"] >= churn.default_session_lifetime
                ]

            for sid in to_release:
                await churn.release_session(sid)

            await asyncio.sleep(1.0)

        # 6. Capture final telemetry snapshot
        sampler.capture_snapshot(manager)

    finally:
        # 7. Complete teardown & audit
        audit = await controller.execute_shutdown_and_cleanup()
        await env.teardown()

        # Save empirical report
        report_dir = os.path.join(os.path.dirname(__file__), "..", "reports")
        report_path = os.path.join(report_dir, "real_process_soak_report.json")
        sampler.save_json_report(report_path)

        # Final assertions
        assert audit["is_clean"], f"Lingering processes detected: {audit['lingering_active_pids']}"
        assert not controller.hard_stop_triggered, f"Soak test was aborted due to hard stop: {controller.hard_stop_reason}"
        contract_passed, contract_msg, contract_data = controller.evaluate_workload_contract()
        assert contract_passed, f"Workload contract validation failed: {contract_msg}"
        summary = sampler.generate_summary()
        assert summary["total_sample_count"] >= 1
        logger.info(f"[RealProcessSoak] Soak run complete ({contract_data['status']}). Report saved to {report_path}")
