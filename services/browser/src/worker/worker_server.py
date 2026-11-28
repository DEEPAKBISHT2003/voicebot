"""
WorkerServer Subprocess Entrypoint
Runs an internal FastAPI service over loopback (127.0.0.1) on an OS-assigned ephemeral port.
Hosts a BrowserWorker instance, handles health checks, session management, and graceful shutdown.
"""

import argparse
import asyncio
import os
import secrets
import signal
import socket
import sys
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from loguru import logger

from .browser_worker import BrowserWorker, WorkerState
from .session_context import SessionContext, SessionState


def find_ephemeral_port(host: str = "127.0.0.1") -> int:
    """Find an available ephemeral port assigned by the OS kernel."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def parse_args():
    parser = argparse.ArgumentParser(description="BrowserWorker Subprocess Server")
    parser.add_argument(
        "--worker-id",
        type=str,
        default=os.getenv("WORKER_ID", f"worker-{os.getpid()}"),
        help="Unique worker identifier",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("PORT", "0")),
        help="Port to bind (0 for OS-assigned ephemeral port)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=os.getenv("HOST", "127.0.0.1"),
        help="Loopback host to bind",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=os.getenv("BOT_HEADLESS", "true").lower() == "true",
        help="Run Chromium in headless mode",
    )
    return parser.parse_args()


# Global server & worker references for lifespan and graceful shutdown
_worker_instance: Optional[BrowserWorker] = None
_server_instance: Optional[uvicorn.Server] = None
_auth_token: Optional[str] = None
_actual_port: int = 0
_worker_id: str = ""


def get_auth_token() -> str:
    """Retrieve and validate the worker auth token from the environment."""
    token = os.getenv("WORKER_AUTH_TOKEN", "").strip()
    if not token:
        logger.critical("[WorkerServer] FATAL: WORKER_AUTH_TOKEN environment variable is missing or empty.")
        sys.exit(1)
    return token


def verify_token(token_header: Optional[str]) -> None:
    """Validate X-Worker-Token against the worker's secret token."""
    global _auth_token
    if not token_header or not _auth_token or not secrets.compare_digest(token_header, _auth_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: invalid or missing X-Worker-Token",
        )


class CreateSessionRequest(BaseModel):
    session_id: str
    meeting_url: Optional[str] = None
    bot_name: str = "Mia - Appz Interviewer"
    bot_role: str = "interviewer"
    prejoin_timeout_ms: int = 75000
    max_lobby_wait_seconds: float = 300.0
    browser_ws_url: Optional[str] = None
    backend_ws_base: Optional[str] = None


class EvalRequest(BaseModel):
    script: str


class NavigateRequest(BaseModel):
    url: str


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Worker application lifespan:
    Initializes Playwright & Chromium, prints WORKER_READY handshake, and manages teardown.
    """
    global _worker_instance, _actual_port, _worker_id
    logger.info(f"[WorkerServer {_worker_id}] Starting BrowserWorker lifecycle on {_actual_port}...")

    # Start the worker (launches Playwright and Chromium)
    await _worker_instance.start()

    # Emit standard handshake token to stdout for supervisor discovery
    # Format: WORKER_READY port=<port> worker_id=<worker_id>
    print(f"WORKER_READY port={_actual_port} worker_id={_worker_id}", flush=True)
    logger.info(f"[WorkerServer {_worker_id}] Ready and listening on http://127.0.0.1:{_actual_port}")

    yield

    # Clean up worker on server exit
    logger.info(f"[WorkerServer {_worker_id}] Shutting down BrowserWorker...")
    if _worker_instance:
        await _worker_instance.close()
    logger.info(f"[WorkerServer {_worker_id}] BrowserWorker cleanup complete.")


def create_worker_app(worker: BrowserWorker) -> FastAPI:
    """Create the FastAPI application with health, control, and session routes."""
    app = FastAPI(
        title=f"BrowserWorker-{worker.worker_id}",
        description="Internal IPC API for Browser Worker subprocess",
        version="2.0.0",
        lifespan=lifespan,
    )

    @app.get("/health")
    async def health(x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token")):
        """
        Worker health endpoint:
        Returns JSON metrics including worker state, session counts, uptime, and memory RSS.
        """
        verify_token(x_worker_token)
        metrics = worker.get_metrics()
        if worker.is_healthy():
            return JSONResponse(status_code=status.HTTP_200_OK, content=metrics)
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=metrics)

    @app.post("/shutdown")
    async def shutdown(x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token")):
        """
        Graceful worker shutdown endpoint:
        Closes active sessions, stops Chromium and Playwright, and exits server.
        """
        verify_token(x_worker_token)
        logger.info(f"[WorkerServer {worker.worker_id}] Graceful shutdown requested via API.")

        def _do_shutdown():
            global _server_instance
            if _server_instance:
                _server_instance.should_exit = True

        asyncio.get_running_loop().call_soon(_do_shutdown)
        return {"status": "shutting_down", "worker_id": worker.worker_id}

    @app.post("/sessions", status_code=status.HTTP_201_CREATED)
    async def create_session(
        req: CreateSessionRequest,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """
        Allocate and initialize an isolated SessionContext on this worker.
        Enforces max 2 concurrent sessions capacity.
        """
        verify_token(x_worker_token)
        try:
            session = await worker.create_session(
                session_id=req.session_id,
                meeting_url=req.meeting_url,
                bot_name=req.bot_name,
                bot_role=req.bot_role,
                prejoin_timeout_ms=req.prejoin_timeout_ms,
                max_lobby_wait_seconds=req.max_lobby_wait_seconds,
                browser_ws_url=req.browser_ws_url,
                backend_ws_base=req.backend_ws_base,
            )
            # If meeting_url is provided, start the background meeting task asynchronously
            if req.meeting_url and hasattr(session, "start_meeting"):
                await session.start_meeting(req.meeting_url)

            return JSONResponse(
                status_code=status.HTTP_201_CREATED,
                content={
                    "status": "session_created",
                    "session_id": session.session_id,
                    "worker_id": worker.worker_id,
                    "active_sessions": len(worker._sessions),
                    "max_sessions": worker.max_sessions,
                },
            )
        except RuntimeError as re:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "error": "worker_capacity_error",
                    "detail": str(re),
                    "active_sessions": len(worker._sessions),
                    "max_sessions": worker.max_sessions,
                },
            )
        except ValueError as ve:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={"error": "duplicate_session", "detail": str(ve)},
            )
        except Exception as e:
            logger.error(f"[WorkerServer {worker.worker_id}] Error creating session {req.session_id}: {e}")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"error": "creation_failed", "detail": str(e)},
            )

    @app.get("/sessions")
    async def list_sessions(x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token")):
        """List health and status for all active sessions on this worker."""
        verify_token(x_worker_token)
        return {
            "worker_id": worker.worker_id,
            "sessions": worker.list_sessions(),
            "active_sessions": len(worker._sessions),
            "max_sessions": worker.max_sessions,
        }

    @app.get("/sessions/{session_id}")
    async def get_session(
        session_id: str,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """Retrieve health and telemetry for a specific session."""
        verify_token(x_worker_token)
        try:
            sess = worker.get_session(session_id)
            health = (
                sess.get_health()
                if hasattr(sess, "get_health")
                else {"session_id": session_id, "state": getattr(sess, "state", "ACTIVE")}
            )
            return JSONResponse(status_code=status.HTTP_200_OK, content=health)
        except KeyError:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"error": "not_found", "detail": f"Session '{session_id}' not found."},
            )

    @app.post("/sessions/{session_id}/stop")
    @app.delete("/sessions/{session_id}")
    async def stop_session(
        session_id: str,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """
        Gracefully stop and unregister a specific session.
        Idempotent; does not impact sibling sessions.
        """
        verify_token(x_worker_token)
        result = await worker.stop_session(session_id)
        return JSONResponse(status_code=status.HTTP_200_OK, content=result)

    @app.post("/sessions/{session_id}/service-off")
    async def service_off_session(
        session_id: str,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """
        Gracefully leave Teams meeting and unregister a specific session.
        Idempotent; does not impact sibling sessions.
        """
        verify_token(x_worker_token)
        result = await worker.service_off_session(session_id)
        return JSONResponse(status_code=status.HTTP_200_OK, content=result)

    @app.post("/sessions/{session_id}/start")
    async def start_session_meeting(
        session_id: str,
        payload: Optional[Dict[str, Any]] = None,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """Start the Teams meeting background loop for an allocated session."""
        verify_token(x_worker_token)
        try:
            sess = worker.get_session(session_id)
            meeting_url = (payload or {}).get("meeting_url")
            if hasattr(sess, "start_meeting"):
                await sess.start_meeting(meeting_url)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"status": "meeting_started", "session_id": session_id, "worker_id": worker.worker_id},
            )
        except KeyError:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"error": "not_found", "detail": f"Session '{session_id}' not found."},
            )

    @app.post("/sessions/{session_id}/navigate")
    async def navigate_session(
        session_id: str,
        req: NavigateRequest,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """Navigate session page to a specified URL."""
        verify_token(x_worker_token)
        try:
            sess = worker.get_session(session_id)
            if not sess.page or sess.page.is_closed():
                return JSONResponse(status_code=400, content={"error": "page_closed"})
            await sess.page.goto(req.url)
            return JSONResponse(status_code=200, content={"status": "navigated", "url": sess.page.url})
        except KeyError:
            return JSONResponse(status_code=404, content={"error": "not_found"})

    @app.post("/sessions/{session_id}/eval")
    async def eval_in_session(
        session_id: str,
        req: EvalRequest,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """Execute a JavaScript expression inside the session page's isolated execution context."""
        verify_token(x_worker_token)
        try:
            sess = worker.get_session(session_id)
            if not sess.page or sess.page.is_closed():
                return JSONResponse(status_code=400, content={"error": "page_closed"})
            result = await sess.page.evaluate(req.script)
            return JSONResponse(status_code=200, content={"result": result})
        except KeyError:
            return JSONResponse(status_code=404, content={"error": "not_found"})
        except Exception as e:
            return JSONResponse(status_code=500, content={"error": str(e)})

    @app.post("/sessions/{session_id}/cookies")
    async def add_session_cookies(
        session_id: str,
        cookies: List[Dict[str, Any]],
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """Add cookies directly to the session's isolated BrowserContext."""
        verify_token(x_worker_token)
        try:
            sess = worker.get_session(session_id)
            if not sess.context:
                return JSONResponse(status_code=400, content={"error": "context_closed"})
            await sess.context.add_cookies(cookies)
            return JSONResponse(status_code=200, content={"status": "cookies_added"})
        except KeyError:
            return JSONResponse(status_code=404, content={"error": "not_found"})

    @app.get("/sessions/{session_id}/cookies")
    async def get_session_cookies(
        session_id: str,
        url: Optional[str] = None,
        x_worker_token: Optional[str] = Header(None, alias="X-Worker-Token"),
    ):
        """Query cookies from the session's isolated BrowserContext."""
        verify_token(x_worker_token)
        try:
            sess = worker.get_session(session_id)
            if not sess.context:
                return JSONResponse(status_code=400, content={"error": "context_closed"})
            c = await sess.context.cookies(url) if url else await sess.context.cookies()
            return JSONResponse(status_code=200, content={"cookies": c})
        except KeyError:
            return JSONResponse(status_code=404, content={"error": "not_found"})

    return app


def main():
    global _worker_instance, _server_instance, _auth_token, _actual_port, _worker_id

    args = parse_args()
    _worker_id = args.worker_id
    _auth_token = get_auth_token()

    # Determine port: if 0, allocate kernel ephemeral port
    _actual_port = args.port if args.port > 0 else find_ephemeral_port(args.host)

    # Initialize BrowserWorker instance
    _worker_instance = BrowserWorker(
        worker_id=_worker_id,
        headless=args.headless,
    )

    app = create_worker_app(_worker_instance)

    config = uvicorn.Config(
        app,
        host=args.host,
        port=_actual_port,
        log_level="warning",
        access_log=False,
    )
    _server_instance = uvicorn.Server(config)

    # Signal handlers for graceful POSIX process group termination
    if sys.platform != "win32":
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, lambda: setattr(_server_instance, "should_exit", True))
            except (NotImplementedError, RuntimeError):
                pass

    logger.info(f"[WorkerServer {_worker_id}] Starting Uvicorn server on {args.host}:{_actual_port}...")
    _server_instance.run()
    logger.info(f"[WorkerServer {_worker_id}] Process exiting with code 0.")
    sys.exit(0)


if __name__ == "__main__":
    main()
