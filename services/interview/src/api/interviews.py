import os
import datetime
import asyncio
import wave
import sys
import io
import struct
import math
from typing import Dict, Any, Optional, List
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, Depends, UploadFile, File, Request, Query
from fastapi.responses import FileResponse
from services.interview.src.parsers.factory import DocumentParserFactory
from pydantic import BaseModel
from loguru import logger

from services.interview.src.core.config import Settings
from services.interview.src.prompts.interview_prompt import InterviewPromptBuilder
from services.interview.src.pipeline.builder import LocalPipecatPipelineBuilder
from pipecat.workers.runner import WorkerRunner
from pipecat.frames.frames import LLMRunFrame

from services.interview.src.api.deps import (
    get_repo,
    get_active_sessions,
    get_repo_ws,
    get_active_sessions_ws
)
from services.auth.src.deps import get_current_user
from services.auth.src.internal_auth import (
    get_internal_service_headers,
    validate_meeting_url,
    validate_strict_uuid,
    verify_internal_ws_token,
)
from services.auth.src.models.user import UserModel
from services.copilot.src.auth import (
    SessionPermission,
    WebSocketTicketError,
    authorize_session_access,
    resolve_session_record,
    ws_ticket_manager,
)
from services.interview.src.api.analytics import parse_analytics_date_boundaries

router = APIRouter(prefix="/api")

def _session_in_date_range(sess_dict: dict, start_dt: Optional[datetime.datetime], end_dt: Optional[datetime.datetime]) -> bool:
    """Checks whether a session falls into timezone-aware half-open interval [start_dt, end_dt)."""
    if not start_dt or not end_dt:
        return True
    raw_ts = sess_dict.get("meeting_started_at") or sess_dict.get("timestamp")
    if not raw_ts:
        return True
    try:
        if isinstance(raw_ts, datetime.datetime):
            dt = raw_ts if raw_ts.tzinfo else raw_ts.replace(tzinfo=datetime.timezone.utc)
        else:
            dt = datetime.datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
        return start_dt <= dt.astimezone(datetime.timezone.utc) < end_dt
    except Exception:
        return True

def classify_speaker_role(text: str, raw_spk: Optional[str], speaker_map: dict) -> str:
    """Hybrid role classifier: combines high-speed linguistic patterns with Deepgram diarization pitch tags."""
    clean_text = text.strip().lower()
    
    # Candidate linguistic markers (Overrides pitch misclassifications)
    candidate_starters = (
        "sir", "my name", "i am", "i have", "we visited", "in my", "my nanaji",
        "i accompanied", "so basically", "i built", "i worked", "my project"
    )
    if any(clean_text.startswith(starter) for starter in candidate_starters):
        return "Candidate"
        
    # Interviewer question indicators
    question_starters = (
        "tell me", "can you", "could you", "will you", "what is", "how do", 
        "why did", "describe", "where", "who", "when", "please explain"
    )
    if clean_text.endswith("?") or any(clean_text.startswith(q) for q in question_starters):
        return "Interviewer"
        
    # Dynamic Speaker ID Diarization Mapping
    if raw_spk is not None:
        spk_key = str(raw_spk)
        if spk_key not in speaker_map:
            if len(speaker_map) == 0:
                speaker_map[spk_key] = "Candidate"
            elif len(speaker_map) == 1:
                speaker_map[spk_key] = "Interviewer"
            else:
                speaker_map[spk_key] = f"Speaker {len(speaker_map) + 1}"
        return speaker_map[spk_key]
        
    return "Candidate"

@router.post("/interviews/parse-resume")
async def parse_resume(
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
):
    try:
        parser = DocumentParserFactory.get_parser(file.filename)
        file_bytes = await file.read()
        text = parser.parse(file_bytes, file.filename)
        return {"text": text, "filename": file.filename}
    except ValueError as ve:
        logger.error(f"Unsupported file format for parsing: {ve}")
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"Failed to parse resume: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to parse resume: {e}")

class StartSessionRequest(BaseModel):
    jd: str
    resume: str
    custom_prompt: str = ""
    resume_filename: str = "resume.txt"
    resume_base64: str = ""
    meeting_url: str = ""
    interviewer: Optional[str] = None
    candidate_name: Optional[str] = None

@router.post("/interviews/start")
async def start_interview(
    req: StartSessionRequest,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    validated_meeting_url = ""
    if req.meeting_url and req.meeting_url.strip():
        validated_meeting_url = validate_meeting_url(req.meeting_url)

    try:
        session_id = await repo.create_session(
            jd=req.jd,
            resume=req.resume,
            custom_prompt=req.custom_prompt,
            resume_filename=req.resume_filename,
            resume_base64=req.resume_base64,
            user_id=current_user.id if current_user else None,
            organizer_email=current_user.email if current_user else None,
            interviewer=req.interviewer or None,
            candidate_name=req.candidate_name or None,
        )
    except Exception as e:
        logger.error(f"Failed to create session folder: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to create session folder: {e}")
        
    active_sessions[session_id] = {
        "status": "Connecting to audio stream...",
        "transcript": [],
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "user_id": str(current_user.id) if current_user else None,
        "organizer_email": current_user.email if current_user else None,
        "organizer": current_user.email if current_user else None,
        "interviewer": req.interviewer or None,
        "candidate_name": req.candidate_name or None,
        "jd": req.jd,
        "resume": req.resume,
        "custom_prompt": req.custom_prompt,
        "is_active": True,
        "worker": None,
        "meeting_url": req.meeting_url
    }

    # If meeting URL is provided, launch observer bot directly via Browser Service
    if validated_meeting_url:
        async def _spawn_interview_browser_bot():
            try:
                import httpx
                browser_url = os.getenv("BROWSER_SERVICE_URL", os.getenv("BROWSER_URL", "http://browser-service:8002"))
                async with httpx.AsyncClient(timeout=60.0) as client:
                    resp = await client.post(
                        f"{browser_url}/join-meeting",
                        json={
                            "session_id": session_id,
                            "meeting_url": validated_meeting_url,
                            "bot_role": "observer",
                            "bot_name": "Appz Meeting Observer"
                        },
                        headers=get_internal_service_headers(),
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    logger.info(f"[MeetingObserverBot] Browser service spawned observer bot: PID={data.get('pid')}")
            except Exception as e:
                logger.error(f"[MeetingObserverBot] Failed to request browser service to spawn bot: {type(e).__name__}: {e}")

        asyncio.create_task(_spawn_interview_browser_bot())
        active_sessions[session_id]["status"] = "Observer joining meeting..."

    return {"session_id": session_id, "status": active_sessions[session_id]["status"]}

@router.post("/interviews/{session_id}/ws-ticket")
async def issue_interview_ws_ticket(
    session_id: str,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    safe_sid = validate_strict_uuid(session_id)
    sess_rec = await resolve_session_record(safe_sid, active_sessions=active_sessions, repo=repo)
    access = await authorize_session_access(
        current_user,
        sess_rec,
        SessionPermission.VIEW_INTERVIEW,
        session_id=safe_sid,
    )
    ticket, ttl = ws_ticket_manager.issue_ticket(
        user_id=str(current_user.id),
        session_id=safe_sid,
        effective_role=access.effective_role,
    )
    return {"ticket": ticket, "expires_in": ttl, "session_id": safe_sid, "role": access.effective_role}


@router.websocket("/ws/interview/{session_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    session_id: str,
    repo=Depends(get_repo_ws),
    active_sessions=Depends(get_active_sessions_ws)
):
    mode = websocket.query_params.get("mode", "")
    raw_ticket = websocket.query_params.get("ticket")
    raw_internal = websocket.query_params.get("internal_token")

    if mode == "observer":
        if not verify_internal_ws_token(raw_internal, session_id=session_id, mode="observer"):
            try:
                ws_ticket_manager.consume_ticket(raw_ticket, session_id=session_id)
            except WebSocketTicketError:
                logger.warning(f"[Mia][{session_id}] Rejected unauthenticated observer WebSocket")
                await websocket.close(code=1008, reason="Unauthorized")
                return
    else:
        try:
            ws_ticket_manager.consume_ticket(raw_ticket, session_id=session_id)
        except WebSocketTicketError as te:
            logger.warning(f"[Mia][{session_id}] Rejected unauthenticated interview WebSocket: {te}")
            await websocket.close(code=1008, reason="Unauthorized")
            return

    try:
        await websocket.accept()
        logger.info(f"[Mia][{session_id}] WebSocket connected.")
        
        if session_id not in active_sessions:
            try:
                db_sess = await repo.load_session(session_id)
            except Exception:
                db_sess = {}
            active_sessions[session_id] = {
                "status": "Initializing...",
                "transcript": db_sess.get("transcript", []),
                "timestamp": db_sess.get("timestamp") or datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "jd": db_sess.get("jd") or "Senior Python Developer\nRequirements:\nPython, FastAPI, REST APIs, PostgreSQL, Docker, Async programming",
                "resume": db_sess.get("resume") or "Candidate has 3 years of Python backend development experience.",
                "custom_prompt": db_sess.get("custom_prompt", ""),
                "is_active": True,
                "worker": None
            }
            
        sess = active_sessions[session_id]
        sess["is_active"] = True
        sess["status"] = "Microphone online! Say 'Hello' to start."
        
        prompt_builder = InterviewPromptBuilder()
        system_instruction = prompt_builder.build_system_instruction(
            sess["jd"], 
            sess["resume"], 
            sess["custom_prompt"]
        )

        def make_transcript_callback(sid):
            async def callback(entry):
                if sid in active_sessions:
                    active_sessions[sid]["transcript"].append(entry)
                    await repo.save_session(
                        sid,
                        {
                            "session_id": sid,
                            "timestamp": active_sessions[sid]["timestamp"],
                            "jd": active_sessions[sid]["jd"],
                            "resume": active_sessions[sid]["resume"],
                            "custom_prompt": active_sessions[sid]["custom_prompt"],
                            "transcript": active_sessions[sid]["transcript"]
                        }
                    )
                    
                    # Dynamic AI Copilot Observer Pipeline Integration
                    try:
                        copilot_sessions = getattr(websocket.app.state, "copilot_sessions", None)
                        if copilot_sessions and sid in copilot_sessions:
                            copilot_sess = copilot_sessions[sid]
                            engine = copilot_sess.get("engine")
                            if engine:
                                speaker_map = copilot_sess.setdefault("speaker_map", {})
                                raw_spk = entry.get("speaker")
                                text_content = entry.get("text", "")
                                
                                speaker = classify_speaker_role(text_content, raw_spk, speaker_map)
                                logger.info(f"[CopilotObserver] Forwarding segment ({speaker}): {text_content}")
                                
                                copilot_ws = copilot_sess.get("websocket")
                                
                                # Add statement to active Copilot engine memory (returns INSTANTLY <5ms)
                                last_msg = await engine.add_message(speaker, text_content, websocket=copilot_ws)
                                
                                # Broadcast instant transcript update frame to dashboard WS client (<5ms)
                                if copilot_ws:
                                    try:
                                        await copilot_ws.send_json({
                                            "type": "copilot_update",
                                            "session_id": sid,
                                            "last_message": last_msg,
                                            "transcript": engine.get_transcript(),
                                            "intelligence": engine.get_intelligence(),
                                            "assistance": engine.get_assistance()
                                        })
                                    except Exception as ws_err:
                                        logger.debug(f"Instant WS broadcast error: {ws_err}")
                    except Exception as e:
                        logger.error(f"[CopilotObserver] Failed to forward segment to Copilot engine: {e}")
            return callback
            
        mode = websocket.query_params.get("mode")
        is_observer = (mode == "observer")
        simulate = websocket.query_params.get("simulate")
        is_simulation = (simulate == "true")
        
        pipeline_builder = LocalPipecatPipelineBuilder(Settings.DEEPGRAM_API_KEY, Settings.DEEPSEEK_API_KEY)
        _, _, worker = pipeline_builder.build_pipeline(
            system_instruction=system_instruction,
            session_id=session_id,
            transcript_callback=make_transcript_callback(session_id),
            websocket=websocket,
            is_observer=is_observer,
            is_simulation=is_simulation
        )
        
        sess["worker"] = worker
        
        runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
        await runner.add_workers(worker)
        if not is_observer:
            logger.info(f"[MIA GREETING] started for session {session_id}")
            logger.info(f"[Mia][{session_id}] Triggering initial greeting: Queuing LLMRunFrame")
            await worker.queue_frames([LLMRunFrame()])
        
        simulation_task = None
        if is_simulation:
            simulation_task = asyncio.create_task(simulate_audio_playback(session_id, worker, websocket))
        
        if is_observer:
            sess["status"] = "Teams Observer Copilot connected and listening..."
        else:
            sess["status"] = "Interview started! Say hello to the interviewer."
        await runner.run()
    except WebSocketDisconnect:
        logger.info(f"[Mia][{session_id}] WebSocket client disconnected.")
        if "sess" in locals() and sess:
            sess["is_active"] = False
            sess["status"] = "Client Disconnected."
    except Exception as e:
        logger.error(f"[Mia][{session_id}] Error in WebSocket endpoint: {e}", exc_info=True)
        if "sess" in locals() and sess:
            sess["status"] = f"Error: {e}"
            sess["is_active"] = False
        sess["status"] = "Mock Interview Stopped."
        await repo.save_session(
            session_id,
            {
                "session_id": session_id,
                "timestamp": sess["timestamp"],
                "jd": sess["jd"],
                "resume": sess["resume"],
                "custom_prompt": sess["custom_prompt"],
                "transcript": sess["transcript"]
            }
        )
        logger.info(f"Session {session_id} voice execution finished.")

@router.post("/interviews/{session_id}/stop")
async def stop_interview(
    session_id: str,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    if session_id not in active_sessions:
        raise HTTPException(status_code=404, detail="Session not found.")
        
    sess = active_sessions[session_id]
    await authorize_session_access(current_user, sess, SessionPermission.STOP_INTERVIEW, session_id=session_id)
    sess["is_active"] = False
    sess["status"] = "Interview Completed and Saved."
    
    if sess["worker"] is not None:
        try:
            await sess["worker"].cancel()
        except Exception as e:
            logger.warning(f"Failed to cancel pipeline worker: {e}")

    # Terminate local bot process if present
    bot_process = sess.get("bot_process")
    if bot_process and bot_process.poll() is None:
        try:
            bot_process.terminate()
        except Exception:
            pass
        sess["bot_process"] = None

    # Request Browser service to stop the meeting bot if running
    try:
        import httpx
        browser_url = os.getenv("BROWSER_SERVICE_URL", os.getenv("BROWSER_URL", "http://browser-service:8002"))
        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(f"{browser_url}/stop-meeting", json={"session_id": session_id})
    except Exception as e:
        logger.debug(f"[MiaBot] Stop notification to Browser service skipped/error: {e}")
            
    await repo.save_session(
        session_id,
        {
            "session_id": session_id,
            "timestamp": sess["timestamp"],
            "jd": sess["jd"],
            "resume": sess["resume"],
            "custom_prompt": sess["custom_prompt"],
            "transcript": sess["transcript"]
        }
    )
    
    return {"status": "Stopped"}

class UpdatePromptRequest(BaseModel):
    custom_prompt: str

@router.patch("/interviews/{session_id}/prompt")
async def update_interview_prompt(
    session_id: str,
    req: UpdatePromptRequest,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.EDIT_PROMPT, session_id=session_id)
    if session_id in active_sessions:
        sess = active_sessions[session_id]
        sess["custom_prompt"] = req.custom_prompt
        await repo.save_session(
            session_id,
            {
                "session_id": session_id,
                "timestamp": sess["timestamp"],
                "jd": sess["jd"],
                "resume": sess["resume"],
                "custom_prompt": sess["custom_prompt"],
                "transcript": sess["transcript"]
            }
        )
        logger.info(f"Updated custom prompt for session {session_id}")
        return {"status": "success", "session_id": session_id, "custom_prompt": req.custom_prompt}
    try:
        data = await repo.load_session(session_id)
        data["custom_prompt"] = req.custom_prompt
        await repo.save_session(session_id, data)
        return {"status": "success", "session_id": session_id, "custom_prompt": req.custom_prompt}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Session not found.")

@router.get("/interviews/{session_id}/status")
async def get_session_status(
    session_id: str,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    sess_rec = await resolve_session_record(session_id, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.VIEW_INTERVIEW, session_id=session_id)
    if session_id in active_sessions:
        sess = active_sessions[session_id]
        return {
            "session_id": session_id,
            "is_active": sess["is_active"],
            "status": sess["status"],
            "transcript": sess["transcript"],
            "custom_prompt": sess.get("custom_prompt", "")
        }
    try:
        data = await repo.load_session(session_id)
        return {
            "session_id": session_id,
            "is_active": False,
            "status": "Mock Interview Stopped.",
            "transcript": data.get("transcript", []),
            "custom_prompt": data.get("custom_prompt", "")
        }
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Session not found.")

def is_valid_human_name(name: Optional[str]) -> bool:
    if not name:
        return False
    s = name.strip()
    if not s or s.isdigit():
        return False
    lower = s.lower()
    if lower in {
        "appz meeting observer", "mia", "mia (ai)", "appz interviewer",
        "observer", "system", "candidate", "unknown", "user",
        "bot", "assistant", "none", "null"
    }:
        return False
    if lower.startswith("speaker") or lower.startswith("channel"):
        return False
    return True

def resolve_actual_interviewer(rec: dict) -> Optional[str]:
    """
    Extracts the actual name of the person who took the interview.
    Prioritizes:
    1. Explicit human interviewer name if set on session.
    2. Speaker names marked with speaker_role == 'interviewer' in transcript.
    3. Human speaker in transcript that is not the candidate.
    4. Literal 'Interviewer' if no specific name was captured.
    Never returns observer bot names or numeric channel IDs.
    """
    stored = rec.get("interviewer")
    if stored and is_valid_human_name(stored):
        return stored.strip()

    transcript = rec.get("transcript") or []
    if not isinstance(transcript, list) or len(transcript) == 0:
        return None

    cand_name = rec.get("candidate_name")

    # 1. Search for speakers tagged as interviewer
    interviewers = []
    seen = set()
    for t in transcript:
        if not isinstance(t, dict):
            continue
        role = (t.get("speaker_role") or t.get("role") or "").lower()
        spk = (t.get("speaker") or t.get("speaker_name") or "").strip()
        if not is_valid_human_name(spk):
            continue
        if cand_name and spk.lower() == cand_name.lower():
            continue
        if role in ("interviewer", "assistant"):
            if spk not in seen:
                seen.add(spk)
                interviewers.append(spk)

    if interviewers:
        return ", ".join(interviewers)

    # 2. Search for any non-candidate human speakers
    for t in transcript:
        if not isinstance(t, dict):
            continue
        spk = (t.get("speaker") or t.get("speaker_name") or "").strip()
        if not is_valid_human_name(spk):
            continue
        if cand_name and spk.lower() == cand_name.lower():
            continue
        role = (t.get("speaker_role") or t.get("role") or "").lower()
        if role != "candidate" and spk not in seen:
            seen.add(spk)
            interviewers.append(spk)

    if interviewers:
        return ", ".join(interviewers)

    # 3. Check for literal 'Interviewer' label
    for t in transcript:
        if isinstance(t, dict) and t.get("speaker") == "Interviewer":
            return "Interviewer"

    return None

def is_session_ongoing(session_id: str, rec: dict, active_sessions: dict, copilot_active: dict) -> bool:
    """
    Authoritatively determines whether an interview/copilot session is currently in progress.
    Precedence:
    1. Terminal: Has finalized final_report (in rec or active in-memory session) -> False
    2. Terminal: Has service_off flag on disk or session -> False
    3. Terminal: Explicitly inactive (is_active == False) in runtime state -> False
    4. Process validation: If local bot_process exists but exited (poll() is not None) -> False
    5. Active runtime evidence:
       - Present in active_sessions (interview) with is_active is True, not service_off, worker/bot valid
       - Present in copilot_active with is_active is True, not service_off, no final_report, bot_process valid
    6. Database/persisted sessions without live in-memory runtime activity -> False
    """
    sid = str(session_id)
    # 1. Check final report terminal state (in record or in active sessions)
    final_rep = rec.get("final_report")
    if final_rep and isinstance(final_rep, dict) and final_rep.get("is_finalized") is True:
        return False

    # 2. Check disk service_off flag across default and copilot storage directories
    if os.path.exists(os.path.join(Settings.DEFAULT_STORAGE_DIR, sid, "service_off.flag")) or \
       os.path.exists(os.path.join(Settings.DEFAULT_STORAGE_DIR, "copilots", sid, "service_off.flag")) or \
       os.path.exists(os.path.join("interviews", sid, "service_off.flag")):
        return False

    # 3. Check copilot_active (meeting observer / copilot session)
    if sid in copilot_active:
        cs = copilot_active[sid]
        if cs.get("service_off"):
            return False
        cs_rep = cs.get("final_report")
        if cs_rep and isinstance(cs_rep, dict) and cs_rep.get("is_finalized") is True:
            return False
        # Check bot subprocess if tracked locally: if exited, session is not ongoing
        bot_proc = cs.get("bot_process")
        if bot_proc and bot_proc.poll() is not None:
            return False
        if cs.get("is_active") is True:
            return True

    # 4. Check active_sessions (voice interview pipeline)
    if sid in active_sessions:
        sess = active_sessions[sid]
        if sess.get("service_off"):
            return False
        # Check bot subprocess if tracked locally: if exited, session is not ongoing
        bot_proc = sess.get("bot_process")
        if bot_proc and bot_proc.poll() is not None:
            return False
        if sess.get("is_active") is True:
            return True

    return False


def normalize_iso_timestamp(ts: Any) -> Optional[str]:
    """
    Normalizes any timestamp representation into a clean, timezone-aware ISO 8601 UTC string.
    Ensures safe parsing across SQLite space separators and preserves genuine UTC instants.
    """
    if not ts:
        return None
    if isinstance(ts, datetime.datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=datetime.timezone.utc)
        return ts.astimezone(datetime.timezone.utc).isoformat()
    if isinstance(ts, str):
        s = ts.strip()
        if not s:
            return None
        # Handle space between date and time (e.g. SQLite raw string '2026-10-21 17:40:09.738686+00:00')
        s = s.replace(" ", "T", 1)
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.astimezone(datetime.timezone.utc).isoformat()
        except Exception:
            return s
    return str(ts)


@router.get("/interviews")
async def list_interviews(
    request: Request,
    page: Optional[int] = Query(None, ge=1, description="1-based page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page (default 20, max 100)"),
    offset: Optional[int] = Query(None, ge=0, description="Legacy offset parameter"),
    search: Optional[str] = Query(None, description="Optional search term"),
    preset: Optional[str] = Query(None, description="Preset: today, yesterday, this_week, this_month, all_time, custom"),
    start_date: Optional[str] = Query(None, description="Start date YYYY-MM-DD (custom range)"),
    end_date: Optional[str] = Query(None, description="End date YYYY-MM-DD (custom range)"),
    user_id: Optional[str] = Query(None, description="Target user ID (admin only) or 'all'"),
    timezone: Optional[str] = Query(None, description="Timezone for boundary alignment (default: Asia/Kolkata)"),
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    try:
        # Determine whether caller requested paginated envelope or legacy flat array
        is_paginated = (page is not None) or ("page" in request.query_params)
        target_page = page if page is not None else 1
        page_size = limit if ("limit" in request.query_params or is_paginated) else 100
        actual_offset = (target_page - 1) * page_size if is_paginated else (offset if offset is not None else 0)

        from services.auth.src.roles import is_admin_role
        is_admin = is_admin_role(getattr(current_user, "role", ""))
        user_id_str = str(current_user.id) if current_user and hasattr(current_user, "id") else None
        user_email = getattr(current_user, "email", None)

        # Normalize Query defaults when invoked directly in unit tests without HTTP ASGI runner
        norm_preset = preset if isinstance(preset, str) else None
        norm_start_date = start_date if isinstance(start_date, str) else None
        norm_end_date = end_date if isinstance(end_date, str) else None
        norm_user_id = user_id if isinstance(user_id, str) else None
        norm_timezone = timezone if isinstance(timezone, str) else None

        # Parse date boundaries if preset or custom dates provided
        start_utc, end_utc, applied_preset, resolved_tz, start_display, end_display = parse_analytics_date_boundaries(
            preset=norm_preset,
            start_date=norm_start_date,
            end_date=norm_end_date,
            timezone_str=norm_timezone,
        )

        # RBAC and Target User Resolution
        filter_all_users = False
        target_user_id: Optional[str] = None
        target_user_email: Optional[str] = None

        if not is_admin:
            if norm_user_id and str(norm_user_id).strip().lower() not in (str(user_id_str).lower() if user_id_str else "", "me"):
                raise HTTPException(
                    status_code=403,
                    detail="Access denied: Regular users can only access their own interview sessions.",
                )
            target_user_id = user_id_str
            target_user_email = user_email
        else:
            if norm_user_id:
                uid_param = str(norm_user_id).strip()
                if uid_param.lower() in ("all", "all_users", "*"):
                    filter_all_users = True
                else:
                    target_user = None
                    try:
                        import uuid
                        target_uuid = uuid.UUID(uid_param)
                        target_user = await UserModel.get_or_none(id=target_uuid)
                    except Exception:
                        try:
                            target_user = await UserModel.get_or_none(email=uid_param.lower())
                        except Exception:
                            target_user = None

                    if not target_user:
                        target_user_id = uid_param
                        target_user_email = uid_param
                    else:
                        target_user_id = str(target_user.id)
                        target_user_email = target_user.email
            else:
                filter_all_users = True

        copilot_repo = getattr(request.app.state, "copilot_repo", None)
        if copilot_repo is None:
            try:
                from services.copilot.src.services.repository import CopilotRepository
                copilot_repo = CopilotRepository()
            except Exception as ce:
                logger.warning(f"Could not load CopilotRepository: {ce}")

        copilot_active = getattr(request.app.state, "copilot_sessions", {})

        # Preload active shared session memberships for the target user (1 query, no N+1)
        shared_roles_by_sid: Dict[str, str] = {}
        if not (is_admin and filter_all_users) and target_user_id:
            try:
                from services.copilot.src.models.copilot import InterviewParticipantModel
                p_rows = await InterviewParticipantModel.filter(
                    user_id=str(target_user_id),
                    status="ACTIVE",
                    revoked_at__isnull=True,
                ).values("session_id", "role")
                for pr in p_rows:
                    psid = str(pr.get("session_id") or "")
                    if psid:
                        shared_roles_by_sid[psid] = str(pr.get("role") or "CO_INTERVIEWER")
            except Exception as p_err:
                logger.debug(f"[Discovery] Participant preload notice: {p_err}")

        def _is_owner_record(s_dict: dict) -> bool:
            s_uid = str(s_dict.get("user_id") or "")
            s_email = str(s_dict.get("organizer_email") or s_dict.get("organizer") or "").strip().lower()
            t_uid = str(target_user_id or "")
            t_email = str(target_user_email or "").strip().lower()
            matches_uid = bool(t_uid and s_uid and s_uid == t_uid)
            matches_email = bool(t_email and s_email and s_email == t_email)
            return matches_uid or matches_email

        def _session_matches_user(s_dict: dict) -> bool:
            if is_admin and filter_all_users:
                return True
            if _is_owner_record(s_dict):
                return True
            sid_str = str(s_dict.get("session_id") or "")
            return bool(sid_str and sid_str in shared_roles_by_sid)

        def _annotate_access_metadata(rec: dict, sid_str: str) -> None:
            if _is_owner_record(rec):
                rec["access_role"] = "OWNER"
                rec["is_shared"] = False
            elif sid_str in shared_roles_by_sid:
                role_val = shared_roles_by_sid[sid_str]
                rec["access_role"] = role_val
                rec["is_shared"] = (role_val != "OWNER")
            elif is_admin:
                rec["access_role"] = "ADMIN"
                rec["is_shared"] = False

        def _session_matches_search(s_dict: dict, query_str: str) -> bool:
            q = query_str.lower().strip()
            cand = (s_dict.get("candidate_name") or "").lower()
            interviewer = (s_dict.get("interviewer") or "").lower()
            org = (s_dict.get("organizer_email") or s_dict.get("organizer") or "").lower()
            sid = str(s_dict.get("session_id") or "").lower()
            resume = (s_dict.get("resume") or "").lower()
            jd = (s_dict.get("jd") or "").lower()
            return (q in cand) or (q in interviewer) or (q in org) or (q in sid) or (q in resume) or (q in jd)

        # Check if repository supports unified database-level query pagination
        if hasattr(repo, "query_unified_page") and hasattr(repo, "load_sessions_by_ids"):
            # 1. Collect matching active in-memory sessions
            matching_active: Dict[str, dict] = {}
            for sid, sess in active_sessions.items():
                if not _session_matches_user(sess):
                    continue
                if search and not _session_matches_search(sess, search):
                    continue
                if not _session_in_date_range(sess, start_utc, end_utc):
                    continue
                matching_active[str(sid)] = sess

            for sid, cs in copilot_active.items():
                if not _session_matches_user(cs):
                    continue
                if search and not _session_matches_search(cs, search):
                    continue
                if not _session_in_date_range(cs, start_utc, end_utc):
                    continue
                if str(sid) not in matching_active:
                    matching_active[str(sid)] = cs

            # 2. Check which active sessions are already in DB
            active_sids = list(matching_active.keys())
            existing_in_db = set()
            if active_sids:
                try:
                    from tortoise import Tortoise
                    conn = Tortoise.get_connection("default")
                    dialect = getattr(conn.capabilities, "dialect", "")
                    placeholders = ", ".join(["?"] * len(active_sids))
                    check_sql = f"""
                    SELECT CAST(session_id AS TEXT) AS session_id FROM interview_sessions WHERE CAST(session_id AS TEXT) IN ({placeholders})
                    UNION
                    SELECT CAST(session_id AS TEXT) AS session_id FROM copilot_sessions WHERE CAST(session_id AS TEXT) IN ({placeholders})
                    """
                    if dialect == "postgres":
                        parts = check_sql.split("?")
                        out = []
                        for i, part in enumerate(parts[:-1]):
                            out.append(part)
                            out.append(f"${i+1}")
                        out.append(parts[-1])
                        check_sql = "".join(out)
                    rows = await conn.execute_query_dict(check_sql, active_sids + active_sids)
                    existing_in_db = {str(r["session_id"]) for r in rows}
                except Exception as ex:
                    logger.warning(f"Error checking active sessions in DB: {ex}")

            unpersisted_active = [
                {"session_id": sid, "timestamp": matching_active[sid].get("timestamp"), "src": "memory"}
                for sid in active_sids if sid not in existing_in_db
            ]
            unpersisted_active.sort(key=lambda x: (x.get("timestamp") or "", x["session_id"]), reverse=True)
            k = len(unpersisted_active)

            # 3. Query unified database pagination with LIMIT and OFFSET
            if k == 0:
                total, page_keys = await repo.query_unified_page(
                    user_id=target_user_id,
                    is_admin=is_admin and filter_all_users,
                    organizer_email=target_user_email,
                    search=search,
                    limit=page_size,
                    offset=actual_offset,
                    start_utc=start_utc,
                    end_utc=end_utc,
                )
            else:
                db_total, _ = await repo.query_unified_page(
                    user_id=target_user_id,
                    is_admin=is_admin and filter_all_users,
                    organizer_email=target_user_email,
                    search=search,
                    limit=0,
                    offset=0,
                    start_utc=start_utc,
                    end_utc=end_utc,
                )
                total = db_total + k
                if actual_offset < k:
                    in_mem_slice = unpersisted_active[actual_offset : actual_offset + page_size]
                    needed_db = page_size - len(in_mem_slice)
                    if needed_db > 0:
                        _, db_keys = await repo.query_unified_page(
                            user_id=target_user_id,
                            is_admin=is_admin and filter_all_users,
                            organizer_email=target_user_email,
                            search=search,
                            limit=needed_db,
                            offset=0,
                            start_utc=start_utc,
                            end_utc=end_utc,
                        )
                    else:
                        db_keys = []
                    page_keys = in_mem_slice + db_keys
                else:
                    db_offset = actual_offset - k
                    _, page_keys = await repo.query_unified_page(
                        user_id=target_user_id,
                        is_admin=is_admin and filter_all_users,
                        organizer_email=target_user_email,
                        search=search,
                        limit=page_size,
                        offset=db_offset,
                        start_utc=start_utc,
                        end_utc=end_utc,
                    )

            total_pages = math.ceil(total / page_size) if total > 0 else 0
            page_sids = [str(item["session_id"]) for item in page_keys]


            # 6. Fetch full payloads ONLY for records needed on the current page
            db_int_records = await repo.load_sessions_by_ids(page_sids)
            db_cop_records = {}
            if copilot_repo and hasattr(copilot_repo, "load_sessions_by_ids"):
                try:
                    db_cop_records = await copilot_repo.load_sessions_by_ids(page_sids)
                except Exception as e:
                    logger.warning(f"Failed to load copilot sessions for page: {e}")

            # 7. Merge and enrich the page records in exact sorted order
            page_records = []
            for sid in page_sids:
                rec = None
                if sid in db_int_records:
                    rec = dict(db_int_records[sid])

                # Active voice interview in-memory override
                if sid in active_sessions:
                    sess = active_sessions[sid]
                    if rec is None:
                        rec = {
                            "session_id": sid,
                            "timestamp": sess.get("timestamp"),
                            "user_id": str(sess.get("user_id") or "") or None,
                            "organizer_email": sess.get("organizer_email") or user_email,
                            "organizer": sess.get("organizer_email") or user_email,
                            "interviewer": sess.get("interviewer"),
                            "candidate_name": sess.get("candidate_name"),
                            "jd": sess.get("jd", ""),
                            "resume": sess.get("resume", ""),
                            "custom_prompt": sess.get("custom_prompt", ""),
                            "transcript": sess.get("transcript", [])
                        }
                    else:
                        if sess.get("transcript"):
                            rec["transcript"] = sess["transcript"]
                        if sess.get("timestamp"):
                            rec["timestamp"] = sess["timestamp"]

                # Merge Copilot persisted record
                if sid in db_cop_records:
                    cs = db_cop_records[sid]
                    if rec is None:
                        rec = dict(cs)
                    else:
                        if not rec.get("transcript") and cs.get("transcript"):
                            rec["transcript"] = cs.get("transcript")
                        if not rec.get("final_report") and cs.get("final_report"):
                            rec["final_report"] = cs.get("final_report")
                        if not rec.get("interviewer") and cs.get("interviewer"):
                            rec["interviewer"] = cs.get("interviewer")
                        if not rec.get("organizer_email") and cs.get("organizer_email"):
                            rec["organizer_email"] = cs["organizer_email"]
                            rec["organizer"] = cs["organizer_email"]

                # Active copilot in-memory override
                if sid in copilot_active:
                    active_c = copilot_active[sid]
                    engine = active_c.get("engine")
                    if rec is None:
                        rec = {
                            "session_id": sid,
                            "timestamp": active_c.get("timestamp"),
                            "user_id": str(active_c.get("user_id") or "") or None,
                            "organizer_email": active_c.get("organizer_email") or user_email,
                            "organizer": active_c.get("organizer_email") or user_email,
                            "interviewer": active_c.get("interviewer"),
                            "candidate_name": active_c.get("candidate_name"),
                            "jd": active_c.get("jd", ""),
                            "resume": active_c.get("resume", ""),
                            "custom_prompt": active_c.get("custom_prompt", ""),
                            "transcript": engine.get_transcript() if engine else active_c.get("transcript", []),
                            "final_report": active_c.get("final_report")
                        }
                    else:
                        rec["transcript"] = engine.get_transcript() if engine else active_c.get("transcript", rec.get("transcript", []))
                        if "timestamp" in active_c:
                            rec["timestamp"] = active_c["timestamp"]

                if rec is not None:
                    rec_sid = str(rec.get("session_id") or sid)
                    _annotate_access_metadata(rec, rec_sid)
                    rec["interviewer"] = resolve_actual_interviewer(rec)
                    if not rec.get("organizer_email") and not rec.get("organizer"):
                        rec["organizer_email"] = "admin@voicebot.com" if is_admin else user_email
                        rec["organizer"] = rec["organizer_email"]
                    rec["is_ongoing"] = is_session_ongoing(rec_sid, rec, active_sessions, copilot_active)
                    rec["timestamp"] = normalize_iso_timestamp(rec.get("timestamp"))
                    page_records.append(rec)

            if is_paginated:
                return {
                    "items": page_records,
                    "page": target_page,
                    "limit": page_size,
                    "total": total,
                    "total_pages": total_pages,
                }
            return page_records

        # Fallback for mock repositories or environments without key-based methods
        fetch_limit = (actual_offset + page_size) if page_size else None
        if hasattr(repo, "list_all_sessions"):
            all_int_sessions = await repo.list_all_sessions(
                limit=fetch_limit,
                offset=0,
                user_id=target_user_id,
                is_admin=is_admin and filter_all_users,
                organizer_email=target_user_email,
                search=search
            )
            interview_sessions = [
                s for s in (all_int_sessions or [])
                if _session_matches_user(s)
                and (not search or _session_matches_search(s, search))
                and _session_in_date_range(s, start_utc, end_utc)
            ]
        else:
            session_ids = await repo.list_sessions()
            if fetch_limit:
                session_ids = session_ids[:fetch_limit]
            interview_sessions = []
            for sid in session_ids:
                try:
                    s_rec = await repo.load_session(sid)
                    if _session_matches_user(s_rec):
                        if not search or _session_matches_search(s_rec, search):
                            if _session_in_date_range(s_rec, start_utc, end_utc):
                                interview_sessions.append(s_rec)
                except Exception:
                    pass

        records_by_id: Dict[str, dict] = {
            str(rec.get("session_id")): rec for rec in interview_sessions if rec and rec.get("session_id")
        }

        for sid, sess in active_sessions.items():
            if not _session_matches_user(sess):
                continue
            if search and not _session_matches_search(sess, search):
                continue
            if not _session_in_date_range(sess, start_utc, end_utc):
                continue

            existing_rec = records_by_id.get(str(sid))
            records_by_id[str(sid)] = {
                "session_id": str(sid),
                "timestamp": (existing_rec.get("timestamp") if existing_rec else None) or sess.get("timestamp"),
                "user_id": sess.get("user_id") or None,
                "organizer_email": sess.get("organizer_email") or user_email,
                "organizer": sess.get("organizer_email") or user_email,
                "interviewer": sess.get("interviewer"),
                "candidate_name": sess.get("candidate_name"),
                "jd": sess.get("jd", ""),
                "resume": sess.get("resume", ""),
                "custom_prompt": sess.get("custom_prompt", ""),
                "transcript": sess.get("transcript", [])
            }

        if copilot_repo and hasattr(copilot_repo, "list_sessions"):
            try:
                copilot_sessions = await copilot_repo.list_sessions(
                    limit=fetch_limit,
                    offset=0,
                    user_id=target_user_id,
                    is_admin=is_admin and filter_all_users,
                    organizer_email=target_user_email,
                    search=search
                )
                for cs in (copilot_sessions or []):
                    cs_id = str(cs.get("session_id", ""))
                    if not cs_id:
                        continue
                    if not _session_matches_user(cs):
                        continue
                    if search and not _session_matches_search(cs, search):
                        continue
                    if not _session_in_date_range(cs, start_utc, end_utc):
                        continue

                    # If active in memory, prefer freshest in-memory transcript & timestamp
                    if cs_id in copilot_active:
                        active_c = copilot_active[cs_id]
                        engine = active_c.get("engine")
                        cs["transcript"] = engine.get_transcript() if engine else active_c.get("transcript", cs.get("transcript", []))
                        if not cs.get("timestamp") and "timestamp" in active_c:
                            cs["timestamp"] = active_c["timestamp"]
                    if cs_id not in records_by_id:
                        records_by_id[cs_id] = {
                            "session_id": cs_id,
                            "timestamp": cs.get("timestamp"),
                            "user_id": cs.get("user_id"),
                            "organizer_email": cs.get("organizer_email") or ("admin@voicebot.com" if is_admin else user_email),
                            "organizer": cs.get("organizer") or cs.get("organizer_email") or ("admin@voicebot.com" if is_admin else user_email),
                            "interviewer": cs.get("interviewer"),
                            "candidate_name": cs.get("candidate_name"),
                            "jd": cs.get("jd", ""),
                            "resume": cs.get("resume", ""),
                            "custom_prompt": cs.get("custom_prompt", ""),
                            "transcript": cs.get("transcript", []),
                            "final_report": cs.get("final_report")
                        }
                    else:
                        existing_rec = records_by_id[cs_id]
                        if not existing_rec.get("transcript") and cs.get("transcript"):
                            existing_rec["transcript"] = cs.get("transcript")
                        if not existing_rec.get("final_report") and cs.get("final_report"):
                            existing_rec["final_report"] = cs.get("final_report")
                        if not existing_rec.get("interviewer") and cs.get("interviewer"):
                            existing_rec["interviewer"] = cs.get("interviewer")
                        if not existing_rec.get("organizer_email"):
                            existing_rec["organizer_email"] = cs.get("organizer_email") or ("admin@voicebot.com" if is_admin else user_email)
                            existing_rec["organizer"] = existing_rec["organizer_email"]
            except Exception as c_err:
                logger.warning(f"Failed to list copilot sessions for merge: {c_err}")

        copilot_active = getattr(request.app.state, "copilot_sessions", {})
        # Resolve actual interviewer name, organizer fields, authoritative is_ongoing status, and normalized timestamp for every record
        for rec in records_by_id.values():
            rec_sid = str(rec.get("session_id") or "")
            _annotate_access_metadata(rec, rec_sid)
            rec["interviewer"] = resolve_actual_interviewer(rec)
            if not rec.get("organizer_email") and not rec.get("organizer"):
                rec["organizer_email"] = "admin@voicebot.com" if is_admin else user_email
                rec["organizer"] = rec["organizer_email"]
            rec["is_ongoing"] = is_session_ongoing(rec_sid, rec, active_sessions, copilot_active)
            rec["timestamp"] = normalize_iso_timestamp(rec.get("timestamp"))

        total = len(records_by_id)
        total_pages = math.ceil(total / page_size) if total > 0 else 0

        detailed_records = sorted(
            records_by_id.values(),
            key=lambda x: (x.get("timestamp") or "", str(x.get("session_id") or "")),
            reverse=True
        )
        sliced_records = detailed_records[actual_offset : actual_offset + page_size]

        if is_paginated:
            return {
                "items": sliced_records,
                "page": target_page,
                "limit": page_size,
                "total": total,
                "total_pages": total_pages,
            }
        return sliced_records
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/interviews/{session_id}")
async def get_interview(
    session_id: str,
    request: Request,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    from services.auth.src.roles import is_admin_role
    is_admin = is_admin_role(getattr(current_user, "role", ""))
    user_id_str = str(current_user.id) if current_user else None
    user_email = current_user.email if current_user else None

    session_data = None
    if session_id in active_sessions:
        sess = active_sessions[session_id]
        db_rec = {}
        try:
            db_rec = await repo.load_session(session_id)
        except Exception:
            db_rec = {}
        session_data = {
            "session_id": session_id,
            "timestamp": db_rec.get("timestamp") or sess.get("timestamp"),
            "user_id": sess.get("user_id") or db_rec.get("user_id"),
            "organizer_email": sess.get("organizer_email") or db_rec.get("organizer_email"),
            "organizer": sess.get("organizer") or sess.get("organizer_email") or db_rec.get("organizer"),
            "interviewer": sess.get("interviewer") or db_rec.get("interviewer"),
            "candidate_name": sess.get("candidate_name") or db_rec.get("candidate_name"),
            "jd": sess.get("jd", "") or db_rec.get("jd", ""),
            "resume": sess.get("resume", "") or db_rec.get("resume", ""),
            "custom_prompt": sess.get("custom_prompt", "") or db_rec.get("custom_prompt", ""),
            "transcript": sess.get("transcript", []) or db_rec.get("transcript", []),
            "final_report": sess.get("final_report") or db_rec.get("final_report")
        }
    else:
        try:
            session_data = await repo.load_session(session_id)
        except FileNotFoundError:
            copilot_repo = getattr(request.app.state, "copilot_repo", None)
            if copilot_repo is None:
                try:
                    from services.copilot.src.services.repository import CopilotRepository
                    copilot_repo = CopilotRepository()
                except Exception:
                    copilot_repo = None
            if copilot_repo:
                try:
                    copilot_active = getattr(request.app.state, "copilot_sessions", {})
                    if session_id in copilot_active:
                        sess = copilot_active[session_id]
                        engine = sess.get("engine")
                        db_cs = {}
                        try:
                            db_cs = await copilot_repo.load_session(session_id)
                        except Exception:
                            db_cs = {}
                        session_data = {
                            "session_id": session_id,
                            "timestamp": db_cs.get("timestamp") or sess.get("timestamp"),
                            "user_id": sess.get("user_id") or db_cs.get("user_id"),
                            "organizer_email": sess.get("organizer_email") or db_cs.get("organizer_email"),
                            "organizer": sess.get("organizer") or sess.get("organizer_email") or db_cs.get("organizer"),
                            "interviewer": sess.get("interviewer") or db_cs.get("interviewer"),
                            "candidate_name": sess.get("candidate_name") or db_cs.get("candidate_name"),
                            "jd": sess.get("jd", "") or db_cs.get("jd", ""),
                            "resume": sess.get("resume", "") or db_cs.get("resume", ""),
                            "custom_prompt": sess.get("custom_prompt", "") or db_cs.get("custom_prompt", ""),
                            "transcript": engine.get_transcript() if engine else sess.get("transcript", db_cs.get("transcript", [])),
                            "final_report": sess.get("final_report") or db_cs.get("final_report")
                        }
                    else:
                        cs = await copilot_repo.load_session(session_id)
                        session_data = {
                            "session_id": session_id,
                            "timestamp": cs.get("timestamp"),
                            "user_id": cs.get("user_id"),
                            "organizer_email": cs.get("organizer_email"),
                            "organizer": cs.get("organizer") or cs.get("organizer_email"),
                            "interviewer": cs.get("interviewer"),
                            "candidate_name": cs.get("candidate_name"),
                            "jd": cs.get("jd", ""),
                            "resume": cs.get("resume", ""),
                            "custom_prompt": cs.get("custom_prompt", ""),
                            "transcript": cs.get("transcript", []),
                            "final_report": cs.get("final_report")
                        }
                except FileNotFoundError:
                    pass

    if not session_data:
        raise HTTPException(status_code=404, detail="Session not found.")

    # Centralized RBAC & Participant access check
    await authorize_session_access(current_user, session_data, SessionPermission.VIEW_INTERVIEW, session_id=session_id)

    # Resolve actual interviewer name, authoritative is_ongoing status, and normalized timestamp
    session_data["interviewer"] = resolve_actual_interviewer(session_data)
    copilot_active = getattr(request.app.state, "copilot_sessions", {})
    session_data["is_ongoing"] = is_session_ongoing(session_id, session_data, active_sessions, copilot_active)
    session_data["timestamp"] = normalize_iso_timestamp(session_data.get("timestamp"))
    return session_data

@router.get("/interviews/{session_id}/recording")
async def get_recording(
    session_id: str,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    safe_sid = validate_strict_uuid(session_id)
    sess_rec = await resolve_session_record(safe_sid, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.VIEW_INTERVIEW, session_id=safe_sid)

    directory = os.path.join(Settings.DEFAULT_STORAGE_DIR, safe_sid)
    recording_path = os.path.join(directory, "recording.wav")
    if os.path.exists(recording_path):
        return FileResponse(recording_path, media_type="audio/wav", filename="recording.wav")

    # Fallback to Copilot directory if recording exists under copilots/
    copilot_recording = os.path.join(Settings.DEFAULT_STORAGE_DIR, "copilots", safe_sid, "recording.wav")
    if os.path.exists(copilot_recording):
        return FileResponse(copilot_recording, media_type="audio/wav", filename="recording.wav")

    raise HTTPException(status_code=404, detail="Recording audio not found.")

@router.get("/interviews/{session_id}/resume")
async def get_resume(
    session_id: str,
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    safe_sid = validate_strict_uuid(session_id)
    sess_rec = await resolve_session_record(safe_sid, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.VIEW_INTERVIEW, session_id=safe_sid)

    directory = os.path.join(Settings.DEFAULT_STORAGE_DIR, safe_sid)
    docx_path = os.path.join(directory, "resume.docx")
    pdf_path = os.path.join(directory, "resume.pdf")
    txt_path = os.path.join(directory, "resume.txt")
    
    if os.path.exists(docx_path):
        return FileResponse(docx_path, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", filename="resume.docx")
    elif os.path.exists(pdf_path):
        return FileResponse(pdf_path, media_type="application/pdf", filename="resume.pdf")
    elif os.path.exists(txt_path):
        return FileResponse(txt_path, media_type="text/plain", filename="resume.txt")

    # Fallback to Copilot resume storage: interviews/copilots/{session_id}/...
    copilot_directory = os.path.join(Settings.DEFAULT_STORAGE_DIR, "copilots", safe_sid)
    copilot_docx = os.path.join(copilot_directory, "resume.docx")
    copilot_pdf = os.path.join(copilot_directory, "resume.pdf")
    copilot_txt = os.path.join(copilot_directory, "resume.txt")
    if os.path.exists(copilot_docx):
        return FileResponse(copilot_docx, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", filename="resume.docx")
    elif os.path.exists(copilot_pdf):
        return FileResponse(copilot_pdf, media_type="application/pdf", filename="resume.pdf")
    elif os.path.exists(copilot_txt):
        return FileResponse(copilot_txt, media_type="text/plain", filename="resume.txt")
    else:
        raise HTTPException(status_code=404, detail="Resume file not found.")

async def simulate_audio_playback(session_id: str, worker, websocket: WebSocket = None):
    # Find the wav file in the session directory
    directory = os.path.join(Settings.DEFAULT_STORAGE_DIR, session_id)
    file_path = os.path.join(directory, "uploaded_audio.wav")
    if not os.path.exists(file_path):
        logger.error(f"Simulation failed: file not found at {file_path}")
        return
    
    # Ensure audio file is normalized to 16kHz Mono PCM on the fly
    try:
        with open(file_path, "rb") as f:
            raw_bytes = f.read()
        normalized_bytes = normalize_wav_to_16k_mono(raw_bytes)
        if normalized_bytes != raw_bytes:
            with open(file_path, "wb") as f:
                f.write(normalized_bytes)
            logger.info(f"On-the-fly resampled and updated audio file at {file_path} to 16kHz Mono PCM.")
    except Exception as ne:
        logger.warning(f"Could not pre-check audio normalization: {ne}")

    logger.info(f"Starting audio simulation from {file_path}...")
    try:
        # Give some initial delay for websocket stabilization
        await asyncio.sleep(1.0)
        
        with wave.open(file_path, "rb") as wf:
            # Read 100ms chunks: 16000 * 0.1 = 1600 samples
            # 1600 samples * 2 bytes = 3200 bytes per chunk
            chunk_size = 1600
            
            while True:
                data = wf.readframes(chunk_size)
                if not data:
                    break
                
                from pipecat.frames.frames import InputAudioRawFrame
                frame = InputAudioRawFrame(
                    audio=data,
                    sample_rate=16000,
                    num_channels=1
                )
                await worker.queue_frames([frame])

                # Send raw binary audio bytes to client WebSocket so browser can hear it
                if websocket:
                    try:
                        await websocket.send_bytes(data)
                    except Exception as we:
                        logger.info(f"WebSocket client disconnected, ending audio simulation stream.")
                        break

                await asyncio.sleep(0.1) # 100ms interval
                
        logger.info("Audio simulation complete.")

        # Notify observer client that simulation has finished
        if websocket:
            try:
                await websocket.send_json({
                    "type": "simulation_complete",
                    "session_id": session_id
                })
            except Exception:
                pass

        # Update copilot session state if active
        copilot_sessions = getattr(websocket.app.state, "copilot_sessions", None) if websocket else None
        if copilot_sessions and session_id in copilot_sessions:
            copilot_sess = copilot_sessions[session_id]
            copilot_sess["is_active"] = False
            copilot_sess["status"] = "Recording finished. Click View Final Results to generate report."
            copilot_ws = copilot_sess.get("websocket")
            if copilot_ws:
                try:
                    await copilot_ws.send_json({
                        "type": "simulation_complete",
                        "session_id": session_id
                    })
                except Exception:
                    pass

    except asyncio.CancelledError:
        logger.info("Audio simulation task cancelled.")
    except Exception as e:
        logger.error(f"Error during audio simulation: {e}")

def normalize_wav_to_16k_mono(file_bytes: bytes) -> bytes:
    """
    Normalizes any WAV audio file bytes to strict 16000Hz 16-bit Mono PCM format.
    Supports 8-bit, 16-bit, 24-bit, 32-bit int and float PCM WAV inputs with arbitrary sample rates and channel counts.
    """
    try:
        in_io = io.BytesIO(file_bytes)
        with wave.open(in_io, "rb") as wf:
            nchannels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            nframes = wf.getnframes()
            raw_data = wf.readframes(nframes)

        logger.info(f"Normalizing uploaded WAV file: {framerate}Hz, {nchannels}-channel, {sampwidth*8}-bit -> 16000Hz Mono 16-bit PCM...")

        # If already 16kHz mono 16-bit PCM, return as-is
        if nchannels == 1 and sampwidth == 2 and framerate == 16000:
            logger.info("Uploaded WAV is already 16kHz Mono 16-bit PCM.")
            return file_bytes

        # Extract samples as integer list
        total_samples = nframes * nchannels
        if sampwidth == 2:
            samples = list(struct.unpack(f"<{total_samples}h", raw_data))
        elif sampwidth == 1:
            # 8-bit unsigned
            raw_samples = struct.unpack(f"<{total_samples}B", raw_data)
            samples = [(s - 128) * 256 for s in raw_samples]
        elif sampwidth == 4:
            # 32-bit int or float
            try:
                raw_samples = struct.unpack(f"<{total_samples}i", raw_data)
                samples = [int(s / 65536) for s in raw_samples]
            except Exception:
                raw_samples = struct.unpack(f"<{total_samples}f", raw_data)
                samples = [int(s * 32767) for s in raw_samples]
        else:
            # Fallback for unknown widths
            try:
                import audioop
                converted_data, _ = audioop.ratecv(raw_data, sampwidth, nchannels, framerate, 16000, None)
                if nchannels > 1:
                    converted_data = audioop.tomono(converted_data, sampwidth, 0.5, 0.5)
                if sampwidth != 2:
                    converted_data = audioop.lin2lin(converted_data, sampwidth, 2)
                
                out_io = io.BytesIO()
                with wave.open(out_io, "wb") as out_wf:
                    out_wf.setnchannels(1)
                    out_wf.setsampwidth(2)
                    out_wf.setframerate(16000)
                    out_wf.writeframes(converted_data)
                return out_io.getvalue()
            except Exception as ae:
                logger.warning(f"Audioop fallback conversion warning: {ae}")
                return file_bytes

        # Step 1: Convert multi-channel (stereo) to mono
        if nchannels > 1:
            mono_samples = []
            for i in range(0, len(samples), nchannels):
                frame_chunk = samples[i:i + nchannels]
                avg_sample = sum(frame_chunk) // nchannels
                mono_samples.append(avg_sample)
            samples = mono_samples

        # Step 2: Resample to 16000 Hz if needed
        if framerate != 16000:
            target_length = int(len(samples) * 16000 / framerate)
            if target_length > 0:
                resampled = []
                step = (len(samples) - 1) / (target_length - 1) if target_length > 1 else 0
                for i in range(target_length):
                    pos = i * step
                    idx = int(pos)
                    frac = pos - idx
                    if idx + 1 < len(samples):
                        sample_val = int(samples[idx] * (1 - frac) + samples[idx + 1] * frac)
                    else:
                        sample_val = samples[idx] if idx < len(samples) else 0
                    resampled.append(sample_val)
                samples = resampled

        # Clamp 16-bit values (-32768 to 32767)
        clamped_samples = [max(-32768, min(32767, s)) for s in samples]
        pcm_bytes = struct.pack(f"<{len(clamped_samples)}h", *clamped_samples)

        out_io = io.BytesIO()
        with wave.open(out_io, "wb") as out_wf:
            out_wf.setnchannels(1)
            out_wf.setsampwidth(2)
            out_wf.setframerate(16000)
            out_wf.writeframes(pcm_bytes)

        logger.info(f"Successfully normalized audio to 16kHz Mono 16-bit PCM ({len(clamped_samples)/16000:.1f}s).")
        return out_io.getvalue()
    except Exception as e:
        logger.error(f"Failed to normalize WAV file, using raw uploaded bytes: {e}")
        return file_bytes

@router.post("/interviews/{session_id}/upload-audio")
async def upload_audio_file(
    session_id: str,
    file: UploadFile = File(...),
    repo=Depends(get_repo),
    active_sessions=Depends(get_active_sessions),
    current_user=Depends(get_current_user),
):
    safe_sid = validate_strict_uuid(session_id)
    sess_rec = await resolve_session_record(safe_sid, active_sessions=active_sessions, repo=repo)
    await authorize_session_access(current_user, sess_rec, SessionPermission.EDIT_PROMPT, session_id=safe_sid)

    directory = os.path.join(Settings.DEFAULT_STORAGE_DIR, safe_sid)
    os.makedirs(directory, exist_ok=True)
    
    # Save the file as uploaded_audio.wav after normalizing to 16kHz Mono PCM
    file_path = os.path.join(directory, "uploaded_audio.wav")
    
    try:
        content = await file.read()
        normalized_content = normalize_wav_to_16k_mono(content)
        with open(file_path, "wb") as buffer:
            buffer.write(normalized_content)
        logger.info(f"Successfully uploaded and normalized test audio file to {file_path}")
        return {"status": "success", "file_path": file_path}
    except Exception as e:
        logger.error(f"Failed to save uploaded audio file: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded audio: {e}")

