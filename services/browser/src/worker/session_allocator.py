"""
SessionAllocator for Phase 2D: Browser Worker Pool Orchestration.
Implements least-loaded worker selection, atomic two-phase reservation,
bounded FIFO queuing (capacity 5, timeout 30s), and deterministic rollback.
"""

import time
import uuid
import asyncio
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field
from loguru import logger
import httpx

from services.browser.src.config import config
from services.browser.src.worker.worker_pool import WorkerPool, WorkerInfo
from services.browser.src.worker.browser_worker import WorkerState


class CapacityError(Exception):
    """Raised when worker pool and queue are at maximum capacity."""
    pass


class AllocationTimeoutError(Exception):
    """Raised when session allocation times out in queue or worker dispatch."""
    pass


@dataclass
class Reservation:
    """Atomic slot reservation tracking."""
    reservation_id: str
    session_id: str
    worker_id: str
    generation: int
    created_at: float = field(default_factory=time.time)


@dataclass
class QueuedRequest:
    """Item waiting in the bounded FIFO queue."""
    request_id: str
    session_id: str
    future: asyncio.Future
    created_at: float = field(default_factory=time.time)


@dataclass
class SessionRecord:
    """Historical lifecycle and audit record for a session."""
    session_id: str
    worker_id: str
    generation: int
    state: str  # "ACTIVE", "STOPPED", "FAILED"
    created_at: float = field(default_factory=time.time)
    meeting_url: Optional[str] = None
    bot_name: Optional[str] = None
    bot_role: Optional[str] = None
    failure_reason: Optional[str] = None
    failure_timestamp: Optional[float] = None
    stopped_at: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "worker_id": self.worker_id,
            "worker_generation": self.generation,
            "state": self.state,
            "created_at": self.created_at,
            "meeting_url": self.meeting_url,
            "bot_name": self.bot_name,
            "bot_role": self.bot_role,
            "failure_reason": self.failure_reason,
            "failure_timestamp": self.failure_timestamp,
            "stopped_at": self.stopped_at,
        }


class SessionAllocator:
    """
    Manages session placement across BrowserWorker instances in the WorkerPool.
    Guarantees concurrency safety via atomic two-phase reservations and a bounded FIFO queue.
    """

    def __init__(
        self,
        worker_pool: WorkerPool,
        queue_capacity: int = 5,
        queue_timeout_seconds: float = 30.0,
        allocation_timeout_seconds: float = 10.0,
    ):
        self.worker_pool = worker_pool
        self.queue_capacity = queue_capacity
        self.queue_timeout_seconds = queue_timeout_seconds
        self.allocation_timeout_seconds = allocation_timeout_seconds

        self._lock = asyncio.Lock()
        self._reservations: Dict[str, Reservation] = {}  # reservation_id -> Reservation
        self._session_to_worker: Dict[str, Tuple[str, int]] = {}  # session_id -> (worker_id, generation)
        self._session_history: Dict[str, SessionRecord] = {}  # session_id -> SessionRecord
        self._queue: List[QueuedRequest] = []

    @property
    def queue_depth(self) -> int:
        return len(self._queue)

    @property
    def active_session_count(self) -> int:
        return len(self._session_to_worker)

    @property
    def reserved_session_count(self) -> int:
        return len(self._reservations)

    def get_session_location(self, session_id: str) -> Optional[Tuple[str, int]]:
        """Returns (worker_id, generation) if session is active."""
        return self._session_to_worker.get(session_id)

    def get_session_record(self, session_id: str) -> Optional[SessionRecord]:
        """Returns historical lifecycle record for a session."""
        return self._session_history.get(session_id)

    def is_session_reserved(self, session_id: str) -> bool:
        """Returns True if a session has an in-flight reservation."""
        return any(res.session_id == session_id for res in self._reservations.values())

    def _select_least_loaded_worker(self) -> Optional[WorkerInfo]:
        """
        Selects the best eligible worker using least-loaded policy.
        Must be called while holding self._lock.
        """
        eligible = self.worker_pool.get_eligible_workers()
        if not eligible:
            return None

        # Sort by:
        # 1. Effective load ascending (active + reserved)
        # 2. Total sessions served ascending (spread wear)
        # 3. Uptime ascending (prefer newer healthy workers)
        eligible.sort(key=lambda w: (w.effective_load, w.total_sessions_served, w.created_at))
        return eligible[0]

    def _create_reservation_under_lock(self, session_id: str, worker: WorkerInfo) -> Reservation:
        """Atomically claims a slot on the worker."""
        worker.reserved_session_count += 1
        res_id = str(uuid.uuid4())
        reservation = Reservation(
            reservation_id=res_id,
            session_id=session_id,
            worker_id=worker.worker_id,
            generation=worker.generation
        )
        self._reservations[res_id] = reservation
        logger.info(
            f"[SessionAllocator] Slot reserved on {worker.worker_id} (res_id={res_id}) for session {session_id}. "
            f"Load: {worker.effective_load}/{worker.max_sessions}"
        )
        return reservation

    def _rollback_reservation_under_lock(self, reservation: Reservation) -> None:
        """Releases a reserved slot back to the worker upon failure."""
        res_id = reservation.reservation_id
        if res_id in self._reservations:
            self._reservations.pop(res_id, None)
            worker = self.worker_pool.get_worker(reservation.worker_id)
            if worker and worker.generation == reservation.generation:
                worker.reserved_session_count = max(0, worker.reserved_session_count - 1)
                logger.warning(
                    f"[SessionAllocator] Rolled back reservation {res_id} on {worker.worker_id}. "
                    f"Load: {worker.effective_load}/{worker.max_sessions}"
                )

    def _process_queue_under_lock(self) -> None:
        """Pops eligible queued requests and resolves their reservation futures."""
        while self._queue:
            # Clean up any cancelled / timed-out futures at front of queue
            front = self._queue[0]
            if front.future.done():
                self._queue.pop(0)
                continue

            worker = self._select_least_loaded_worker()
            if not worker:
                break  # No capacity available for queued requests

            item = self._queue.pop(0)
            if not item.future.done():
                reservation = self._create_reservation_under_lock(item.session_id, worker)
                item.future.set_result((worker, reservation))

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
        """
        Allocates a session to an eligible BrowserWorker.
        Uses atomic two-phase reservation with bounded FIFO fallback queuing.
        """
        worker: Optional[WorkerInfo] = None
        reservation: Optional[Reservation] = None

        # PHASE 1: Atomic duplicate check + reservation under single lock
        scale_task = None
        async with self._lock:
            if session_id in self._session_to_worker:
                loc = self._session_to_worker[session_id]
                raise ValueError(f"Session {session_id} is already active on worker {loc[0]} (gen {loc[1]})")
            if self.is_session_reserved(session_id):
                raise ValueError(f"Session '{session_id}' creation is already in progress.")
            if session_id in self._session_history:
                existing = self._session_history[session_id]
                raise ValueError(f"Session {session_id} already exists in historical records (state={existing.state}). Session ID reuse is prohibited.")

            worker = self._select_least_loaded_worker()
            if worker:
                reservation = self._create_reservation_under_lock(session_id, worker)
            else:
                # Attempt dynamic scale-up if permitted
                if self.worker_pool.active_worker_count < self.worker_pool.max_workers:
                    logger.info("[SessionAllocator] Pool full, attempting dynamic scale-up before queuing...")
                    scale_task = asyncio.create_task(self.worker_pool.scale_up_if_needed())

        if not worker and scale_task:
            new_worker = await scale_task
            if new_worker and new_worker.is_eligible:
                async with self._lock:
                    if session_id in self._session_to_worker or self.is_session_reserved(session_id) or session_id in self._session_history:
                        raise ValueError(f"Session '{session_id}' was concurrently allocated.")
                    if new_worker.is_eligible:
                        worker = new_worker
                        reservation = self._create_reservation_under_lock(session_id, worker)
                    self._process_queue_under_lock()

        if not worker:
            # Need to enqueue into bounded FIFO queue
            queued_req: Optional[QueuedRequest] = None
            async with self._lock:
                # Re-check eligible worker under lock in case slot freed
                worker = self._select_least_loaded_worker()
                if worker:
                    reservation = self._create_reservation_under_lock(session_id, worker)
                else:
                    if len(self._queue) >= self.queue_capacity:
                        raise CapacityError(
                            f"Worker pool and queue capacity saturated. Active: {self.active_session_count}, "
                            f"Queue: {len(self._queue)}/{self.queue_capacity}"
                        )
                    loop = asyncio.get_running_loop()
                    future = loop.create_future()
                    req_id = str(uuid.uuid4())
                    queued_req = QueuedRequest(request_id=req_id, session_id=session_id, future=future)
                    self._queue.append(queued_req)
                    logger.info(
                        f"[SessionAllocator] Enqueued session {session_id} in FIFO queue (pos={len(self._queue)}/{self.queue_capacity})"
                    )

            if queued_req:
                try:
                    worker, reservation = await asyncio.wait_for(
                        queued_req.future,
                        timeout=self.queue_timeout_seconds
                    )
                except asyncio.CancelledError:
                    async with self._lock:
                        if queued_req in self._queue:
                            self._queue.remove(queued_req)
                    logger.info(f"[SessionAllocator] Queued session {session_id} cancelled.")
                    raise
                except asyncio.TimeoutError as te:
                    async with self._lock:
                        if queued_req in self._queue:
                            self._queue.remove(queued_req)
                    logger.warning(f"[SessionAllocator] Queued session {session_id} timed out ({te})")
                    raise AllocationTimeoutError(f"Session {session_id} timed out waiting in allocation queue") from te

        if not worker or not reservation:
            raise CapacityError("Failed to obtain worker reservation")

        # PHASE 2: Dispatch to Worker IPC outside lock
        payload = {
            "session_id": session_id,
            "meeting_url": meeting_url,
            "bot_name": bot_name,
            "bot_role": bot_role,
            "prejoin_timeout_ms": prejoin_timeout_ms,
            "max_lobby_wait_seconds": max_lobby_wait_seconds,
            "browser_ws_url": browser_ws_url,
            "backend_ws_base": backend_ws_base,
        }

        try:
            async with httpx.AsyncClient(timeout=self.allocation_timeout_seconds) as client:
                resp = await client.post(
                    f"{worker.base_url}/sessions",
                    json=payload,
                    headers={"X-Worker-Token": worker.auth_token}
                )

            if resp.status_code == 201:
                data = resp.json()
                worker_pid = worker.process.pid if worker.process else 0
                data["pid"] = worker_pid
                data["generation"] = worker.generation
                async with self._lock:
                    # Finalize reservation into active session
                    self._reservations.pop(reservation.reservation_id, None)
                    worker.reserved_session_count = max(0, worker.reserved_session_count - 1)
                    worker.active_session_count += 1
                    worker.total_sessions_served += 1
                    worker.idle_since = None
                    self._session_to_worker[session_id] = (worker.worker_id, worker.generation)
                    # Record historical lifecycle record
                    self._session_history[session_id] = SessionRecord(
                        session_id=session_id,
                        worker_id=worker.worker_id,
                        generation=worker.generation,
                        state="ACTIVE",
                        created_at=time.time(),
                        meeting_url=meeting_url,
                        bot_name=bot_name,
                        bot_role=bot_role,
                    )
                    logger.info(
                        f"[SessionAllocator] Session {session_id} successfully allocated to {worker.worker_id} "
                        f"(Active: {worker.active_session_count}/{worker.max_sessions}, PID: {worker_pid})"
                    )
                return data
            else:
                err_msg = f"Worker {worker.worker_id} rejected session {session_id}: HTTP {resp.status_code} {resp.text}"
                logger.error(f"[SessionAllocator] {err_msg}")
                raise RuntimeError(err_msg)

        except asyncio.CancelledError:
            # Caller cancelled while HTTP POST was in-flight or waiting for worker
            logger.warning(
                f"[SessionAllocator] Session {session_id} allocation cancelled during IPC dispatch. "
                f"Rolling back reservation & verifying clean worker state..."
            )
            async with self._lock:
                self._rollback_reservation_under_lock(reservation)
                self._process_queue_under_lock()

            # Handle late worker response safely: explicitly stop session on worker in case worker finished creating it
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    await client.post(
                        f"{worker.base_url}/sessions/{session_id}/stop",
                        headers={"X-Worker-Token": worker.auth_token}
                    )
            except Exception as se:
                logger.debug(f"[SessionAllocator] Post-cancellation cleanup /stop error for {session_id}: {se}")
            raise

        except (httpx.TimeoutException, httpx.RequestError, TimeoutError) as net_err:
            logger.warning(
                f"[SessionAllocator] IPC transport error/timeout allocating {session_id} on {worker.worker_id}: {net_err}. "
                f"Initiating ambiguous IPC reconciliation probe..."
            )
            # Reconcile: probe worker to see if session actually exists
            session_confirmed_active = False
            try:
                async with httpx.AsyncClient(timeout=2.0) as probe_client:
                    probe_resp = await probe_client.get(
                        f"{worker.base_url}/sessions/{session_id}",
                        headers={"X-Worker-Token": worker.auth_token}
                    )
                    if probe_resp.status_code == 200:
                        session_confirmed_active = True
            except Exception as pe:
                logger.warning(f"[SessionAllocator] Worker probe failed during reconciliation: {pe}")

            if session_confirmed_active:
                logger.info(f"[SessionAllocator] Case A Reconciled: session {session_id} is ACTIVE on {worker.worker_id}.")
                worker_pid = worker.process.pid if worker.process else 0
                async with self._lock:
                    self._reservations.pop(reservation.reservation_id, None)
                    worker.reserved_session_count = max(0, worker.reserved_session_count - 1)
                    worker.active_session_count += 1
                    worker.total_sessions_served += 1
                    worker.idle_since = None
                    self._session_to_worker[session_id] = (worker.worker_id, worker.generation)
                    self._session_history[session_id] = SessionRecord(
                        session_id=session_id,
                        worker_id=worker.worker_id,
                        generation=worker.generation,
                        state="ACTIVE",
                        created_at=time.time(),
                        meeting_url=meeting_url,
                        bot_name=bot_name,
                        bot_role=bot_role,
                    )
                return {
                    "status": "session_created",
                    "session_id": session_id,
                    "worker_id": worker.worker_id,
                    "generation": worker.generation,
                    "pid": worker_pid,
                    "active_sessions": worker.active_session_count,
                    "max_sessions": worker.max_sessions,
                }
            else:
                # Case B / C: definitively absent or worker crashed; roll back reservation & record history
                logger.warning(f"[SessionAllocator] Case B/C: session {session_id} absent/unreachable on {worker.worker_id}. Rolling back.")
                async with self._lock:
                    self._session_history[session_id] = SessionRecord(
                        session_id=session_id,
                        worker_id=worker.worker_id,
                        generation=worker.generation,
                        state="FAILED",
                        created_at=time.time(),
                        failure_reason=f"IPC transport error: {net_err}",
                        failure_timestamp=time.time(),
                        meeting_url=meeting_url,
                        bot_name=bot_name,
                        bot_role=bot_role,
                    )
                    self._rollback_reservation_under_lock(reservation)
                    self._process_queue_under_lock()
                raise AllocationTimeoutError(f"Worker {worker.worker_id} allocation timed out / unreachable: {net_err}")

        except Exception as exc:
            # Rollback reservation deterministically
            async with self._lock:
                self._rollback_reservation_under_lock(reservation)
                # Check if queued items can be served
                self._process_queue_under_lock()
            raise

    async def release_session(self, session_id: str) -> Dict[str, Any]:
        """
        Stops a session on its owning worker and updates capacity accounting.
        Wakes any pending queued allocation requests.
        """
        location: Optional[Tuple[str, int]] = None
        async with self._lock:
            location = self._session_to_worker.pop(session_id, None)
            if session_id in self._session_history:
                rec = self._session_history[session_id]
                if rec.state != "FAILED":
                    rec.state = "STOPPED"
                    rec.stopped_at = time.time()

        if not location:
            logger.info(f"[SessionAllocator] Release requested for untracked session {session_id} (idempotent).")
            return {"status": "stopped", "session_id": session_id, "detail": "not_active"}

        worker_id, generation = location
        worker = self.worker_pool.get_worker(worker_id)

        res_data = {"status": "stopped", "session_id": session_id, "worker_id": worker_id}

        if worker and worker.generation == generation and worker.state != WorkerState.TERMINATED:
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.post(
                        f"{worker.base_url}/sessions/{session_id}/stop",
                        headers={"X-Worker-Token": worker.auth_token}
                    )
                    if resp.status_code == 200:
                        res_data = resp.json()
            except Exception as e:
                logger.warning(f"[SessionAllocator] Error sending /stop to {worker_id} for {session_id}: {e}")

        async with self._lock:
            if worker and worker.generation == generation:
                worker.active_session_count = max(0, worker.active_session_count - 1)
                if worker.active_session_count == 0 and worker.reserved_session_count == 0:
                    worker.idle_since = time.time()
                logger.info(
                    f"[SessionAllocator] Released session {session_id} from {worker_id}. "
                    f"Load: {worker.effective_load}/{worker.max_sessions}"
                )
            # Process next queued request now that capacity is freed
            self._process_queue_under_lock()

        return res_data

    async def service_off_session(self, session_id: str) -> Dict[str, Any]:
        """
        Gracefully departs Teams meeting for a specific session on its owning worker
        and releases capacity. Sibling sessions and shared Chromium remain operational.
        """
        location: Optional[Tuple[str, int]] = None
        async with self._lock:
            location = self._session_to_worker.pop(session_id, None)
            if session_id in self._session_history:
                rec = self._session_history[session_id]
                if rec.state != "FAILED":
                    rec.state = "STOPPED"
                    rec.stopped_at = time.time()

        if not location:
            logger.info(f"[SessionAllocator] /service-off requested for untracked session {session_id} (idempotent).")
            return {"status": "service_off_completed", "session_id": session_id, "detail": "bot_not_active"}

        worker_id, generation = location
        worker = self.worker_pool.get_worker(worker_id)
        res_data = {"status": "service_off_completed", "session_id": session_id, "worker_id": worker_id}

        if worker and worker.generation == generation and worker.state != WorkerState.TERMINATED:
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.post(
                        f"{worker.base_url}/sessions/{session_id}/service-off",
                        headers={"X-Worker-Token": worker.auth_token}
                    )
                    if resp.status_code == 200:
                        res_data = resp.json()
            except Exception as e:
                logger.warning(f"[SessionAllocator] Error sending /service-off to {worker_id} for {session_id}: {e}")

        async with self._lock:
            if worker and worker.generation == generation:
                worker.active_session_count = max(0, worker.active_session_count - 1)
                if worker.active_session_count == 0 and worker.reserved_session_count == 0:
                    worker.idle_since = time.time()
                logger.info(
                    f"[SessionAllocator] Released session {session_id} after service-off from {worker_id}. "
                    f"Load: {worker.effective_load}/{worker.max_sessions}"
                )
            self._process_queue_under_lock()

        return res_data

    def handle_worker_failure(self, worker_id: str, generation: int, reason: str) -> List[str]:
        """
        Called by WorkerSupervisor when a worker process crashes or fails health checks.
        Marks all active sessions on that worker as failed, preserves failure history,
        and purges reservations.
        """
        affected_sessions: List[str] = []
        for sid, loc in list(self._session_to_worker.items()):
            if loc == (worker_id, generation):
                affected_sessions.append(sid)
                self._session_to_worker.pop(sid, None)

        for res_id, res in list(self._reservations.items()):
            if res.worker_id == worker_id and res.generation == generation:
                self._reservations.pop(res_id, None)

        # Update historical session records without overwriting on duplicate calls
        for sid in affected_sessions:
            if sid in self._session_history:
                rec = self._session_history[sid]
                if rec.state != "FAILED":
                    rec.state = "FAILED"
                    rec.failure_reason = reason
                    rec.failure_timestamp = time.time()

        logger.error(
            f"[SessionAllocator] Worker {worker_id} (gen {generation}) failed: {reason}. "
            f"Marked {len(affected_sessions)} sessions as FAILED: {affected_sessions}"
        )
        return affected_sessions
