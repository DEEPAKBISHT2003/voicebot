"""
Pytest Fixtures and Configuration for Phase 2F Synthetic Test Harness.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Test-Run Ownership & Architecture Contract Alignment.

Provides isolated test environments, deterministic lifecycle fixtures,
process safety controls, and automatic unconditional cleanup.
"""

import os
import sys
import asyncio
from typing import AsyncGenerator, Generator
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from httpx import AsyncClient, ASGITransport

from services.browser.src.config import config
from services.browser.src.main import app, get_browser_manager, start_browser_service, shutdown_browser_service
from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.session_allocator import SessionAllocator
from services.browser.src.worker.worker_supervisor import WorkerSupervisor
from services.browser.src.worker.browser_manager import BrowserManager, ManagerState

from services.browser.tests.phase2f.helpers.queue_instrumentation import InstrumentedQueue
from services.browser.tests.phase2f.helpers.process_controller import ProcessController
from services.browser.tests.phase2f.helpers.metrics_collector import MetricsCollector
from services.browser.tests.phase2f.helpers.fault_injector import FaultInjector
from services.browser.tests.phase2f.helpers.cleanup_manager import CleanupManager
from services.browser.tests.phase2f.helpers.load_generator import LoadGenerator


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def proc_controller() -> ProcessController:
    """Fixture providing positive-ownership process controller with unique test_run_id."""
    return ProcessController()


@pytest.fixture
def cleanup_mgr(proc_controller: ProcessController) -> Generator[CleanupManager, None, None]:
    """Fixture providing CleanupManager with guaranteed teardown in finally block."""
    mgr = CleanupManager(proc_controller)
    yield mgr
    # Unconditional synchronous/async cleanup safety
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(mgr.cleanup_all())
        else:
            loop.run_until_complete(mgr.cleanup_all())
    except Exception:
        pass


@pytest.fixture
def metrics() -> MetricsCollector:
    """Fixture providing isolated metrics collector."""
    return MetricsCollector(test_id="phase2f-test")


@pytest.fixture
def fault_injector(proc_controller: ProcessController) -> FaultInjector:
    """Fixture providing controlled fault injection."""
    return FaultInjector(proc_controller)


@pytest.fixture
def load_gen() -> LoadGenerator:
    """Fixture providing concurrent synthetic load generator."""
    return LoadGenerator()


@pytest.fixture
def isolated_config():
    """
    Sets isolated test configuration for worker pool tests and restores originals on teardown.
    """
    orig_flag = config.ENABLE_BROWSER_WORKER_POOL
    orig_min = config.BROWSER_MIN_WORKERS
    orig_max = config.BROWSER_MAX_WORKERS
    orig_max_sess = config.BROWSER_MAX_SESSIONS_PER_WORKER
    orig_interval = config.BROWSER_SUPERVISOR_INTERVAL_SECONDS

    # Isolated test defaults
    config.ENABLE_BROWSER_WORKER_POOL = True
    config.BROWSER_MIN_WORKERS = 2
    config.BROWSER_MAX_WORKERS = 5
    config.BROWSER_MAX_SESSIONS_PER_WORKER = 2
    config.BROWSER_SUPERVISOR_INTERVAL_SECONDS = 1.0

    BrowserManager.reset_instance()

    yield config

    # Teardown
    config.ENABLE_BROWSER_WORKER_POOL = orig_flag
    config.BROWSER_MIN_WORKERS = orig_min
    config.BROWSER_MAX_WORKERS = orig_max
    config.BROWSER_MAX_SESSIONS_PER_WORKER = orig_max_sess
    config.BROWSER_SUPERVISOR_INTERVAL_SECONDS = orig_interval
    BrowserManager.reset_instance()


@pytest.fixture
async def test_client(isolated_config) -> AsyncGenerator[AsyncClient, None]:
    """Provides an httpx.AsyncClient connected to the Browser Service FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=35.0) as client:
        yield client


@pytest.fixture
def mock_worker_factory(proc_controller: ProcessController):
    """
    Factory fixture creating mock WorkerInfo and subprocess stubs
    with positive test-run ownership registration.
    """
    def _create(worker_id: str, generation: int = 1, port: int = 8001, max_sessions: int = 2, pid: int = 12345):
        proc = MagicMock()
        proc.pid = pid
        proc.poll.return_value = None

        proc_controller.register_worker_process(
            pid=pid,
            worker_id=worker_id,
            generation=generation,
        )

        worker = WorkerInfo(
            worker_id=worker_id,
            generation=generation,
            ipc_port=port,
            state=WorkerState.READY,
            max_sessions=max_sessions,
            process=proc,
        )
        return worker

    return _create
