"""
SessionContext Implementation
Encapsulates an isolated meeting session within a BrowserWorker.
Owns a single Playwright BrowserContext, Page, TeamsMeeting, and AudioBridge.
Guarantees complete cookie, storage, DOM, and audio pipeline isolation between sessions.
"""

import asyncio
import os
import time
from typing import Any, Dict, Optional
from loguru import logger
from playwright.async_api import BrowserContext, Page

try:
    from config import BrowserConfig, USE_SHARED_NAMESPACE, MIA_JOIN_ONLY
    from audio import AudioBridge
    from teams import TeamsMeeting
except ImportError:
    from services.browser.src.config import BrowserConfig, USE_SHARED_NAMESPACE, MIA_JOIN_ONLY
    from services.browser.src.audio import AudioBridge
    from services.browser.src.teams import TeamsMeeting


class SessionState:
    CREATED = "CREATED"
    INITIALIZING = "INITIALIZING"
    READY = "READY"
    JOINING = "JOINING"
    CONNECTED = "CONNECTED"
    ACTIVE = "ACTIVE"
    LEAVING = "LEAVING"
    TERMINATING = "TERMINATING"
    TERMINATED = "TERMINATED"
    FAILED = "FAILED"


class SessionContext:
    """
    Manages an independent meeting session within a shared BrowserWorker Chromium instance.
    Owns its own BrowserContext, Page, TeamsMeeting instance, and AudioBridge.
    """

    def __init__(
        self,
        worker: Any,
        session_id: str,
        meeting_url: Optional[str] = None,
        bot_name: str = "Mia - Appz Interviewer",
        bot_role: str = "interviewer",
        prejoin_timeout_ms: int = 75000,
        max_lobby_wait_seconds: float = 300.0,
        browser_ws_url: Optional[str] = None,
        backend_ws_base: Optional[str] = None,
        user_agent: Optional[str] = None,
        mia_join_only: bool = MIA_JOIN_ONLY,
    ):
        self.worker = worker
        self.session_id = session_id
        self.meeting_url = meeting_url
        self.bot_name = bot_name
        self.bot_role = bot_role
        self.prejoin_timeout_ms = prejoin_timeout_ms
        self.max_lobby_wait_seconds = max_lobby_wait_seconds
        self.browser_ws_url = browser_ws_url or BrowserConfig.get_ws_url(session_id, bot_role)
        self.backend_ws_base = backend_ws_base or getattr(BrowserConfig, "BACKEND_WS_BASE", "ws://127.0.0.1:8000")
        self.user_agent = user_agent or getattr(worker, "user_agent", None)
        self.mia_join_only = mia_join_only

        self.state: str = SessionState.CREATED
        self.start_time: float = time.time()

        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.meeting: Optional[TeamsMeeting] = None
        self.audio_bridge: Optional[AudioBridge] = None
        self.meeting_task: Optional[asyncio.Task] = None
        self._lock: asyncio.Lock = asyncio.Lock()

        # Session-specific debug directory and service_off flag
        self.debug_dir = os.path.join(os.getcwd(), "interviews", session_id)
        self.service_off_flag_path = os.path.join(self.debug_dir, "service_off.flag")

    async def initialize(self) -> None:
        """
        Create isolated BrowserContext, configure routing/CDP, and create Page.
        Does NOT launch Chromium (Chromium is owned by the worker).
        """
        async with self._lock:
            if self.state in (SessionState.READY, SessionState.ACTIVE, SessionState.JOINING):
                logger.warning(f"[SessionContext {self.session_id}] initialize() called but state is {self.state}")
                return

            if not self.worker.browser or not self.worker.browser.is_connected():
                self.state = SessionState.FAILED
                raise RuntimeError(f"Cannot initialize session {self.session_id}: Worker Chromium is not connected.")

            self.state = SessionState.INITIALIZING
            logger.info(f"[SessionContext {self.session_id}] Initializing isolated BrowserContext and Page...")

            try:
                # 1. Create independent BrowserContext (isolated cookies, storage, permissions)
                self.context = await self.worker.browser.new_context(
                    permissions=["microphone", "camera"],
                    bypass_csp=True,
                    user_agent=self.user_agent,
                )

                # 2. Suppress msteams://, intent://, file://, private/metadata SSRF, and unapproved localhost routes
                from services.browser.src.security import is_safe_navigation_request
                await self.context.route(
                    "**/*",
                    lambda route: route.continue_()
                    if is_safe_navigation_request(route.request)
                    else route.abort(),
                )

                # 3. Override navigator.webdriver to undefined to prevent Teams bot detection
                await self.context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )

                # 4. Initialize session-scoped AudioBridge
                self.audio_bridge = AudioBridge(browser_ws_url=self.browser_ws_url)
                formatted_unified_js = self.audio_bridge.get_formatted_js()

                if not self.mia_join_only:
                    await self.context.add_init_script(formatted_unified_js)

                # 5. Create independent Page
                self.page = await self.context.new_page()
                self.page.on(
                    "console",
                    lambda msg: logger.info(f"[BrowserConsole-{self.session_id}] {msg.type}: {msg.text}"),
                )

                # 6. Configure CDP Page.setBypassCSP for WebSocket connection support
                try:
                    cdp = await self.context.new_cdp_session(self.page)
                    await cdp.send("Page.setBypassCSP", {"enabled": True})
                    logger.info(f"[SessionContext {self.session_id}] CDP Page.setBypassCSP enabled.")
                except Exception as cdpe:
                    logger.warning(f"[SessionContext {self.session_id}] CDP Page.setBypassCSP warning: {cdpe}")

                # 7. Create TeamsMeeting instance if meeting_url is provided
                if self.meeting_url:
                    self._create_teams_meeting_instance(formatted_unified_js)

                self.state = SessionState.READY
                logger.info(f"[SessionContext {self.session_id}] Initialized successfully (state=READY).")

            except Exception as e:
                self.state = SessionState.FAILED
                logger.error(f"[SessionContext {self.session_id}] Initialization failed: {e}")
                await self._cleanup_resources()
                raise

    def _create_teams_meeting_instance(self, formatted_unified_js: str) -> None:
        """Helper to instantiate TeamsMeeting on the session's Page."""
        self.meeting = TeamsMeeting(
            page=self.page,
            meeting_url=self.meeting_url,
            session_id=self.session_id,
            bot_display_name=self.bot_name,
            prejoin_timeout_ms=self.prejoin_timeout_ms,
            mia_join_only=self.mia_join_only,
            browser_ws_url=self.browser_ws_url,
            unified_browser_audio_js=formatted_unified_js,
        )

    async def start_meeting(self, meeting_url: Optional[str] = None) -> None:
        """Start Teams meeting join and lifecycle background task."""
        async with self._lock:
            if meeting_url:
                self.meeting_url = meeting_url

            if not self.meeting_url:
                raise ValueError(f"Session {self.session_id} cannot start meeting: meeting_url is required.")

            if not self.page or not self.context:
                await self.initialize()

            if not self.meeting:
                formatted_js = self.audio_bridge.get_formatted_js() if self.audio_bridge else ""
                self._create_teams_meeting_instance(formatted_js)

            self.state = SessionState.JOINING
            self.meeting_task = asyncio.create_task(self._run_meeting_loop())
            logger.info(f"[SessionContext {self.session_id}] Meeting task started for {self.meeting_url}")

    async def _run_meeting_loop(self) -> None:
        """Internal worker task executing TeamsMeeting flow."""
        try:
            logger.info(f"[SessionContext {self.session_id}] Navigating to Teams meeting: {self.meeting_url}")
            await self.meeting.open_and_select_web()

            if not self.mia_join_only and self.audio_bridge:
                self.audio_bridge.start_injector(self.page)

            logger.info(f"[SessionContext {self.session_id}] Handling prejoin credentials...")
            await self.meeting.handle_prejoin_and_join()

            self.state = SessionState.ACTIVE
            logger.info(f"[SessionContext {self.session_id}] Joined meeting (state=ACTIVE). Running lifecycle loop...")

            await self.meeting.run_lifecycle_loop()
            self.state = SessionState.TERMINATED

        except asyncio.CancelledError:
            logger.info(f"[SessionContext {self.session_id}] Meeting task cancelled.")
            self.state = SessionState.TERMINATED
        except Exception as e:
            logger.error(f"[SessionContext {self.session_id}] Error in meeting loop: {e}")
            self.state = SessionState.FAILED
        finally:
            if self.audio_bridge:
                self.audio_bridge.stop_injector()
            await self.close()

    async def stop_meeting(self) -> None:
        """Request graceful departure from the meeting and terminate session."""
        logger.info(f"[SessionContext {self.session_id}] Stopping meeting session...")
        self.state = SessionState.LEAVING

        # Create service_off.flag to notify backend and stop ongoing polling loops
        try:
            os.makedirs(os.path.dirname(self.service_off_flag_path), exist_ok=True)
            with open(self.service_off_flag_path, "w", encoding="utf-8") as f:
                f.write("service_off\n")
            logger.info(f"[SessionContext {self.session_id}] Created service_off.flag.")
        except Exception as fe:
            logger.warning(f"[SessionContext {self.session_id}] Could not write service_off.flag: {fe}")

        # Cancel the background meeting task if running
        if self.meeting_task and not self.meeting_task.done():
            self.meeting_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(self.meeting_task), timeout=3.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

        await self.close()

    async def service_off(self, max_wait_sec: float = 6.0) -> None:
        """
        Executes session-scoped graceful Teams departure for /service-off:
        1. Writes the session-specific service_off.flag.
        2. Gracefully calls TeamsMeeting.leave_meeting() (clicks Leave button).
        3. Waits up to max_wait_sec (default 6s) for departure to finish.
        4. Cancels the meeting background task.
        5. Forcibly closes only this session's Page and BrowserContext (NEVER Chromium).
        """
        logger.info(f"[SessionContext {self.session_id}] Executing graceful /service-off departure...")
        self.state = SessionState.LEAVING

        # 1. Create service_off.flag
        try:
            os.makedirs(os.path.dirname(self.service_off_flag_path), exist_ok=True)
            with open(self.service_off_flag_path, "w", encoding="utf-8") as f:
                f.write("service_off\n")
            logger.info(f"[SessionContext {self.session_id}] Created service_off.flag.")
        except Exception as fe:
            logger.warning(f"[SessionContext {self.session_id}] Could not write service_off.flag: {fe}")

        # 2. Gracefully click Teams Leave button
        if self.meeting and hasattr(self.meeting, "leave_meeting"):
            try:
                left = await asyncio.wait_for(self.meeting.leave_meeting(), timeout=max_wait_sec)
                logger.info(f"[SessionContext {self.session_id}] Teams leave_meeting completed: {left}")
            except Exception as le:
                logger.warning(f"[SessionContext {self.session_id}] Error or timeout during leave_meeting: {le}")

        # 3. Cancel background meeting task
        if self.meeting_task and not self.meeting_task.done():
            self.meeting_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(self.meeting_task), timeout=2.0)
            except Exception:
                pass

        # 4. Clean up this session's Page and BrowserContext (leaves shared Chromium untouched)
        await self.close()

    async def _cleanup_resources(self) -> None:
        """Clean up Page, BrowserContext, and audio injector without touching Chromium."""
        if self.audio_bridge:
            try:
                self.audio_bridge.stop_injector()
            except Exception:
                pass

        if self.page:
            try:
                if not self.page.is_closed():
                    await self.page.close()
                logger.debug(f"[SessionContext {self.session_id}] Page closed.")
            except Exception as pe:
                logger.warning(f"[SessionContext {self.session_id}] Error closing page: {pe}")
            self.page = None

        if self.context:
            try:
                await self.context.close()
                logger.debug(f"[SessionContext {self.session_id}] BrowserContext closed.")
            except Exception as ce:
                logger.warning(f"[SessionContext {self.session_id}] Error closing BrowserContext: {ce}")
            self.context = None

    async def close(self) -> None:
        """
        Deterministically release all session resources.
        Idempotent and safe: NEVER terminates the shared Chromium browser.
        """
        async with self._lock:
            if self.state in (SessionState.TERMINATING, SessionState.TERMINATED):
                return

            self.state = SessionState.TERMINATING
            logger.info(f"[SessionContext {self.session_id}] Closing session resources...")

            await self._cleanup_resources()

            self.state = SessionState.TERMINATED
            logger.info(f"[SessionContext {self.session_id}] Session terminated cleanly.")

    def get_health(self) -> Dict[str, Any]:
        """Return session state, uptime, and context health metrics."""
        return {
            "session_id": self.session_id,
            "worker_id": getattr(self.worker, "worker_id", "unknown"),
            "state": self.state,
            "uptime_seconds": round(time.time() - self.start_time, 2),
            "has_context": self.context is not None,
            "has_page": bool(self.page and not self.page.is_closed()),
            "meeting_url": self.meeting_url,
            "bot_role": self.bot_role,
        }
