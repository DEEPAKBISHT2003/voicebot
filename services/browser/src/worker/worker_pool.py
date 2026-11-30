"""
WorkerPool & WorkerInfo for Phase 2D: Browser Worker Pool Orchestration.
Manages the lifecycle, subprocess execution, handshake verification,
and state registry for BrowserWorker subprocesses.
"""

import os
import sys
import time
import secrets
import asyncio
import threading
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any
from loguru import logger
import httpx

from services.browser.src.config import config
from services.browser.src.worker.browser_worker import WorkerState


@dataclass
class WorkerInfo:
    """Detailed metadata and tracking for a BrowserWorker subprocess."""
    worker_id: str
    generation: int = 1
    process: Optional[subprocess.Popen] = None
    ipc_host: str = "127.0.0.1"
    ipc_port: int = 0
    auth_token: str = ""
    state: WorkerState = WorkerState.STARTING
    created_at: float = field(default_factory=time.time)
    last_health_check: float = 0.0
    last_successful_health_check: float = 0.0
    active_session_count: int = 0
    reserved_session_count: int = 0
    max_sessions: int = 2
    total_sessions_served: int = 0
    uptime_seconds: float = 0.0
    memory_rss_bytes: int = 0
    restart_count: int = 0
    failure_reason: Optional[str] = None
    drain_reason: Optional[str] = None
    idle_since: Optional[float] = None
    consecutive_health_failures: int = 0
    stdout_drain_thread: Optional[threading.Thread] = None

    @property
    def base_url(self) -> str:
        return f"http://{self.ipc_host}:{self.ipc_port}"

    @property
    def effective_load(self) -> int:
        """Total occupied slots including active sessions and pending reservations."""
        return self.active_session_count + self.reserved_session_count

    @property
    def is_eligible(self) -> bool:
        """Determines if worker can accept a new session reservation."""
        if self.failure_reason or self.drain_reason:
            return False
        if self.state not in (WorkerState.READY, WorkerState.BUSY):
            return False
        return self.effective_load < self.max_sessions

    def to_dict(self) -> Dict[str, Any]:
        """Serializable representation for telemetry and /pool/status."""
        return {
            "worker_id": self.worker_id,
            "generation": self.generation,
            "pid": self.process.pid if self.process else None,
            "port": self.ipc_port,
            "state": self.state.value if isinstance(self.state, WorkerState) else str(self.state),
            "effective_load": self.effective_load,
            "active_session_count": self.active_session_count,
            "reserved_session_count": self.reserved_session_count,
            "max_sessions": self.max_sessions,
            "total_sessions_served": self.total_sessions_served,
            "uptime_seconds": round(time.time() - self.created_at, 1) if self.created_at else 0.0,
            "memory_rss_bytes": self.memory_rss_bytes,
            "restart_count": self.restart_count,
            "failure_reason": self.failure_reason,
            "drain_reason": self.drain_reason,
            "idle_seconds": round(time.time() - self.idle_since, 1) if self.idle_since else None,
        }


def _drain_worker_stdout(proc: subprocess.Popen, worker_id: str) -> None:
    """Continuously drains worker stdout to prevent OS pipe buffer deadlocks."""
    if not proc.stdout:
        return
    try:
        for line in proc.stdout:
            # Drain lines silently or at debug level to prevent filling logs
            pass
    except Exception:
        pass


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """Safely terminates a process and all its child processes."""
    if proc is None or proc.poll() is not None:
        return
    pid = proc.pid
    logger.info(f"[WorkerPool] Terminating process tree for PID {pid}...")
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
            logger.info(f"[WorkerPool] taskkill /PID {pid} /T /F executed.")
        except Exception as te:
            logger.warning(f"[WorkerPool] taskkill error for PID {pid}: {te}")
    else:
        import signal
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)
        except Exception as pe:
            logger.warning(f"[WorkerPool] Process group kill error for PID {pid}: {pe}; direct terminate fallback")
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    proc.kill()
            except Exception as pe2:
                logger.warning(f"[WorkerPool] Direct terminate error for PID {pid}: {pe2}")


class WorkerPool:
    """
    Subprocess supervisor and registry for BrowserWorkers.
    Maintains a pool of min_workers to max_workers subprocesses.
    """

    def __init__(
        self,
        min_workers: int = 2,
        max_workers: int = 5,
        max_sessions_per_worker: int = 2,
        startup_timeout_seconds: float = 15.0,
        health_timeout_seconds: float = 3.0,
    ):
        self.min_workers = min_workers
        self.max_workers = max_workers
        self.max_sessions_per_worker = max_sessions_per_worker
        self.startup_timeout_seconds = startup_timeout_seconds
        self.health_timeout_seconds = health_timeout_seconds

        self._workers: Dict[str, WorkerInfo] = {}
        self._lock = asyncio.Lock()
        self._worker_index: int = 0
        self._pending_spawns: int = 0

    @property
    def total_workers(self) -> int:
        return len(self._workers)

    @property
    def pending_spawns(self) -> int:
        return self._pending_spawns

    @property
    def effective_worker_count(self) -> int:
        """Total count of active and currently-spawning workers."""
        return self.active_worker_count + self._pending_spawns

    @property
    def active_worker_count(self) -> int:
        """Count of workers that are not FAILED or TERMINATED."""
        return sum(
            1 for w in self._workers.values()
            if w.state not in (WorkerState.FAILED, WorkerState.TERMINATED, WorkerState.TERMINATING)
        )

    def get_worker(self, worker_id: str) -> Optional[WorkerInfo]:
        return self._workers.get(worker_id)

    def get_all_workers(self) -> List[WorkerInfo]:
        return list(self._workers.values())

    def get_eligible_workers(self) -> List[WorkerInfo]:
        """Returns all workers capable of taking a new session reservation."""
        return [w for w in self._workers.values() if w.is_eligible]

    async def prewarm_pool(self) -> List[WorkerInfo]:
        """Pre-warms the pool up to min_workers concurrently."""
        async with self._lock:
            current_count = self.active_worker_count
            needed = max(0, self.min_workers - current_count)
            if needed == 0:
                logger.info(f"[WorkerPool] Prewarm: Pool already has {current_count} active workers (min={self.min_workers}).")
                return list(self._workers.values())

            logger.info(f"[WorkerPool] Pre-warming pool: spawning {needed} workers (target min={self.min_workers})...")
            
        # Spawn needed workers
        tasks = []
        for _ in range(needed):
            tasks.append(self.start_worker())
        
        spawned = await asyncio.gather(*tasks, return_exceptions=True)
        results = []
        for idx, res in enumerate(spawned):
            if isinstance(res, Exception):
                logger.error(f"[WorkerPool] Prewarm worker {idx} failed to start: {res}")
            else:
                results.append(res)
        return results

    async def start_worker(
        self,
        worker_id: Optional[str] = None,
        generation: int = 1,
        restart_count: int = 0
    ) -> WorkerInfo:
        """
        Spawns a new BrowserWorker subprocess, reads the handshake,
        verifies initial health, and registers it in the pool.
        """
        async with self._lock:
            if not worker_id:
                self._worker_index += 1
                worker_id = f"worker-{self._worker_index:02d}"

        token = secrets.token_urlsafe(32)
        env = os.environ.copy()
        env["WORKER_AUTH_TOKEN"] = token
        env["PYTHONUNBUFFERED"] = "1"

        cmd = [
            sys.executable,
            "-m",
            "services.browser.src.worker.worker_server",
            f"--worker-id={worker_id}",
            "--port=0",
            "--host=127.0.0.1",
            "--headless"
        ]

        popen_kwargs: Dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "bufsize": 1,
            "env": env,
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True

        logger.info(f"[WorkerPool] Spawning worker subprocess {worker_id} (gen={generation})...")
        proc = subprocess.Popen(cmd, **popen_kwargs)

        port = None
        start_time = time.time()

        # Read handshake asynchronously via thread executor
        def _read_handshake() -> Optional[int]:
            while time.time() - start_time < self.startup_timeout_seconds:
                line = proc.stdout.readline() if proc.stdout else ""
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                    continue
                if "WORKER_READY" in line:
                    parts = line.strip().split()
                    for p in parts:
                        if p.startswith("port="):
                            return int(p.split("=")[1])
            return None

        loop = asyncio.get_running_loop()
        try:
            port = await asyncio.wait_for(
                loop.run_in_executor(None, _read_handshake),
                timeout=self.startup_timeout_seconds + 1.0
            )
        except asyncio.TimeoutError:
            port = None

        if not port or proc.poll() is not None:
            _terminate_process_tree(proc)
            exit_code = proc.poll()
            raise RuntimeError(f"Failed to start worker {worker_id}: handshake timed out or exited (exit={exit_code})")

        # Immediately launch daemon thread to drain worker stdout
        drain_thread = threading.Thread(
            target=_drain_worker_stdout,
            args=(proc, worker_id),
            daemon=True,
            name=f"drain-{worker_id}"
        )
        drain_thread.start()

        # Verify initial health via IPC
        async with httpx.AsyncClient(timeout=self.health_timeout_seconds) as client:
            resp = await client.get(
                f"http://127.0.0.1:{port}/health",
                headers={"X-Worker-Token": token}
            )
            if resp.status_code != 200:
                _terminate_process_tree(proc)
                raise RuntimeError(f"Worker {worker_id} returned unhealthy initial status: {resp.status_code}")
            
            data = resp.json()
            if not data.get("chromium_connected"):
                _terminate_process_tree(proc)
                raise RuntimeError(f"Worker {worker_id} launched but Chromium is not connected.")

        worker_info = WorkerInfo(
            worker_id=worker_id,
            generation=generation,
            process=proc,
            ipc_host="127.0.0.1",
            ipc_port=port,
            auth_token=token,
            state=WorkerState.READY,
            created_at=time.time(),
            last_health_check=time.time(),
            last_successful_health_check=time.time(),
            max_sessions=self.max_sessions_per_worker,
            memory_rss_bytes=data.get("memory_rss_bytes", 0),
            restart_count=restart_count,
            idle_since=time.time(),
            stdout_drain_thread=drain_thread,
        )

        async with self._lock:
            self._workers[worker_id] = worker_info
            logger.info(f"[WorkerPool] Successfully registered {worker_id} (PID: {proc.pid}, port: {port}, gen: {generation}). Total active: {self.active_worker_count}")

        return worker_info

    async def scale_up_if_needed(self) -> Optional[WorkerInfo]:
        """Spawns an additional worker if capacity is saturated and max_workers not exceeded."""
        async with self._lock:
            if self.effective_worker_count >= self.max_workers:
                return None
            eligible = [w for w in self._workers.values() if w.is_eligible]
            if len(eligible) > 0:
                return None  # Still has capacity
            self._pending_spawns += 1
            active_count = self.active_worker_count
            logger.info(
                f"[WorkerPool] Capacity saturated. Scaling up pool from {active_count} "
                f"(pending={self._pending_spawns}) toward {self.max_workers}..."
            )

        try:
            return await self.start_worker()
        except Exception as e:
            logger.error(f"[WorkerPool] Dynamic scale-up failed: {e}")
            return None
        finally:
            async with self._lock:
                self._pending_spawns = max(0, self._pending_spawns - 1)

    async def stop_worker(self, worker_id: str, timeout: float = 5.0) -> bool:
        """Gracefully shuts down a worker subprocess, escalating to taskkill/SIGKILL if necessary."""
        worker = self._workers.get(worker_id)
        if not worker:
            return False

        worker.state = WorkerState.TERMINATING
        logger.info(f"[WorkerPool] Initiating shutdown for {worker_id} (PID: {worker.process.pid if worker.process else 'N/A'})...")

        # 1. Graceful HTTP /shutdown
        if worker.ipc_port and worker.auth_token:
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    await client.post(
                        f"{worker.base_url}/shutdown",
                        headers={"X-Worker-Token": worker.auth_token}
                    )
            except Exception as e:
                logger.debug(f"[WorkerPool] HTTP /shutdown to {worker_id} returned or failed: {e}")

        # 2. Wait for process exit
        proc = worker.process
        if proc:
            loop = asyncio.get_running_loop()
            try:
                await asyncio.wait_for(
                    loop.run_in_executor(None, proc.wait, timeout),
                    timeout=timeout + 0.5
                )
            except (asyncio.TimeoutError, subprocess.TimeoutExpired):
                logger.warning(f"[WorkerPool] Worker {worker_id} did not exit within {timeout}s; applying forced termination...")
                _terminate_process_tree(proc)

        worker.state = WorkerState.TERMINATED
        async with self._lock:
            self._workers.pop(worker_id, None)
            logger.info(f"[WorkerPool] Worker {worker_id} successfully terminated and removed from pool.")
        return True

    async def drain_worker(self, worker_id: str, reason: str = "lifecycle_limit") -> bool:
        """Marks a worker as DRAINING so no new sessions are allocated to it."""
        worker = self._workers.get(worker_id)
        if not worker:
            return False
        worker.drain_reason = reason
        worker.state = WorkerState.DRAINING
        logger.info(f"[WorkerPool] Worker {worker_id} marked as DRAINING (reason={reason}). Active sessions: {worker.active_session_count}")
        return True

    async def shutdown_all(self, timeout: float = 5.0) -> None:
        """Gracefully shuts down all workers in the pool."""
        logger.info(f"[WorkerPool] Shutting down all {len(self._workers)} workers...")
        worker_ids = list(self._workers.keys())
        tasks = [self.stop_worker(wid, timeout=timeout) for wid in worker_ids]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._workers.clear()
        logger.info("[WorkerPool] All workers stopped.")
