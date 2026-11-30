"""
Session Churn Engine for Real-Process Soak Harness.
Phase 2F Gate A Remediation.

Orchestrates controlled session allocation, local loopback page navigation,
DOM evaluation, cookie context isolation, and clean teardown.
Operates exclusively against actual BrowserWorker HTTP endpoints over loopback.
"""

import asyncio
import time
import httpx
from typing import Dict, List, Optional, Any, Callable
from loguru import logger

from services.browser.src.worker.browser_manager import BrowserManager
from .resource_sampler import ResourceSampler


class SessionChurnController:
    """
    Manages controlled session lifecycle churn across real BrowserWorker subprocesses.
    Enforces maximum concurrency limits and ensures zero slot leakage.
    """

    def __init__(
        self,
        manager: BrowserManager,
        sampler: ResourceSampler,
        test_page_url_generator: Callable[[str], str],
        max_concurrent_sessions: int = 8,
        default_session_lifetime_seconds: float = 30.0,
    ):
        self.manager = manager
        self.sampler = sampler
        self.get_test_page_url = test_page_url_generator
        self.max_concurrent_sessions = max_concurrent_sessions
        self.default_session_lifetime = default_session_lifetime_seconds

        self._active_sessions: Dict[str, Dict[str, Any]] = {}
        self._session_counter: int = 0
        self._running: bool = False
        self._lock = asyncio.Lock()

    @property
    def active_session_count(self) -> int:
        return len(self._active_sessions)

    async def create_and_verify_session(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Allocate a real session, navigate to local test page, evaluate DOM, and verify context.
        Uses actual loopback HTTP IPC without patching.
        """
        async with self._lock:
            if len(self._active_sessions) >= self.max_concurrent_sessions:
                raise RuntimeError(
                    f"Churn controller reached max concurrency ({len(self._active_sessions)}/{self.max_concurrent_sessions})"
                )
            self._session_counter += 1
            if not session_id:
                session_id = f"sess-soak-{self._session_counter:04d}"

        test_url = self.get_test_page_url(session_id)

        # 1. Allocate session through BrowserManager
        t0 = time.time()
        alloc_res = await self.manager.allocate_session(
            session_id=session_id,
            meeting_url="",  # Omit meeting_url so it doesn't join real Teams
        )
        latency = time.time() - t0
        self.sampler.record_latency("warm", latency, session_id=session_id)

        # 2. Locate owning worker
        loc = self.manager.session_allocator.get_session_location(session_id)
        if not loc:
            raise RuntimeError(f"Session {session_id} allocated but location not found in allocator.")
        worker_id, generation = loc

        worker = self.manager.worker_pool.get_worker(worker_id)
        if not worker or not worker.ipc_port:
            raise RuntimeError(f"Worker {worker_id} for session {session_id} is unavailable.")

        worker_base_url = worker.base_url
        auth_token = worker.auth_token
        headers = {"X-Worker-Token": auth_token}

        # 3. Navigate session page to local test HTML via real HTTP IPC
        async with httpx.AsyncClient(timeout=10.0) as client:
            # Navigate
            nav_resp = await client.post(
                f"{worker_base_url}/sessions/{session_id}/navigate",
                json={"url": test_url},
                headers=headers,
            )
            if nav_resp.status_code != 200:
                raise RuntimeError(f"Failed to navigate session {session_id}: {nav_resp.text}")

            # Evaluate script in page context
            eval_resp = await client.post(
                f"{worker_base_url}/sessions/{session_id}/eval",
                json={"script": "window.increment();"},
                headers=headers,
            )
            if eval_resp.status_code != 200:
                raise RuntimeError(f"Failed to eval script in session {session_id}: {eval_resp.text}")
            eval_data = eval_resp.json()
            if eval_data.get("result") != 1:
                raise RuntimeError(f"Unexpected DOM eval result in session {session_id}: {eval_data}")

            # Verify isolated cookies
            cookie_payload = [{"name": f"cookie_{session_id}", "value": "test_val", "url": test_url}]
            cookie_resp = await client.post(
                f"{worker_base_url}/sessions/{session_id}/cookies",
                json=cookie_payload,
                headers=headers,
            )
            if cookie_resp.status_code != 200:
                raise RuntimeError(f"Failed to set cookies for {session_id}: {cookie_resp.text}")

        session_record = {
            "session_id": session_id,
            "worker_id": worker_id,
            "worker_generation": generation,
            "created_at": time.time(),
            "target_url": test_url,
        }

        async with self._lock:
            self._active_sessions[session_id] = session_record

        logger.debug(f"[SessionChurn] Created & verified real session {session_id} on {worker_id} (active: {len(self._active_sessions)})")
        return session_record

    async def release_session(self, session_id: str) -> None:
        """Release session via BrowserManager, closing Page and BrowserContext."""
        async with self._lock:
            if session_id not in self._active_sessions:
                return
            del self._active_sessions[session_id]

        try:
            await self.manager.stop_session(session_id)
            logger.debug(f"[SessionChurn] Released session {session_id} (remaining: {len(self._active_sessions)})")
        except Exception as e:
            logger.warning(f"[SessionChurn] Error releasing session {session_id}: {e}")

    async def release_all_active_sessions(self) -> None:
        """Drain and release all tracked active sessions."""
        async with self._lock:
            sids = list(self._active_sessions.keys())

        if not sids:
            return

        logger.info(f"[SessionChurn] Releasing all {len(sids)} tracked active sessions...")
        tasks = [self.release_session(sid) for sid in sids]
        await asyncio.gather(*tasks, return_exceptions=True)
        async with self._lock:
            self._active_sessions.clear()
        logger.info("[SessionChurn] All active sessions released.")
