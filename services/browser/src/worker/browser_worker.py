"""
BrowserWorker Implementation
Manages a dedicated Playwright instance, Chromium browser process,
and lifecycle state for up to two concurrent meeting sessions.
Authoritative supervisor of SessionContext instances.
"""

import asyncio
import os
import sys
import time
from typing import Any, Dict, List, Optional
from loguru import logger
from playwright.async_api import async_playwright, Playwright, Browser

from .session_context import SessionContext, SessionState


class WorkerState:
    STARTING = "STARTING"
    READY = "READY"
    BUSY = "BUSY"
    FULL = "FULL"
    DRAINING = "DRAINING"
    TERMINATING = "TERMINATING"
    TERMINATED = "TERMINATED"
    FAILED = "FAILED"


def get_process_memory_rss() -> int:
    """
    Zero-dependency cross-platform Resident Set Size (RSS) memory measurement in bytes.
    Uses ctypes GetProcessMemoryInfo on Windows and /proc/{pid}/status on Linux.
    """
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            handle = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        except Exception as e:
            logger.debug(f"Failed to query Windows process memory: {e}")
            return 0
    elif sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{os.getpid()}/status", "r") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            return int(parts[1]) * 1024
        except Exception as e:
            logger.debug(f"Failed to query Linux process memory: {e}")
            return 0
    return 0


class BrowserWorker:
    """
    Independent Chromium Browser Worker process manager.
    Owns one Playwright driver instance and one Chromium browser instance.
    Supports a hard bounded capacity of max 2 concurrent meeting sessions.
    """

    DEFAULT_USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    )

    def __init__(
        self,
        worker_id: str,
        max_sessions: int = 2,
        browser_ws_url: str = "ws://127.0.0.1:8000",
        backend_ws_base: str = "ws://127.0.0.1:8000",
        headless: bool = True,
        user_agent: Optional[str] = None,
    ):
        self.worker_id = worker_id
        self.max_sessions = max_sessions
        self.browser_ws_url = browser_ws_url
        self.backend_ws_base = backend_ws_base
        self.headless = headless
        self.user_agent = user_agent or self.DEFAULT_USER_AGENT

        self.state: str = WorkerState.STARTING
        self.start_time: float = time.time()
        self.completed_sessions: int = 0

        self._playwright: Optional[Playwright] = None
        self.browser: Optional[Browser] = None
        self._sessions: Dict[str, Any] = {}
        self._lock: asyncio.Lock = asyncio.Lock()

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()

    def get_launch_args(self) -> List[str]:
        """Construct Chromium launch arguments including WebRTC bypass and origin safety flags."""
        return [
            "--use-fake-ui-for-media-stream",
            "--use-fake-device-for-media-stream",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-popup-blocking",
            "--disable-external-intent-requests",
            "--allow-insecure-localhost",
            "--disable-web-security",
            "--allow-running-insecure-content",
            "--ignore-certificate-errors",
            f"--unsafely-treat-insecure-origin-as-secure={self.browser_ws_url}",
            f"--unsafely-treat-insecure-origin-as-secure={self.backend_ws_base}",
            "--disable-features=BlockInsecurePrivateNetworkRequests,BlockInsecurePrivateNetworkRequestsFromPrivateNetwork,ExternalProtocolHandler,PrivateNetworkAccessPermissionPrompt,LocalNetworkAccessChecks",
        ]

    async def start(self) -> None:
        """Initialize Playwright and launch the Chromium browser instance."""
        async with self._lock:
            if self.state in (WorkerState.READY, WorkerState.BUSY, WorkerState.FULL):
                logger.warning(f"[Worker {self.worker_id}] start() called but worker is already in {self.state}")
                return

            self.state = WorkerState.STARTING
            logger.info(f"[Worker {self.worker_id}] Initializing Playwright and Chromium (headless={self.headless})...")

            try:
                self._playwright = await async_playwright().start()
                launch_args = self.get_launch_args()

                self.browser = await self._playwright.chromium.launch(
                    headless=self.headless,
                    args=launch_args,
                )

                # Attach browser disconnect listener for crash detection
                self.browser.on("disconnected", self._on_browser_disconnected)

                self.state = WorkerState.READY
                logger.info(f"[Worker {self.worker_id}] Chromium launched successfully (pid={os.getpid()}).")
            except Exception as e:
                self.state = WorkerState.FAILED
                logger.error(f"[Worker {self.worker_id}] Failed to start Playwright/Chromium: {e}")
                # Clean up partial resources if any
                if self.browser:
                    try:
                        await self.browser.close()
                    except Exception:
                        pass
                    self.browser = None
                if self._playwright:
                    try:
                        await self._playwright.stop()
                    except Exception:
                        pass
                    self._playwright = None
                raise

    def _on_browser_disconnected(self) -> None:
        """Callback invoked when the underlying Chromium process terminates or crashes."""
        if self.state not in (WorkerState.TERMINATING, WorkerState.TERMINATED):
            logger.error(
                f"[Worker {self.worker_id}] Chromium browser disconnected unexpectedly! Transitioning to FAILED."
            )
            self.state = WorkerState.FAILED

    def is_healthy(self) -> bool:
        """Verify worker responsiveness and Chromium process connectivity."""
        if self.state not in (WorkerState.READY, WorkerState.BUSY, WorkerState.FULL, WorkerState.DRAINING):
            return False
        return bool(self.browser and self.browser.is_connected())

    def get_memory_rss(self) -> int:
        """Query resident memory of the worker process in bytes."""
        return get_process_memory_rss()

    def get_metrics(self) -> Dict[str, Any]:
        """Produce structured worker health and resource metrics."""
        return {
            "worker_id": self.worker_id,
            "pid": os.getpid(),
            "state": self.state,
            "active_sessions": len(self._sessions),
            "max_sessions": self.max_sessions,
            "completed_sessions": self.completed_sessions,
            "uptime_seconds": round(time.time() - self.start_time, 2),
            "chromium_connected": bool(self.browser and self.browser.is_connected()),
            "memory_rss_bytes": self.get_memory_rss(),
        }

    async def create_session(
        self,
        session_id: str,
        meeting_url: Optional[str] = None,
        bot_name: str = "Mia - Appz Interviewer",
        bot_role: str = "interviewer",
        prejoin_timeout_ms: int = 75000,
        max_lobby_wait_seconds: float = 300.0,
        browser_ws_url: Optional[str] = None,
        backend_ws_base: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> SessionContext:
        """
        Create, initialize, and register an isolated SessionContext on this worker.
        Enforces maximum capacity limit of 2 sessions.
        """
        cfg = config or {}
        m_url = cfg.get("meeting_url", meeting_url)
        b_name = cfg.get("bot_name", bot_name)
        b_role = cfg.get("bot_role", bot_role)
        p_timeout = cfg.get("prejoin_timeout_ms", prejoin_timeout_ms)
        l_timeout = cfg.get("max_lobby_wait_seconds", max_lobby_wait_seconds)
        ws_url = cfg.get("browser_ws_url", browser_ws_url)
        be_ws = cfg.get("backend_ws_base", backend_ws_base)

        async with self._lock:
            if self.state == WorkerState.DRAINING:
                raise RuntimeError(f"Worker {self.worker_id} is DRAINING and cannot accept new sessions.")
            if self.state in (WorkerState.TERMINATING, WorkerState.TERMINATED, WorkerState.FAILED):
                raise RuntimeError(f"Worker {self.worker_id} is {self.state} and cannot accept new sessions.")
            if not self.is_healthy():
                raise RuntimeError(f"Worker {self.worker_id} is unhealthy (state={self.state}).")
            if session_id in self._sessions:
                raise ValueError(f"Session '{session_id}' already exists on worker {self.worker_id}.")
            if len(self._sessions) >= self.max_sessions:
                raise RuntimeError(
                    f"Worker {self.worker_id} reached maximum capacity ({len(self._sessions)}/{self.max_sessions})."
                )

            session = SessionContext(
                worker=self,
                session_id=session_id,
                meeting_url=m_url,
                bot_name=b_name,
                bot_role=b_role,
                prejoin_timeout_ms=p_timeout,
                max_lobby_wait_seconds=l_timeout,
                browser_ws_url=ws_url,
                backend_ws_base=be_ws,
                user_agent=self.user_agent,
            )

            # Initialize the session's BrowserContext and Page
            await session.initialize()

            self._sessions[session_id] = session
            if len(self._sessions) >= self.max_sessions:
                self.state = WorkerState.FULL
            else:
                self.state = WorkerState.BUSY

            logger.info(
                f"[Worker {self.worker_id}] Created and registered session {session_id} "
                f"(active: {len(self._sessions)}/{self.max_sessions})"
            )
            return session

    def get_session(self, session_id: str) -> Any:
        """Lookup an active session by session_id."""
        if session_id not in self._sessions:
            raise KeyError(f"Session '{session_id}' not found on worker '{self.worker_id}'.")
        return self._sessions[session_id]

    def list_sessions(self) -> List[Dict[str, Any]]:
        """List health and status metrics for all active sessions."""
        results = []
        for sid, sess in self._sessions.items():
            if hasattr(sess, "get_health") and callable(sess.get_health):
                results.append(sess.get_health())
            else:
                results.append({"session_id": sid, "state": getattr(sess, "state", "ACTIVE")})
        return results

    async def stop_session(self, session_id: str) -> Dict[str, Any]:
        """
        Gracefully terminate and unregister a specific session.
        Leaves sibling sessions and the shared Chromium process operational.
        """
        async with self._lock:
            session = self._sessions.get(session_id)
            if not session:
                logger.info(f"[Worker {self.worker_id}] stop_session: session {session_id} not active (idempotent).")
                return {
                    "status": "stopped",
                    "session_id": session_id,
                    "worker_id": self.worker_id,
                    "detail": "not_active",
                }

            try:
                if hasattr(session, "close") and callable(session.close):
                    if asyncio.iscoroutinefunction(session.close):
                        await session.close()
                    else:
                        session.close()
            except Exception as se:
                logger.warning(f"[Worker {self.worker_id}] Error closing session {session_id}: {se}")

            if session_id in self._sessions:
                del self._sessions[session_id]
                self.completed_sessions += 1
                logger.info(
                    f"[Worker {self.worker_id}] Unregistered session {session_id} (remaining: {len(self._sessions)})"
                )

            # Recalculate worker state
            if self.state == WorkerState.DRAINING:
                if len(self._sessions) == 0:
                    self.state = WorkerState.TERMINATING
                    logger.info(f"[Worker {self.worker_id}] Drain complete. Ready for termination.")
            elif self.state not in (WorkerState.TERMINATING, WorkerState.TERMINATED, WorkerState.FAILED):
                if len(self._sessions) == 0:
                    self.state = WorkerState.READY
                else:
                    self.state = WorkerState.BUSY

            return {
                "status": "stopped",
                "session_id": session_id,
                "worker_id": self.worker_id,
                "remaining_sessions": len(self._sessions),
            }

    async def service_off_session(self, session_id: str, max_wait_sec: float = 6.0) -> Dict[str, Any]:
        """
        Gracefully depart from Teams meeting and unregister the target session.
        Leaves sibling sessions and the shared Chromium process operational.
        """
        async with self._lock:
            session = self._sessions.get(session_id)
            if not session:
                logger.info(f"[Worker {self.worker_id}] service_off_session: session {session_id} not active.")
                return {
                    "status": "service_off_completed",
                    "session_id": session_id,
                    "worker_id": self.worker_id,
                    "detail": "bot_not_active",
                }

        # Perform graceful departure outside worker lock so sibling sessions continue executing
        try:
            if hasattr(session, "service_off") and callable(session.service_off):
                await session.service_off(max_wait_sec=max_wait_sec)
            elif hasattr(session, "close") and callable(session.close):
                await session.close()
        except Exception as se:
            logger.warning(f"[Worker {self.worker_id}] Error in service_off for {session_id}: {se}")

        async with self._lock:
            if session_id in self._sessions:
                del self._sessions[session_id]
                self.completed_sessions += 1
                logger.info(
                    f"[Worker {self.worker_id}] Unregistered session {session_id} after service-off (remaining: {len(self._sessions)})"
                )

            # Recalculate worker state
            if self.state == WorkerState.DRAINING:
                if len(self._sessions) == 0:
                    self.state = WorkerState.TERMINATING
                    logger.info(f"[Worker {self.worker_id}] Drain complete after service-off. Ready for termination.")
            elif self.state not in (WorkerState.TERMINATING, WorkerState.TERMINATED, WorkerState.FAILED):
                if len(self._sessions) == 0:
                    self.state = WorkerState.READY
                else:
                    self.state = WorkerState.BUSY

            return {
                "status": "service_off_completed",
                "session_id": session_id,
                "worker_id": self.worker_id,
                "remaining_sessions": len(self._sessions),
            }

    async def register_session(self, session_id: str, session: Any) -> None:
        """
        Legacy registration method preserved for backwards compatibility.
        Enforces maximum capacity of 2 sessions.
        """
        async with self._lock:
            if self.state == WorkerState.DRAINING:
                raise RuntimeError(f"Worker {self.worker_id} is DRAINING and cannot accept new sessions.")
            if len(self._sessions) >= self.max_sessions:
                raise RuntimeError(
                    f"Worker {self.worker_id} reached capacity ({len(self._sessions)}/{self.max_sessions})."
                )
            if not self.is_healthy():
                raise RuntimeError(f"Worker {self.worker_id} is unhealthy (state={self.state}).")

            self._sessions[session_id] = session
            if len(self._sessions) >= self.max_sessions:
                self.state = WorkerState.FULL
            else:
                self.state = WorkerState.BUSY

            logger.info(
                f"[Worker {self.worker_id}] Registered session {session_id} (active: {len(self._sessions)}/{self.max_sessions})"
            )

    async def unregister_session(self, session_id: str) -> None:
        """
        Legacy unregistration method preserved for backwards compatibility.
        Updates worker state and completed session count.
        """
        async with self._lock:
            if session_id in self._sessions:
                del self._sessions[session_id]
                self.completed_sessions += 1
                logger.info(
                    f"[Worker {self.worker_id}] Unregistered session {session_id} (remaining: {len(self._sessions)})"
                )

            if self.state == WorkerState.DRAINING:
                if len(self._sessions) == 0:
                    self.state = WorkerState.TERMINATING
                    logger.info(f"[Worker {self.worker_id}] Drain complete. Ready for termination.")
            elif self.state not in (WorkerState.TERMINATING, WorkerState.TERMINATED, WorkerState.FAILED):
                if len(self._sessions) == 0:
                    self.state = WorkerState.READY
                else:
                    self.state = WorkerState.BUSY

    def mark_draining(self) -> None:
        """Mark worker as draining: no new sessions accepted; terminates when active sessions hit 0."""
        if self.state in (WorkerState.READY, WorkerState.BUSY, WorkerState.FULL):
            self.state = WorkerState.DRAINING
            logger.info(f"[Worker {self.worker_id}] Marked as DRAINING (active: {len(self._sessions)}).")
            if len(self._sessions) == 0:
                self.state = WorkerState.TERMINATING

    async def close(self) -> None:
        """Gracefully terminate all active sessions, close Chromium, and stop Playwright."""
        async with self._lock:
            if self.state in (WorkerState.TERMINATING, WorkerState.TERMINATED):
                return

            self.state = WorkerState.TERMINATING
            logger.info(f"[Worker {self.worker_id}] Closing worker (active sessions: {len(self._sessions)})...")

            # Teardown any remaining active sessions
            for sid, sess in list(self._sessions.items()):
                try:
                    if hasattr(sess, "close") and callable(sess.close):
                        if asyncio.iscoroutinefunction(sess.close):
                            await sess.close()
                        else:
                            sess.close()
                except Exception as se:
                    logger.warning(f"[Worker {self.worker_id}] Error closing session {sid}: {se}")
            self._sessions.clear()

            # Close Chromium browser
            if self.browser:
                try:
                    await self.browser.close()
                    logger.info(f"[Worker {self.worker_id}] Chromium browser closed cleanly.")
                except Exception as be:
                    logger.warning(f"[Worker {self.worker_id}] Error closing browser: {be}")
                self.browser = None

            # Stop Playwright driver
            if self._playwright:
                try:
                    await self._playwright.stop()
                    logger.info(f"[Worker {self.worker_id}] Playwright stopped.")
                except Exception as pe:
                    logger.warning(f"[Worker {self.worker_id}] Error stopping Playwright: {pe}")
                self._playwright = None

            self.state = WorkerState.TERMINATED
            logger.info(f"[Worker {self.worker_id}] Terminated successfully.")
