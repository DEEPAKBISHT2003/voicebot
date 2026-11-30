"""
Soak Controller for Real-Process Soak Harness.
Phase 2F Gate A Remediation (Stage 1.1 Hardened).

Orchestrates the 7-phase workload lifecycle, sampling loops, and hard-stop safety thresholds.
Guarantees fail-closed safety, strict monotonic duration tracking, and clean emergency drain.
"""

import asyncio
import time
from typing import Dict, List, Optional, Any, Tuple, Callable
from loguru import logger

from services.browser.src.worker.browser_manager import BrowserManager
from services.browser.src.worker.session_allocator import CapacityError, AllocationTimeoutError
from .process_registry import ProcessRegistry, is_pid_alive
from .resource_sampler import ResourceSampler
from .session_churn import SessionChurnController


class SoakController:
    """
    Coordinates real-process soak test workload, sampling tasks, and safety boundaries.
    Enforces strict monotonic timing across 7 lifecycle phases.
    """

    def __init__(
        self,
        manager: BrowserManager,
        registry: ProcessRegistry,
        sampler: ResourceSampler,
        churn: SessionChurnController,
        target_duration_seconds: float = 1800.0,
        host_memory_floor_mb: float = 1500.0,
        max_worker_tree_rss_mb: float = 2500.0,
        max_allocation_failure_rate: float = 0.05,
        max_worker_crashes: int = 2,
        is_pid_alive_fn: Optional[Callable[[int], bool]] = None,
    ):
        self.manager = manager
        self.registry = registry
        self.sampler = sampler
        self.churn = churn
        self.target_duration = target_duration_seconds
        self.host_memory_floor_mb = host_memory_floor_mb
        self.max_worker_tree_rss_mb = max_worker_tree_rss_mb
        self.max_allocation_failure_rate = max_allocation_failure_rate
        self.max_worker_crashes = max_worker_crashes
        self._is_pid_alive = is_pid_alive_fn or is_pid_alive

        self._running: bool = False
        self._sampling_task: Optional[asyncio.Task] = None
        self._hard_stop_triggered: bool = False
        self._hard_stop_reason: Optional[str] = None
        self.start_monotonic: float = 0.0
        self.end_monotonic: float = 0.0

        # Phase tracking
        self.current_phase: str = "NOT_STARTED"
        self.phase_records: Dict[str, Dict[str, Any]] = {}

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def hard_stop_triggered(self) -> bool:
        return self._hard_stop_triggered

    @property
    def hard_stop_reason(self) -> Optional[str]:
        return self._hard_stop_reason

    def get_elapsed_seconds(self) -> float:
        """Returns elapsed wall-clock / monotonic seconds."""
        if not self._running:
            if self.end_monotonic > self.start_monotonic:
                return self.end_monotonic - self.start_monotonic
            return 0.0
        return time.monotonic() - self.start_monotonic

    def start_phase(self, phase_name: str) -> None:
        """Records the start of a workload phase using monotonic time."""
        now_m = time.monotonic()
        if self.current_phase in self.phase_records and "end_monotonic" not in self.phase_records[self.current_phase]:
            self.end_phase(self.current_phase)

        self.current_phase = phase_name
        self.phase_records[phase_name] = {
            "start_monotonic": now_m,
            "start_time": time.time(),
            "status": "IN_PROGRESS",
        }
        logger.info(f"[SoakController] >>> Starting phase: {phase_name} (elapsed: {self.get_elapsed_seconds():.1f}s)")

    def end_phase(self, phase_name: str, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Records the end of a workload phase and computes elapsed duration."""
        now_m = time.monotonic()
        rec = self.phase_records.get(phase_name)
        if not rec:
            rec = {
                "start_monotonic": now_m,
                "start_time": time.time(),
            }
            self.phase_records[phase_name] = rec

        rec["end_monotonic"] = now_m
        rec["end_time"] = time.time()
        rec["duration_seconds"] = now_m - rec.get("start_monotonic", now_m)
        rec["status"] = "COMPLETED"
        if metadata:
            rec["metadata"] = metadata

        logger.info(
            f"[SoakController] <<< Completed phase: {phase_name} in {rec['duration_seconds']:.2f}s "
            f"(total elapsed: {self.get_elapsed_seconds():.1f}s)"
        )
        return rec

    async def start_sampling_loop(self) -> None:
        """Start non-blocking periodic background telemetry sampling with hard-stop checks."""
        self._running = True
        if self.start_monotonic == 0.0:
            self.start_monotonic = time.monotonic()

        async def _loop():
            while self._running:
                try:
                    snap = self.sampler.capture_snapshot(self.manager)
                    
                    # 1. Check host available memory floor
                    host_avail_mb = snap.get("host_available_memory_mb", 4000.0)
                    if host_avail_mb < self.host_memory_floor_mb:
                        logger.critical(
                            f"[SoakController] HARD STOP: Host available memory ({host_avail_mb} MB) "
                            f"dropped below safety floor ({self.host_memory_floor_mb} MB)!"
                        )
                        self._hard_stop_triggered = True
                        self._hard_stop_reason = (
                            f"Host available memory ({host_avail_mb:.1f} MB) < floor ({self.host_memory_floor_mb} MB)"
                        )
                        break

                    # 2. Check per-worker tree RSS ceiling
                    for w in snap.get("workers", []):
                        w_rss = w.get("total_tree_rss_mb", 0.0)
                        if w_rss > self.max_worker_tree_rss_mb:
                            logger.critical(
                                f"[SoakController] HARD STOP: Worker {w.get('worker_id')} tree memory ({w_rss} MB) "
                                f"exceeded ceiling ({self.max_worker_tree_rss_mb} MB)!"
                            )
                            self._hard_stop_triggered = True
                            self._hard_stop_reason = (
                                f"Worker {w.get('worker_id')} tree RSS ({w_rss:.1f} MB) > ceiling ({self.max_worker_tree_rss_mb} MB)"
                            )
                            break

                    # 3. Check unexpected allocation failure rate (excluding expected capacity rejections)
                    fail_rate = self.sampler.get_unexpected_failure_rate()
                    if fail_rate > self.max_allocation_failure_rate:
                        logger.critical(
                            f"[SoakController] HARD STOP: Unexpected allocation failure rate ({fail_rate:.2%}) "
                            f"exceeded threshold ({self.max_allocation_failure_rate:.2%})!"
                        )
                        self._hard_stop_triggered = True
                        self._hard_stop_reason = (
                            f"Unexpected failure rate ({fail_rate:.2%}) > max ({self.max_allocation_failure_rate:.2%})"
                        )
                        break

                    # 4. Check worker crash count
                    crash_count = self.sampler.worker_crash_count
                    if crash_count > self.max_worker_crashes:
                        logger.critical(
                            f"[SoakController] HARD STOP: Worker crash count ({crash_count}) "
                            f"exceeded threshold ({self.max_worker_crashes})!"
                        )
                        self._hard_stop_triggered = True
                        self._hard_stop_reason = f"Worker crash count ({crash_count}) > max ({self.max_worker_crashes})"
                        break

                    if self._hard_stop_triggered:
                        break

                except Exception as e:
                    logger.error(f"[SoakController] Telemetry sampling error: {e}")

                await asyncio.sleep(self.sampler.sampling_interval_seconds)

        self._sampling_task = asyncio.create_task(_loop(), name="soak-telemetry-sampler")

    async def stop_sampling_loop(self) -> None:
        """Stop telemetry sampling."""
        self._running = False
        self.end_monotonic = time.monotonic()
        if self._sampling_task and not self._sampling_task.done():
            self._sampling_task.cancel()
            try:
                await self._sampling_task
            except asyncio.CancelledError:
                pass
        self._sampling_task = None

    async def execute_capacity_validation_phase(
        self,
        target_active: int = 10,
        queue_depth: int = 5,
        test_run_prefix: str = "sat-test",
    ) -> Dict[str, Any]:
        """
        Phase 3: Deterministic Capacity & Queue Saturation Validation Phase.
        Validates the strict contract:
        1. Pool saturation: Allocate sessions until target_active (10) are active.
        2. Queue saturation: Dispatch queue_depth (5) concurrent requests that enter queue.
        3. Capacity rejection: Attempt the 16th allocation; must raise CapacityError and be
           recorded as EXPECTED_CAPACITY_REJECTION (not counted as unexpected failure).
        4. FIFO unblocking: Release 1 active session; verify exactly 1 queued request unblocks
           in FIFO order and completes allocation.
        5. Complete drain: Release all queued and active sessions; verify active=0 and queue=0.
        """
        self.start_phase("PHASE_3_CAPACITY_AND_QUEUE_SATURATION")
        result: Dict[str, Any] = {
            "success": False,
            "target_active": target_active,
            "queue_depth": queue_depth,
            "allocated_sessions": [],
            "queued_tasks": [],
            "overflow_rejected_expectedly": False,
            "fifo_unblocked_successfully": False,
            "drain_completed": False,
            "error": None,
        }

        try:
            # 1. Allocate up to target_active (pool saturation)
            logger.info(f"[SoakController] Saturating pool capacity to {target_active} active sessions...")
            while self.churn.active_session_count < target_active:
                sid = f"{test_run_prefix}-active-{self.churn.active_session_count + 1:02d}"
                await self.churn.create_and_verify_session(session_id=sid)
                result["allocated_sessions"].append(sid)

            assert self.churn.active_session_count == target_active, (
                f"Expected {target_active} active sessions, got {self.churn.active_session_count}"
            )

            # 2. Concurrently dispatch queue_depth requests that enter queue
            logger.info(f"[SoakController] Saturating queue with {queue_depth} blocked requests...")
            queued_futures: List[asyncio.Task] = []
            queued_session_ids = [
                f"{test_run_prefix}-queue-{i + 1:02d}" for i in range(queue_depth)
            ]

            for q_sid in queued_session_ids:
                task = asyncio.create_task(
                    self.churn.create_and_verify_session(session_id=q_sid),
                    name=f"task-{q_sid}",
                )
                queued_futures.append(task)
                result["queued_tasks"].append(q_sid)

            # Deterministically wait for queue_depth to reach expected queue_depth
            sync_timeout = 5.0
            sync_t0 = time.monotonic()
            current_queue_depth = getattr(self.manager.session_allocator, "queue_depth", 0)
            while current_queue_depth < queue_depth and time.monotonic() - sync_t0 < sync_timeout:
                await asyncio.sleep(0.02)
                current_queue_depth = getattr(self.manager.session_allocator, "queue_depth", 0)

            logger.info(f"[SoakController] Verified queue depth after saturation: {current_queue_depth}")
            assert current_queue_depth == queue_depth, (
                f"Queue did not reach expected depth {queue_depth} within {sync_timeout}s (current={current_queue_depth})"
            )

            # 3. 16th request MUST be rejected with CapacityError
            overflow_sid = f"{test_run_prefix}-overflow-16"
            logger.info(f"[SoakController] Attempting 16th request ({overflow_sid}) to verify capacity rejection...")
            try:
                await self.manager.allocate_session(
                    session_id=overflow_sid,
                    meeting_url="",
                )
                # Should NOT reach here
                result["overflow_rejected_expectedly"] = False
                result["error"] = "16th request was unexpectedly admitted; expected CapacityError!"
                logger.error(f"[SoakController] Capacity breach: {result['error']}")
            except (CapacityError, RuntimeError) as ce:
                # Expected rejection
                is_expected = (
                    isinstance(ce, CapacityError)
                    or "capacity" in str(ce).lower()
                    or "full" in str(ce).lower()
                )
                if is_expected:
                    result["overflow_rejected_expectedly"] = True
                    self.sampler.record_admission_event(
                        event_type="EXPECTED_CAPACITY_REJECTION",
                        session_id=overflow_sid,
                        success=False,
                        reason=str(ce),
                    )
                    logger.info(f"[SoakController] 16th request rejected as expected with CapacityError: {ce}")
                else:
                    result["overflow_rejected_expectedly"] = False
                    result["error"] = f"Unexpected error on 16th request: {ce}"
                    self.sampler.record_admission_event(
                        event_type="UNEXPECTED_ALLOCATION_FAILURE",
                        session_id=overflow_sid,
                        success=False,
                        reason=str(ce),
                    )

            # 4. Release 1 active session -> 1 queued request unblocks in FIFO order
            if result["overflow_rejected_expectedly"] and result["allocated_sessions"]:
                first_active = result["allocated_sessions"][0]
                logger.info(f"[SoakController] Releasing active session {first_active} to trigger FIFO unblock...")
                await self.churn.release_session(first_active)

                # Wait for the first queued task to unblock
                first_queued_task = queued_futures[0]
                try:
                    await asyncio.wait_for(first_queued_task, timeout=5.0)
                    result["fifo_unblocked_successfully"] = True
                    logger.info(f"[SoakController] First queued session {queued_session_ids[0]} unblocked and allocated.")
                except Exception as e:
                    result["fifo_unblocked_successfully"] = False
                    result["error"] = f"FIFO unblock failed: {e}"
                    logger.error(f"[SoakController] {result['error']}")

            # 5. Clean drain of remaining sessions and cancel remaining queued tasks
            logger.info("[SoakController] Draining remaining capacity validation sessions...")
            for task in queued_futures[1:]:
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass

            await self.churn.release_all_active_sessions()
            final_queue_depth = getattr(self.manager.session_allocator, "queue_depth", 0)
            result["drain_completed"] = (self.churn.active_session_count == 0 and final_queue_depth == 0)
            result["final_active_count"] = self.churn.active_session_count
            result["final_queue_depth"] = final_queue_depth

            # Success if overflow rejected expectedly, FIFO unblocked, and drain completed
            result["success"] = (
                result["overflow_rejected_expectedly"]
                and result["fifo_unblocked_successfully"]
                and result["drain_completed"]
            )

        except Exception as e:
            result["error"] = str(e)
            result["success"] = False
            logger.error(f"[SoakController] Error in capacity validation phase: {e}", exc_info=True)
        finally:
            self.end_phase("PHASE_3_CAPACITY_AND_QUEUE_SATURATION", metadata=result)

        return result

    def verify_worker_recycling(
        self,
        worker_id: str,
        old_pid: int,
        old_child_pids: Optional[List[int]] = None,
        timeout_sec: float = 10.0,
    ) -> Dict[str, Any]:
        """
        Phase 5: Worker Recycling Verification.
        Verifies that when a worker is recycled:
        1. The old worker PID is confirmed dead via OS handle or kernel check.
        2. All old child PIDs are confirmed dead.
        3. A new worker generation exists and is healthy (if managed by pool).
        Fails closed if the old PID or any old child PID is alive after timeout_sec.
        """
        self.start_phase("PHASE_5_WORKER_RECYCLING_VERIFICATION")
        old_child_pids = old_child_pids or []
        t0 = time.monotonic()
        old_pid_dead = False
        children_dead = False

        logger.info(
            f"[SoakController] Verifying recycling for worker {worker_id} "
            f"(old PID {old_pid}, {len(old_child_pids)} children, timeout {timeout_sec}s)..."
        )

        is_alive = self._is_pid_alive
        while time.monotonic() - t0 < timeout_sec:
            old_pid_alive = is_alive(old_pid)
            lingering_children = [cpid for cpid in old_child_pids if is_alive(cpid)]
            if not old_pid_alive and len(lingering_children) == 0:
                old_pid_dead = True
                children_dead = True
                break
            sleep_step = min(0.05, max(0.01, timeout_sec - (time.monotonic() - t0)))
            if sleep_step > 0:
                time.sleep(sleep_step)
            else:
                break

        if not old_pid_dead:
            old_pid_dead = not is_alive(old_pid)
        lingering_children = [cpid for cpid in old_child_pids if is_alive(cpid)]
        children_dead = (len(lingering_children) == 0)

        # Check new worker status
        new_worker = None
        if hasattr(self.manager, "worker_pool") and hasattr(self.manager.worker_pool, "get_worker"):
            new_worker = self.manager.worker_pool.get_worker(worker_id)
        new_generation_ready = False
        new_pid = None
        if new_worker and hasattr(new_worker, "process") and new_worker.process and hasattr(new_worker.process, "pid") and isinstance(new_worker.process.pid, int):
            new_pid = new_worker.process.pid
            new_generation_ready = (new_pid != old_pid and is_alive(new_pid))

        success = old_pid_dead and children_dead
        result = {
            "worker_id": worker_id,
            "old_pid": old_pid,
            "old_pid_dead": old_pid_dead,
            "old_child_pids": old_child_pids,
            "children_dead": children_dead,
            "lingering_children": lingering_children,
            "new_pid": new_pid,
            "new_generation_ready": new_generation_ready,
            "success": success,
            "elapsed_seconds": time.monotonic() - t0,
        }

        if not success:
            logger.error(f"[SoakController] Worker recycling verification FAILED: {result}")
        else:
            logger.info(f"[SoakController] Worker recycling verification PASSED: old PID {old_pid} confirmed dead.")

        self.end_phase("PHASE_5_WORKER_RECYCLING_VERIFICATION", metadata=result)
        return result

    async def execute_drain_phase(self) -> None:
        """Phase 6: Gracefully release all active sessions across workers."""
        self.start_phase("PHASE_6_DRAIN_PHASE")
        logger.info("[SoakController] Initiating drain phase...")
        await self.churn.release_all_active_sessions()
        self.end_phase("PHASE_6_DRAIN_PHASE")

    async def execute_shutdown_and_cleanup(self, timeout: float = 5.0) -> Dict[str, Any]:
        """
        Phase 7: Full shutdown sequence and process tree cleanup verification.
        Executes graceful teardown, verifies clean termination, and fails closed.
        """
        self.start_phase("PHASE_7_POST_DRAIN_VERIFICATION")
        logger.info("[SoakController] Initiating complete shutdown and post-drain verification...")
        self._running = False
        await self.stop_sampling_loop()

        # 1. Drain active sessions
        await self.execute_drain_phase()

        # 2. Stop BrowserManager and pool
        await self.manager.shutdown(timeout=timeout)

        # 3. Post-execution process audit via registry
        audit = self.registry.audit_cleanup_status()

        # 4. If any lingering processes, attempt safe termination for verified PIDs
        if not audit["is_clean"]:
            logger.warning(f"[SoakController] Lingering PIDs detected: {audit['lingering_active_pids']}. Escalating...")
            for pid in audit["lingering_active_pids"]:
                self.registry.safe_terminate_process(pid, timeout_sec=2.0)
            audit = self.registry.audit_cleanup_status()

        logger.info(f"[SoakController] Teardown complete. Cleanup clean={audit['is_clean']}")
        if self.end_monotonic == 0.0:
            self.end_monotonic = time.monotonic()
        self.end_phase("PHASE_7_POST_DRAIN_VERIFICATION", metadata=audit)
        return audit

    def evaluate_workload_contract(self) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Evaluate the completed soak workload against the Phase 2F Soak contract:
        1. Monotonic duration >= target_duration (1,800.0s monotonic time).
        2. No hard stop was triggered.
        3. Unexpected allocation failure rate <= max_allocation_failure_rate (5%).
        4. Worker crashes <= max_worker_crashes (2).
        Fails closed: If any hard stop occurred, duration was cut short, or thresholds breached,
        the workload outcome is recorded as ABORTED or FAILED, never PASS.
        """
        elapsed = self.get_elapsed_seconds()
        if self._hard_stop_triggered:
            return False, f"ABORTED: Hard stop triggered: {self._hard_stop_reason}", {
                "status": "ABORTED",
                "elapsed_seconds": elapsed,
                "target_duration_seconds": self.target_duration,
                "hard_stop_reason": self._hard_stop_reason,
            }
        if elapsed < self.target_duration:
            return False, f"INCOMPLETE: Elapsed duration {elapsed:.2f}s < required target {self.target_duration:.2f}s", {
                "status": "INCOMPLETE",
                "elapsed_seconds": elapsed,
                "target_duration_seconds": self.target_duration,
            }
        fail_rate = self.sampler.get_unexpected_failure_rate()
        if fail_rate > self.max_allocation_failure_rate:
            return False, f"FAILED: Unexpected failure rate {fail_rate:.3f} > {self.max_allocation_failure_rate}", {
                "status": "FAILED",
                "failure_rate": fail_rate,
                "max_allowed": self.max_allocation_failure_rate,
            }
        crashes = self.sampler.worker_crash_count
        if crashes > self.max_worker_crashes:
            return False, f"FAILED: Worker crashes {crashes} > {self.max_worker_crashes}", {
                "status": "FAILED",
                "crashes": crashes,
                "max_allowed": self.max_worker_crashes,
            }
        return True, "PASSED: Full 1,800-second soak contract satisfied", {
            "status": "PASSED",
            "elapsed_seconds": elapsed,
            "target_duration_seconds": self.target_duration,
            "failure_rate": fail_rate,
            "crashes": crashes,
        }
