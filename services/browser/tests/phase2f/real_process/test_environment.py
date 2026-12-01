"""
Test Environment & Deterministic Loopback Test Server.
Phase 2F Gate A Remediation.

Provides:
1. In-process loopback HTTP server serving deterministic local test HTML.
   Eliminates external web dependencies, WebRTC cloud traffic, and Microsoft Teams.
2. Isolated configuration manager for BrowserManager without altering production config.
"""

import os
import sys
import time
import socket
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Optional, Dict, Any
from loguru import logger

from services.browser.src.worker.browser_manager import BrowserManager


TEST_PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Browser Worker Pool Soak Test Page</title>
    <style>
        body { font-family: sans-serif; margin: 40px; background: #f0f2f5; }
        .card { background: white; padding: 20px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }
        #counter { font-size: 24px; font-weight: bold; color: #0066cc; }
    </style>
</head>
<body>
    <div class="card">
        <h1>Deterministic Real-Process Soak Page</h1>
        <p>Session ID: <span id="session-id">unknown</span></p>
        <p>Interaction Counter: <span id="counter">0</span></p>
        <button id="increment-btn" onclick="increment()">Increment</button>
    </div>
    <script>
        window.__soak_ready = true;
        window.__counter = 0;
        function increment() {
            window.__counter += 1;
            document.getElementById('counter').innerText = window.__counter;
            return window.__counter;
        }
        // Parse session from query param
        const params = new URLSearchParams(window.location.search);
        const sid = params.get('sid') || 'test-session';
        document.getElementById('session-id').innerText = sid;
    </script>
</body>
</html>
"""


class LocalTestRequestHandler(BaseHTTPRequestHandler):
    """Simple HTTP request handler for local deterministic test assets."""

    def log_message(self, format, *args):
        # Silence standard HTTP logging to keep test console clean
        pass

    def do_GET(self):
        if self.path.startswith("/test_page.html") or self.path == "/":
            content = TEST_PAGE_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        elif self.path == "/health":
            body = b'{"status": "ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


class LocalTestServer:
    """Embedded loopback HTTP server running in a daemon thread."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.host = host
        self.port = port
        self.server: Optional[HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.actual_port: int = 0

    def start(self) -> str:
        """Start server and return base URL."""
        self.server = HTTPServer((self.host, self.port), LocalTestRequestHandler)
        self.actual_port = self.server.server_port
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
            name="local-test-http-server",
        )
        self._thread.start()
        logger.info(f"[LocalTestServer] Started local test server on http://{self.host}:{self.actual_port}")
        return self.base_url

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.actual_port}"

    def get_test_page_url(self, session_id: str) -> str:
        return f"{self.base_url}/test_page.html?sid={session_id}"

    def stop(self) -> None:
        """Shut down the test server."""
        if self.server:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception as e:
                logger.debug(f"[LocalTestServer] Shutdown error: {e}")
            self.server = None
        logger.info("[LocalTestServer] Local test server stopped.")


class RealProcessTestEnvironment:
    """Manages test environment setup, local server, and BrowserManager lifecycle."""

    def __init__(
        self,
        min_workers: int = 2,
        max_workers: int = 5,
        max_sessions_per_worker: int = 2,
        queue_capacity: int = 5,
    ):
        self.min_workers = min_workers
        self.max_workers = max_workers
        self.max_sessions_per_worker = max_sessions_per_worker
        self.queue_capacity = queue_capacity
        self.server: Optional[LocalTestServer] = None
        self.manager: Optional[BrowserManager] = None

    def start_test_server(self) -> str:
        self.server = LocalTestServer()
        return self.server.start()

    def get_test_page_url(self, session_id: str) -> str:
        if not self.server:
            raise RuntimeError("LocalTestServer has not been started.")
        return self.server.get_test_page_url(session_id)

    def create_manager(self) -> BrowserManager:
        """Create a dedicated BrowserManager instance with test parameters."""
        BrowserManager.reset_instance()
        self.manager = BrowserManager(
            min_workers=self.min_workers,
            max_workers=self.max_workers,
            max_sessions_per_worker=self.max_sessions_per_worker,
            queue_capacity=self.queue_capacity,
            queue_timeout_seconds=30.0,
            allocation_timeout_seconds=15.0,
            supervisor_interval_seconds=2.0,
            health_timeout_seconds=3.0,
            drain_sessions=10,
            drain_uptime_hours=4.0,
            idle_ttl_seconds=600.0,
        )
        return self.manager

    async def teardown(self) -> None:
        """Clean up manager and test server."""
        if self.manager:
            try:
                await self.manager.shutdown(timeout=5.0)
            except Exception as e:
                logger.warning(f"[RealProcessTestEnvironment] Manager shutdown warning: {e}")
            self.manager = None
            BrowserManager.reset_instance()

        if self.server:
            self.server.stop()
            self.server = None
