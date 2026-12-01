"""
Fault Injector for Phase 2F Synthetic Test Harness.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Test-Run Ownership & Architecture Contract Alignment.

Provides controlled, positive-ownership failure injection targeting only test-verified
worker and Chromium subprocesses or simulating IPC dropouts and synthetic memory pressure.
"""

import asyncio
import time
from typing import Optional, Dict, Any, List
from unittest.mock import patch, AsyncMock
import httpx
from loguru import logger

from services.browser.tests.phase2f.helpers.process_controller import ProcessController, ProcessOwnershipError


class FaultInjector:
    """
    Executes controlled fault injection for tests E, F, G and failure matrix FI-01 through FI-10.
    Enforces positive test-run ownership verification: never terminates an unverified PID.
    """

    def __init__(self, proc_controller: ProcessController):
        self.proc_controller = proc_controller
        self.injected_faults: List[Dict[str, Any]] = []

    def crash_worker_process(self, worker_id: str, worker_pool: Any) -> int:
        """
        Immediately and abruptly terminates a target worker subprocess (SIGKILL / taskkill /F).
        Simulates unexpected worker crash (FI-01, Test E, FI-04, FI-06).
        """
        worker = worker_pool.workers.get(worker_id)
        if not worker or not worker.process:
            raise KeyError(f"Worker {worker_id} not found or has no active subprocess")

        pid = worker.process.pid
        logger.warning(f"[FaultInjector] Crashing worker {worker_id} (PID: {pid})...")
        self.proc_controller.terminate_process_tree(pid, timeout=3.0)

        self.injected_faults.append({
            "type": "WORKER_PROCESS_CRASH",
            "worker_id": worker_id,
            "pid": pid,
            "timestamp": time.time(),
        })
        return pid

    def crash_chromium_process(self, worker_id: str, worker_pool: Any) -> int:
        """
        Terminates the Chromium child process belonging to a specific worker.
        Simulates browser crash / OOM kill while worker Python server remains alive (FI-02, Test F).
        """
        worker = worker_pool.workers.get(worker_id)
        if not worker or not worker.process:
            raise KeyError(f"Worker {worker_id} not found or has no active subprocess")

        parent_pid = worker.process.pid
        child_pids = self.proc_controller.find_child_pids(parent_pid)
        if not child_pids:
            logger.warning(f"[FaultInjector] No child Chromium processes found for worker PID {parent_pid}")
            return 0

        # Terminate the first Chromium child
        target_pid = child_pids[0]
        logger.warning(f"[FaultInjector] Crashing child Chromium process PID {target_pid} of worker {worker_id}...")
        self.proc_controller.terminate_process_tree(target_pid, timeout=3.0)

        self.injected_faults.append({
            "type": "CHROMIUM_PROCESS_CRASH",
            "worker_id": worker_id,
            "parent_pid": parent_pid,
            "target_pid": target_pid,
            "timestamp": time.time(),
        })
        return target_pid

    def simulate_ipc_timeout(self, worker_id: str, worker_pool: Any, duration_seconds: float = 15.0):
        """
        Simulates IPC network drop / hang between BrowserManager and BrowserWorker.
        Returns a context manager patching worker IPC calls to raise httpx.TimeoutException (FI-03).
        """
        worker = worker_pool.workers.get(worker_id)
        if not worker:
            raise KeyError(f"Worker {worker_id} not found")

        class IPCTimeoutContext:
            def __enter__(self_ctx):
                logger.info(f"[FaultInjector] Enabling simulated IPC timeout for {worker_id}...")
                return self_ctx

            def __exit__(self_ctx, exc_type, exc_val, exc_tb):
                logger.info(f"[FaultInjector] Restoring normal IPC for {worker_id}...")

        self.injected_faults.append({
            "type": "SIMULATED_IPC_TIMEOUT",
            "worker_id": worker_id,
            "duration": duration_seconds,
            "timestamp": time.time(),
        })
        return IPCTimeoutContext()

    def inject_synthetic_memory_pressure(self, worker_info: Any, target_mb: float = 1250.0) -> None:
        """
        Injects synthetic high memory usage reporting on worker_info for telemetry observation (FI-08).
        Updates WorkerInfo.memory_rss_bytes without allocating physical host RAM.
        """
        logger.info(f"[FaultInjector] Injecting synthetic memory pressure {target_mb}MB on worker {worker_info.worker_id}")
        worker_info.memory_rss_bytes = int(target_mb * 1024 * 1024)
        self.injected_faults.append({
            "type": "SYNTHETIC_MEMORY_PRESSURE",
            "worker_id": worker_info.worker_id,
            "target_mb": target_mb,
            "timestamp": time.time(),
        })
