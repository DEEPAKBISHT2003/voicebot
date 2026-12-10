import os
import time
import asyncio
import json
import datetime
import inspect
from fastapi import APIRouter, HTTPException, Depends, Request, Response, WebSocket, WebSocketDisconnect, Query, Header
from pydantic import BaseModel
from loguru import logger
from typing import Dict, Any, List, Literal, Optional

from services.copilot.src.api.deps import get_copilot_repo, get_copilot_sessions
from services.copilot.src.services.repository import CopilotRepository
from services.copilot.src.engine.session import CopilotSessionEngine
from services.copilot.src.core.config import Settings
from services.auth.src.deps import get_current_user, require_admin
from services.auth.src.internal_auth import (
    get_internal_service_headers,
    validate_meeting_url,
    validate_strict_uuid,
    verify_internal_service_token,
    verify_internal_ws_token,
)
from services.copilot.src.auth import (
    SessionPermission,
    authorize_session_access,
    resolve_session_record,
    ws_ticket_manager,
)
from services.copilot.src.services.participants import (
    invite_co_interviewer,
    list_session_participants,
    revoke_participant,
)
from services.copilot.src.services.readiness import compute_readiness
from services.copilot.src.websocket.handler import stop_native_monitor
from services.interview.src.api.interviews import is_session_ongoing

router = APIRouter()

async def _safe_finalize_duration(repo: Any, session_id: str) -> None:
    if hasattr(repo, "finalize_meeting_duration"):
        try:
            res = repo.finalize_meeting_duration(session_id)
            if inspect.isawaitable(res):
                await res
        except Exception as e:
            logger.debug(f"[MeetingDuration] Notice finalizing duration: {e}")

from services.copilot.src.technical_coding.schemas import (
    TechnicalCodingConfig,
    CandidateLinkGenerationRequest,
    CandidateLinkResponse,
    CandidateLinkStatusResponse,
    CandidateTokenValidationRequest,
    CandidateTokenValidationResponse,
    CandidateQuestionResponse,
    QuestionGenerationRequest,
    InterviewerQuestionResponse,
    QuestionUpdateRequest,
    QuestionReorderRequest,
    QuestionRecommendationResponse,
    CodingRoundControlRequest,
    CandidateSubmissionRequest,
    CandidateSubmissionResponse,
)
from services.copilot.src.technical_coding.execution_schemas import (
    CandidateCodeExecutionRequest,
    CodeExecutionResult,
)
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
from services.copilot.src.technical_coding.ws_manager import technical_ws_manager
from services.copilot.src.technical_coding.execution_service import technical_execution_service
from services.copilot.src.technical_coding.rate_limiter import candidate_rate_limiter, extract_client_ip
from services.copilot.src.models.copilot import CopilotSessionModel
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    EvaluationStatus,
    DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES,
)
from services.copilot.src.technical_coding.evaluation_service import TechnicalEvaluationService
from services.copilot.src.technical_coding.schemas import (
    QualitativeEvaluationResponse,
    EvaluationTriggerRequest,
    SessionEvaluationSummaryResponse,
    SubmissionEvaluationSummaryItem,
    AddTechnicalCodingTopicRequest,
    AddTechnicalCodingTopicResponse,
)

class StartCopilotRequest(BaseModel):
    jd: Optional[str] = ""
    resume: str
    custom_prompt: str = ""
    session_id: str = ""  # Optional: use existing interview session_id
    interviewer: Optional[str] = None
    candidate_name: Optional[str] = None
    technical_coding_enabled: Optional[bool] = None
    technical_coding: Optional[TechnicalCodingConfig] = None

@router.post("/start")
async def start_copilot(
    req: StartCopilotRequest,
    repo: CopilotRepository = Depends(get_copilot_repo),
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    try:
        user_id_str = str(current_user.id) if current_user else None
        user_email = current_user.email if current_user else None

        # Enforce single active session policy per user and prevent duplicate bot spawns
        for sid, sess in active_sessions.items():
            s_uid = str(sess.get("user_id") or "")
            s_email = sess.get("organizer_email")
            if (user_id_str and s_uid == user_id_str) or (user_email and s_email == user_email):
                if is_session_ongoing(sid, sess, active_sessions={}, copilot_active=active_sessions):
                    if not req.session_id or req.session_id != sid:
                        logger.warning(f"User {user_email or user_id_str} attempted duplicate session start while {sid} is ongoing")
                        raise HTTPException(
                            status_code=409,
                            detail=f"An active interview session is already in progress ({sid}). Please resume or end the existing session before starting a new one."
                        )

        # Prevent session ownership hijacking when client supplies an explicit session_id
        if req.session_id:
            safe_req_sid = validate_strict_uuid(req.session_id, field_name="session_id")
            existing_rec = await resolve_session_record(safe_req_sid, active_sessions=active_sessions, repo=repo)
            if existing_rec is not None:
                await authorize_session_access(
                    current_user,
                    existing_rec,
                    SessionPermission.LIFECYCLE_CONTROLS,
                    session_id=safe_req_sid,
                )

        jd_text = req.jd or ""

        # Determine technical coding configuration
        is_tech_enabled = False
        if req.technical_coding_enabled is not None:
            is_tech_enabled = bool(req.technical_coding_enabled)
        elif req.technical_coding is not None:
            is_tech_enabled = bool(req.technical_coding.enabled)

        tech_config = await TechnicalSessionService.build_jd_derived_config_async(jd_text) if is_tech_enabled else None

        session_id = await repo.create_session(
            jd=jd_text,
            resume=req.resume,
            custom_prompt=req.custom_prompt,
            session_id=req.session_id or None,
            user_id=current_user.id if current_user else None,
            organizer_email=current_user.email if current_user else None,
            interviewer=req.interviewer or None,
            candidate_name=req.candidate_name or None,
            technical_coding=tech_config,
            technical_coding_enabled=is_tech_enabled,
        )
        
        # Track session in active memory
        engine = CopilotSessionEngine(session_id, repo, [], jd=jd_text, resume=req.resume, custom_prompt=req.custom_prompt)
        
        # Phase 1: Pre-compile profile in background during initialization
        asyncio.create_task(engine.precompile())

        active_sessions[session_id] = {
            "engine": engine,
            "status": "Connecting to audio stream...",
            "session_state": "CONNECTED",
            "report_ready": False,
            "report_status": "not_ready",
            "report_error": None,
            "transcript": engine.get_transcript(),
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "user_id": str(current_user.id) if current_user else None,
            "organizer_email": current_user.email if current_user else None,
            "organizer": current_user.email if current_user else None,
            "interviewer": req.interviewer or None,
            "candidate_name": req.candidate_name or None,
            "jd": jd_text,
            "resume": req.resume,
            "custom_prompt": req.custom_prompt,
            "is_active": True,
            "service_off": False,
            "websocket": None,
            "bot_joined": False,
            "caption_socket_connected": False,
            "transcript_processor_initialized": True,
            "first_caption_received": False,
            "readiness_confirmed": False,
            "caption_count": 0,
            "unique_speakers": set(),
            "unique_speakers_detected": 0,
            "first_caption_timestamp": None,
            "last_caption_time": None,
            "technical_coding_enabled": is_tech_enabled,
            "technical_coding": tech_config.model_dump() if tech_config and hasattr(tech_config, "model_dump") else (tech_config.dict() if tech_config else None),
        }
        
        logger.info(f"Initialized AI Copilot Session: {session_id} (technical_coding_enabled={is_tech_enabled})")
        return {
            "session_id": session_id,
            "status": "Connecting to audio stream...",
            "technical_coding_enabled": is_tech_enabled,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to start copilot session: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/{session_id}/stop")
async def stop_copilot(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.STOP_INTERVIEW, session_id=session_id)

    if session_id in active_sessions:

        # Mark inactive
        active_sessions[session_id]["is_active"] = False
        active_sessions[session_id]["status"] = "Session stopped."
        
        # Terminate Playwright bot subprocess if active locally or via browser-service
        browser_url = os.getenv("BROWSER_SERVICE_URL", os.getenv("BROWSER_URL", "http://browser-service:8002"))
        try:
            import httpx
            async with httpx.AsyncClient(timeout=3.0) as client:
                await client.post(f"{browser_url}/stop-meeting", json={"session_id": session_id})
        except Exception:
            pass

        bot_process = active_sessions[session_id].get("bot_process")
        if bot_process and bot_process.poll() is None:
            logger.info(f"[TeamsBot] Terminating local bot subprocess for session {session_id} (PID: {bot_process.pid})")
            try:
                bot_process.terminate()
                try:
                    bot_process.wait(timeout=3.0)
                except Exception:
                    logger.warning(f"[TeamsBot] Process {bot_process.pid} did not exit gracefully, killing...")
                    bot_process.kill()
            except Exception as pe:
                logger.warning(f"[TeamsBot] Error terminating bot subprocess: {pe}")
        active_sessions[session_id]["bot_process"] = None

        ws = active_sessions[session_id].get("websocket")
        if ws:
            try:
                await ws.close()
            except Exception:
                pass
        await _safe_finalize_duration(repo, session_id)
        logger.info(f"Stopped AI Copilot Session: {session_id}")
        return {"status": "stopped"}
    else:
        # Check database fallback
        await _safe_finalize_duration(repo, session_id)
        return {"status": "stopped"}

async def _execute_service_off_finalization(session_id: str, sess: dict, repo: CopilotRepository):
    """
    Executes session finalization following service disconnect:
    1. FINALIZING: Flushes turn aggregators into transcript and finalizes QA FSM.
    2. GENERATING_REPORT: Invokes engine.finalize_report().
    3. REPORT_READY: Updates report_ready=True, report_status='ready', persists to DB.
    On error: Sets report_ready=False, report_status='failed', report_error=...
    """
    logger.info(f"[CopilotServiceOff] Background finalization started for session {session_id}")
    dashboards = list(sess.get("dashboard_websockets", set()))
    try:
        sess["session_state"] = "FINALIZING"
        sess["status"] = "Finalizing session..."

        # Notify dashboards of FINALIZING state
        for ws in dashboards:
            try:
                await ws.send_json({
                    "type": "copilot_update",
                    "session_id": session_id,
                    "status": "Finalizing session...",
                    "session_state": "FINALIZING",
                    "report_ready": False,
                    "report_status": "generating",
                    "service_off": True
                })
            except Exception:
                pass

        # Capture and commit any pending speech/turns from aggregators
        turn_agg = sess.get("turn_aggregator")
        logical_agg = sess.get("logical_aggregator")
        engine = sess.get("engine")
        if turn_agg and logical_agg and engine:
            try:
                flushed_seqs = turn_agg.finalize_all_pending()
                for s_list in flushed_seqs.values():
                    for fseq in s_list:
                        turns = logical_agg.process_finalized_sequence(fseq)
                        for t in turns:
                            await engine.add_message(
                                speaker=t.speaker_name,
                                text=t.text,
                                source="teams_native",
                                allow_merge=False,
                                turn_id=t.logical_turn_id,
                                is_final=True
                            )
                final_turns = logical_agg.flush()
                for t in final_turns:
                    await engine.add_message(
                        speaker=t.speaker_name,
                        text=t.text,
                        source="teams_native",
                        allow_merge=False,
                        turn_id=t.logical_turn_id,
                        is_final=True
                    )
                sess["transcript"] = engine.get_transcript()
            except Exception as flush_err:
                logger.warning(f"[CopilotServiceOff] Aggregator turn flush warning: {flush_err}")

        # Stop native monitor task as part of service off finalization
        stop_native_monitor(sess, session_id, reason="service_off_finalization")

        # Transition to GENERATING_REPORT
        sess["session_state"] = "GENERATING_REPORT"
        sess["status"] = "Generating final report..."
        for ws in dashboards:
            try:
                await ws.send_json({
                    "type": "copilot_update",
                    "session_id": session_id,
                    "status": "Generating final report...",
                    "session_state": "GENERATING_REPORT",
                    "report_ready": False,
                    "report_status": "generating",
                    "service_off": True
                })
            except Exception:
                pass

        if not engine:
            db_sess = await repo.load_session(session_id)
            engine = CopilotSessionEngine(
                session_id,
                repo,
                db_sess.get("transcript", []),
                jd=db_sess.get("jd", ""),
                resume=db_sess.get("resume", ""),
                custom_prompt=db_sess.get("custom_prompt", ""),
                confirmed_qa_pairs=db_sess.get("confirmed_qa_pairs", [])
            )
            sess["engine"] = engine

        res = await engine.finalize_report()
        if res and res.get("is_finalized"):
            sess["final_report"] = res
            sess["session_state"] = "REPORT_READY"
            sess["report_ready"] = True
            sess["report_status"] = "ready"
            sess["status"] = "Service Disconnected"
            sess["report_error"] = None

            # Persist finalized report and state to DB
            await repo.save_session(
                session_id,
                {
                    "session_id": session_id,
                    "status": "Service Disconnected",
                    "service_off": True,
                    "final_report": res,
                    "transcript": engine.get_transcript(),
                    "report_ready": True
                }
            )
            logger.info(f"[CopilotServiceOff] Final evaluation report successfully generated and saved for {session_id}")

            for ws in dashboards:
                try:
                    await ws.send_json({
                        "type": "copilot_update",
                        "session_id": session_id,
                        "status": "Service Disconnected",
                        "session_state": "REPORT_READY",
                        "report_ready": True,
                        "report_status": "ready",
                        "service_off": True,
                        "final_report": res
                    })
                    await ws.close(code=1000)
                except Exception:
                    pass
            sess.get("dashboard_websockets", set()).clear()

        else:
            raise RuntimeError("Final evaluation synthesis produced invalid or unconfirmed report")

    except Exception as fe:
        logger.error(f"[CopilotServiceOff] Final report generation failed for session {session_id}: {fe}")
        sess["session_state"] = "SERVICE_DISCONNECTED"
        sess["report_ready"] = False
        sess["report_status"] = "failed"
        sess["report_error"] = "Final report generation failed."
        sess["status"] = "Final report generation failed."

        for ws in dashboards:
            try:
                await ws.send_json({
                    "type": "copilot_update",
                    "session_id": session_id,
                    "status": "Final report generation failed.",
                    "session_state": "SERVICE_DISCONNECTED",
                    "report_ready": False,
                    "report_status": "failed",
                    "report_error": "Final report generation failed.",
                    "service_off": True
                })
                await ws.close(code=1000)
            except Exception:
                pass
        sess.get("dashboard_websockets", set()).clear()


async def execute_service_off_teardown(
    session_id: str,
    active_sessions: Dict[str, Any],
    repo: CopilotRepository,
    reason: str = "manual_disconnect"
) -> Dict[str, Any]:
    """
    Unified teardown implementation for both manual user disconnect and automatic disconnect:
    1. Idempotently marks session as service_off and DISCONNECT_REQUESTED.
    2. Writes service_off.flag to session storage directory.
    3. Notifies browser service to leave meeting gracefully.
    4. Waits/terminates local bot process if spawned locally.
    5. Closes audio buffer/WebSocket/workers.
    6. Broadcasts DISCONNECT_REQUESTED to dashboards.
    7. Finalizes duration and initiates background finalization (_execute_service_off_finalization).
    """
    logger.info(f"[CopilotServiceOff] Executing teardown for session {session_id} (reason='{reason}')")

    # 1. Update in-memory session state
    if session_id in active_sessions:
        sess = active_sessions[session_id]
        if sess.get("service_off") and sess.get("session_state") in ("DISCONNECT_REQUESTED", "FINALIZING", "GENERATING_REPORT", "REPORT_READY"):
            logger.info(f"[CopilotServiceOff] Teardown already in progress or completed for {session_id}; returning current state.")
            return {
                "status": "Service Disconnected",
                "session_id": session_id,
                "session_state": sess.get("session_state"),
                "report_ready": sess.get("report_ready", False),
                "report_status": sess.get("report_status", "generating")
            }
        sess["service_off"] = True
        sess["is_active"] = False
        sess["session_state"] = "DISCONNECT_REQUESTED"
        sess["report_ready"] = False
        sess["report_status"] = "generating"
        sess["report_error"] = None
        sess["status"] = "Lobby wait timed out." if (reason and reason.startswith("lobby_timeout")) else "Disconnecting..."
    else:
        active_sessions[session_id] = {
            "service_off": True,
            "is_active": False,
            "session_state": "DISCONNECT_REQUESTED",
            "report_ready": False,
            "report_status": "generating",
            "report_error": None,
            "status": "Lobby wait timed out." if (reason and reason.startswith("lobby_timeout")) else "Disconnecting...",
            "transcript": [],
            "dashboard_websockets": set()
        }
        sess = active_sessions[session_id]

    # 2. Persist flag to session directory
    try:
        session_dir = os.path.join("interviews", session_id)
        os.makedirs(session_dir, exist_ok=True)
        flag_path = os.path.join(session_dir, "service_off.flag")
        with open(flag_path, "w", encoding="utf-8") as f:
            f.write("service_off")
    except Exception as fe:
        logger.warning(f"[CopilotServiceOff] Error creating local flag: {fe}")

    # 3. Request Browser Service to execute Service Off (gracefully clicking Leave)
    # Skip if teardown was initiated directly by the browser bot itself (eliminates circular deadlock)
    is_bot_initiated = bool(reason and (reason.startswith("bot_alone") or reason.startswith("auto_disconnect") or reason.startswith("lobby_timeout")))
    if not is_bot_initiated:
        browser_url = os.getenv("BROWSER_SERVICE_URL", os.getenv("BROWSER_URL", "http://browser-service:8002"))
        try:
            import httpx
            async with httpx.AsyncClient(timeout=8.0, headers=get_internal_service_headers()) as client:
                resp = await client.post(
                    f"{browser_url}/service-off",
                    json={"session_id": session_id},
                )
                logger.info(f"[CopilotServiceOff] Browser service response: {resp.status_code}")
        except Exception as be:
            logger.warning(f"[CopilotServiceOff] Notification to browser-service failed or skipped ({be}); checking local bot process...")
    else:
        logger.info(f"[CopilotServiceOff] Teardown was initiated by bot itself ({reason}); skipping redundant browser service-off call.")

    # 4. If bot process was spawned locally, wait bounded time or terminate
    bot_process = sess.get("bot_process")
    if bot_process and bot_process.poll() is None:
        logger.info(f"[CopilotServiceOff] Waiting for local bot process PID {bot_process.pid} to exit gracefully...")
        start_t = asyncio.get_event_loop().time()
        while (asyncio.get_event_loop().time() - start_t) < 6.0:
            if bot_process.poll() is not None:
                break
            await asyncio.sleep(0.5)

        if bot_process.poll() is None:
            logger.warning(f"[CopilotServiceOff] Local bot PID {bot_process.pid} did not exit within timeout, terminating process tree...")
            try:
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/PID", str(bot_process.pid), "/T", "/F"], capture_output=True, check=False)
                else:
                    bot_process.terminate()
                    try:
                        bot_process.wait(timeout=2.0)
                    except Exception:
                        bot_process.kill()
            except Exception as pe:
                logger.warning(f"[CopilotServiceOff] Error terminating local bot: {pe}")
        sess["bot_process"] = None

    # 4b. Explicitly save audio recording if buffered, stop worker/runner, and close audio producer WebSocket
    audio_buf = sess.get("audio_buffer")
    if audio_buf:
        rec_path = os.path.join(Settings.DEFAULT_STORAGE_DIR, session_id, "recording.wav")
        if not os.path.exists(rec_path):
            try:
                import wave
                user_audio = bytes(audio_buf._user_audio_buffer) if hasattr(audio_buf, "_user_audio_buffer") else b""
                directory = os.path.join(Settings.DEFAULT_STORAGE_DIR, session_id)
                os.makedirs(directory, exist_ok=True)
                frames_to_write = user_audio if len(user_audio) > 0 else (b"\x00" * 32000)
                with wave.open(rec_path, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(frames_to_write)
                logger.info(f"[CopilotServiceOff] Directly saved recording.wav for session {session_id} ({len(frames_to_write)} bytes)")
            except Exception as fe:
                logger.warning(f"[CopilotServiceOff] Error directly saving recording: {fe}")

    audio_ws = sess.get("audio_websocket")
    if audio_ws:
        try:
            await audio_ws.close(code=1000)
            logger.info(f"[CopilotServiceOff] Closed audio producer WebSocket for session {session_id}")
        except Exception as awe:
            logger.warning(f"[CopilotServiceOff] Error closing audio producer WebSocket: {awe}")
        sess["audio_websocket"] = None

    worker = sess.get("worker")
    if worker:
        try:
            if hasattr(worker, "cancel"):
                await worker.cancel()
            elif hasattr(worker, "stop"):
                await worker.stop()
        except Exception as we:
            logger.warning(f"[CopilotServiceOff] Error stopping worker: {we}")

    runner = sess.get("runner")
    if runner:
        try:
            if hasattr(runner, "stop"):
                await runner.stop()
            elif hasattr(runner, "cancel"):
                await runner.cancel()
        except Exception as re:
            logger.warning(f"[CopilotServiceOff] Error stopping runner: {re}")

    # 5. Broadcast DISCONNECT_REQUESTED to dashboards
    dashboards = list(sess.get("dashboard_websockets", set()))
    for ws in dashboards:
        try:
            await ws.send_json({
                "type": "copilot_update",
                "session_id": session_id,
                "status": "Disconnecting...",
                "session_state": "DISCONNECT_REQUESTED",
                "service_off": True,
                "is_active": False,
                "report_ready": False,
                "report_status": "generating"
            })
        except Exception:
            pass

    # 6. Save intermediate session state & finalize meeting duration
    try:
        await _safe_finalize_duration(repo, session_id)
        await repo.save_session(
            session_id,
            {
                "session_id": session_id,
                "status": "Service Disconnected",
                "service_off": True,
                "transcript": sess.get("transcript", [])
            }
        )
    except Exception as se:
        logger.debug(f"[CopilotServiceOff] Session save notice: {se}")

    # 7. Spawn background finalization task to transition FINALIZING -> GENERATING_REPORT -> REPORT_READY
    asyncio.create_task(_execute_service_off_finalization(session_id, sess, repo))

    logger.info(f"[CopilotServiceOff] Teardown initiated for {session_id}; finalization dispatched in background")
    return {
        "status": "Service Disconnected",
        "session_id": session_id,
        "session_state": "DISCONNECT_REQUESTED",
        "report_ready": False,
        "report_status": "generating"
    }


class ServiceOffInternalRequest(BaseModel):
    session_id: str
    reason: Optional[str] = "bot_alone_60s"


@router.post("/{session_id}/service-off-internal", dependencies=[Depends(verify_internal_service_token)])
async def service_off_internal(
    session_id: str,
    req: Optional[ServiceOffInternalRequest] = None,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
):
    """
    Internal service-off endpoint called by the Browser Microservice / TeamsBot
    when auto-disconnect triggers (e.g. 60 seconds alone).
    Invokes the EXACT same teardown path as manual Disconnect.
    """
    safe_sid = validate_strict_uuid(session_id)
    reason = req.reason if req and req.reason else "bot_alone_60s"
    return await execute_service_off_teardown(
        session_id=safe_sid,
        active_sessions=active_sessions,
        repo=repo,
        reason=reason
    )


@router.post("/{session_id}/service-off")
async def service_off_copilot(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    Dedicated SERVICE OFF endpoint (User / Frontend initiated):
    Invokes the EXACT same teardown path as automatic disconnect.
    """
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.LIFECYCLE_CONTROLS, session_id=session_id)

    logger.info(f"[CopilotServiceOff] Received SERVICE OFF request for session: {session_id}")
    return await execute_service_off_teardown(
        session_id=session_id,
        active_sessions=active_sessions,
        repo=repo,
        reason="user_service_off"
    )


@router.post("/{session_id}/admin-disconnect")
async def admin_disconnect_copilot(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    SUPERADMIN-only administrative live interview disconnect endpoint:
    - Enforces LIVE_INTERVIEW_ADMIN_DISCONNECT via centralized session_auth.
    - Validates session existence and active state (returns 404 if missing, 409 if already ended).
    - Reuses execute_service_off_teardown for full Teams bot termination, WS cleanup, and report finalization.
    - Records audit log entry for success and failure outcomes.
    """
    from services.auth.src.audit import record_admin_audit_event
    from services.copilot.src.auth.session_auth import AdminPermission, authorize_admin_action

    try:
        authorize_admin_action(current_user, AdminPermission.LIVE_INTERVIEW_ADMIN_DISCONNECT)
    except HTTPException as exc:
        await record_admin_audit_event(
            actor=current_user,
            operation=AdminPermission.LIVE_INTERVIEW_ADMIN_DISCONNECT.value,
            target_type="SESSION",
            target_id=session_id,
            outcome="FAILURE",
            reason=str(exc.detail),
        )
        raise

    try:
        safe_sid = validate_strict_uuid(session_id)
    except HTTPException as exc:
        await record_admin_audit_event(
            actor=current_user,
            operation=AdminPermission.LIVE_INTERVIEW_ADMIN_DISCONNECT.value,
            target_type="SESSION",
            target_id=session_id,
            outcome="FAILURE",
            reason="Invalid session ID format",
        )
        raise exc

    sess_rec = await resolve_session_record(safe_sid, active_sessions=active_sessions, repo=repo)
    if not sess_rec:
        await record_admin_audit_event(
            actor=current_user,
            operation=AdminPermission.LIVE_INTERVIEW_ADMIN_DISCONNECT.value,
            target_type="SESSION",
            target_id=safe_sid,
            outcome="FAILURE",
            reason="Session not found",
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Interview session not found.",
        )

    mem_sess = active_sessions.get(safe_sid) if isinstance(active_sessions, dict) else None
    is_already_ended = False
    if isinstance(mem_sess, dict):
        if mem_sess.get("service_off") or mem_sess.get("session_state") in (
            "DISCONNECT_REQUESTED",
            "FINALIZING",
            "GENERATING_REPORT",
            "REPORT_READY",
            "SERVICE_DISCONNECTED",
        ):
            is_already_ended = True
    else:
        # Not in active memory; check if DB record already ended
        try:
            from services.copilot.src.models.copilot import CopilotSessionModel
            db_cs = await CopilotSessionModel.get_or_none(session_id=safe_sid)
            if db_cs and db_cs.meeting_ended_at is not None:
                is_already_ended = True
        except Exception:
            pass

    if is_already_ended:
        await record_admin_audit_event(
            actor=current_user,
            operation=AdminPermission.LIVE_INTERVIEW_ADMIN_DISCONNECT.value,
            target_type="SESSION",
            target_id=safe_sid,
            outcome="FAILURE",
            reason="Session is already disconnected or completed",
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview session is already disconnected or completed.",
        )

    logger.info(
        f"[CopilotServiceOff] SUPERADMIN {getattr(current_user, 'email', current_user.id)} "
        f"initiating administrative disconnect for session {safe_sid}"
    )
    result = await execute_service_off_teardown(
        session_id=safe_sid,
        active_sessions=active_sessions,
        repo=repo,
        reason=f"superadmin_disconnect:{current_user.id}",
    )

    await record_admin_audit_event(
        actor=current_user,
        operation=AdminPermission.LIVE_INTERVIEW_ADMIN_DISCONNECT.value,
        target_type="SESSION",
        target_id=safe_sid,
        outcome="SUCCESS",
        details={
            "organizer_email": sess_rec.get("organizer_email"),
            "candidate_name": sess_rec.get("candidate_name"),
        },
    )

    return {
        "status": result.get("status", "Service Disconnected"),
        "session_id": safe_sid,
        "message": "Live interview disconnected by SUPERADMIN.",
        "disconnected_by": getattr(current_user, "email", str(current_user.id)),
    }

# ==============================================================================
# PHASE D: USAGE & CREDIT DASHBOARD ENDPOINTS
# ==============================================================================

@router.get("/usage/balance")
async def get_usage_balance(
    force_refresh: bool = False,
    current_admin=Depends(require_admin),
):
    """
    Retrieve current DeepSeek credit/account balance with 60-second in-memory TTL caching.
    """
    try:
        from services.copilot.src.services.dashboard_service import dashboard_service
        return await dashboard_service.get_deepseek_balance(force_refresh=force_refresh)
    except Exception as e:
        logger.error(f"[UsageAPI] Error fetching balance: {e}")
        return {
            "is_available": False,
            "balance": None,
            "currency": "USD",
            "error": "Internal error retrieving balance",
            "source": "deepseek",
            "cached": False,
            "retrieved_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }

@router.get("/usage/summary")
async def get_usage_summary(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    preset: Optional[str] = None,
    timezone: Optional[str] = None,
    current_admin=Depends(require_admin),
):
    """
    Dashboard-level global usage totals across all sessions and stages,
    filtered by date range or preset.
    """
    try:
        from services.copilot.src.services.dashboard_service import dashboard_service
        return await dashboard_service.get_usage_summary(
            start_date=start_date,
            end_date=end_date,
            preset=preset,
            timezone_str=timezone or "UTC",
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"[UsageAPI] Error fetching usage summary: {e}")
        raise HTTPException(status_code=500, detail="Failed to calculate usage summary")

@router.get("/usage/sessions")
async def get_usage_sessions(
    page: int = 1,
    limit: int = 20,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    preset: Optional[str] = None,
    timezone: Optional[str] = None,
    current_admin=Depends(require_admin),
):
    """
    Paginated session-level usage rollups including meeting duration, tokens, cost, and LLM call counts,
    optionally filtered by date range or preset.
    """
    if page < 1:
        raise HTTPException(status_code=400, detail="Page must be greater than or equal to 1")
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=400, detail="Limit must be between 1 and 100")
    try:
        from services.copilot.src.services.dashboard_service import dashboard_service
        return await dashboard_service.get_session_usage_list(
            page=page,
            limit=limit,
            start_date=start_date,
            end_date=end_date,
            preset=preset,
            timezone_str=timezone or "UTC",
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"[UsageAPI] Error listing session usage: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve session usage list")

@router.get("/usage/sessions/{session_id}")
async def get_session_usage_detail(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    Detailed session breakdown with stage-level aggregation and chronological immutable LLM call records.
    """
    safe_sid = validate_strict_uuid(session_id)
    sess_rec = await resolve_session_record(safe_sid, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.VIEW_INTERVIEW, session_id=safe_sid)
    try:
        from services.copilot.src.services.dashboard_service import dashboard_service
        detail = await dashboard_service.get_session_usage_detail(safe_sid)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        return detail
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[UsageAPI] Error fetching session usage detail for {session_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve session usage detail")

@router.get("")
async def list_copilot_sessions(
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    try:
        is_admin = (getattr(current_user, "role", "") == "ADMIN")
        user_id_str = str(current_user.id) if current_user else None
        user_email = current_user.email if current_user else None
        return await repo.list_sessions(user_id=user_id_str, is_admin=is_admin, organizer_email=user_email)
    except Exception as e:
        logger.error(f"Failed to list copilot sessions: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/active")
async def get_active_copilot_session(
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """
    Returns the currently active Copilot session for the authenticated user, if one exists.
    Enforces user isolation and authoritative session-ongoing validation.
    """
    try:
        user_id_str = str(current_user.id) if current_user else None
        user_email = current_user.email if current_user else None

        candidate_sessions = []
        for sid, sess in active_sessions.items():
            sess_uid = str(sess.get("user_id") or "")
            sess_email = sess.get("organizer_email")

            # RBAC: Only match sessions belonging to current_user
            if (user_id_str and sess_uid == user_id_str) or (user_email and sess_email == user_email):
                if is_session_ongoing(sid, sess, active_sessions={}, copilot_active=active_sessions):
                    candidate_sessions.append((sid, sess))

        if not candidate_sessions:
            return {
                "has_active_session": False,
                "session_id": None,
            }

        # If multiple exist for any reason, sort by timestamp descending to pick latest
        candidate_sessions.sort(key=lambda item: item[1].get("timestamp") or "", reverse=True)
        active_sid, active_sess = candidate_sessions[0]

        return {
            "has_active_session": True,
            "session_id": str(active_sid),
            "candidate_name": active_sess.get("candidate_name"),
            "interviewer": active_sess.get("interviewer"),
            "timestamp": active_sess.get("timestamp"),
        }
    except Exception as e:
        logger.error(f"Error querying active copilot session: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve active session status.")

@router.post("/{session_id}/ws-ticket")
async def issue_copilot_ws_ticket(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    Issues a short-lived, single-use WebSocket authentication ticket bound to
    the authenticated user and target session_id.
    """
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    access = await authorize_session_access(
        current_user,
        sess_rec,
        SessionPermission.VIEW_INTERVIEW,
        session_id=session_id,
    )
    ticket, ttl = ws_ticket_manager.issue_ticket(
        user_id=str(current_user.id),
        session_id=session_id,
        effective_role=access.effective_role,
    )
    return {
        "ticket": ticket,
        "expires_in": ttl,
        "session_id": session_id,
        "role": access.effective_role,
    }


class InviteParticipantRequest(BaseModel):
    user_id: str


@router.post("/{session_id}/participants")
async def invite_session_participant(
    session_id: str,
    req: InviteParticipantRequest,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    Invite an existing registered USER as CO_INTERVIEWER (or reactivate a REVOKED participant).
    Restricted to OWNER and ADMIN via SessionPermission.MANAGE_PARTICIPANTS.
    """
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    access = await authorize_session_access(
        current_user,
        sess_rec,
        SessionPermission.MANAGE_PARTICIPANTS,
        session_id=session_id,
    )
    return await invite_co_interviewer(
        session_id=session_id,
        session_dict=access.session,
        target_user_id=req.user_id,
        actor_user=current_user,
    )


@router.get("/{session_id}/participants")
async def get_session_participants(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    List all participants for a session, including effective OWNER.
    Allowed for OWNER, active CO_INTERVIEWER, and ADMIN via SessionPermission.VIEW_INTERVIEW.
    """
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    access = await authorize_session_access(
        current_user,
        sess_rec,
        SessionPermission.VIEW_INTERVIEW,
        session_id=session_id,
    )
    return await list_session_participants(
        session_id=session_id,
        session_dict=access.session,
    )


@router.delete("/{session_id}/participants/{participant_id}")
async def revoke_session_participant(
    session_id: str,
    participant_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    Idempotently revoke a CO_INTERVIEWER's access, preserving audit history.
    Restricted to OWNER and ADMIN via SessionPermission.MANAGE_PARTICIPANTS.
    """
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    access = await authorize_session_access(
        current_user,
        sess_rec,
        SessionPermission.MANAGE_PARTICIPANTS,
        session_id=session_id,
    )
    return await revoke_participant(
        session_id=session_id,
        session_dict=access.session,
        participant_id=participant_id,
        actor_user=current_user,
        active_sessions=active_sessions,
    )


@router.get("/{session_id}")
async def get_copilot_session(
    session_id: str,
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    try:
        sess = await repo.load_session(session_id)
        await authorize_session_access(current_user, sess, SessionPermission.VIEW_INTERVIEW, session_id=session_id)
        return sess
    except HTTPException:
        raise
    except FileNotFoundError as fnf:
        raise HTTPException(status_code=404, detail=str(fnf))
    except Exception as e:
        logger.error(f"Failed to load copilot session: {e}")
        raise HTTPException(status_code=500, detail=str(e))

class AddTranscriptRequest(BaseModel):
    speaker: str
    text: str

@router.post("/{session_id}/transcript")
async def add_copilot_transcript(
    session_id: str,
    req: AddTranscriptRequest,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.EDIT_PROMPT, session_id=session_id)
    if session_id in active_sessions:
        engine = active_sessions[session_id]["engine"]
        msg = await engine.add_message(req.speaker, req.text)
        active_sessions[session_id]["transcript"] = engine.get_transcript()
        return msg
    else:
        try:
            db_session = await repo.load_session(session_id)
            engine = CopilotSessionEngine(
                session_id, 
                repo, 
                db_session.get("transcript", []),
                jd=db_session.get("jd", ""),
                resume=db_session.get("resume", ""),
                custom_prompt=db_session.get("custom_prompt", "")
            )
            msg = await engine.add_message(req.speaker, req.text)
            return msg
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Session not found")

class UpdateCopilotPromptRequest(BaseModel):
    custom_prompt: str

@router.patch("/{session_id}/prompt")
async def update_copilot_prompt(
    session_id: str,
    req: UpdateCopilotPromptRequest,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.EDIT_PROMPT, session_id=session_id)
    if session_id in active_sessions:
        active_sessions[session_id]["custom_prompt"] = req.custom_prompt
        try:
            db_session = await repo.load_session(session_id)
            db_session["custom_prompt"] = req.custom_prompt
            await repo.save_session(session_id, db_session)
        except Exception as e:
            logger.warning(f"Could not update custom_prompt file for {session_id}: {e}")
        return {"status": "success", "session_id": session_id, "custom_prompt": req.custom_prompt}
    try:
        db_session = await repo.load_session(session_id)
        db_session["custom_prompt"] = req.custom_prompt
        await repo.save_session(session_id, db_session)
        return {"status": "success", "session_id": session_id, "custom_prompt": req.custom_prompt}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")

@router.get("/{session_id}/status")
async def get_copilot_status(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    # Guard against non-UUID session IDs (e.g. browser prefetch hitting /start/status)
    import uuid as _uuid
    try:
        _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    access = await authorize_session_access(current_user, sess_rec, SessionPermission.VIEW_INTERVIEW, session_id=session_id)
    if session_id in active_sessions:
        sess = active_sessions[session_id]
        engine = sess.get("engine")
        final_rep = sess.get("final_report")
        if not final_rep:
            try:
                db_sess = await repo.load_session(session_id)
                if db_sess.get("final_report"):
                    final_rep = db_sess.get("final_report")
                    sess["final_report"] = final_rep
                    sess["is_active"] = False
                    sess["status"] = "Service Disconnected" if db_sess.get("service_off") else "Session completed."
            except Exception:
                pass
        elif isinstance(final_rep, dict):
            try:
                from services.copilot.src.technical_coding.report_service import TechnicalCodingReportService
                refreshed_rep, rep_updated = await TechnicalCodingReportService.refresh_report_technical_coding(
                    session_id, final_rep
                )
                if rep_updated:
                    final_rep = refreshed_rep
                    sess["final_report"] = final_rep
                    await repo.save_session(session_id, {"final_report": final_rep, "is_finalized": True})
            except Exception as tc_sync_err:
                logger.debug(f"[Status] Notice refreshing technical coding for active session {session_id}: {tc_sync_err}")

        intelligence = engine.get_intelligence() if engine else {}
        assistance = engine.get_assistance() if engine else {}
        if isinstance(final_rep, dict):
            if not intelligence or intelligence.get("current_topic") == "":
                intelligence = final_rep.get("intelligence", intelligence)
            if not assistance or not assistance.get("suggested_follow_up_questions"):
                assistance = final_rep.get("assistance", assistance)

        raw_transcript = engine.get_transcript() if engine else sess.get("transcript", [])
        normalized_transcript = []
        for idx, entry in enumerate(raw_transcript):
            e_copy = dict(entry)
            t_id = e_copy.get("turn_id") if e_copy.get("turn_id") is not None else (idx + 1)
            e_copy.setdefault("turn_id", t_id)
            e_copy.setdefault("id", f"{session_id}-turn-{t_id}")
            e_copy.setdefault("source", "teams_native")
            normalized_transcript.append(e_copy)

        has_ready_report = bool(final_rep and isinstance(final_rep, dict) and final_rep.get("is_finalized") is True)
        report_ready = sess.get("report_ready", has_ready_report) or has_ready_report

        session_state = sess.get("session_state")
        if not session_state:
            if report_ready:
                session_state = "REPORT_READY"
            elif sess.get("service_off"):
                session_state = "SERVICE_DISCONNECTED"
            elif sess.get("is_active"):
                session_state = "IN_MEETING" if raw_transcript else "CONNECTED"
            else:
                session_state = "CONNECTED"

        report_status = sess.get("report_status")
        if not report_status:
            if report_ready:
                report_status = "ready"
            elif sess.get("service_off") and not report_ready:
                report_status = "generating" if not sess.get("report_error") else "failed"
            else:
                report_status = "not_ready"

        is_act = False if (report_ready or sess.get("service_off")) else sess.get("is_active", True)
        status_text = sess.get("status", "ready")
        if sess.get("service_off") and report_ready:
            status_text = "Service Disconnected"

        readiness = compute_readiness(sess)

        return {
            "session_id": session_id,
            "access_role": access.effective_role,
            "is_active": is_act,
            "service_off": sess.get("service_off", False),
            "status": status_text,
            "session_state": session_state,
            "report_ready": report_ready,
            "report_status": report_status,
            "report_error": sess.get("report_error"),
            "readiness": readiness,
            "interview_ready": readiness["interview_ready"],
            "readiness_confirmed": readiness["readiness_confirmed"],
            "readiness_state": readiness["state"],
            "bot_joined": readiness["bot_joined"],
            "caption_socket_connected": readiness["caption_socket_connected"],
            "transcript_processor_initialized": readiness["transcript_processor_initialized"],
            "first_caption_received": readiness["first_caption_received"],
            "has_proven_transcript": readiness.get("has_proven_transcript", False),
            "caption_count": readiness["caption_count"],
            "unique_speakers_detected": readiness["unique_speakers_detected"],
            "first_caption_timestamp": readiness["first_caption_timestamp"],
            "transcript": normalized_transcript,
            "intelligence": intelligence,
            "assistance": assistance,
            "confirmed_qa_pairs": getattr(engine, "confirmed_qa_pairs", []) if engine else sess.get("confirmed_qa_pairs", []),
            "final_report": final_rep,
            "custom_prompt": sess.get("custom_prompt", ""),
            "technical_coding_enabled": bool(sess.get("technical_coding_enabled", False)),
        }
    else:
        # Fallback to database load
        try:
            db_session = await repo.load_session(session_id)
            is_service_off = db_session.get("service_off", False)
            final_report = db_session.get("final_report")
            has_ready_report = bool(final_report and isinstance(final_report, dict) and final_report.get("is_finalized") is True)

            intelligence = {}
            assistance = {}
            if isinstance(final_report, dict):
                intelligence = final_report.get("intelligence", {})
                assistance = final_report.get("assistance", {})
            elif db_session.get("intelligence"):
                intelligence = db_session.get("intelligence", {})
                assistance = db_session.get("assistance", {})

            raw_transcript = db_session.get("transcript", [])
            normalized_transcript = []
            for idx, entry in enumerate(raw_transcript):
                e_copy = dict(entry)
                t_id = e_copy.get("turn_id") if e_copy.get("turn_id") is not None else (idx + 1)
                e_copy.setdefault("turn_id", t_id)
                e_copy.setdefault("id", f"{session_id}-turn-{t_id}")
                e_copy.setdefault("source", "teams_native")
                normalized_transcript.append(e_copy)

            session_state = "REPORT_READY" if has_ready_report else ("SERVICE_DISCONNECTED" if is_service_off else "CONNECTED")
            report_status = "ready" if has_ready_report else ("not_ready" if not is_service_off else "failed")
            status_text = "Service Disconnected" if is_service_off else "Session completed."

            readiness = compute_readiness(db_session)

            return {
                "session_id": session_id,
                "access_role": access.effective_role,
                "is_active": False,
                "service_off": is_service_off,
                "status": status_text,
                "session_state": session_state,
                "report_ready": has_ready_report,
                "report_status": report_status,
                "report_error": None if has_ready_report else ("Final report not found" if is_service_off else None),
                "readiness": readiness,
                "interview_ready": readiness["interview_ready"],
                "readiness_confirmed": readiness["readiness_confirmed"],
                "readiness_state": readiness["state"],
                "bot_joined": readiness["bot_joined"],
                "caption_socket_connected": readiness["caption_socket_connected"],
                "transcript_processor_initialized": readiness["transcript_processor_initialized"],
                "first_caption_received": readiness["first_caption_received"],
                "caption_count": readiness["caption_count"],
                "unique_speakers_detected": readiness["unique_speakers_detected"],
                "first_caption_timestamp": readiness["first_caption_timestamp"],
                "transcript": normalized_transcript,
                "intelligence": intelligence,
                "assistance": assistance,
                "confirmed_qa_pairs": db_session.get("confirmed_qa_pairs", []),
                "final_report": final_report,
                "custom_prompt": db_session.get("custom_prompt", ""),
                "technical_coding_enabled": bool(db_session.get("technical_coding_enabled", False)),
            }
        except FileNotFoundError:
            # Session not yet initialized in copilot — return a default waiting state
            readiness = compute_readiness({})
            return {
                "session_id": session_id,
                "access_role": access.effective_role,
                "is_active": False,
                "status": "Copilot session initializing...",
                "session_state": "CONNECTED",
                "report_ready": False,
                "report_status": "not_ready",
                "report_error": None,
                "readiness": readiness,
                "interview_ready": readiness["interview_ready"],
                "readiness_confirmed": readiness["readiness_confirmed"],
                "readiness_state": readiness["state"],
                "bot_joined": readiness["bot_joined"],
                "caption_socket_connected": readiness["caption_socket_connected"],
                "transcript_processor_initialized": readiness["transcript_processor_initialized"],
                "first_caption_received": readiness["first_caption_received"],
                "caption_count": readiness["caption_count"],
                "unique_speakers_detected": readiness["unique_speakers_detected"],
                "first_caption_timestamp": readiness["first_caption_timestamp"],
                "transcript": [],
                "intelligence": {},
                "assistance": {},
                "final_report": None,
                "custom_prompt": "",
                "technical_coding_enabled": False,
            }

def _check_copilot_session_ownership(parent: CopilotSessionModel, current_user: Any, action: str = "view") -> None:
    is_admin = (getattr(current_user, "role", "") == "ADMIN")
    user_id_str = str(current_user.id) if current_user and hasattr(current_user, "id") else None
    user_email = getattr(current_user, "email", None)
    if not is_admin:
        owner_id = str(parent.user_id or "") if parent.user_id else None
        owner_email = parent.organizer_email
        # Deny-by-default: unowned legacy sessions must fail closed
        if not owner_id and not owner_email:
            raise HTTPException(status_code=403, detail="You do not have permission to view this session.")
        if owner_id and owner_id != user_id_str:
            raise HTTPException(status_code=403, detail="You do not have permission to view this session.")
        if owner_email and owner_email.strip().lower() != (user_email or "").strip().lower():
            raise HTTPException(status_code=403, detail="You do not have permission to view this session.")


async def _authorize_technical_coding_view(parent: CopilotSessionModel, current_user: Any) -> None:
    """Allow OWNER/ADMIN via _check_copilot_session_ownership, plus active CO_INTERVIEWER participants for view."""
    try:
        _check_copilot_session_ownership(parent, current_user, action="view")
    except HTTPException as exc:
        if exc.status_code == 403 and current_user and getattr(current_user, "id", None):
            from services.copilot.src.auth.session_auth import _find_active_participant
            participant = await _find_active_participant(str(parent.session_id), current_user.id)
            if participant is not None:
                return
        raise


@router.post("/technical-coding/candidate/validate", response_model=CandidateTokenValidationResponse)
async def validate_candidate_access_token(
    req: CandidateTokenValidationRequest,
    request: Request = None,
    response: Response = None,
):
    """
    Public candidate access token validation endpoint.
    - Protected against enumeration via sliding-window rate limiting.
    - Performs constant-time hash comparison without revealing whether token exists.
    - Sets Cache-Control: no-store, no-cache.
    - Never issues an interviewer JWT or exposes internal credentials.
    """
    client_ip = extract_client_ip(request)

    is_limited, retry_after = candidate_rate_limiter.is_rate_limited(client_ip)
    if is_limited:
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed validation attempts. Please try again after {retry_after} seconds."
        )

    res = await TechnicalSessionService.validate_candidate_token(req.token)

    if not res.get("valid"):
        candidate_rate_limiter.record_failure(client_ip)
        status_val = res.get("status", "INVALID")
        if status_val == "EXPIRED":
            raise HTTPException(status_code=400, detail="This candidate access link has expired")
        elif status_val == "REVOKED":
            raise HTTPException(status_code=400, detail="This candidate access link has been revoked")
        elif status_val == "INELIGIBLE":
            raise HTTPException(status_code=400, detail="This technical coding session is no longer active")
        elif status_val == "DISABLED":
            raise HTTPException(status_code=400, detail="Technical coding round is not enabled for this interview session")
        else:
            raise HTTPException(status_code=400, detail="Invalid candidate access token")

    candidate_rate_limiter.record_success(client_ip)

    if response:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"

    return res


@router.post("/technical-coding/candidate/bootstrap", response_model=CandidateTokenValidationResponse)
async def bootstrap_candidate_workspace(
    req: CandidateTokenValidationRequest,
    request: Request = None,
    response: Response = None,
):
    """
    Public candidate workspace bootstrap endpoint.
    Revalidates the candidate access token server-side with sliding-window rate limiting.
    Returns strictly sanitized workspace metadata and the active published question (if available).
    Never exposes draft questions, token hashes, or interviewer secrets.
    """
    return await validate_candidate_access_token(req, request=request, response=response)


@router.post("/technical-coding/candidate/run", response_model=CodeExecutionResult)
async def run_candidate_code(
    req: CandidateCodeExecutionRequest,
    request: Request = None,
    response: Response = None,
):
    """
    Public candidate code execution endpoint.
    - Authenticated exclusively via candidate access token.
    - Revalidates token, session eligibility, and technical coding status server-side.
    - Enforces rate limiting and strict single-concurrency execution per session.
    - Dispatches execution to remote Judge0-compatible isolated sandbox.
    - Never executes code inside the application process or container.
    - Never logs source code or exposes sandbox infrastructure secrets.
    - Sets Cache-Control: no-store, no-cache.
    """
    client_ip = extract_client_ip(request)
    result = await technical_execution_service.execute_code(req, client_ip=client_ip)

    if response:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"

    return result


@router.post("/technical-coding/candidate/submit", response_model=CandidateSubmissionResponse)
async def submit_candidate_code(
    req: CandidateSubmissionRequest,
    request: Request = None,
    response: Response = None,
    x_idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
):
    """
    Public candidate code submission endpoint.
    - Authenticated exclusively via candidate access token.
    - Validates token, session eligibility, question ownership, and PUBLISHED lifecycle.
    - Enforces rate limiting and single-concurrency submission slot per session.
    - Enforces idempotency via idempotency key and payload hash matching (409 on conflict).
    - Persists immutable submission snapshot BEFORE grading begins.
    - Evaluates submission against deterministic grading engine (30% visible / 70% hidden).
    - Emits conservative WebSocket notification for status updates.
    - Returns strictly candidate-safe response via explicit allowlist (zero hidden test leakage).
    - Sets Cache-Control: no-store, no-cache.
    """
    client_ip = extract_client_ip(request)
    header_key = x_idempotency_key if isinstance(x_idempotency_key, str) else None
    idemp_key = req.idempotency_key or header_key

    result = await TechnicalSubmissionService.submit_candidate_code(
        token=req.token,
        language=req.language,
        source_code=req.source_code,
        question_id=req.question_id,
        idempotency_key=idemp_key,
        execution_contract=req.execution_contract,
        client_ip=client_ip,
    )

    if response:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"

    return result



@router.get("/{session_id}/technical-coding")
async def get_technical_coding_session(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    Retrieves Technical Coding Session configuration, status, and metadata.
    Returns 404 if parent Copilot session not found.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    # Verify parent copilot session exists
    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    # RBAC & Ownership Enforcement (Consistent with get_copilot_session)
    await _authorize_technical_coding_view(parent, current_user)

    tech_session = await TechnicalSessionService.get_technical_session(sid_uuid)
    if not tech_session:
        return {
            "session_id": session_id,
            "technical_coding_enabled": bool(parent.technical_coding_enabled),
            "status": "NOT_CONFIGURED",
            "session": None,
        }

    return {
        "session_id": session_id,
        "technical_coding_enabled": True,
        "status": tech_session.status,
        "session": {
            "id": str(tech_session.id),
            "copilot_session_id": str(tech_session.copilot_session_id),
            "status": tech_session.status,
            "configuration": tech_session.configuration,
            "created_at": tech_session.created_at.isoformat() if tech_session.created_at else None,
            "started_at": tech_session.started_at.isoformat() if tech_session.started_at else None,
            "completed_at": tech_session.completed_at.isoformat() if tech_session.completed_at else None,
        }
    }


@router.post("/{session_id}/technical-coding/topics", response_model=AddTechnicalCodingTopicResponse)
async def add_technical_coding_topic(
    session_id: str,
    req: AddTechnicalCodingTopicRequest,
    current_user=Depends(get_current_user),
):
    """
    Allows the session interviewer/owner to add a custom coding or technical topic
    without modifying the JD-derived topic snapshot.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    if not parent.technical_coding_enabled:
        raise HTTPException(
            status_code=400,
            detail="Technical coding round is not enabled for this interview session",
        )

    descriptor, updated_cfg = await TechnicalSessionService.add_interviewer_topic(
        copilot_session_id=sid_uuid,
        raw_topic=req.topic,
        category=req.category,
        response_format=req.response_format,
    )
    return AddTechnicalCodingTopicResponse(
        topic=descriptor,
        configuration=updated_cfg,
    )


@router.post("/{session_id}/technical-coding/access-link", response_model=CandidateLinkResponse)
async def generate_candidate_access_link(
    session_id: str,
    req: Optional[CandidateLinkGenerationRequest] = None,
    current_user=Depends(get_current_user),
):
    """
    Generates or regenerates a cryptographically secure, temporary candidate access link.
    Invalidates any previously issued link for this session.
    Only the session owner or platform administrator can generate links.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    if not parent.technical_coding_enabled:
        raise HTTPException(
            status_code=400,
            detail="Technical coding round is not enabled for this interview session"
        )

    duration_minutes = DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES
    if req:
        if req.expiry_hours is not None:
            duration_minutes = req.expiry_hours * 60
        elif req.duration_minutes is not None:
            duration_minutes = req.duration_minutes

    link_data = await TechnicalSessionService.generate_candidate_link(
        copilot_session_id=sid_uuid,
        duration_minutes=duration_minutes,
    )
    return link_data


@router.get("/{session_id}/technical-coding/access-link", response_model=CandidateLinkStatusResponse)
async def get_candidate_access_link_status(
    session_id: str,
    current_user=Depends(get_current_user),
):
    """
    Inspects candidate link status without exposing the raw token or hash.
    Only the session owner or platform administrator can inspect link status.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    await _authorize_technical_coding_view(parent, current_user)

    if not parent.technical_coding_enabled:
        return {
            "session_id": session_id,
            "has_link": False,
            "status": "NOT_CONFIGURED",
            "is_expired": False,
            "is_revoked": False,
            "expires_at": None,
            "created_at": None,
            "revoked_at": None,
        }

    status_data = await TechnicalSessionService.get_candidate_link_status(sid_uuid)
    return status_data


@router.delete("/{session_id}/technical-coding/access-link")
async def revoke_candidate_access_link(
    session_id: str,
    current_user=Depends(get_current_user),
):
    """
    Immediately revokes the active candidate access link.
    Only the session owner or platform administrator can revoke links.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    res = await TechnicalSessionService.revoke_candidate_link(sid_uuid)
    if not res:
        raise HTTPException(status_code=404, detail=f"Technical coding session not found for {session_id}")

    return res


# ==============================================================================
# Phase 5: AI Coding Question Generation and Interviewer Controls
# ==============================================================================

@router.post("/{session_id}/technical-coding/questions/generate", response_model=List[InterviewerQuestionResponse])
async def generate_technical_coding_questions(
    session_id: str,
    req: Optional[QuestionGenerationRequest] = None,
    x_idempotency_key: Optional[str] = Header(default=None, alias="X-Idempotency-Key"),
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """
    Generates structured technical coding questions via DeepSeek AI gateway.
    Only the session owner or platform administrator can generate questions.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    return await TechnicalQuestionService.generate_questions(
        copilot_session_id=sid_uuid,
        req=req,
        active_sessions=active_sessions,
        idempotency_key=x_idempotency_key,
    )


@router.get("/{session_id}/technical-coding/questions", response_model=List[InterviewerQuestionResponse])
async def list_technical_coding_questions(
    session_id: str,
    current_user=Depends(get_current_user),
):
    """Lists all technical coding questions in the session for interviewer review."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    await _authorize_technical_coding_view(parent, current_user)

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        return []

    questions = await TechnicalQuestionService.get_questions_for_session(tech_sess.id)
    return await TechnicalQuestionService.serialize_questions_with_submission_state(
        tech_sess.id,
        questions,
    )


@router.get("/{session_id}/technical-coding/questions/recommend", response_model=QuestionRecommendationResponse)
async def recommend_next_technical_coding_question(
    session_id: str,
    current_user=Depends(get_current_user),
):
    """Provides advisory AI next-question recommendation based on difficulty, coverage, and progress."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    await _authorize_technical_coding_view(parent, current_user)

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=400, detail="Technical coding round not configured")

    return await TechnicalQuestionService.recommend_next_question(tech_sess.id)


@router.get("/{session_id}/technical-coding/questions/{question_id}", response_model=InterviewerQuestionResponse)
async def get_technical_coding_question_detail(
    session_id: str,
    question_id: str,
    current_user=Depends(get_current_user),
):
    """Retrieves full details of a specific question for interviewer inspection."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        qid_uuid = _uuid.UUID(question_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or question ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    await _authorize_technical_coding_view(parent, current_user)

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    q = await TechnicalQuestionService.get_question_by_id(qid_uuid, tech_sess.id)
    if not q:
        raise HTTPException(status_code=404, detail=f"Question not found: {question_id}")

    return TechnicalQuestionService.serialize_question_for_interviewer(q)


@router.put("/{session_id}/technical-coding/questions/{question_id}", response_model=InterviewerQuestionResponse)
async def update_technical_coding_question(
    session_id: str,
    question_id: str,
    req: QuestionUpdateRequest,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """Modifies question details, test cases, starter code, or metadata."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        qid_uuid = _uuid.UUID(question_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or question ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    return await TechnicalQuestionService.update_question(
        technical_session_id=tech_sess.id,
        question_id=qid_uuid,
        update_data=req,
        active_sessions=active_sessions,
    )


@router.post("/{session_id}/technical-coding/questions/{question_id}/approve", response_model=InterviewerQuestionResponse)
async def approve_technical_coding_question(
    session_id: str,
    question_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """Approves a technical coding question for publishing."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        qid_uuid = _uuid.UUID(question_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or question ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    return await TechnicalQuestionService.approve_question(
        technical_session_id=tech_sess.id,
        question_id=qid_uuid,
        active_sessions=active_sessions,
    )


@router.post("/{session_id}/technical-coding/questions/{question_id}/publish", response_model=InterviewerQuestionResponse)
async def publish_technical_coding_question(
    session_id: str,
    question_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """
    Publishes a question to the candidate workspace.
    Explicit interviewer action: AI never automatically publishes questions.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        qid_uuid = _uuid.UUID(question_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or question ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    return await TechnicalQuestionService.publish_question(
        technical_session_id=tech_sess.id,
        question_id=qid_uuid,
        active_sessions=active_sessions,
    )


@router.post("/{session_id}/technical-coding/questions/{question_id}/unpublish", response_model=InterviewerQuestionResponse)
async def unpublish_technical_coding_question(
    session_id: str,
    question_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """Unpublishes an active question, reverting its status to APPROVED."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        qid_uuid = _uuid.UUID(question_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or question ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    return await TechnicalQuestionService.unpublish_question(
        technical_session_id=tech_sess.id,
        question_id=qid_uuid,
        active_sessions=active_sessions,
    )


@router.post("/{session_id}/technical-coding/questions/reorder", response_model=List[InterviewerQuestionResponse])
async def reorder_technical_coding_questions(
    session_id: str,
    req: QuestionReorderRequest,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """Reorders questions within the technical coding session."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    return await TechnicalQuestionService.reorder_questions(
        technical_session_id=tech_sess.id,
        orders=req.orders,
        active_sessions=active_sessions,
    )


@router.delete("/{session_id}/technical-coding/questions/{question_id}")
async def delete_technical_coding_question(
    session_id: str,
    question_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """Deletes a draft or unapproved question. Published questions cannot be deleted without unpublishing."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        qid_uuid = _uuid.UUID(question_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or question ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    success = await TechnicalQuestionService.delete_question(
        technical_session_id=tech_sess.id,
        question_id=qid_uuid,
        active_sessions=active_sessions,
    )
    return {"status": "success", "deleted": success, "question_id": question_id}


@router.post("/{session_id}/technical-coding/control")
async def control_technical_coding_round(
    session_id: str,
    req: CodingRoundControlRequest,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    current_user=Depends(get_current_user),
):
    """Controls coding round lifecycle (pause, resume, end)."""
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not found")

    return await TechnicalQuestionService.control_round(
        technical_session_id=tech_sess.id,
        action=req.action,
        active_sessions=active_sessions,
    )



# ------------------------------------------------------------------------------
# Interviewer Qualitative AI Evaluation Endpoints (Phase 6B.4.5)
# ------------------------------------------------------------------------------

@router.get(
    "/{session_id}/technical-coding/submissions/{submission_id}/evaluation",
    response_model=QualitativeEvaluationResponse,
)
async def get_submission_qualitative_evaluation(
    session_id: str,
    submission_id: str,
    current_user=Depends(get_current_user),
):
    """
    Authenticated interviewer-only endpoint to retrieve qualitative AI evaluation for a coding submission.
    - Strictly read-only: does not trigger evaluation or create synthetic records.
    - Enforces interviewer session ownership and multi-tenant isolation.
    - Validates that submission belongs to the session.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        sub_uuid = _uuid.UUID(submission_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or submission ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    await _authorize_technical_coding_view(parent, current_user)

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not configured")

    submission = await TechnicalCodingSubmissionModel.get_or_none(
        id=sub_uuid,
        technical_session=tech_sess,
    )
    if not submission:
        raise HTTPException(status_code=404, detail=f"Submission '{submission_id}' not found in this session")

    eval_rec = await TechnicalCodingEvaluationModel.get_or_none(submission=submission)
    if not eval_rec:
        raise HTTPException(status_code=404, detail=f"Evaluation record not found for submission '{submission_id}'")

    return TechnicalEvaluationService.serialize_evaluation_for_interviewer(eval_rec)


@router.post(
    "/{session_id}/technical-coding/submissions/{submission_id}/evaluation/trigger",
    response_model=QualitativeEvaluationResponse,
)
async def trigger_submission_qualitative_evaluation(
    session_id: str,
    submission_id: str,
    req: Optional[EvaluationTriggerRequest] = None,
    current_user=Depends(get_current_user),
):
    """
    Authenticated interviewer-only endpoint to trigger or retry qualitative evaluation.
    - Validates interviewer session ownership with manage permission.
    - Validates submission belongs to session and is successfully GRADED.
    - Rejects ungraded (SUBMITTED, RUNNING_TESTS) or invalid submissions with 400.
    - Enforces retry limits: rejects if evaluation failed permanently or reached max retries.
    - Dispatches asynchronously via existing durable mechanism and returns current status immediately.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
        sub_uuid = _uuid.UUID(submission_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid session or submission ID format")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    _check_copilot_session_ownership(parent, current_user, action="manage")

    if req and req.rubric_weights:
        raise HTTPException(
            status_code=400,
            detail="Rubric weight overrides are not permitted. Standard 5-dimension weights remain strictly fixed.",
        )

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        raise HTTPException(status_code=404, detail="Technical coding session not configured")

    submission = await TechnicalCodingSubmissionModel.get_or_none(
        id=sub_uuid,
        technical_session=tech_sess,
    )
    if not submission:
        raise HTTPException(status_code=404, detail=f"Submission '{submission_id}' not found in this session")

    if submission.status != SubmissionStatus.GRADED.value:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot evaluate submission with status '{submission.status}'. Only successfully GRADED submissions are eligible.",
        )

    # Check existing evaluation status & retry budget
    eval_rec = await TechnicalCodingEvaluationModel.get_or_none(submission=submission)
    if eval_rec:
        if eval_rec.status == EvaluationStatus.COMPLETED.value:
            return TechnicalEvaluationService.serialize_evaluation_for_interviewer(eval_rec)
        elif eval_rec.status == EvaluationStatus.RUNNING.value:
            return TechnicalEvaluationService.serialize_evaluation_for_interviewer(eval_rec)
        elif eval_rec.status == EvaluationStatus.FAILED.value:
            f_data = eval_rec.evaluation_data or {}
            retries = int(f_data.get("retry_count", 0))
            eligible = bool(f_data.get("retry_eligible", True))
            if not eligible or retries >= Settings.MAX_EVALUATION_RETRIES:
                raise HTTPException(
                    status_code=400,
                    detail=f"Evaluation failed permanently or reached maximum retry limit ({retries}/{Settings.MAX_EVALUATION_RETRIES}).",
                )

    # Dispatch using existing durable asynchronous mechanism (rubric weights remain strictly fixed)
    eval_record = await TechnicalEvaluationService.dispatch_evaluation(submission)
    if not eval_record:
        eval_record = await TechnicalCodingEvaluationModel.get_or_none(submission=submission)
        if not eval_record:
            raise HTTPException(status_code=500, detail="Failed to initialize evaluation dispatch")

    return TechnicalEvaluationService.serialize_evaluation_for_interviewer(eval_record)


@router.get(
    "/{session_id}/technical-coding/evaluations/summary",
    response_model=SessionEvaluationSummaryResponse,
)
async def get_session_evaluations_summary(
    session_id: str,
    question_id: Optional[str] = Query(None, description="Optional question ID filter"),
    current_user=Depends(get_current_user),
):
    """
    Authenticated interviewer-only summary of coding submissions and their qualitative evaluations.
    - Aggregates status counts and qualitative scores efficiently at database level.
    - Validates question ownership if question_id is provided.
    - Does not load full raw JSON payloads into memory.
    """
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Invalid session id: {session_id}")

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        raise HTTPException(status_code=404, detail=f"Copilot session not found: {session_id}")

    await _authorize_technical_coding_view(parent, current_user)

    tech_sess = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
    if not tech_sess:
        return SessionEvaluationSummaryResponse(session_id=session_id)

    qid_uuid = None
    if question_id:
        try:
            qid_uuid = _uuid.UUID(question_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Invalid question ID format")
        q_exists = await TechnicalCodingQuestionModel.filter(
            id=qid_uuid,
            technical_session=tech_sess,
        ).exists()
        if not q_exists:
            raise HTTPException(status_code=404, detail=f"Question '{question_id}' not found in this session")

    # Fetch submissions for session (filtered by question_id if specified)
    sub_query = TechnicalCodingSubmissionModel.filter(technical_session=tech_sess)
    if qid_uuid:
        sub_query = sub_query.filter(question_id=qid_uuid)
    submissions = await sub_query.order_by("submission_number").values(
        "id", "submission_number", "status", "deterministic_score"
    )

    if not submissions:
        return SessionEvaluationSummaryResponse(
            session_id=session_id,
            question_id=str(qid_uuid) if qid_uuid else None,
            total_submissions=0,
        )

    sub_ids = [s["id"] for s in submissions]
    eval_records = await TechnicalCodingEvaluationModel.filter(
        submission_id__in=sub_ids
    ).values("submission_id", "status", "overall_qualitative_score", "evaluation_data", "evaluated_at")

    eval_by_sub = {e["submission_id"]: e for e in eval_records}

    pending_cnt = 0
    running_cnt = 0
    completed_cnt = 0
    failed_cnt = 0
    completed_scores = []
    items = []

    for s in submissions:
        sid = s["id"]
        ev = eval_by_sub.get(sid)
        ev_status = ev["status"] if ev else None
        ev_score: Optional[float] = None
        if ev and ev_status == EvaluationStatus.COMPLETED.value:
            ev_data = ev.get("evaluation_data")
            calc_score = ev_data.get("calculated_score") if isinstance(ev_data, dict) else None
            if not isinstance(calc_score, bool) and isinstance(calc_score, (int, float)):
                ev_score = round(float(calc_score), 2)
            else:
                legacy_score = ev.get("overall_qualitative_score")
                if not isinstance(legacy_score, bool) and isinstance(legacy_score, (int, float)):
                    ev_score = round(float(legacy_score), 2)
        ev_at = ev["evaluated_at"].isoformat() if ev and ev.get("evaluated_at") else None

        if ev_status == EvaluationStatus.PENDING.value:
            pending_cnt += 1
        elif ev_status == EvaluationStatus.RUNNING.value:
            running_cnt += 1
        elif ev_status == EvaluationStatus.COMPLETED.value:
            completed_cnt += 1
            if ev_score is not None:
                completed_scores.append(ev_score)
        elif ev_status == EvaluationStatus.FAILED.value:
            failed_cnt += 1

        items.append(
            SubmissionEvaluationSummaryItem(
                submission_id=str(sid),
                submission_number=s["submission_number"],
                submission_status=s["status"],
                deterministic_score=s["deterministic_score"],
                evaluation_status=ev_status,
                overall_qualitative_score=ev_score,
                evaluated_at=ev_at,
            )
        )

    avg_score = round(sum(completed_scores) / len(completed_scores), 2) if completed_scores else None

    return SessionEvaluationSummaryResponse(
        session_id=session_id,
        question_id=str(qid_uuid) if qid_uuid else None,
        total_submissions=len(submissions),
        pending_evaluations=pending_cnt,
        running_evaluations=running_cnt,
        completed_evaluations=completed_cnt,
        failed_evaluations=failed_cnt,
        average_qualitative_score=avg_score,
        submissions=items,
    )


@router.websocket("/{session_id}/technical-coding/ws")
async def interviewer_technical_coding_websocket(
    websocket: WebSocket,
    session_id: str,
):
    """
    Real-time interviewer WebSocket connection for Technical Coding Round.
    - Enforces first-message JWT authentication ({"type": "authenticate", "token": "..."})
      within 5.0 seconds. Query-string tokens are not accepted to prevent token leakage in URLs.
    - Decodes JWT access token and verifies active interviewer identity.
    - Validates session ownership; rejects unauthorized interviewers and candidates (code 4003).
    - Subscribes connection to TechnicalCodingWSManager for session events.
    - Streams technical_evaluation.pending, running, completed, failed events in real-time.
    - Guarantees disconnection never interrupts background evaluation execution.
    """
    await websocket.accept()
    try:
        try:
            asyncio.get_running_loop()
            auth_msg_raw = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
        except RuntimeError:
            auth_msg_raw = await websocket.receive_text()
        auth_payload = json.loads(auth_msg_raw)
        if isinstance(auth_payload, dict) and auth_payload.get("type") == "authenticate":
            auth_token = auth_payload.get("token")
        else:
            logger.warning("[InterviewerWS] Invalid initial message format (expected {type: 'authenticate'})")
            await websocket.close(code=4001, reason="Invalid authentication payload: expected type 'authenticate'")
            return
    except (asyncio.TimeoutError, TimeoutError):
        logger.warning("[InterviewerWS] Authentication timed out waiting for auth message")
        await websocket.close(code=4001, reason="Authentication timed out")
        return
    except Exception as ex:
        logger.warning(f"[InterviewerWS] Error parsing auth payload: {ex}")
        await websocket.close(code=4001, reason="Invalid authentication payload format")
        return

    if not auth_token or not isinstance(auth_token, str):
        logger.warning("[InterviewerWS] Missing authentication token")
        await websocket.close(code=4001, reason="Missing authentication token")
        return

    # Validate JWT Bearer token & active server-side session
    try:
        from services.auth.src.security import decode_access_token
        from services.auth.src.models.user import UserModel, UserSessionModel
        payload = decode_access_token(auth_token.strip())
        user_id = payload.get("sub")
        if not user_id:
            await websocket.close(code=4001, reason="Invalid token payload")
            return
        user = await UserModel.get_or_none(id=user_id)
        if not user or not user.is_active:
            await websocket.close(code=4003, reason="User inactive or not found")
            return
        tok_session_id = payload.get("session_id")
        if tok_session_id:
            user_sess = await UserSessionModel.get_or_none(session_id=tok_session_id, user_id=user.id)
            if not user_sess or not user_sess.is_active:
                await websocket.close(code=4001, reason="Session revoked or logged out")
                return
    except Exception as auth_err:
        logger.warning(f"[InterviewerWS] JWT validation failed: {auth_err}")
        await websocket.close(code=4001, reason="Invalid authentication token")
        return

    # Validate session ownership
    import uuid as _uuid
    try:
        sid_uuid = _uuid.UUID(session_id)
    except ValueError:
        await websocket.close(code=4004, reason="Invalid session ID format")
        return

    parent = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
    if not parent:
        await websocket.close(code=4004, reason="Session not found")
        return

    try:
        await _authorize_technical_coding_view(parent, user)
    except HTTPException as forbidden_err:
        logger.warning(f"[InterviewerWS] Ownership check rejected user {user.id} on session {session_id}")
        await websocket.close(code=4003, reason="Forbidden: you do not own this session")
        return

    await technical_ws_manager.register_interviewer(session_id, websocket)

    try:
        # Send initial confirmation message
        await websocket.send_text(json.dumps({
            "type": "technical_coding.connection_established",
            "session_id": session_id,
            "role": "interviewer",
            "timestamp": time.time(),
        }))

        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    except Exception as ex:
        logger.debug(f"[InterviewerWS] Exception: {ex}")
    finally:
        await technical_ws_manager.unregister_interviewer(session_id, websocket)



# ------------------------------------------------------------------------------
# Candidate Public Question & Real-Time Sync Endpoints
# ------------------------------------------------------------------------------

@router.post("/technical-coding/candidate/question", response_model=Optional[CandidateQuestionResponse])
async def post_candidate_published_question(
    req: CandidateTokenValidationRequest,
    request: Request = None,
    response: Response = None,
):
    """Fetch currently published question with token in POST JSON body (avoids URL/log exposure)."""
    return await get_candidate_published_question(token=req.token, request=request, response=response)


@router.get("/technical-coding/candidate/question", response_model=Optional[CandidateQuestionResponse])
async def get_candidate_published_question(
    token: str = Query(..., min_length=16, max_length=256),
    request: Request = None,
    response: Response = None,
):
    """
    Public candidate endpoint to fetch the currently published question.
    - Authenticated exclusively via candidate access token.
    - Protected against token enumeration via sliding-window rate limiting.
    - Strictly sanitized: never reveals hidden tests, solutions, or rubric.
    - Sets Cache-Control: no-store, no-cache.
    """
    client_ip = extract_client_ip(request) if request else "127.0.0.1"
    is_limited, retry_after = candidate_rate_limiter.is_rate_limited(client_ip)
    if is_limited:
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed validation attempts. Please try again after {retry_after} seconds.",
        )

    auth_res = await TechnicalSessionService.validate_candidate_token(token)
    if not auth_res.get("valid"):
        candidate_rate_limiter.record_failure(client_ip)
        status_val = auth_res.get("status", "INVALID")
        if status_val == "EXPIRED":
            raise HTTPException(status_code=400, detail="This candidate access link has expired")
        elif status_val == "REVOKED":
            raise HTTPException(status_code=400, detail="This candidate access link has been revoked")
        elif status_val == "INELIGIBLE":
            raise HTTPException(status_code=400, detail="This technical coding session is no longer active")
        else:
            raise HTTPException(status_code=400, detail="Invalid candidate access token")

    if response:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"

    return auth_res.get("question")


@router.websocket("/technical-coding/candidate/ws")
async def candidate_technical_coding_websocket(
    websocket: WebSocket,
    token: Optional[str] = Query(None, max_length=256),
):
    """
    Real-time candidate WebSocket connection.
    - Uses first-message authentication ({"type": "authenticate", "token": "..."}) to eliminate
      long-lived access tokens from the WebSocket URL query string and access logs.
    - Supports optional query token parameter as backward-compatible fallback.
    - Validates candidate access token server-side before registering subscription or sending events.
    - Strictly checks session lifecycle and rejects expired/revoked/ineligible sessions.
    - Restores only the currently published question upon connection or reconnection.
    - Streams technical_coding.question_published, round_paused, round_resumed, round_ended events in real time.
    - Guarantees candidate receives only sanitized question data (zero secret/hidden test leakage).
    """
    await websocket.accept()

    candidate_token = token if isinstance(token, str) else None
    if not candidate_token:
        try:
            auth_msg_raw = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
            auth_payload = json.loads(auth_msg_raw)
            if isinstance(auth_payload, dict) and auth_payload.get("type") == "authenticate":
                candidate_token = auth_payload.get("token")
            else:
                logger.warning("[CandidateWS] Invalid initial message format (expected {type: 'authenticate'})")
                await websocket.close(code=4001, reason="Invalid authentication payload")
                return
        except asyncio.TimeoutError:
            logger.warning("[CandidateWS] Authentication timed out waiting for first auth message")
            await websocket.close(code=4001, reason="Authentication timed out")
            return
        except Exception as ex:
            logger.warning(f"[CandidateWS] Error parsing auth payload: {ex}")
            await websocket.close(code=4001, reason="Invalid authentication payload")
            return

    if not candidate_token or not isinstance(candidate_token, str):
        logger.warning("[CandidateWS] Missing candidate authentication token")
        await websocket.close(code=4001, reason="Missing candidate authentication token")
        return

    auth_res = await TechnicalSessionService.validate_candidate_token(candidate_token)
    if not auth_res.get("valid"):
        status_val = auth_res.get("status", "INVALID")
        status_code = 4003 if status_val in ("EXPIRED", "REVOKED", "INELIGIBLE") else 4001
        logger.warning(f"[CandidateWS] Candidate token validation failed (status={status_val})")
        await websocket.close(code=status_code, reason=auth_res.get("detail", "Invalid candidate access token"))
        return

    session_id = auth_res.get("session_id")
    await technical_ws_manager.register_candidate(session_id, websocket)

    try:
        # Immediately push active question and session status upon connection
        init_payload = {
            "type": "technical_coding.session_state",
            "session_id": session_id,
            "data": {
                "status": auth_res.get("status"),
                "question": auth_res.get("question"),
                "duration_minutes": auth_res.get("duration_minutes"),
                "started_at": auth_res.get("started_at"),
            },
        }
        await websocket.send_text(json.dumps(init_payload))

        while True:
            # Keep-alive heartbeat / ping handler
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    except Exception as ex:
        logger.debug(f"[CandidateWS] Exception: {ex}")
    finally:
        await technical_ws_manager.unregister_candidate(session_id, websocket)


@router.post("/{session_id}/finalize")
async def finalize_copilot_report(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.LIFECYCLE_CONTROLS, session_id=session_id)
    # 1. Always check PostgreSQL first for an already persisted final_report
    db_session = None
    try:
        db_session = await repo.load_session(session_id)
        rep = db_session.get("final_report")
        if rep and isinstance(rep, dict) and rep.get("is_finalized") is True:
            logger.info(f"Returning already finalized report from DB for session {session_id} (zero LLM calls)")
            if session_id in active_sessions:
                active_sessions[session_id]["is_active"] = False
                active_sessions[session_id]["final_report"] = rep
                active_sessions[session_id]["report_ready"] = True
                active_sessions[session_id]["report_status"] = "ready"
                active_sessions[session_id]["session_state"] = "REPORT_READY"
                active_sessions[session_id]["status"] = "Service Disconnected"
            return rep
    except FileNotFoundError:
        pass

    # 2. Check active memory
    if session_id in active_sessions:
        sess = active_sessions[session_id]

        # Idempotency check: if report already finalized for active session, return it
        rep = sess.get("final_report")
        if rep and isinstance(rep, dict) and rep.get("is_finalized") is True:
            logger.info(f"Returning already finalized report for active session {session_id}")
            sess["is_active"] = False
            sess["report_ready"] = True
            sess["report_status"] = "ready"
            sess["session_state"] = "REPORT_READY"
            sess["status"] = "Service Disconnected"
            return rep

        engine = sess["engine"]

        # Capture and commit any pending speech/turns from aggregators before terminating bot
        try:
            turn_agg = sess.get("turn_aggregator")
            logical_agg = sess.get("logical_aggregator")
            if turn_agg and logical_agg:
                flushed_seqs = turn_agg.finalize_all_pending()
                for s_list in flushed_seqs.values():
                    for fseq in s_list:
                        turns = logical_agg.process_finalized_sequence(fseq)
                        for t in turns:
                            await engine.add_message(
                                speaker=t.speaker_name,
                                text=t.text,
                                source="teams_native",
                                allow_merge=False,
                                turn_id=t.logical_turn_id,
                                is_final=True
                            )
                final_turns = logical_agg.flush()
                for t in final_turns:
                    await engine.add_message(
                        speaker=t.speaker_name,
                        text=t.text,
                        source="teams_native",
                        allow_merge=False,
                        turn_id=t.logical_turn_id,
                        is_final=True
                    )
                sess["transcript"] = engine.get_transcript()
        except Exception as flush_err:
            logger.warning(f"[Finalize] Error flushing pending turns before bot termination: {flush_err}")

        # Stop native monitor task as part of finalize endpoint execution
        stop_native_monitor(sess, session_id, reason="session_finalize_endpoint")

        # Safely terminate bot process now that caption buffers are flushed
        bot_process = sess.get("bot_process")
        if bot_process and bot_process.poll() is None:
            logger.info(f"[TeamsBot] Terminating bot process for session {session_id} on finalize (PID: {bot_process.pid})")
            try:
                bot_process.terminate()
            except Exception:
                pass
        sess["bot_process"] = None
        await _safe_finalize_duration(repo, session_id)

        sess["session_state"] = "GENERATING_REPORT"
        sess["report_status"] = "generating"
        res = await engine.finalize_report()
        if res and res.get("is_finalized"):
            sess["is_active"] = False
            sess["final_report"] = res
            sess["report_ready"] = True
            sess["report_status"] = "ready"
            sess["session_state"] = "REPORT_READY"
            sess["status"] = "Service Disconnected"
            sess["report_error"] = None
            try:
                await repo.save_session(session_id, {
                    "final_report": res,
                    "status": "Service Disconnected",
                    "service_off": True,
                    "transcript": engine.get_transcript(),
                    "report_ready": True
                })
            except Exception as se:
                logger.debug(f"[Finalize] Save report notice: {se}")
        else:
            sess["report_ready"] = False
            sess["report_status"] = "failed"
            sess["report_error"] = "Final report generation failed."
        return res
    else:
        if not db_session:
            raise HTTPException(status_code=404, detail="Session not found")

        engine = CopilotSessionEngine(
            session_id,
            repo,
            db_session.get("transcript", []),
            jd=db_session.get("jd", ""),
            resume=db_session.get("resume", ""),
            custom_prompt=db_session.get("custom_prompt", ""),
            confirmed_qa_pairs=db_session.get("confirmed_qa_pairs", [])
        )
        res = await engine.finalize_report()
        return res



class JoinMeetingRequest(BaseModel):
    meeting_url: str
    bot_role: Literal["observer", "interviewer"] = "observer"
    bot_name: str = "Appzlogic Observer"

@router.post("/{session_id}/join-meeting")
async def join_meeting(
    session_id: str,
    req: JoinMeetingRequest,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    """
    Spawns the Playwright Teams Bot from the Copilot Service.
    The bot joins the Teams meeting and streams audio to the copilot WebSocket.
    """
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.LIFECYCLE_CONTROLS, session_id=session_id)
    validated_meeting_url = validate_meeting_url(req.meeting_url)
    import os
    import sys
    import subprocess
    import threading
    import httpx

    browser_url = os.getenv("BROWSER_SERVICE_URL", os.getenv("BROWSER_URL", "http://browser-service:8002"))
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{browser_url}/join-meeting",
                json={
                    "session_id": session_id,
                    "meeting_url": validated_meeting_url,
                    "bot_role": req.bot_role,
                    "bot_name": req.bot_name
                },
                headers=get_internal_service_headers(),
            )
            if resp.status_code == 200:
                logger.info(f"[TeamsBot] Successfully delegated bot spawning to browser-service at {browser_url}")
                return resp.json()
            else:
                logger.error(f"[TeamsBot] Browser service at {browser_url} returned error status {resp.status_code}: {resp.text}")
                if session_id in active_sessions:
                    active_sessions[session_id]["status"] = f"Failed to join meeting: browser-service error ({resp.status_code})"
                raise HTTPException(
                    status_code=502,
                    detail=f"Browser service returned error {resp.status_code}: {resp.text}"
                )
    except HTTPException:
        raise
    except Exception as err:
        logger.error(f"[TeamsBot] Could not contact browser-service at {browser_url} ({err}). Browser service is unavailable.")
        if session_id in active_sessions:
            active_sessions[session_id]["status"] = "Failed to join meeting: browser-service unavailable"
        raise HTTPException(
            status_code=503,
            detail=f"Browser service is unavailable at {browser_url} ({err}). Cannot join meeting."
        )


class NativeCaptionEventRequest(BaseModel):
    event_type: str = "native_caption"
    session_id: Optional[str] = None
    event_id: Optional[str] = None
    speaker_name: Optional[str] = "Unknown"
    text: str
    detected_at: Optional[str] = None
    source: str = "teams_native"
    is_final: Optional[bool] = None
    finality: Optional[str] = "unknown"
    caption_sequence: Optional[int] = None
    dom_action: Optional[str] = "updated"


@router.post("/{session_id}/native-captions")
async def post_native_caption(
    session_id: str,
    req: NativeCaptionEventRequest,
    internal_token: Optional[str] = Query(None),
    x_internal_service_token: Optional[str] = Header(None, alias="X-Internal-Service-Token"),
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions)
):
    """
    HTTP REST fallback endpoint for Teams Native Live Caption transport.
    Requires either X-Internal-Service-Token header or session-scoped internal_token HMAC.
    """
    import uuid
    import json
    import hmac as _hmac
    from services.auth.src.internal_auth import get_internal_service_token

    safe_sid = validate_strict_uuid(session_id)
    expected_svc = get_internal_service_token()
    has_svc_header = bool(expected_svc and x_internal_service_token and _hmac.compare_digest(x_internal_service_token.strip(), expected_svc))
    has_ws_hmac = verify_internal_ws_token(internal_token, session_id=safe_sid, mode="native_captions")
    if not has_svc_header and not has_ws_hmac:
        raise HTTPException(status_code=401, detail="Invalid or missing internal authentication token.")

    # Guard against inactive, completed, or Service Off sessions
    sess = active_sessions.get(safe_sid)
    is_service_off = os.path.exists(os.path.join("interviews", safe_sid, "service_off.flag"))
    if sess:
        is_service_off = is_service_off or sess.get("service_off", False)
        is_completed = bool(sess.get("final_report")) or (sess.get("is_active") is False)
    else:
        is_completed = is_service_off

    if is_service_off or is_completed:
        raise HTTPException(
            status_code=403 if is_service_off else 400,
            detail="Session is inactive or marked Service Off. Native caption rejected."
        )

    text = req.text.strip() if req.text else ""
    if not text:
        return {"status": "skipped", "reason": "empty_text"}

    raw_speaker = (req.speaker_name or "").strip() or "Unknown"
    detected_at_str = req.detected_at
    received_at_dt = datetime.datetime.now(datetime.timezone.utc)
    received_at_str = received_at_dt.isoformat()

    latency_ms = None
    if detected_at_str:
        try:
            detected_dt = datetime.datetime.fromisoformat(detected_at_str.replace("Z", "+00:00"))
            latency_ms = max(0.0, (received_at_dt - detected_dt).total_seconds() * 1000.0)
        except Exception:
            pass

    event_record = {
        "event_type": "native_caption",
        "session_id": session_id,
        "event_id": req.event_id or str(uuid.uuid4()),
        "speaker_name": raw_speaker,
        "text": text,
        "detected_at": detected_at_str or received_at_str,
        "received_at": received_at_str,
        "latency_ms": round(latency_ms, 2) if latency_ms is not None else None,
        "source": "teams_native",
        "is_final": req.is_final,
        "finality": req.finality or "unknown",
        "caption_sequence": req.caption_sequence,
        "dom_action": req.dom_action or "updated",
    }

    if sess:
        sess["bot_joined"] = True
        sess["caption_socket_connected"] = True
        sess["first_caption_received"] = True
        now_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()
        sess["last_caption_time"] = now_ts
        if "first_caption_timestamp" not in sess or sess["first_caption_timestamp"] is None:
            sess["first_caption_timestamp"] = now_ts
        sess["caption_count"] = sess.get("caption_count", 0) + 1
        if not isinstance(sess.get("unique_speakers"), set):
            sess["unique_speakers"] = set(sess.get("unique_speakers") or [])
        if raw_speaker and raw_speaker.lower() != "unknown":
            sess["unique_speakers"].add(raw_speaker)
        sess["unique_speakers_detected"] = len(sess["unique_speakers"])
        sess.setdefault("native_captions", []).append(event_record)
        logical_agg = sess.get("logical_aggregator")
        eng = sess.get("engine")
        if logical_agg and eng:
            active_prog = logical_agg.update_interim_text(
                sequence_id=req.caption_sequence,
                speaker_name=raw_speaker,
                text=text,
                current_time=detected_dt if detected_at_str else received_at_dt
            )
            if active_prog:
                logger.info(
                    f"[Transcript] Progressive Turn Emitted: session_id={session_id}, speaker='{active_prog.speaker_name}', "
                    f"sequence_id={req.caption_sequence}, turn_id={active_prog.logical_turn_id}, timestamp='{received_at_str}'"
                )
                async def _dispatch_prog(t=active_prog):
                    prog_msg = await eng.add_message(
                        speaker=t.speaker_name,
                        text=t.text,
                        source="teams_native",
                        allow_merge=False,
                        turn_id=t.logical_turn_id,
                        is_final=False
                    )
                    sess["transcript"] = eng.get_transcript()
                    sess["has_proven_transcript"] = True
                    if sess.get("engine") and sess["engine"].on_update_callback:
                        await sess["engine"].on_update_callback(prog_msg, is_final=False)
                    logger.info(
                        f"[Transcript] Interim Broadcast Sent: session_id={session_id}, speaker='{t.speaker_name}', "
                        f"turn_id={t.logical_turn_id}, text='{t.text}'"
                    )
                import asyncio
                asyncio.create_task(_dispatch_prog())

        readiness = compute_readiness(sess)
        if readiness["readiness_confirmed"]:
            sess["readiness_confirmed"] = True

        aggregator = sess.get("turn_aggregator")
        if aggregator:
            try:
                newly_fin = aggregator.process_raw_event(event_record)
                disp_ids = sess.get("dispatched_seq_ids")
                if logical_agg and eng and disp_ids is not None:
                    for strat in ("strategy_c_quiescence_1500ms", "strategy_b_dom_removal"):
                        for fseq in newly_fin.get(strat, []):
                            if fseq.sequence_id not in disp_ids:
                                disp_ids.add(fseq.sequence_id)
                                completed_turns = logical_agg.process_finalized_sequence(fseq)
                                for turn in completed_turns:
                                    import asyncio
                                    import time as _time
                                    logger.info(
                                        f"[Transcript] Final Turn Replaced Interim: session_id={session_id}, speaker='{turn.speaker_name}', "
                                        f"turn_id={turn.logical_turn_id}, text='{turn.text}'"
                                    )
                                    async def _dispatch_turn(t=turn):
                                        last_msg = await eng.add_message(
                                            speaker=t.speaker_name,
                                            text=t.text,
                                            source="teams_native",
                                            allow_merge=False,
                                            turn_id=t.logical_turn_id,
                                            is_final=True
                                        )
                                        sess["transcript"] = eng.get_transcript()
                                        sess["last_speech_time"] = _time.time()
                                        sess["has_proven_transcript"] = True
                                        if sess.get("engine") and sess["engine"].on_update_callback:
                                            await sess["engine"].on_update_callback(last_msg, is_final=True)
                                    asyncio.create_task(_dispatch_turn())
            except Exception as agg_err:
                logger.warning(f"[NativeHTTP] Error processing event in turn_aggregator: {agg_err}")

        for sub_ws in list(sess.get("native_caption_websockets", set())):
            try:
                import asyncio
                asyncio.create_task(sub_ws.send_text(json.dumps(event_record)))
            except Exception:
                pass

    session_dir = os.path.join("interviews", session_id)
    os.makedirs(session_dir, exist_ok=True)
    captions_file_path = os.path.join(session_dir, "native_captions.jsonl")
    with open(captions_file_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event_record) + "\n")

    poc_dir = os.path.join("interviews", "phase2i_poc")
    os.makedirs(poc_dir, exist_ok=True)
    with open(os.path.join(poc_dir, "native_captions.jsonl"), "a", encoding="utf-8") as pf:
        pf.write(json.dumps(event_record) + "\n")

    lat_disp = f"{latency_ms:.1f}ms" if latency_ms is not None else "N/A"
    logger.info(
        f"[TEAMS_NATIVE_HTTP] speaker='{raw_speaker}' text='{text}' "
        f"seq={req.caption_sequence} detected_at='{detected_at_str}' received_at='{received_at_str}' latency={lat_disp}"
    )

    return {"status": "recorded", "event_id": event_record["event_id"]}

