"""
WorkerSupervisor for Phase 2D: Browser Worker Pool Orchestration.
Runs a periodic supervision loop (5s default) monitoring subprocess liveness,
health check endpoints, fail-fast crash detection, session failure marking,
single-generation recovery, worker draining/recycling, and idle downscaling.
"""

import time
import asyncio
from typing import Set, Tuple, Optional, Dict, Any
from loguru import logger
import httpx

from services.browser.src.config import config
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo, _terminate_process_tree
from services.browser.src.worker.session_allocator import SessionAllocator
from services.browser.src.worker.browser_worker import WorkerState


class WorkerSupervisor:
    """
    Supervises the health and lifecycle of BrowserWorkers in the pool.
    Guarantees no orphaned subprocesses and automatic self-healing.
    """

    def __init__(
        self,
        worker_pool: WorkerPool,
        session_allocator: SessionAllocator,
        check_interval_seconds: float = 5.0,
        health_timeout_seconds: float = 3.0,
        drain_sessions: int = 10,
        drain_uptime_hours: float = 4.0,
        idle_ttl_seconds: float = 600.0,
        max_restarts_per_worker: int = 3,
    ):
        self.worker_pool = worker_pool
        self.session_allocator = session_allocator
        self.check_interval_seconds = check_interval_seconds
        self.health_timeout_seconds = health_timeout_seconds
        self.drain_sessions = drain_sessions
        self.drain_uptime_hours = drain_uptime_hours
        self.idle_ttl_seconds = idle_ttl_seconds
        self.max_restarts_per_worker = max_restarts_per_worker

        self._running: bool = False
        self._task: Optional[asyncio.Task] = None
        self._recovering_generations: Set[Tuple[str, int]] = set()  # (worker_id, generation)
        self._lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Starts the background supervisor task."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._supervision_loop(), name="worker-supervisor")
        logger.info(f"[WorkerSupervisor] Started supervisor loop (interval={self.check_interval_seconds}s).")

    async def stop(self) -> None:
        """Stops the supervisor loop."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        logger.info("[WorkerSupervisor] Stopped supervisor loop.")

    async def _supervision_loop(self) -> None:
        """Continuous polling loop."""
        while self._running:
            try:
                await self.tick()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[WorkerSupervisor] Unexpected error in supervision tick: {e}", exc_info=True)

            try:
                await asyncio.sleep(self.check_interval_seconds)
            except asyncio.CancelledError:
                break

    async def tick(self) -> None:
        """Single supervision cycle executing all health and lifecycle policies."""
        workers = self.worker_pool.get_all_workers()

        for worker in workers:
            # 1. Subprocess Liveness Check
            proc = worker.process
            if proc and proc.poll() is not None and worker.state not in (WorkerState.TERMINATED, WorkerState.TERMINATING):
                exit_code = proc.poll()
                await self._handle_worker_crash(
                    worker,
                    reason=f"Subprocess terminated unexpectedly with exit code {exit_code}"
                )
                continue

            # Skip checking workers already in terminal states
            if worker.state in (WorkerState.TERMINATED, WorkerState.TERMINATING, WorkerState.FAILED):
                continue

            # 2. HTTP /health Check
            await self._check_worker_health(worker)

            # 3. Worker Recycling / Draining Check
            await self._check_worker_recycling(worker)

        # 4. Idle Downscaling Check
        await self._check_idle_downscaling()

        # 5. Maintain Minimum Pool Capacity
        await self._ensure_min_pool_capacity()

    async def _handle_worker_crash(self, worker: WorkerInfo, reason: str) -> None:
        """Handles fail-fast crash detection for a worker subprocess."""
        logger.error(f"[WorkerSupervisor] Worker {worker.worker_id} crashed: {reason}")
        worker.state = WorkerState.FAILED
        worker.failure_reason = reason
        worker.active_session_count = 0
        worker.reserved_session_count = 0

        # Terminate any remaining orphan processes in the group
        if worker.process:
            _terminate_process_tree(worker.process)

        # Mark all active sessions on this worker as failed
        affected = self.session_allocator.handle_worker_failure(
            worker.worker_id,
            worker.generation,
            reason
        )
        logger.warning(
            f"[WorkerSupervisor] Marked {len(affected)} sessions as FAILED on crashed {worker.worker_id}: {affected}"
        )

        # Trigger single recovery per generation
        recovery_key = (worker.worker_id, worker.generation)
        async with self._lock:
            if recovery_key in self._recovering_generations:
                return  # Recovery already in-flight
            self._recovering_generations.add(recovery_key)

        asyncio.create_task(self._recover_crashed_worker(worker, recovery_key))

    async def _recover_crashed_worker(self, worker: WorkerInfo, recovery_key: Tuple[str, int]) -> None:
        """Spawns a replacement worker subprocess with backoff."""
        try:
            if worker.restart_count >= self.max_restarts_per_worker:
                logger.error(
                    f"[WorkerSupervisor] Worker {worker.worker_id} exceeded max restarts "
                    f"({worker.restart_count}/{self.max_restarts_per_worker}). Spawning fresh worker under new ID."
                )
                await self.worker_pool.stop_worker(worker.worker_id, timeout=1.0)
                await self.worker_pool.start_worker()
                return

            logger.info(
                f"[WorkerSupervisor] Initiating single recovery for {worker.worker_id} "
                f"(gen={worker.generation + 1}, restart={worker.restart_count + 1})..."
            )
            # Remove crashed worker entry
            await self.worker_pool.stop_worker(worker.worker_id, timeout=1.0)

            # Spawn replacement with incremented generation
            await self.worker_pool.start_worker(
                worker_id=worker.worker_id,
                generation=worker.generation + 1,
                restart_count=worker.restart_count + 1
            )
            logger.info(f"[WorkerSupervisor] Replacement worker {worker.worker_id} successfully restored.")
        except Exception as e:
            logger.error(f"[WorkerSupervisor] Failed to recover worker {worker.worker_id}: {e}")
        finally:
            async with self._lock:
                self._recovering_generations.discard(recovery_key)

    async def _check_worker_health(self, worker: WorkerInfo) -> None:
        """Probes worker /health endpoint and validates Chromium connectivity."""
        if not worker.ipc_port or not worker.auth_token:
            return

        worker.last_health_check = time.time()
        try:
            async with httpx.AsyncClient(timeout=self.health_timeout_seconds) as client:
                resp = await client.get(
                    f"{worker.base_url}/health",
                    headers={"X-Worker-Token": worker.auth_token}
                )

            if resp.status_code == 200:
                data = resp.json()
                if data.get("chromium_connected"):
                    worker.last_successful_health_check = time.time()
                    worker.consecutive_health_failures = 0
                    worker.memory_rss_bytes = data.get("memory_rss_bytes", worker.memory_rss_bytes)
                    return

            # Response not 200 or chromium not connected
            worker.consecutive_health_failures += 1
            logger.warning(
                f"[WorkerSupervisor] Worker {worker.worker_id} health probe unhealthy (code={resp.status_code}, "
                f"failures={worker.consecutive_health_failures}/2)"
            )

        except Exception as e:
            worker.consecutive_health_failures += 1
            logger.warning(
                f"[WorkerSupervisor] Worker {worker.worker_id} health check request failed ({e}) "
                f"(failures={worker.consecutive_health_failures}/2)"
            )

        # Fail-fast if 2 consecutive health failures
        if worker.consecutive_health_failures >= 2:
            await self._handle_worker_crash(
                worker,
                reason=f"Failed {worker.consecutive_health_failures} consecutive health checks or Chromium disconnected"
            )

    async def _check_worker_recycling(self, worker: WorkerInfo) -> None:
        """Evaluates worker for graceful recycling after serving max sessions or uptime."""
        if worker.state == WorkerState.DRAINING:
            # Check if active sessions have finished naturally
            if worker.active_session_count == 0 and worker.reserved_session_count == 0:
                logger.info(
                    f"[WorkerSupervisor] Draining worker {worker.worker_id} has finished all sessions. "
                    f"Recycling clean worker..."
                )
                wid = worker.worker_id
                next_gen = worker.generation + 1
                await self.worker_pool.stop_worker(wid)
                # Spawn replacement with incremented generation
                await self.worker_pool.start_worker(worker_id=wid, generation=next_gen)
            return

        # Check threshold triggers
        sessions_exceeded = worker.total_sessions_served >= self.drain_sessions
        uptime_exceeded = (time.time() - worker.created_at) >= (self.drain_uptime_hours * 3600)

        if sessions_exceeded or uptime_exceeded:
            reason = "sessions_served_limit" if sessions_exceeded else "uptime_limit"
            await self.worker_pool.drain_worker(worker.worker_id, reason=reason)

    async def _check_idle_downscaling(self) -> None:
        """Scales down excess idle workers toward min_workers."""
        active_count = self.worker_pool.active_worker_count
        if active_count <= self.worker_pool.min_workers:
            return

        now = time.time()
        for worker in self.worker_pool.get_all_workers():
            if active_count <= self.worker_pool.min_workers:
                break
            if worker.state == WorkerState.READY and worker.active_session_count == 0 and worker.reserved_session_count == 0:
                if worker.idle_since and (now - worker.idle_since) >= self.idle_ttl_seconds:
                    logger.info(
                        f"[WorkerSupervisor] Downscaling idle worker {worker.worker_id} "
                        f"(idle for {now - worker.idle_since:.1f}s >= {self.idle_ttl_seconds}s). "
                        f"Active workers: {active_count} -> {active_count - 1}"
                    )
                    await self.worker_pool.stop_worker(worker.worker_id)
                    active_count -= 1

    async def _ensure_min_pool_capacity(self) -> None:
        """Ensures the pool maintains at least min_workers active."""
        active_count = self.worker_pool.active_worker_count
        if active_count < self.worker_pool.min_workers and not self._recovering_generations:
            deficit = self.worker_pool.min_workers - active_count
            logger.info(f"[WorkerSupervisor] Active workers ({active_count}) < min ({self.worker_pool.min_workers}). Spawning {deficit} workers...")
            for _ in range(deficit):
                try:
                    await self.worker_pool.start_worker()
                except Exception as e:
                    logger.error(f"[WorkerSupervisor] Failed to spawn worker to meet min pool capacity: {e}")
