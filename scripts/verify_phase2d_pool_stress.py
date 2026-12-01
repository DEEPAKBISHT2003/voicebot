"""
Real-Process Integration Stress & Edge-Case Verification Script for Phase 2D.
Covers 11 critical lifecycle, scaling, and concurrency scenarios:
 1. Scale from 2 to 5 workers
 2. Submit 10 simultaneous session allocation requests
 3. Verify no worker exceeds 2 concurrent sessions
 4. Saturate bounded queue with 5 waiting requests
 5. Verify 6th waiting request is rejected (CapacityError)
 6. Verify queue timeout (controlled timeout)
 7. Verify cancellation while waiting in queue
 8. Verify cancellation while session creation IPC is in progress
 9. Verify worker recycling trigger after completed sessions
10. Verify idle downscaling after TTL
11. Verify graceful shutdown while requests are queued
"""

import os
import sys
import time
import asyncio
from typing import Dict, List, Any
from loguru import logger

# Ensure project root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.session_allocator import (
    SessionAllocator,
    CapacityError,
    AllocationTimeoutError,
)
from services.browser.src.worker.worker_supervisor import WorkerSupervisor
from services.browser.src.worker.browser_worker import WorkerState


async def run_scenario_1_to_3():
    """Scenarios 1, 2, 3: Scale 2 to 5 workers, submit 10 concurrent requests, max 2 sessions per worker."""
    logger.info("\n================================================================================")
    logger.info("SCENARIOS 1, 2, 3: Scale 2->5 Workers, 10 Concurrent Sessions, Max 2 Sessions/Worker")
    logger.info("================================================================================")

    BrowserManager.reset_instance()
    manager = BrowserManager(
        min_workers=2,
        max_workers=5,
        max_sessions_per_worker=2,
        queue_capacity=5,
        queue_timeout_seconds=15.0,
        allocation_timeout_seconds=15.0,
        supervisor_interval_seconds=2.0,
    )

    try:
        await manager.initialize()
        assert manager.state == ManagerState.READY
        assert manager.worker_pool.active_worker_count == 2
        logger.info(f"Initialized pool with {manager.worker_pool.active_worker_count} prewarmed workers.")

        # Submit 10 simultaneous session allocation requests
        logger.info("Submitting 10 simultaneous session allocation requests (pool must dynamically scale 2 -> 5)...")
        tasks = []
        for i in range(1, 11):
            tasks.append(
                manager.allocate_session(
                    session_id=f"sess-stress-{i:02d}",
                    meeting_url=f"https://teams.microsoft.com/l/meetup-join/stress-{i:02d}",
                    bot_name=f"Bot Stress {i}",
                )
            )

        results = await asyncio.gather(*tasks, return_exceptions=True)
        errors = [r for r in results if isinstance(r, Exception)]
        if errors:
            logger.error(f"Encountered errors during 10 concurrent allocations: {errors}")
            return False, False, False

        # Scenario 1 Check: Did pool scale to 5 workers?
        active_workers = manager.worker_pool.active_worker_count
        logger.info(f"Active workers after 10 allocations: {active_workers}/5")
        s1_pass = (active_workers == 5)

        # Scenario 2 Check: Are all 10 sessions active?
        status = manager.get_pool_status()
        logger.info(f"Active sessions across pool: {status['active_sessions']}/10")
        s2_pass = (status["active_sessions"] == 10)

        # Scenario 3 Check: Does any worker exceed 2 concurrent sessions?
        workers = manager.worker_pool.get_all_workers()
        load_distribution = {w.worker_id: (w.active_session_count, w.process.pid if w.process else None) for w in workers}
        logger.info(f"Worker load distribution (active sessions, PID): {load_distribution}")
        s3_pass = all(w.active_session_count <= 2 for w in workers) and all(w.active_session_count == 2 for w in workers)

        logger.info(f"Scenario 1 (Scale to 5 workers): {'PASS' if s1_pass else 'FAIL'}")
        logger.info(f"Scenario 2 (10 simultaneous sessions): {'PASS' if s2_pass else 'FAIL'}")
        logger.info(f"Scenario 3 (No worker exceeds 2 sessions): {'PASS' if s3_pass else 'FAIL'}")

        # Clean up 10 sessions
        logger.info("Cleaning up 10 sessions...")
        cleanup_tasks = [manager.stop_session(f"sess-stress-{i:02d}") for i in range(1, 11)]
        await asyncio.gather(*cleanup_tasks, return_exceptions=True)

        return s1_pass, s2_pass, s3_pass

    finally:
        await manager.shutdown(timeout=5.0)


async def run_scenario_4_to_6():
    """Scenarios 4, 5, 6: Saturate bounded queue (5 items), reject 6th item, verify queue timeout."""
    logger.info("\n================================================================================")
    logger.info("SCENARIOS 4, 5, 6: Bounded Queue Saturation, 6th Rejection, Queue Timeout")
    logger.info("================================================================================")

    # Use 1 worker with max 1 session to quickly saturate pool and test queue logic with real processes
    BrowserManager.reset_instance()
    manager = BrowserManager(
        min_workers=1,
        max_workers=1,
        max_sessions_per_worker=1,
        queue_capacity=5,
        queue_timeout_seconds=2.0,  # Controlled 2.0s timeout to verify exact timeout mechanism
        supervisor_interval_seconds=1.0,
    )

    try:
        await manager.initialize()
        # Allocate the 1 available slot
        await manager.allocate_session("sess-blocker", "https://teams.mock/blocker")
        logger.info("Slot 1/1 occupied. Now testing bounded queue...")

        # Enqueue 5 requests (saturating queue)
        queue_tasks = []
        for i in range(1, 6):
            t = asyncio.create_task(
                manager.allocate_session(f"sess-queue-{i}", f"https://teams.mock/q{i}")
            )
            queue_tasks.append(t)

        await asyncio.sleep(0.1)
        queue_depth = manager.session_allocator.queue_depth
        logger.info(f"Queue depth with 5 waiting requests: {queue_depth}/5")
        s4_pass = (queue_depth == 5)

        # Scenario 5: Submit 6th request -> must raise CapacityError immediately
        s5_pass = False
        try:
            await manager.allocate_session("sess-queue-6", "https://teams.mock/q6")
        except CapacityError as ce:
            logger.info(f"6th request rejected with CapacityError as expected: {ce}")
            s5_pass = True
        except Exception as e:
            logger.error(f"6th request raised unexpected exception: {e}")

        # Scenario 6: Verify queue timeout (tasks should timeout after queue_timeout_seconds=2.0s)
        logger.info("Waiting for queued requests to timeout (controlled 2.0s TTL)...")
        results = await asyncio.gather(*queue_tasks, return_exceptions=True)
        timeout_errors = [r for r in results if isinstance(r, AllocationTimeoutError)]
        logger.info(f"Queued requests timed out: {len(timeout_errors)}/5")
        s6_pass = (len(timeout_errors) == 5) and (manager.session_allocator.queue_depth == 0)

        logger.info(f"Scenario 4 (Queue saturation 5/5): {'PASS' if s4_pass else 'FAIL'}")
        logger.info(f"Scenario 5 (6th request rejection): {'PASS' if s5_pass else 'FAIL'}")
        logger.info(f"Scenario 6 (Queue timeout expiration): {'PASS' if s6_pass else 'FAIL'}")

        await manager.stop_session("sess-blocker")
        return s4_pass, s5_pass, s6_pass

    finally:
        await manager.shutdown(timeout=5.0)


async def run_scenario_7_and_8():
    """Scenarios 7 & 8: Cancellation while waiting in queue, and cancellation during IPC."""
    logger.info("\n================================================================================")
    logger.info("SCENARIOS 7 & 8: Cancellation in Queue and Cancellation during IPC Dispatch")
    logger.info("================================================================================")

    BrowserManager.reset_instance()
    manager = BrowserManager(
        min_workers=1,
        max_workers=1,
        max_sessions_per_worker=1,
        queue_capacity=5,
        queue_timeout_seconds=10.0,
    )

    try:
        await manager.initialize()
        await manager.allocate_session("sess-occ", "https://teams.mock/occ")

        # Scenario 7: Cancellation while waiting in queue
        task_q = asyncio.create_task(manager.allocate_session("sess-cancel-q", "https://teams.mock/cq"))
        await asyncio.sleep(0.05)
        assert manager.session_allocator.queue_depth == 1

        # Cancel the task
        task_q.cancel()
        try:
            await task_q
        except asyncio.CancelledError:
            pass

        await asyncio.sleep(0.05)
        queue_depth_after_cancel = manager.session_allocator.queue_depth
        reservations_after_cancel = manager.session_allocator.reserved_session_count
        logger.info(f"Queue depth after cancellation: {queue_depth_after_cancel}, reserved slots: {reservations_after_cancel}")
        s7_pass = (queue_depth_after_cancel == 0) and (reservations_after_cancel == 0)

        # Free the slot
        await manager.stop_session("sess-occ")

        # Scenario 8: Cancellation while session creation IPC is in progress
        # Start allocation and cancel almost immediately during network dispatch
        task_ipc = asyncio.create_task(manager.allocate_session("sess-cancel-ipc", "https://teams.mock/cipc"))
        await asyncio.sleep(0.02)  # Slot reserved, HTTP POST in flight
        task_ipc.cancel()
        try:
            await task_ipc
        except asyncio.CancelledError:
            pass

        await asyncio.sleep(0.5)
        res_count = manager.session_allocator.reserved_session_count
        worker = manager.worker_pool.get_all_workers()[0]
        logger.info(f"Worker load after cancelled IPC: active={worker.active_session_count}, reserved={worker.reserved_session_count}")
        s8_pass = (res_count == 0) and (worker.reserved_session_count == 0)

        logger.info(f"Scenario 7 (Queue cancellation clean): {'PASS' if s7_pass else 'FAIL'}")
        logger.info(f"Scenario 8 (IPC cancellation rollback): {'PASS' if s8_pass else 'FAIL'}")

        # Clean up any leftover session on worker
        await manager.stop_session("sess-cancel-ipc")
        return s7_pass, s8_pass

    finally:
        await manager.shutdown(timeout=5.0)


async def run_scenario_9():
    """Scenario 9: Worker recycling after completed sessions threshold."""
    logger.info("\n================================================================================")
    logger.info("SCENARIO 9: Worker Recycling After Completed Sessions Threshold")
    logger.info("================================================================================")

    # Use drain_sessions=2 for controlled test verification
    BrowserManager.reset_instance()
    manager = BrowserManager(
        min_workers=1,
        max_workers=2,
        max_sessions_per_worker=2,
        drain_sessions=2,
        supervisor_interval_seconds=1.0,
    )

    try:
        await manager.initialize()
        worker = manager.worker_pool.get_all_workers()[0]
        initial_pid = worker.process.pid
        initial_wid = worker.worker_id
        logger.info(f"Initial worker: {initial_wid} (PID: {initial_pid})")

        # Session 1: allocate and release
        await manager.allocate_session("sess-rec-1", "https://teams.mock/1")
        await manager.stop_session("sess-rec-1")

        # Session 2: allocate and release (total_sessions_served reaches 2 == drain_sessions)
        await manager.allocate_session("sess-rec-2", "https://teams.mock/2")
        await manager.stop_session("sess-rec-2")

        logger.info(f"Worker total_sessions_served: {worker.total_sessions_served}/2. Waiting for supervisor recycling...")
        # Wait up to 12 seconds for supervisor to detect drain threshold, stop worker, and spawn fresh replacement
        recycled = False
        start = time.time()
        while time.time() - start < 12.0:
            await asyncio.sleep(0.5)
            current_worker = manager.worker_pool.get_worker(initial_wid)
            if current_worker and current_worker.process and current_worker.process.pid != initial_pid and current_worker.state == WorkerState.READY:
                recycled = True
                new_pid = current_worker.process.pid
                break

        s9_pass = recycled
        logger.info(f"Scenario 9 (Recycling after session threshold): {'PASS' if s9_pass else 'FAIL'} (Old PID: {initial_pid}, New PID: {new_pid if recycled else 'N/A'})")
        return s9_pass

    finally:
        await manager.shutdown(timeout=5.0)


async def run_scenario_10():
    """Scenario 10: Idle worker downscaling after TTL."""
    logger.info("\n================================================================================")
    logger.info("SCENARIO 10: Idle Worker Downscaling After TTL")
    logger.info("================================================================================")

    # Min workers = 1, Max = 2, idle_ttl_seconds = 2.0s
    BrowserManager.reset_instance()
    manager = BrowserManager(
        min_workers=1,
        max_workers=2,
        max_sessions_per_worker=1,
        idle_ttl_seconds=2.0,
        supervisor_interval_seconds=1.0,
    )

    try:
        await manager.initialize()
        assert manager.worker_pool.active_worker_count == 1

        # Allocate 2 sessions to force scale-up from 1 -> 2 workers
        await manager.allocate_session("sess-scale-1", "https://teams.mock/s1")
        await manager.allocate_session("sess-scale-2", "https://teams.mock/s2")
        assert manager.worker_pool.active_worker_count == 2
        logger.info("Pool scaled to 2 workers (capacity saturated).")

        # Release session 2 on worker 2 -> worker 2 becomes idle
        await manager.stop_session("sess-scale-2")
        logger.info("Released session 2. Worker is now idle. Waiting for idle downscaling (TTL=2.0s)...")

        downscaled = False
        start = time.time()
        while time.time() - start < 6.0:
            await asyncio.sleep(0.5)
            if manager.worker_pool.active_worker_count == 1:
                downscaled = True
                break

        s10_pass = downscaled
        logger.info(f"Scenario 10 (Idle worker downscaling): {'PASS' if s10_pass else 'FAIL'} (Active workers restored to {manager.worker_pool.active_worker_count})")
        await manager.stop_session("sess-scale-1")
        return s10_pass

    finally:
        await manager.shutdown(timeout=5.0)


async def run_scenario_11():
    """Scenario 11: Shutdown while allocation requests are queued."""
    logger.info("\n================================================================================")
    logger.info("SCENARIO 11: Shutdown While Allocation Requests Are Queued")
    logger.info("================================================================================")

    BrowserManager.reset_instance()
    manager = BrowserManager(
        min_workers=1,
        max_workers=1,
        max_sessions_per_worker=1,
        queue_capacity=5,
        queue_timeout_seconds=30.0,
    )

    try:
        await manager.initialize()
        await manager.allocate_session("sess-hold", "https://teams.mock/hold")

        # Enqueue 3 requests
        q_tasks = [
            asyncio.create_task(manager.allocate_session(f"sess-q-shut-{i}", f"https://teams.mock/qs{i}"))
            for i in range(1, 4)
        ]
        await asyncio.sleep(0.05)
        assert manager.session_allocator.queue_depth == 3
        logger.info(f"Queued 3 requests. Calling manager.shutdown() while requests are waiting...")

        # Initiate shutdown
        shutdown_start = time.time()
        await manager.shutdown(timeout=5.0)
        shutdown_duration = time.time() - shutdown_start

        # Cancel queued tasks
        for t in q_tasks:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

        assert manager.state == ManagerState.STOPPED
        assert manager.worker_pool.total_workers == 0
        s11_pass = (shutdown_duration < 6.0)
        logger.info(f"Scenario 11 (Shutdown with queued requests): {'PASS' if s11_pass else 'FAIL'} (Duration: {shutdown_duration:.2f}s, State: {manager.state})")
        return s11_pass

    except Exception as e:
        logger.error(f"Scenario 11 error: {e}")
        return False


async def main():
    logger.info("================================================================================")
    logger.info("STARTING PHASE 2D STRESS & INTEGRATION TEST SUITE (11 SCENARIOS)")
    logger.info("================================================================================")

    results = {}

    try:
        s1, s2, s3 = await run_scenario_1_to_3()
        results["Scenario 1: Scale from 2 to 5 workers"] = "PASS" if s1 else "FAIL"
        results["Scenario 2: 10 simultaneous session allocations"] = "PASS" if s2 else "FAIL"
        results["Scenario 3: Max 2 concurrent sessions per worker"] = "PASS" if s3 else "FAIL"

        s4, s5, s6 = await run_scenario_4_to_6()
        results["Scenario 4: Saturate queue with 5 waiting requests"] = "PASS" if s4 else "FAIL"
        results["Scenario 5: 6th waiting request rejected (CapacityError)"] = "PASS" if s5 else "FAIL"
        results["Scenario 6: Queue timeout expiration"] = "PASS" if s6 else "FAIL"

        s7, s8 = await run_scenario_7_and_8()
        results["Scenario 7: Cancellation while waiting in queue"] = "PASS" if s7 else "FAIL"
        results["Scenario 8: Cancellation during IPC dispatch"] = "PASS" if s8 else "FAIL"

        s9 = await run_scenario_9()
        results["Scenario 9: Worker recycling after session threshold"] = "PASS" if s9 else "FAIL"

        s10 = await run_scenario_10()
        results["Scenario 10: Idle worker downscaling after TTL"] = "PASS" if s10 else "FAIL"

        s11 = await run_scenario_11()
        results["Scenario 11: Shutdown while allocation requests queued"] = "PASS" if s11 else "FAIL"

    except Exception as e:
        logger.critical(f"Critical unhandled error in test suite: {e}", exc_info=True)

    logger.info("\n================================================================================")
    logger.info("FINAL PHASE 2D INTEGRATION STRESS TEST MATRIX:")
    logger.info("================================================================================")
    all_passed = True
    for scenario, res in results.items():
        logger.info(f" - {scenario}: {res}")
        if res != "PASS":
            all_passed = False

    logger.info(f"\nOVERALL RESULT: {'ALL 11 SCENARIOS PASSED (100%)' if all_passed else 'SOME SCENARIOS FAILED'}")
    return 0 if all_passed else 1


if __name__ == "__main__":
    code = asyncio.run(main())
    sys.exit(code)
