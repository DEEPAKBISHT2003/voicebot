"""
BrowserManager for Phase 2D: Browser Worker Pool Orchestration.
Central orchestrator and async singleton managing WorkerPool, SessionAllocator,
and WorkerSupervisor with full lifecycle state management and telemetry.
"""

import os
import time
import asyncio
from enum import Enum
from typing import Dict, Optional, Any, List
from loguru import logger
import httpx

from services.browser.src.config import config
from services.browser.src.worker.browser_worker import WorkerState
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.session_allocator import (
    SessionAllocator,
    CapacityError,
    AllocationTimeoutError,
)
from services.browser.src.worker.worker_supervisor import WorkerSupervisor


class ManagerState(str, Enum):
    UNINITIALIZED = "UNINITIALIZED"
    INITIALIZING = "INITIALIZING"
    READY = "READY"
    DEGRADED = "DEGRADED"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    STOPPED = "STOPPED"


class BrowserManager:
    """
    Central supervisor and async singleton managing the Browser Worker Pool.
    Coordinates subprocess management, concurrency control, failure isolation, and telemetry.
    """

    _instance: Optional["BrowserManager"] = None

    def __init__(
        self,
        min_workers: int = 2,
        max_workers: int = 5,
        max_sessions_per_worker: int = 2,
        queue_capacity: int = 5,
        queue_timeout_seconds: float = 30.0,
        allocation_timeout_seconds: float = 10.0,
        supervisor_interval_seconds: float = 5.0,
        health_timeout_seconds: float = 3.0,
        drain_sessions: int = 10,
        drain_uptime_hours: float = 4.0,
        idle_ttl_seconds: float = 600.0,
    ):
        self.min_workers = min_workers
        self.max_workers = max_workers
        self.max_sessions_per_worker = max_sessions_per_worker

        self.state = ManagerState.UNINITIALIZED
        self.initialized_at: Optional[float] = None

        # Guard against multi-worker Uvicorn configurations
        web_concurrency = int(os.getenv("WEB_CONCURRENCY", "1"))
        if web_concurrency > 1:
            logger.warning(
                f"[BrowserManager] WEB_CONCURRENCY={web_concurrency} detected! "
                f"BrowserManager singleton requires single Uvicorn process. Process-local isolation may be compromised."
            )

        self.worker_pool = WorkerPool(
            min_workers=min_workers,
            max_workers=max_workers,
            max_sessions_per_worker=max_sessions_per_worker,
            health_timeout_seconds=health_timeout_seconds,
        )

        self.session_allocator = SessionAllocator(
            worker_pool=self.worker_pool,
            queue_capacity=queue_capacity,
            queue_timeout_seconds=queue_timeout_seconds,
            allocation_timeout_seconds=allocation_timeout_seconds,
        )

        self.worker_supervisor = WorkerSupervisor(
            worker_pool=self.worker_pool,
            session_allocator=self.session_allocator,
            check_interval_seconds=supervisor_interval_seconds,
            health_timeout_seconds=health_timeout_seconds,
            drain_sessions=drain_sessions,
            drain_uptime_hours=drain_uptime_hours,
            idle_ttl_seconds=idle_ttl_seconds,
        )

    @classmethod
    def get_instance(cls) -> "BrowserManager":
        """Returns or creates the shared BrowserManager singleton."""
        if cls._instance is None:
            cls._instance = cls(
                min_workers=config.BROWSER_MIN_WORKERS,
                max_workers=config.BROWSER_MAX_WORKERS,
                max_sessions_per_worker=config.BROWSER_MAX_SESSIONS_PER_WORKER,
                queue_capacity=config.BROWSER_POOL_QUEUE_CAPACITY,
                queue_timeout_seconds=config.BROWSER_POOL_QUEUE_TIMEOUT_SECONDS,
                allocation_timeout_seconds=config.BROWSER_WORKER_ALLOCATION_TIMEOUT_SECONDS,
                supervisor_interval_seconds=config.BROWSER_SUPERVISOR_INTERVAL_SECONDS,
                health_timeout_seconds=config.BROWSER_WORKER_HEALTH_TIMEOUT_SECONDS,
                drain_sessions=config.BROWSER_WORKER_DRAIN_SESSIONS,
                drain_uptime_hours=config.BROWSER_WORKER_DRAIN_UPTIME_HOURS,
                idle_ttl_seconds=config.BROWSER_WORKER_IDLE_TTL_SECONDS,
            )
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Resets the singleton for clean test fixtures."""
        cls._instance = None

    async def initialize(self) -> None:
        """
        Initializes the browser worker pool.
        Prewarms min_workers and starts the worker supervisor loop.
        """
        if self.state in (ManagerState.INITIALIZING, ManagerState.READY):
            logger.info("[BrowserManager] initialize() called but already initialized/initializing.")
            return

        self.state = ManagerState.INITIALIZING
        logger.info(
            f"[BrowserManager] Initializing Browser Worker Pool (min={self.min_workers}, "
            f"max={self.max_workers}, max_per_worker={self.max_sessions_per_worker})..."
        )

        try:
            # 1. Prewarm pool to min_workers
            prewarmed = await self.worker_pool.prewarm_pool()
            active_count = len(prewarmed)

            # 2. Start supervisor loop
            self.worker_supervisor.start()

            self.initialized_at = time.time()
            if active_count >= self.min_workers:
                self.state = ManagerState.READY
                logger.info(f"[BrowserManager] Worker Pool READY with {active_count} healthy workers.")
            else:
                self.state = ManagerState.DEGRADED
                logger.warning(
                    f"[BrowserManager] Worker Pool initialized in DEGRADED state ({active_count}/{self.min_workers} healthy workers)."
                )

        except Exception as e:
            self.state = ManagerState.DEGRADED
            logger.error(f"[BrowserManager] Error during worker pool initialization: {e}", exc_info=True)
            raise

    async def allocate_session(
        self,
        session_id: str,
        meeting_url: str,
        bot_name: str = "Mia - Appz Interviewer",
        bot_role: str = "interviewer",
        prejoin_timeout_ms: int = 75000,
        max_lobby_wait_seconds: float = 300.0,
        browser_ws_url: Optional[str] = None,
        backend_ws_base: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Allocates and dispatches a new session to a BrowserWorker."""
        if self.state not in (ManagerState.READY, ManagerState.DEGRADED):
            raise RuntimeError(f"Cannot allocate session: BrowserManager state is {self.state}")

        return await self.session_allocator.allocate_session(
            session_id=session_id,
            meeting_url=meeting_url,
            bot_name=bot_name,
            bot_role=bot_role,
            prejoin_timeout_ms=prejoin_timeout_ms,
            max_lobby_wait_seconds=max_lobby_wait_seconds,
            browser_ws_url=browser_ws_url,
            backend_ws_base=backend_ws_base,
        )

    async def stop_session(self, session_id: str) -> Dict[str, Any]:
        """Stops an active session and reclaims capacity."""
        return await self.session_allocator.release_session(session_id)

    async def service_off_session(self, session_id: str) -> Dict[str, Any]:
        """Gracefully departs Teams meeting for a session and reclaims capacity."""
        return await self.session_allocator.service_off_session(session_id)

    async def get_session_status(self, session_id: str) -> Optional[Dict[str, Any]]:
        """
        Queries the owning worker for current session health status,
        falling back to historical SessionRecord if completed or failed.
        """
        # 1. Check active session location
        loc = self.session_allocator.get_session_location(session_id)
        if loc:
            worker_id, generation = loc
            worker = self.worker_pool.get_worker(worker_id)
            if worker and worker.generation == generation:
                try:
                    async with httpx.AsyncClient(timeout=2.0) as client:
                        resp = await client.get(
                            f"{worker.base_url}/sessions/{session_id}",
                            headers={"X-Worker-Token": worker.auth_token}
                        )
                        if resp.status_code == 200:
                            return resp.json()
                except Exception as e:
                    logger.debug(f"[BrowserManager] Failed to get session {session_id} status from {worker_id}: {e}")

            return {"session_id": session_id, "state": "UNREACHABLE", "worker_id": worker_id, "worker_generation": generation}

        # 2. Check historical record (completed, stopped, or failed)
        record = self.session_allocator.get_session_record(session_id)
        if record:
            return record.to_dict()

        # 3. Session is unknown
        return None

    def get_pool_status(self) -> Dict[str, Any]:
        """Returns comprehensive telemetry and health status across the pool."""
        workers = self.worker_pool.get_all_workers()
        active_workers = [
            w for w in workers
            if w.state not in (WorkerState.FAILED, WorkerState.TERMINATED, WorkerState.TERMINATING)
        ]

        total_active_sessions = sum(w.active_session_count for w in active_workers)
        total_reserved_sessions = sum(w.reserved_session_count for w in active_workers)
        total_capacity = len(active_workers) * self.max_sessions_per_worker
        total_rss = sum(w.memory_rss_bytes for w in workers)

        return {
            "manager_state": self.state.value,
            "uptime_seconds": round(time.time() - self.initialized_at, 1) if self.initialized_at else 0.0,
            "total_workers": len(workers),
            "active_workers": len(active_workers),
            "min_workers": self.min_workers,
            "max_workers": self.max_workers,
            "max_sessions_per_worker": self.max_sessions_per_worker,
            "total_capacity": total_capacity,
            "active_sessions": total_active_sessions,
            "reserved_sessions": total_reserved_sessions,
            "available_slots": max(0, total_capacity - (total_active_sessions + total_reserved_sessions)),
            "queue_depth": self.session_allocator.queue_depth,
            "queue_capacity": self.session_allocator.queue_capacity,
            "total_memory_rss_bytes": total_rss,
            "workers": [w.to_dict() for w in workers]
        }

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Gracefully shuts down supervisor and terminates all workers."""
        if self.state == ManagerState.STOPPED:
            return

        self.state = ManagerState.SHUTTING_DOWN
        logger.info("[BrowserManager] Shutting down Browser Worker Pool...")

        # 1. Stop supervisor
        await self.worker_supervisor.stop()

        # 2. Terminate all workers
        await self.worker_pool.shutdown_all(timeout=timeout)

        self.state = ManagerState.STOPPED
        logger.info("[BrowserManager] Shutdown complete. State: STOPPED.")


# Global factory function
def get_browser_manager() -> BrowserManager:
    return BrowserManager.get_instance()
