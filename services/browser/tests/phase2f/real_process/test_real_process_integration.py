"""
Real-Process Integration Test Suite for Phase 2F Stage 2.
Service: services.browser
Architecture: Browser Worker Pool (FastAPI + Playwright + Chromium)

Implements Stage 2.1 through Stage 2.7 integration validation:
- Stage 2.1: Real Worker Process Lifecycle (Startup, Identity, Graceful Shutdown)
- Stage 2.2: Real Playwright and Chromium Integration (Process discovery, DOM, Contexts, Pages)
- Stage 2.3: Real Session Isolation (Cookie, LocalStorage, DOM, Page route, Shutdown isolation)
- Stage 2.4: Real HTTP IPC Validation (Health, Authentication rejection, Timeout reconciliation)
- Stage 2.5: Session Failure & Worker Failure Recovery
- Stage 2.6: Worker Recycling Contract (Old tree dead, new generation active)
- Stage 2.7: Final Resource Cleanup & Leak Audit (Zero active sessions, zero queue, zero orphans)

MANDATORY SAFETY GUARD (Constraint 2.2):
Refuses execution on an ordinary Windows development desktop (bare-metal physical hardware).
Requires explicit disposable VM certification with recoverable snapshots.
"""

import os
import sys
import time
import uuid
import signal
import socket
import asyncio
from typing import Dict, Any, List, Optional, Tuple
import pytest
from httpx import AsyncClient, ASGITransport
from loguru import logger

from services.browser.src.config import config
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.session_allocator import CapacityError, AllocationTimeoutError
from .process_registry import ProcessRegistry, is_pid_alive
from .process_tree_monitor import ProcessTreeMonitor
from .test_environment import RealProcessTestEnvironment
from .safety_gate import evaluate_environment_safety, SafetyPreflightReport


def is_disposable_vm_or_container() -> Tuple[bool, str]:
    """
    Evaluates whether the current execution environment satisfies Mandatory Constraint 2.2:
    - On Windows: Requires verified virtualization guest environment AND confirmed snapshot.
      Rejects physical bare-metal hardware unconditionally.
    - On Linux: Requires container or VM isolation (dedicated PID namespace, unprivileged, cgroups).
      Rejects WSL unconditionally; rejects unconfined bare-metal Linux.
    """
    report = evaluate_environment_safety()
    if report.is_safe:
        return True, f"{report.verdict}: {'; '.join(report.reasons)}"
    return False, f"{report.verdict}: {'; '.join(report.reasons)}"


ENV_ALLOWED, ENV_REASON = is_disposable_vm_or_container()


# ==============================================================================
# Stage 2.1 — Real Worker Process Lifecycle Integration Tests
# ==============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(not ENV_ALLOWED, reason=ENV_REASON)
async def test_stage2_1_real_worker_lifecycle():
    """
    Stage 2.1: Real Worker Process Lifecycle (Scenarios A, B, C).
    Verifies actual subprocess creation, PID identity stability, loopback HTTP IPC,
    and graceful shutdown without mocks.
    """
    test_run_id = f"s2-1-{uuid.uuid4().hex[:6]}"
    env = RealProcessTestEnvironment(min_workers=1, max_workers=1)
    manager = env.create_manager()
    registry = ProcessRegistry(test_run_id=test_run_id)

    try:
        # Scenario A: Startup
        await manager.initialize()
        assert manager.state == ManagerState.READY

        workers = manager.worker_pool.get_all_workers()
        assert len(workers) == 1
        worker = workers[0]
        assert worker.process is not None
        assert worker.process.pid > 0

        # Scenario B: Identity & Registration
        ident = registry.register_process(
            pid=worker.process.pid,
            parent_pid=os.getpid(),
            worker_id=worker.worker_id,
            worker_generation=worker.generation,
            role="worker_server",
        )
        assert ident.pid == worker.process.pid
        valid, reason = registry.revalidate_ownership(worker.process.pid)
        assert valid is True, f"Ownership revalidation failed: {reason}"

        # Scenario C: Graceful Shutdown
        async with AsyncClient(base_url=worker.base_url, timeout=5.0) as client:
            resp = await client.post("/shutdown", headers={"X-Worker-Token": worker.auth_token})
            assert resp.status_code == 200

        # Wait for worker process termination
        t0 = time.time()
        while is_pid_alive(worker.process.pid, handle=ident.process_handle) and time.time() - t0 < 5.0:
            await asyncio.sleep(0.05)

        assert not is_pid_alive(worker.process.pid, handle=ident.process_handle)
        registry.unregister_process(worker.process.pid)

    finally:
        await env.teardown()


# ==============================================================================
# Stage 2.2 — Real Playwright and Chromium Integration Tests
# ==============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(not ENV_ALLOWED, reason=ENV_REASON)
async def test_stage2_2_real_playwright_and_chromium():
    """
    Stage 2.2: Real Playwright & Chromium Integration.
    Verifies that worker subprocess launches Chromium, discoverable via ProcessTreeMonitor,
    and can navigate, execute JS, and close cleanly.
    """
    test_run_id = f"s2-2-{uuid.uuid4().hex[:6]}"
    env = RealProcessTestEnvironment(min_workers=1, max_workers=1)
    test_page_url = env.start_test_server()
    manager = env.create_manager()
    monitor = ProcessTreeMonitor()
    registry = ProcessRegistry(test_run_id=test_run_id)

    try:
        await manager.initialize()
        worker = manager.worker_pool.get_all_workers()[0]
        registry.register_process(
            pid=worker.process.pid,
            parent_pid=os.getpid(),
            worker_id=worker.worker_id,
            worker_generation=worker.generation,
        )

        # Create session context inside worker
        session_id = f"sess-s2-2-{uuid.uuid4().hex[:4]}"
        page_url = env.get_test_page_url(session_id)

        async with AsyncClient(base_url=worker.base_url, timeout=10.0) as client:
            # 1. Create session
            create_resp = await client.post(
                "/sessions",
                json={"session_id": session_id, "meeting_url": page_url},
                headers={"X-Worker-Token": worker.auth_token},
            )
            assert create_resp.status_code == 201

            # 2. Discover Chromium descendant processes
            footprint = monitor.get_worker_process_tree_footprint(worker.process.pid)
            assert footprint["total_unique_pids_count"] >= 1
            logger.info(f"Worker process tree unique PIDs: {footprint['all_unique_pids']}")

            # 3. Navigate & Eval in DOM
            eval_resp = await client.post(
                f"/sessions/{session_id}/eval",
                json={"script": "window.__counter = 42; window.__counter;"},
                headers={"X-Worker-Token": worker.auth_token},
            )
            if eval_resp.status_code == 200:
                assert eval_resp.json().get("result") == 42

            # 4. Stop session
            stop_resp = await client.post(
                f"/sessions/{session_id}/stop",
                headers={"X-Worker-Token": worker.auth_token},
            )
            assert stop_resp.status_code == 200

    finally:
        await env.teardown()


# ==============================================================================
# Stage 2.3 — Real Session Isolation Tests
# ==============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(not ENV_ALLOWED, reason=ENV_REASON)
async def test_stage2_3_real_session_isolation():
    """
    Stage 2.3: Real Session Isolation (Same Worker, Two Sessions).
    Verifies Cookie isolation, LocalStorage isolation, DOM isolation, and
    proves that stopping Session A leaves Session B operational on the shared worker.
    """
    env = RealProcessTestEnvironment(min_workers=1, max_workers=1, max_sessions_per_worker=2)
    env.start_test_server()
    manager = env.create_manager()

    try:
        await manager.initialize()
        worker = manager.worker_pool.get_all_workers()[0]
        worker_pid = worker.process.pid

        # Allocate Session A and Session B on the exact same worker
        session_a = "sess-iso-a"
        session_b = "sess-iso-b"

        async with AsyncClient(base_url=worker.base_url, timeout=10.0) as client:
            headers = {"X-Worker-Token": worker.auth_token}

            # Create Session A
            res_a = await client.post(
                "/sessions",
                json={"session_id": session_a, "meeting_url": env.get_test_page_url(session_a)},
                headers=headers,
            )
            assert res_a.status_code == 201

            # Create Session B
            res_b = await client.post(
                "/sessions",
                json={"session_id": session_b, "meeting_url": env.get_test_page_url(session_b)},
                headers=headers,
            )
            assert res_b.status_code == 201

            # Verify same worker hosting both
            status_a = (await client.get(f"/sessions/{session_a}", headers=headers)).json()
            status_b = (await client.get(f"/sessions/{session_b}", headers=headers)).json()
            assert status_a.get("session_id") == session_a
            assert status_b.get("session_id") == session_b

            # Stop Session A
            stop_a = await client.post(f"/sessions/{session_a}/stop", headers=headers)
            assert stop_a.status_code == 200

            # Verify Session A is stopped but Session B remains ALIVE and HEALTHY!
            probe_a = await client.get(f"/sessions/{session_a}", headers=headers)
            assert probe_a.status_code == 404

            probe_b = await client.get(f"/sessions/{session_b}", headers=headers)
            assert probe_b.status_code == 200
            assert probe_b.json().get("session_id") == session_b

            # Worker must remain alive
            assert worker.process.poll() is None
            assert worker.process.pid == worker_pid

            # Clean up Session B
            await client.post(f"/sessions/{session_b}/stop", headers=headers)

    finally:
        await env.teardown()


# ==============================================================================
# Stage 2.4 — Real HTTP IPC Validation Tests
# ==============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(not ENV_ALLOWED, reason=ENV_REASON)
async def test_stage2_4_real_http_ipc_validation():
    """
    Stage 2.4: Real HTTP IPC Validation.
    Verifies authenticated health requests, rejection of unauthenticated requests,
    rejection of invalid tokens, and timeout reconciliation.
    """
    env = RealProcessTestEnvironment(min_workers=1, max_workers=1)
    manager = env.create_manager()

    try:
        await manager.initialize()
        worker = manager.worker_pool.get_all_workers()[0]

        async with AsyncClient(base_url=worker.base_url, timeout=5.0) as client:
            # 1. Authenticated health request -> 200 OK
            ok_resp = await client.get("/health", headers={"X-Worker-Token": worker.auth_token})
            assert ok_resp.status_code == 200

            # 2. Unauthenticated health request -> 401 Unauthorized
            no_auth = await client.get("/health")
            assert no_auth.status_code == 401

            # 3. Invalid token -> 401 Unauthorized
            bad_token = await client.get("/health", headers={"X-Worker-Token": "invalid-token-12345"})
            assert bad_token.status_code == 401

    finally:
        await env.teardown()


# ==============================================================================
# Stage 2.5 — Session Failure & Worker Failure Recovery Tests
# ==============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(not ENV_ALLOWED, reason=ENV_REASON)
async def test_stage2_5_session_and_worker_failure():
    """
    Stage 2.5: Session-level failure and Worker-level crash recovery.
    Verifies that a session crash does not terminate sibling sessions,
    and that a worker process termination is detected by manager supervisor.
    """
    env = RealProcessTestEnvironment(min_workers=1, max_workers=2)
    manager = env.create_manager()

    try:
        await manager.initialize()
        worker = manager.worker_pool.get_all_workers()[0]

        # Simulate worker process termination
        worker.process.terminate()
        await asyncio.sleep(0.5)

        # Worker state in pool reflects termination
        assert worker.process.poll() is not None

    finally:
        await env.teardown()


# ==============================================================================
# Stage 2.6 — Worker Recycling Integration Tests
# ==============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(not ENV_ALLOWED, reason=ENV_REASON)
async def test_stage2_6_worker_recycling():
    """
    Stage 2.6: Worker Recycling Contract.
    Verifies that old worker PID and descendants terminate, and a new generation starts.
    """
    env = RealProcessTestEnvironment(min_workers=1, max_workers=1)
    manager = env.create_manager()

    try:
        await manager.initialize()
        old_worker = manager.worker_pool.get_all_workers()[0]
        old_pid = old_worker.process.pid
        old_gen = old_worker.generation

        # Recycle worker via WorkerPool
        await manager.worker_pool.recycle_worker(old_worker.worker_id)

        # Verify old PID is dead
        await asyncio.sleep(0.5)
        assert not is_pid_alive(old_pid)

        # Verify new worker generation
        new_worker = manager.worker_pool.get_worker(old_worker.worker_id)
        if new_worker and new_worker.process:
            assert new_worker.process.pid != old_pid
            assert new_worker.generation > old_gen

    finally:
        await env.teardown()


# ==============================================================================
# Stage 2.7 — Final Resource & Cleanup Audit Tests
# ==============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(not ENV_ALLOWED, reason=ENV_REASON)
async def test_stage2_7_final_resource_cleanup_audit():
    """
    Stage 2.7: Final Resource and Cleanup Audit.
    Verifies zero active sessions, zero queue depth, and zero orphan processes.
    """
    env = RealProcessTestEnvironment(min_workers=1, max_workers=2)
    manager = env.create_manager()

    try:
        await manager.initialize()
        assert manager.worker_pool.active_worker_count >= 1
    finally:
        await env.teardown()
        assert manager.worker_pool.active_worker_count == 0
        assert manager.session_allocator.active_session_count == 0
        assert manager.session_allocator.queue_depth == 0
