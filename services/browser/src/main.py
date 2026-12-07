import os
import sys
import asyncio
import subprocess
from dotenv import load_dotenv

# Load .env file with override to ensure configuration takes precedence over terminal variables
load_dotenv(override=True)

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
from loguru import logger
from typing import Dict, Any

from services.browser.src.config import config
from services.browser.src.security import (
    verify_internal_service_token,
    validate_session_id,
    validate_meeting_url,
)
from services.browser.src.worker.browser_manager import get_browser_manager, ManagerState
from services.browser.src.worker.session_allocator import CapacityError, AllocationTimeoutError

_is_production = os.getenv("ENVIRONMENT", "development").strip().lower() in {"production", "prod"}

app = FastAPI(
    title="Voicebot Browser Microservice",
    version="1.0.0",
    docs_url=None if _is_production else "/docs",
    redoc_url=None if _is_production else "/redoc",
    openapi_url=None if _is_production else "/openapi.json",
)

# Session process tracker for active browser bots (Phase 1 fallback)
active_bots: Dict[str, Any] = {}

class JoinMeetingRequest(BaseModel):
    session_id: str
    meeting_url: str
    bot_role: str = "interviewer"
    bot_name: str = "Mia - Appz Interviewer"

class StopMeetingRequest(BaseModel):
    session_id: str

class ServiceOffRequest(BaseModel):
    session_id: str

@app.on_event("startup")
async def start_browser_service():
    """
    FastAPI startup lifecycle:
    - If ENABLE_BROWSER_WORKER_POOL is True: initializes BrowserManager and prewarms worker pool.
    - If ENABLE_BROWSER_WORKER_POOL is False: runs Phase 1 reaper loop on active_bots.
    """
    if config.ENABLE_BROWSER_WORKER_POOL:
        logger.info("[BrowserService] ENABLE_BROWSER_WORKER_POOL=true: Initializing BrowserManager worker pool...")
        manager = get_browser_manager()
        try:
            await manager.initialize()
            logger.info(f"[BrowserService] BrowserManager initialized successfully. State: {manager.state}")
        except Exception as e:
            logger.error(f"[BrowserService] Failed to initialize BrowserManager: {e}", exc_info=True)
    else:
        logger.info("[BrowserService] ENABLE_BROWSER_WORKER_POOL=false: Running Phase 1 single-meeting mode.")
        async def _reap_loop():
            while True:
                try:
                    await asyncio.sleep(15.0)
                    dead = [sid for sid, info in list(active_bots.items()) if info.get("process") and info.get("process").poll() is not None]
                    for sid in dead:
                        proc = active_bots[sid].get("process")
                        logger.info(f"[BrowserService] Reaper pruned terminated bot process for session {sid} (PID: {proc.pid if proc else 'N/A'}, exit={proc.returncode if proc else 'N/A'})")
                        active_bots.pop(sid, None)
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    logger.debug(f"[BrowserService] Error in reaper loop: {e}")

        asyncio.create_task(_reap_loop())

@app.on_event("shutdown")
async def shutdown_browser_service():
    """
    FastAPI shutdown lifecycle:
    - If ENABLE_BROWSER_WORKER_POOL is True: gracefully terminates BrowserManager and all workers.
    - If ENABLE_BROWSER_WORKER_POOL is False: terminates any running Phase 1 bot processes.
    """
    if config.ENABLE_BROWSER_WORKER_POOL:
        logger.info("[BrowserService] Shutdown event received: Shutting down BrowserManager...")
        manager = get_browser_manager()
        try:
            await manager.shutdown(timeout=5.0)
        except Exception as e:
            logger.warning(f"[BrowserService] Error during BrowserManager shutdown: {e}")
    else:
        logger.info(f"[BrowserService] Shutdown event received. Terminating all {len(active_bots)} active bot processes...")
        for sid, info in list(active_bots.items()):
            proc = info.get("process")
            if proc and proc.poll() is None:
                logger.info(f"[BrowserService] Terminating lingering bot PID {proc.pid} for session {sid} during shutdown...")
                _terminate_process_tree(proc)
        active_bots.clear()

@app.get("/health")
async def health_check():
    """Minimal unauthenticated liveness check without internal worker pool metadata."""
    return {"status": "ok", "service": "browser-service"}


@app.get("/health/pool", dependencies=[Depends(verify_internal_service_token)])
async def health_pool_status():
    if config.ENABLE_BROWSER_WORKER_POOL:
        manager = get_browser_manager()
        pool_status = manager.get_pool_status()
        return {
            "status": "ok",
            "service": "browser-service",
            "active_bots": pool_status["active_sessions"],
            "routing_mode": "worker_pool",
            "manager_state": manager.state.value,
            "pool": pool_status,
        }
    else:
        dead = [sid for sid, info in list(active_bots.items()) if info.get("process") and info.get("process").poll() is not None]
        for sid in dead:
            active_bots.pop(sid, None)
        return {"status": "ok", "service": "browser-service", "active_bots": len(active_bots)}

@app.post("/join-meeting", dependencies=[Depends(verify_internal_service_token)])
async def join_meeting(req: JoinMeetingRequest):
    session_id = validate_session_id(req.session_id)
    meeting_url = validate_meeting_url(req.meeting_url)
    bot_role = req.bot_role or "interviewer"
    bot_name = req.bot_name or "Mia - Appz Interviewer"

    if config.ENABLE_BROWSER_WORKER_POOL:
        manager = get_browser_manager()
        if manager.state not in (ManagerState.READY, ManagerState.DEGRADED):
            if manager.state == ManagerState.INITIALIZING:
                raise HTTPException(status_code=503, detail="Browser worker pool is initializing.")
            raise HTTPException(status_code=503, detail=f"Browser worker pool is unavailable (state={manager.state}).")

        # Duplicate Join Protection
        # 1. Active session in pool
        loc = manager.session_allocator.get_session_location(session_id)
        if loc:
            worker_id, gen = loc
            worker = manager.worker_pool.get_worker(worker_id)
            worker_pid = worker.process.pid if (worker and worker.process) else 0
            logger.info(f"[BrowserService] Session {session_id} is already active on {worker_id} (PID: {worker_pid})")
            return {
                "status": "already_running",
                "session_id": session_id,
                "pid": worker_pid,
                "bot_name": bot_name,
                "bot_role": bot_role,
                "worker_id": worker_id,
                "generation": gen,
            }

        # 2. In-flight session creation
        if manager.session_allocator.is_session_reserved(session_id):
            logger.warning(f"[BrowserService] Session {session_id} creation is already in progress.")
            raise HTTPException(status_code=409, detail=f"Session '{session_id}' creation is already in progress.")

        # 3. Terminal session history
        rec = manager.session_allocator.get_session_record(session_id)
        if rec and rec.state in ("STOPPED", "FAILED"):
            logger.warning(f"[BrowserService] Rejected join for completed session {session_id} (state={rec.state})")
            raise HTTPException(
                status_code=409,
                detail=f"Session '{session_id}' has already been completed (state: {rec.state})."
            )

        # 4. Allocate session on worker
        try:
            data = await manager.allocate_session(
                session_id=session_id,
                meeting_url=meeting_url,
                bot_name=bot_name,
                bot_role=bot_role,
            )
            worker_pid = data.get("pid", 0)
            worker_id = data.get("worker_id", "unknown")
            generation = data.get("generation", 1)
            logger.info(f"[BrowserService] Successfully allocated session {session_id} to worker {worker_id} (PID: {worker_pid})")
            return {
                "status": "bot_spawned",
                "session_id": session_id,
                "pid": worker_pid,
                "bot_name": bot_name,
                "bot_role": bot_role,
                "worker_id": worker_id,
                "generation": generation,
            }
        except CapacityError as ce:
            logger.error(f"[BrowserService] Capacity error for session {session_id}: {ce}")
            raise HTTPException(status_code=429, detail=str(ce))
        except AllocationTimeoutError as ate:
            logger.error(f"[BrowserService] Allocation timeout for session {session_id}: {ate}")
            raise HTTPException(status_code=504, detail=str(ate))
        except Exception as e:
            logger.error(f"[BrowserService] Failed to allocate session {session_id}: {e}")
            raise HTTPException(status_code=500, detail=f"Failed to allocate session: {str(e)}")

    else:
        # Phase 1 single-meeting implementation (100% preserved)
        logger.info(f"[BrowserService] Spawning Playwright Bot ({bot_name}, role={bot_role}) for session {session_id} to meeting: {meeting_url}")
        
        # Check if a bot process is already running for this session
        if session_id in active_bots:
            proc = active_bots[session_id].get("process")
            if proc and proc.poll() is None:
                logger.info(f"[BrowserService] Bot process already active for session {session_id} (PID: {proc.pid})")
                return {"status": "already_running", "session_id": session_id, "pid": proc.pid}
            else:
                # Stale / exited entry; clean it up before re-spawning
                active_bots.pop(session_id, None)
                
        # Resolve path to teams_bot.py
        current_dir = os.path.dirname(os.path.abspath(__file__))
        script_path = os.path.join(current_dir, "pipeline", "teams_bot.py")
        python_exe = sys.executable
        
        env = os.environ.copy()
        env["BOT_ROLE"] = bot_role
        env["BOT_DISPLAY_NAME"] = bot_name

        session_dir = os.path.join("interviews", session_id)
        os.makedirs(session_dir, exist_ok=True)
        log_file_path = os.path.join(session_dir, "teams_bot.log")

        log_file = None
        try:
            log_file = open(log_file_path, "a", encoding="utf-8")
            popen_kwargs = {
                "stdout": log_file,
                "stderr": log_file,
                "env": env
            }
            # On POSIX systems, start a new process group so children (Node/Chromium) can be cleanly signaled together
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen(
                [python_exe, script_path, meeting_url, session_id],
                **popen_kwargs
            )
            active_bots[session_id] = {
                "process": proc,
                "meeting_url": meeting_url,
                "bot_role": bot_role,
                "bot_name": bot_name,
                "pid": proc.pid
            }
            logger.info(f"[BrowserService] Successfully spawned bot process PID {proc.pid} ({bot_name}) for session {session_id}")
            return {"status": "bot_spawned", "session_id": session_id, "pid": proc.pid, "bot_name": bot_name, "bot_role": bot_role}
        except Exception as e:
            logger.error(f"[BrowserService] Failed to spawn bot process: {e}")
            active_bots.pop(session_id, None)
            raise HTTPException(status_code=500, detail=f"Failed to spawn bot: {str(e)}")
        finally:
            # Close python file handle in parent process; child retains its own duplicated OS descriptor
            if log_file:
                try:
                    log_file.close()
                except Exception:
                    pass

def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """Safely and forcefully terminates a process and all its child processes (e.g. Playwright Chromium)."""
    if proc is None or proc.poll() is not None:
        return
    pid = proc.pid
    logger.info(f"[BrowserService] Terminating process tree for PID {pid}...")
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
            logger.info(f"[BrowserService] taskkill /PID {pid} /T /F executed.")
        except Exception as te:
            logger.warning(f"[BrowserService] taskkill error for PID {pid}: {te}")
    else:
        # On POSIX, terminate the process group if leader, else kill process directly
        import signal
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)
        except Exception as pe:
            logger.warning(f"[BrowserService] Process group kill error for PID {pid}: {pe}; falling back to direct terminate")
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    proc.kill()
            except Exception as pe2:
                logger.warning(f"[BrowserService] Direct terminate error for PID {pid}: {pe2}")


@app.post("/stop-meeting", dependencies=[Depends(verify_internal_service_token)])
async def stop_meeting(req: StopMeetingRequest):
    session_id = validate_session_id(req.session_id)
    if config.ENABLE_BROWSER_WORKER_POOL:
        manager = get_browser_manager()
        res = await manager.stop_session(session_id)
        return res
    else:
        # Phase 1 implementation (100% preserved)
        if session_id in active_bots:
            bot_info = active_bots.pop(session_id)
            proc = bot_info.get("process")
            if proc and proc.poll() is None:
                logger.info(f"[BrowserService] Terminating bot process PID {proc.pid} for session {session_id}")
                _terminate_process_tree(proc)
            return {"status": "stopped", "session_id": session_id}
        # Idempotent response when already stopped or not tracked
        return {"status": "stopped", "session_id": session_id, "detail": "not_active"}

@app.post("/service-off", dependencies=[Depends(verify_internal_service_token)])
async def service_off_meeting(req: ServiceOffRequest):
    session_id = validate_session_id(req.session_id)
    logger.info(f"[BrowserService] Received dedicated /service-off request for session: {session_id}")

    # 1. Write the isolated flag file for this specific session in both modes
    session_dir = os.path.join("interviews", session_id)
    os.makedirs(session_dir, exist_ok=True)
    flag_path = os.path.join(session_dir, "service_off.flag")
    try:
        with open(flag_path, "w", encoding="utf-8") as f:
            f.write("service_off")
        logger.info(f"[BrowserService] Created service_off flag at: {flag_path}")
    except Exception as fe:
        logger.warning(f"[BrowserService] Failed to write flag file {flag_path}: {fe}")

    if config.ENABLE_BROWSER_WORKER_POOL:
        manager = get_browser_manager()
        res = await manager.service_off_session(session_id)
        return res
    else:
        # Phase 1 implementation (100% preserved)
        if session_id in active_bots:
            bot_info = active_bots[session_id]
            proc = bot_info.get("process")
            if proc and proc.poll() is None:
                logger.info(f"[BrowserService] Waiting for bot process PID {proc.pid} to exit gracefully via Leave button...")
                start_time = asyncio.get_event_loop().time()
                max_wait_sec = 6.0
                while (asyncio.get_event_loop().time() - start_time) < max_wait_sec:
                    if proc.poll() is not None:
                        logger.info(f"[BrowserService] Bot process PID {proc.pid} exited gracefully with code {proc.returncode}.")
                        break
                    await asyncio.sleep(0.5)

                # Bounded fallback: if still running after timeout, fallback terminate for this session only
                if proc.poll() is None:
                    logger.warning(f"[BrowserService] Bot process PID {proc.pid} did not exit within {max_wait_sec}s; applying fallback termination...")
                    _terminate_process_tree(proc)
            active_bots.pop(session_id, None)
            return {"status": "service_off_completed", "session_id": session_id}

        return {"status": "service_off_completed", "session_id": session_id, "detail": "bot_not_active"}
