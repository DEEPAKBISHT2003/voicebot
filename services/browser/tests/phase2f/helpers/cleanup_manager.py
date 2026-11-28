"""
Cleanup Manager for Phase 2F Synthetic Test Harness.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Test-Run Ownership & Architecture Contract Alignment.

Guarantees 100% reliable teardown of all test-owned sessions, workers, Chromium processes,
and temporary resources. Runs unconditionally during fixture teardown.
"""

import os
import sys
import time
import asyncio
from typing import Set, List, Dict, Any, Optional
from loguru import logger

from services.browser.tests.phase2f.helpers.process_controller import ProcessController


class CleanupManager:
    """
    Tracks and safely reaps test-created sessions, workers, and processes.
    Enforces targeted process-tree cleanup and zero lingering orphan processes.
    """

    def __init__(self, proc_controller: ProcessController):
        self.proc_controller = proc_controller
        self.active_session_ids: Set[str] = set()
        self.active_worker_pids: Set[int] = set()
        self.temp_file_paths: Set[str] = set()
        self.cleanup_audit: List[Dict[str, Any]] = []

    def register_session(self, session_id: str) -> None:
        """Register a synthetic session ID for cleanup tracking."""
        self.active_session_ids.add(session_id)

    def unregister_session(self, session_id: str) -> None:
        """Unregister a session after confirmed teardown."""
        self.active_session_ids.discard(session_id)

    def register_worker_pid(self, pid: int, worker_id: str = "worker-test", generation: int = 1) -> None:
        """Register a worker PID with positive test-run ownership metadata."""
        if pid > 0:
            self.active_worker_pids.add(pid)
            self.proc_controller.register_worker_process(
                pid=pid,
                worker_id=worker_id,
                generation=generation,
            )

    def register_temp_file(self, filepath: str) -> None:
        """Register a temporary flag or artifact for cleanup."""
        self.temp_file_paths.add(filepath)

    async def cleanup_all(self, browser_manager: Optional[Any] = None) -> Dict[str, Any]:
        """
        Executes complete teardown sequence:
        1. Drain all registered active sessions via stop_session or stop_meeting.
        2. Shut down BrowserManager and WorkerPool via shutdown().
        3. Audit lingering processes; reap remaining verified test-owned PIDs via targeted kill.
        4. Remove temporary files.
        5. Verify zero lingering processes.
        """
        start_time = time.time()
        logger.info("[CleanupManager] Starting mandatory teardown sequence...")
        report = {
            "initial_sessions_count": len(self.active_session_ids),
            "initial_workers_count": len(self.active_worker_pids),
            "sessions_drained": 0,
            "processes_reaped": 0,
            "lingering_orphans": 0,
            "errors": [],
        }

        # Step 1: Drain active sessions gracefully
        if browser_manager:
            drain_tasks = []
            for sid in list(self.active_session_ids):
                async def _drain(s_id: str):
                    try:
                        logger.debug(f"[CleanupManager] Draining session {s_id}...")
                        if hasattr(browser_manager, "stop_session"):
                            await browser_manager.stop_session(s_id)
                        elif hasattr(browser_manager, "stop_meeting"):
                            await browser_manager.stop_meeting(s_id)
                        report["sessions_drained"] += 1
                    except Exception as e:
                        logger.debug(f"[CleanupManager] Exception draining session {s_id}: {e}")
                drain_tasks.append(_drain(sid))

            if drain_tasks:
                await asyncio.gather(*drain_tasks, return_exceptions=True)
            self.active_session_ids.clear()

        # Step 2: Shut down BrowserManager if still running
        if browser_manager:
            try:
                if hasattr(browser_manager, "shutdown"):
                    logger.info("[CleanupManager] Shutting down BrowserManager via shutdown()...")
                    await browser_manager.shutdown(timeout=5.0)
                elif hasattr(browser_manager, "stop"):
                    logger.info("[CleanupManager] Shutting down BrowserManager via stop()...")
                    await browser_manager.stop()
            except Exception as e:
                report["errors"].append(f"BrowserManager shutdown error: {e}")

        # Step 3: Audit and reap test-owned worker PIDs and their Chromium children
        for pid in list(self.active_worker_pids):
            try:
                # Find children before terminating parent
                child_pids = self.proc_controller.find_child_pids(pid)
                if self.proc_controller.is_process_alive(pid):
                    logger.warning(f"[CleanupManager] Lingering worker PID {pid} detected; executing targeted termination...")
                    self.proc_controller.terminate_process_tree(pid, timeout=4.0)
                    report["processes_reaped"] += 1

                for c_pid in child_pids:
                    if self.proc_controller.is_process_alive(c_pid):
                        logger.warning(f"[CleanupManager] Lingering Chromium child PID {c_pid} detected; reaping...")
                        self.proc_controller.terminate_process_tree(c_pid, timeout=3.0)
                        report["processes_reaped"] += 1
            except Exception as e:
                report["errors"].append(f"Error terminating PID {pid}: {e}")

        self.active_worker_pids.clear()

        # Step 4: Delete temporary test files
        for fpath in list(self.temp_file_paths):
            try:
                if os.path.exists(fpath):
                    os.remove(fpath)
            except Exception as e:
                report["errors"].append(f"Error removing temp file {fpath}: {e}")
        self.temp_file_paths.clear()

        # Step 5: Verification of zero lingering test processes
        lingering = [
            p for p in self.proc_controller._registered_processes
            if self.proc_controller.is_process_alive(p)
        ]
        report["lingering_orphans"] = len(lingering)
        if lingering:
            logger.error(f"[CleanupManager] ALERT: Lingering orphan PIDs detected: {lingering}")
        else:
            logger.info("[CleanupManager] Teardown complete. Zero lingering test-owned processes.")

        report["duration_seconds"] = round(time.time() - start_time, 2)
        self.cleanup_audit.append(report)
        return report
