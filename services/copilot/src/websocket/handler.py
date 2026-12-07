from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends
from loguru import logger
from typing import Dict, Any, Set, Optional
import json
import asyncio
import time
import os
import uuid
import datetime
import inspect

from services.copilot.src.api.deps import get_copilot_sessions_ws, get_copilot_repo_ws
from services.copilot.src.auth import WebSocketTicketError, ws_ticket_manager
from services.auth.src.internal_auth import verify_internal_ws_token
from services.copilot.src.services.repository import CopilotRepository
from services.copilot.src.engine.session import CopilotSessionEngine
from services.copilot.src.pipeline.builder import CopilotPipelineBuilder
from services.copilot.src.pipeline.native_turn_finalizer import NativeTurnAggregator
from services.copilot.src.pipeline.native_turn_aligner import NativeLogicalTurnAggregator
from services.copilot.src.core.config import Settings
from services.copilot.src.services.readiness import compute_readiness

async def _safe_record_start(repo: Any, session_id: str) -> None:
    if hasattr(repo, "record_meeting_start"):
        try:
            res = repo.record_meeting_start(session_id)
            if inspect.isawaitable(res):
                await res
        except Exception as e:
            logger.debug(f"[MeetingDuration] Notice recording start: {e}")

async def _safe_finalize_duration(repo: Any, session_id: str) -> None:
    if hasattr(repo, "finalize_meeting_duration"):
        try:
            res = repo.finalize_meeting_duration(session_id)
            if inspect.isawaitable(res):
                await res
        except Exception as e:
            logger.debug(f"[MeetingDuration] Notice finalizing duration: {e}")

def stop_native_monitor(sess: dict, session_id: str, reason: str = "explicit_cleanup"):
    """Safely cancels and cleans up the session-level native turn monitor task."""
    mon_task = sess.get("native_monitor_task")
    if mon_task and not mon_task.done() and not mon_task.cancelled():
        logger.info(f"[CopilotWS] [Monitor Cancel Reason] Stopping native turn monitor for session {session_id}: reason='{reason}'")
        mon_task.cancel()
        logger.info(f"[CopilotWS] [Monitor Stopped] Native turn monitor stopped for session {session_id}")
    sess["native_monitor_task"] = None
try:
    from pipecat.pipeline.runner import PipelineRunner as WorkerRunner
except ImportError:
    try:
        from pipecat.workers.runner import WorkerRunner
    except ImportError:
        try:
            from pipecat.runner.runner import PipelineRunner as WorkerRunner
        except ImportError:
            class WorkerRunner:
                def __init__(self, **kwargs): pass
                async def add_workers(self, w): pass
                async def run(self): pass

router = APIRouter()

@router.websocket("/api/ws/copilot/{session_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions_ws),
    repo: CopilotRepository = Depends(get_copilot_repo_ws)
):
    mode = websocket.query_params.get("mode", "")
    is_audio_producer = (mode == "audio_stream")
    is_native_captions = (mode == "native_captions")
    ticket_claims: Optional[Dict[str, Any]] = None

    if not is_audio_producer and not is_native_captions:
        raw_ticket = websocket.query_params.get("ticket")
        try:
            ticket_claims = ws_ticket_manager.consume_ticket(raw_ticket, session_id=session_id)
        except WebSocketTicketError as te:
            logger.warning(f"[CopilotWS] Rejected unauthenticated/invalid dashboard WebSocket for session={session_id}: {te}")
            await websocket.close(code=1008, reason="Unauthorized")
            return
    else:
        raw_internal_token = websocket.query_params.get("internal_token")
        if not verify_internal_ws_token(raw_internal_token, session_id=session_id, mode=mode):
            logger.warning(f"[CopilotWS] Rejected unauthenticated internal bot WebSocket (mode={mode}) for session={session_id}")
            await websocket.close(code=1008, reason="Unauthorized")
            return

    await websocket.accept()
    logger.info(f"[CopilotWS] WebSocket client connected (session={session_id}, is_audio_producer={is_audio_producer}, is_native_captions={is_native_captions})")
    
    # Initialize active session state if not already started
    if session_id not in active_sessions:
        try:
            db_session = await repo.load_session(session_id)
            is_service_off = db_session.get("service_off", False) or os.path.exists(os.path.join("interviews", session_id, "service_off.flag"))
            final_report = db_session.get("final_report")
            is_completed = bool(final_report and isinstance(final_report, dict) and final_report.get("is_finalized") is True) or is_service_off
            jd = db_session.get("jd", "")
            resume = db_session.get("resume", "")
            engine = CopilotSessionEngine(session_id, repo, db_session.get("transcript", []), jd=jd, resume=resume)
            if db_session.get("initial_suggestions"):
                engine.initial_suggestions = list(db_session["initial_suggestions"])
                engine._initial_suggestions_generated = True
                engine.assistance["initial_suggestions"] = list(db_session["initial_suggestions"])
                if not engine.assistance.get("suggested_follow_up_questions"):
                    engine.assistance["suggested_follow_up_questions"] = list(db_session["initial_suggestions"])
            if db_session.get("dynamic_suggestions"):
                engine.dynamic_suggestions = list(db_session["dynamic_suggestions"])
                engine.assistance["dynamic_suggestions"] = list(db_session["dynamic_suggestions"])
                engine.assistance["suggested_follow_up_questions"] = list(db_session["dynamic_suggestions"])
            if db_session.get("scenario_questions") and db_session.get("verification_questions"):
                sc_q = db_session["scenario_questions"]
                ver_q = db_session["verification_questions"]
                if len(sc_q) == 5 and len(ver_q) == 5:
                    engine.scenario_questions = list(sc_q)
                    engine.verification_questions = list(ver_q)
                    engine.static_questions_generated = True
                    engine.assistance["scenario_questions"] = list(sc_q)
                    engine.assistance["suggested_practical_questions"] = list(sc_q)
                    engine.assistance["verification_questions"] = list(ver_q)
            if isinstance(final_report, dict):
                if "intelligence" in final_report and isinstance(final_report["intelligence"], dict):
                    engine.intelligence = final_report["intelligence"]
                if "assistance" in final_report and isinstance(final_report["assistance"], dict):
                    engine.assistance = final_report["assistance"]
            active_sessions[session_id] = {
                "engine": engine,
                "status": "Service Off" if is_service_off else ("Session completed." if is_completed else "Ready"),
                "service_off": is_service_off,
                "transcript": engine.get_transcript(),
                "timestamp": db_session.get("timestamp"),
                "jd": jd,
                "resume": resume,
                "custom_prompt": db_session.get("custom_prompt", ""),
                "is_active": False if is_completed else True,
                "final_report": final_report,
                "dashboard_websockets": set(),
                "speaker_map": {},
                "technical_coding_enabled": db_session.get("technical_coding_enabled", False),
            }
        except Exception:
            engine = CopilotSessionEngine(session_id, repo, [], jd="", resume="")
            active_sessions[session_id] = {
                "engine": engine,
                "status": "Ready",
                "transcript": engine.get_transcript(),
                "timestamp": None,
                "jd": "",
                "resume": "",
                "custom_prompt": "",
                "is_active": True,
                "dashboard_websockets": set(),
                "speaker_map": {}
            }
            
    sess = active_sessions[session_id]
    if "engine" not in sess:
        try:
            db_session = await repo.load_session(session_id)
            final_report = db_session.get("final_report")
            is_completed = bool(final_report and isinstance(final_report, dict) and final_report.get("is_finalized") is True) or db_session.get("service_off", False)
            sess["engine"] = CopilotSessionEngine(
                session_id, 
                repo, 
                db_session.get("transcript", []),
                jd=db_session.get("jd", ""),
                resume=db_session.get("resume", "")
            )
            if db_session.get("initial_suggestions"):
                sess["engine"].initial_suggestions = list(db_session["initial_suggestions"])
                sess["engine"]._initial_suggestions_generated = True
                sess["engine"].assistance["initial_suggestions"] = list(db_session["initial_suggestions"])
                if not sess["engine"].assistance.get("suggested_follow_up_questions"):
                    sess["engine"].assistance["suggested_follow_up_questions"] = list(db_session["initial_suggestions"])
            if db_session.get("dynamic_suggestions"):
                sess["engine"].dynamic_suggestions = list(db_session["dynamic_suggestions"])
                sess["engine"].assistance["dynamic_suggestions"] = list(db_session["dynamic_suggestions"])
                sess["engine"].assistance["suggested_follow_up_questions"] = list(db_session["dynamic_suggestions"])
            if db_session.get("scenario_questions") and db_session.get("verification_questions"):
                sc_q = db_session["scenario_questions"]
                ver_q = db_session["verification_questions"]
                if len(sc_q) == 5 and len(ver_q) == 5:
                    sess["engine"].scenario_questions = list(sc_q)
                    sess["engine"].verification_questions = list(ver_q)
                    sess["engine"].static_questions_generated = True
                    sess["engine"].assistance["scenario_questions"] = list(sc_q)
                    sess["engine"].assistance["suggested_practical_questions"] = list(sc_q)
                    sess["engine"].assistance["verification_questions"] = list(ver_q)
            sess["final_report"] = final_report
            if db_session.get("service_off", False):
                sess["service_off"] = True
                sess["is_active"] = False
                sess["status"] = "Service Off"
            elif is_completed:
                sess["is_active"] = False
                sess["status"] = "Session completed."
        except Exception:
            sess["engine"] = CopilotSessionEngine(session_id, repo, [], jd="", resume="")

    # Guard against reactivating completed or permanently stopped Service Off sessions
    rep = sess.get("final_report")
    has_final_report = bool(rep and isinstance(rep, dict) and rep.get("is_finalized") is True)
    is_service_off = sess.get("service_off", False) or os.path.exists(os.path.join("interviews", session_id, "service_off.flag"))
    if has_final_report or is_service_off or sess.get("is_active") is False:
        sess["service_off"] = is_service_off
        sess["is_active"] = False
        sess["status"] = "Service Off" if is_service_off else "Session completed."
        if sess.get("engine"):
            sess["engine"].stop_qa_checkpoint()
        logger.info(f"[CopilotWS] Rejecting live WebSocket connection for completed session: {session_id}")
        try:
            eng = sess.get("engine")
            intel = eng.get_intelligence() if eng else {}
            assist = eng.get_assistance() if eng else {}
            rep = sess.get("final_report")
            if isinstance(rep, dict):
                intel = rep.get("intelligence", intel)
                assist = rep.get("assistance", assist)
            await websocket.send_json({
                "type": "copilot_update",
                "session_id": session_id,
                "status": sess["status"],
                "service_off": is_service_off,
                "is_active": False,
                "transcript": sess.get("transcript", []),
                "intelligence": intel,
                "assistance": assist,
                "final_report": rep
            })
            await websocket.close(code=1000)
        except Exception:
            pass
        return

    sess["is_active"] = True
    sess.setdefault("dashboard_websockets", set())
    sess.setdefault("dashboard_principals", {})
    broadcast_lock = sess.setdefault("broadcast_lock", asyncio.Lock())
    speaker_map = sess.setdefault("speaker_map", {})

    ws_concurrency = max(1, int(os.getenv("WS_BROADCAST_CONCURRENCY", "16")))
    ws_send_timeout = max(0.05, float(os.getenv("WS_SEND_TIMEOUT_SECONDS", "2.0")))

    async def _fanout_to_dashboards(payload_dict: Dict[str, Any], event_label: str) -> None:
        dashboards = list(sess.get("dashboard_websockets", set()))
        if not dashboards:
            return
        payload_text = json.dumps(payload_dict, default=str)
        sem = asyncio.Semaphore(ws_concurrency)

        async def _send_one(dash_ws: Any):
            async with sem:
                try:
                    if hasattr(dash_ws, "send_text"):
                        await asyncio.wait_for(dash_ws.send_text(payload_text), timeout=ws_send_timeout)
                    else:
                        await asyncio.wait_for(dash_ws.send_json(payload_dict), timeout=ws_send_timeout)
                    return None
                except Exception as ws_err:
                    return dash_ws, ws_err

        results = await asyncio.gather(*(_send_one(w) for w in dashboards))
        dead_sockets = set()
        principals = sess.get("dashboard_principals")
        for res in results:
            if res is not None:
                dead_ws, ws_err = res
                dead_sockets.add(dead_ws)
                logger.warning(
                    f"[CopilotWS] Fan-out {event_label} failed/timed out "
                    f"(session={session_id}, error={type(ws_err).__name__}); pruning socket."
                )
        if dead_sockets:
            sess["dashboard_websockets"].difference_update(dead_sockets)
            if isinstance(principals, dict):
                for dw in dead_sockets:
                    principals.pop(dw, None)

    # Helper function to broadcast updated session state to all connected dashboard clients
    async def broadcast_update(last_message: Optional[dict] = None, is_final: Optional[bool] = None):
        eng = sess.get("engine")
        if not eng:
            return
        async with broadcast_lock:
            if not sess.get("dashboard_websockets"):
                return
            readiness = compute_readiness(sess)
            payload = {
                "type": "copilot_update",
                "session_id": session_id,
                "last_message": last_message,
                "transcript": eng.get_transcript(),
                "intelligence": eng.get_intelligence(),
                "assistance": eng.get_assistance(),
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
                "unique_speakers": readiness["unique_speakers"],
                "unique_speakers_detected": readiness["unique_speakers_detected"],
                "first_caption_timestamp": readiness["first_caption_timestamp"],
            }
            await _fanout_to_dashboards(payload, "copilot_update")

            # Also broadcast dedicated single-turn transcript event frame if last_message is provided
            if last_message and sess.get("dashboard_websockets"):
                turn_id_val = last_message.get("turn_id")
                id_val = last_message.get("id") or (f"{session_id}-turn-{turn_id_val}" if turn_id_val else None)
                speaker_val = last_message.get("speaker", "")
                final_flag = is_final if is_final is not None else last_message.get("is_final", True)
                transcript_frame = {
                    "type": "transcript",
                    "session_id": session_id,
                    "id": id_val,
                    "turn_id": turn_id_val,
                    "speaker": speaker_val,
                    "speaker_name": speaker_val,
                    "speaker_role": last_message.get("speaker_role", "unknown"),
                    "text": last_message.get("text", ""),
                    "timestamp": last_message.get("timestamp"),
                    "source": last_message.get("source", "teams_native"),
                    "is_final": final_flag,
                }
                await _fanout_to_dashboards(transcript_frame, "transcript")

    # Phase 2Y Patch: Helper function to broadcast qa_evaluated accuracy events to all connected dashboard clients
    async def broadcast_qa_evaluated(qa_id: str, accuracy_score: int, question: str = "", answer: str = ""):
        async with broadcast_lock:
            if not sess.get("dashboard_websockets"):
                logger.debug(f"[CopilotWS] No active dashboards to broadcast qa_evaluated for session {session_id}")
                return
            event_payload = {
                "type": "qa_evaluated",
                "session_id": session_id,
                "qa_id": qa_id,
                "accuracy_score": accuracy_score,
                "question": question,
                "answer": answer,
            }
            await _fanout_to_dashboards(event_payload, "qa_evaluated")

    if sess.get("engine"):
        sess["engine"].on_update_callback = broadcast_update
        sess["engine"].on_qa_evaluated_callback = broadcast_qa_evaluated
        # Phase 2U: Start 15-second LLM Q/A Checkpoint loop
        sess["engine"].start_qa_checkpoint()

    # Audio Producer Branch (Teams Bot / Raw Audio Stream for recording.wav capture)
    if is_audio_producer:
        sess["bot_joined"] = True
        sess["status"] = "Listening to audio stream..."
        sess["last_speech_time"] = time.time()

        # Phase 2S: Trigger initial suggestions when entering IN_MEETING (audio producer connected)
        if sess.get("engine"):
            asyncio.create_task(sess["engine"].generate_initial_suggestions())
            # Phase 2X: Trigger static scenario & verification questions
            asyncio.create_task(sess["engine"].generate_static_scenario_verification_questions())

        # Inactivity timeout monitor (default 15 mins / 900 seconds)
        timeout_sec = int(os.getenv("INACTIVITY_TIMEOUT_SECONDS", "900"))
        
        async def monitor_inactivity():
            logger.info(f"[CopilotWS] Inactivity monitor active for session {session_id} (timeout={timeout_sec}s)")
            while True:
                await asyncio.sleep(15)
                last_time = sess.get("last_speech_time", time.time())
                idle_duration = time.time() - last_time
                if idle_duration > timeout_sec:
                    logger.warning(
                        f"[CopilotWS] Inactivity timeout: No speech/audio received for {int(idle_duration)}s "
                        f"(threshold={timeout_sec}s). Shutting down session {session_id} and terminating bot process..."
                    )
                    sess["is_active"] = False
                    sess["status"] = "Terminated due to audio inactivity."
                    
                    # Request Browser Service to terminate the bot process for this session
                    browser_url = os.getenv("BROWSER_SERVICE_URL", os.getenv("BROWSER_URL", "http://browser-service:8002"))
                    try:
                        import httpx
                        async with httpx.AsyncClient(timeout=3.0) as client:
                            await client.post(f"{browser_url}/stop-meeting", json={"session_id": session_id})
                    except Exception as be:
                        logger.warning(f"[CopilotWS] Failed to notify browser-service on inactivity for {session_id}: {be}")

                    bot_process = sess.get("bot_process")
                    if bot_process and bot_process.poll() is None:
                        try:
                            bot_process.terminate()
                        except Exception:
                            pass
                    sess["bot_process"] = None
                    
                    try:
                        await websocket.close()
                    except Exception:
                        pass
                    break

        inactivity_task = asyncio.create_task(monitor_inactivity())

        builder = CopilotPipelineBuilder()
        pipeline_res = builder.build_observer_pipeline(websocket, session_id)

        if pipeline_res is not None:
            pipeline, worker, audio_buffer = pipeline_res
            sess["worker"] = worker
            sess["audio_buffer"] = audio_buffer
            sess["audio_websocket"] = websocket
            runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
            sess["runner"] = runner
            logger.info(f"[CopilotWS] Pipecat audio recorder runner active for audio producer session {session_id}")
            try:
                if hasattr(runner, "add_workers"):
                    await runner.add_workers(worker)
                    await runner.run()
                else:
                    await runner.run(worker)
            except WebSocketDisconnect:
                logger.info(f"[CopilotWS] Audio producer disconnected: {session_id}")
            except Exception as err:
                logger.error(f"[CopilotWS] Audio pipeline error: {err}")
            finally:
                inactivity_task.cancel()
                if audio_buffer:
                    user_audio_snapshot = bytes(audio_buffer._user_audio_buffer) if hasattr(audio_buffer, "_user_audio_buffer") else b""
                    try:
                        logger.info(f"[CopilotWS] Stopping audio_buffer and saving recording for session: {session_id}")
                        await audio_buffer.stop_recording()
                        await asyncio.sleep(0.5)
                    except Exception as abe:
                        logger.warning(f"[CopilotWS] Error flushing audio buffer: {abe}")
                    # Direct disk write fallback if on_audio_data didn't write yet
                    rec_path = os.path.join("interviews", session_id, "recording.wav")
                    if not os.path.exists(rec_path):
                        try:
                            import wave
                            directory = os.path.join("interviews", session_id)
                            os.makedirs(directory, exist_ok=True)
                            frames_to_write = user_audio_snapshot if len(user_audio_snapshot) > 0 else (b"\x00" * 32000)
                            with wave.open(rec_path, "wb") as wf:
                                wf.setnchannels(1)
                                wf.setsampwidth(2)
                                wf.setframerate(16000)
                                wf.writeframes(frames_to_write)
                            logger.info(f"[CopilotWS] Successfully wrote fallback recording directly: {rec_path} ({len(frames_to_write)} bytes)")
                        except Exception as fe:
                            logger.warning(f"[CopilotWS] Fallback recording write failed: {fe}")
        else:
            logger.warning(f"[CopilotWS] Could not build observer pipeline for audio producer. Falling back to byte echo.")
            try:
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    if "bytes" in msg:
                        await websocket.send_bytes(msg["bytes"])
            except WebSocketDisconnect:
                pass
            finally:
                inactivity_task.cancel()

    # Native Captions Branch (Teams Bot Live Captions Producer — Production Transcript Source)
    elif is_native_captions:
        sess.setdefault("native_captions", [])
        sess["native_caption_websockets"] = sess.setdefault("native_caption_websockets", set())
        sess["native_caption_websockets"].add(websocket)
        logger.info(f"[CopilotWS] Native captions client connected (session={session_id})")
        await _safe_record_start(repo, session_id)

        # Idempotently verify/create technical coding session if enabled
        if sess.get("technical_coding_enabled"):
            try:
                from services.copilot.src.technical_coding.session_service import TechnicalSessionService
                asyncio.create_task(TechnicalSessionService.create_or_get_technical_session(session_id))
            except Exception as tech_err:
                logger.debug(f"[TechnicalCoding] Notice verifying technical session on bot join: {tech_err}")

        # Phase 2S: Trigger initial suggestions if not already initiated
        if sess.get("engine"):
            asyncio.create_task(sess["engine"].generate_initial_suggestions())
            # Phase 2X: Trigger static scenario & verification questions
            asyncio.create_task(sess["engine"].generate_static_scenario_verification_questions())

        # Native Captions Production Pipeline Components
        sess["bot_joined"] = True
        sess["caption_socket_connected"] = True
        sess["transcript_processor_initialized"] = True
        sess.setdefault("native_caption_websockets", set()).add(websocket)
        asyncio.create_task(broadcast_update())

        turn_aggregator: NativeTurnAggregator = sess.setdefault(
            "turn_aggregator",
            NativeTurnAggregator(session_id=session_id)
        )
        logical_aggregator: NativeLogicalTurnAggregator = sess.setdefault(
            "logical_aggregator",
            NativeLogicalTurnAggregator(session_id=session_id, inactivity_threshold_ms=1800.0)
        )
        dispatched_seq_ids: Set[int] = sess.setdefault("dispatched_seq_ids", set())
        dispatched_seq_text: Dict[int, str] = sess.setdefault("dispatched_seq_text", {})

        session_dir = os.path.join("interviews", session_id)
        os.makedirs(session_dir, exist_ok=True)
        captions_file_path = os.path.join(session_dir, "native_captions.jsonl")

        poc_dir = os.path.join("interviews", "phase2i_poc")
        os.makedirs(poc_dir, exist_ok=True)
        poc_captions_file_path = os.path.join(poc_dir, "native_captions.jsonl")

        async def dispatch_finalized_sequences(newly_fin: Dict[str, list]):
            eng = sess.get("engine")
            if not eng:
                return
            for strat in ("strategy_c_quiescence_800ms", "strategy_b_dom_removal"):
                for fseq in newly_fin.get(strat, []):
                    clean_text = fseq.text.strip() if fseq.text else ""
                    if not clean_text:
                        continue
                    prev_text = dispatched_seq_text.get(fseq.sequence_id)
                    if prev_text == clean_text:
                        continue  # Identical text already processed, skip duplicate

                    dispatched_seq_text[fseq.sequence_id] = clean_text
                    dispatched_seq_ids.add(fseq.sequence_id)

                    completed_turns = logical_aggregator.process_finalized_sequence(fseq)
                    for turn in completed_turns:
                        logger.info(f"[CopilotWS] Emitting completed turn: speaker='{turn.speaker_name}', text='{turn.text}'")
                        logger.info(
                            f"[Transcript] Final Turn Replaced Interim: session_id={session_id}, speaker='{turn.speaker_name}', "
                            f"turn_id={turn.logical_turn_id}, text='{turn.text}'"
                        )
                        last_msg = await eng.add_message(
                            speaker=turn.speaker_name,
                            text=turn.text,
                            source="teams_native",
                            allow_merge=False,
                            turn_id=turn.logical_turn_id,
                            is_final=True
                        )
                        sess["transcript"] = eng.get_transcript()
                        sess["last_speech_time"] = time.time()
                        sess["has_proven_transcript"] = True
                        await broadcast_update(last_msg, is_final=True)

                    # Emit progressive update for active logical turn immediately (<1s display latency)
                    if logical_aggregator.active_turn:
                        active = logical_aggregator.active_turn
                        logger.info(f"[CopilotWS] Emitting progressive turn: speaker='{active.speaker_name}', text='{active.text}'")
                        last_msg = await eng.add_message(
                            speaker=active.speaker_name,
                            text=active.text,
                            source="teams_native",
                            allow_merge=False,
                            turn_id=active.logical_turn_id,
                            is_final=False
                        )
                        sess["transcript"] = eng.get_transcript()
                        sess["last_speech_time"] = time.time()
                        sess["has_proven_transcript"] = True
                        await broadcast_update(last_msg, is_final=False)

        async def monitor_native_turn_inactivity():
            logger.info(f"[CopilotWS] [Monitor Started] Native turn monitor running for session {session_id}")
            try:
                while True:
                    await asyncio.sleep(0.25)
                    # Check shutdown conditions
                    is_off = sess.get("service_off") or os.path.exists(os.path.join(Settings.DEFAULT_STORAGE_DIR, session_id, "service_off.flag"))
                    rep = sess.get("final_report")
                    has_final_report = bool(rep and isinstance(rep, dict) and rep.get("is_finalized") is True)
                    is_finalizing = sess.get("session_state") in ("FINALIZING", "GENERATING_REPORT", "REPORT_READY") or has_final_report
                    if is_off or sess.get("is_active") is False or is_finalizing:
                        logger.info(f"[CopilotWS] [Monitor Stopped] Natural shutdown condition met for session {session_id} (is_off={is_off}, is_finalizing={is_finalizing})")
                        break

                    # 1. Quiescence check on turn_aggregator (evaluates 800ms threshold)
                    q_fin = turn_aggregator.check_quiescence()
                    await dispatch_finalized_sequences(q_fin)

                    # 2. Inactivity timeout check on logical_aggregator (finalizes turn after 3s conversational pause)
                    timeout_turns = logical_aggregator.check_inactivity()
                    eng = sess.get("engine")
                    if eng:
                        for turn in timeout_turns:
                            logger.info(f"[CopilotWS] Emitting production turn (inactivity timeout): speaker='{turn.speaker_name}', text='{turn.text}'")
                            logger.info(
                                f"[Transcript] Final Turn Replaced Interim: session_id={session_id}, speaker='{turn.speaker_name}', "
                                f"turn_id={turn.logical_turn_id}, text='{turn.text}'"
                            )
                            last_msg = await eng.add_message(
                                speaker=turn.speaker_name,
                                text=turn.text,
                                source="teams_native",
                                allow_merge=False,
                                turn_id=turn.logical_turn_id,
                                is_final=True
                            )
                            sess["transcript"] = eng.get_transcript()
                            sess["last_speech_time"] = time.time()
                            sess["has_proven_transcript"] = True
                            await broadcast_update(last_msg, is_final=True)
            except asyncio.CancelledError:
                logger.info(f"[CopilotWS] [Monitor Stopped] Native turn monitor cancelled for session {session_id}")
                raise
            except Exception as mon_err:
                logger.error(f"[CopilotWS] Native turn monitor error for session {session_id}: {mon_err}")
            finally:
                logger.info(f"[CopilotWS] [Monitor Stopped] Native turn monitor loop finished for session {session_id}")

        existing_monitor = sess.get("native_monitor_task")
        if existing_monitor and not existing_monitor.done() and not existing_monitor.cancelled():
            logger.info(f"[CopilotWS] [Monitor Reused] Native turn monitor already active for session {session_id}")
        else:
            sess["native_monitor_task"] = asyncio.create_task(monitor_native_turn_inactivity())
            logger.info(f"[CopilotWS] [Monitor Started] Started session-level native turn monitor for session {session_id}")

        try:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    raise WebSocketDisconnect(code=msg.get("code", 1000))

                # Guard against inactive or service off sessions during live transport
                is_off = sess.get("service_off") or os.path.exists(os.path.join("interviews", session_id, "service_off.flag"))
                rep = sess.get("final_report")
                has_final_report = bool(rep and isinstance(rep, dict) and rep.get("is_finalized") is True)
                if is_off or sess.get("is_active") is False or has_final_report:
                    logger.info(f"[CopilotWS] Session {session_id} is inactive or Service Off. Closing native captions socket.")
                    if sess.get("engine"):
                        sess["engine"].stop_qa_checkpoint()
                    try:
                        await websocket.close(code=1000)
                    except Exception:
                        pass
                    break

                if "text" in msg:
                    try:
                        payload = json.loads(msg["text"])
                        if not isinstance(payload, dict):
                            continue

                        event_type = payload.get("event_type")
                        if event_type != "native_caption":
                            logger.warning(f"[CopilotWS] Ignored unexpected event_type '{event_type}' on native captions channel.")
                            continue

                        payload_session_id = payload.get("session_id")
                        if payload_session_id and payload_session_id != session_id:
                            logger.warning(f"[CopilotWS] Mismatched session_id in payload: {payload_session_id} != {session_id}")
                            continue

                        text = (payload.get("text") or "").strip()
                        if not text:
                            continue

                        raw_speaker = payload.get("speaker_name")
                        if not raw_speaker or not str(raw_speaker).strip():
                            raw_speaker = "Unknown"
                        else:
                            raw_speaker = str(raw_speaker).strip()

                        detected_at_str = payload.get("detected_at")
                        received_at_dt = datetime.datetime.now(datetime.timezone.utc)
                        received_at_str = received_at_dt.isoformat()

                        latency_ms = None
                        if detected_at_str:
                            try:
                                detected_dt = datetime.datetime.fromisoformat(detected_at_str.replace("Z", "+00:00"))
                                latency_ms = max(0.0, (received_at_dt - detected_dt).total_seconds() * 1000.0)
                            except Exception:
                                pass

                        seq_num = payload.get("caption_sequence")
                        dom_action = payload.get("dom_action", "updated")

                        event_record = {
                            "event_type": "native_caption",
                            "session_id": session_id,
                            "event_id": payload.get("event_id") or str(uuid.uuid4()),
                            "speaker_name": raw_speaker,
                            "text": text,
                            "detected_at": detected_at_str or received_at_str,
                            "received_at": received_at_str,
                            "latency_ms": round(latency_ms, 2) if latency_ms is not None else None,
                            "source": "teams_native",
                            "is_final": payload.get("is_final"),
                            "finality": payload.get("finality", "unknown"),
                            "caption_sequence": seq_num,
                            "dom_action": dom_action,
                        }

                        # 1. In-memory runtime persistence
                        was_first = not sess.get("first_caption_received", False)
                        prev_ready = sess.get("readiness_confirmed", False)
                        sess["bot_joined"] = True
                        sess["caption_socket_connected"] = True
                        sess["transcript_processor_initialized"] = True
                        sess["first_caption_received"] = True
                        sess["last_caption_time"] = time.time()
                        if "first_caption_timestamp" not in sess or sess["first_caption_timestamp"] is None:
                            sess["first_caption_timestamp"] = time.time()
                        sess["caption_count"] = sess.get("caption_count", 0) + 1
                        unique_spks = sess.get("unique_speakers")
                        logger.error(
                            f"[CaptionDebug] variable=unique_speakers "
                            f"type={type(unique_spks)} "
                            f"value={repr(unique_spks)[:500]}"
                        )
                        if not isinstance(sess.get("unique_speakers"), set):
                            sess["unique_speakers"] = set(sess.get("unique_speakers") or [])
                        if raw_speaker and raw_speaker.lower() != "unknown":
                            sess["unique_speakers"].add(raw_speaker)
                        sess["unique_speakers_detected"] = len(sess["unique_speakers"])

                        sess["native_captions"].append(event_record)
                        sess["last_speech_time"] = time.time()

                        # PROGRESSIVE TRANSCRIPT STREAMING (INC-2026-0928-01)
                        # Immediately update active logical turn while the speaker is talking
                        active_prog = logical_aggregator.update_interim_text(
                            sequence_id=seq_num,
                            speaker_name=raw_speaker,
                            text=text,
                            current_time=detected_dt if detected_at_str else received_at_dt
                        )
                        eng = sess.get("engine")
                        if active_prog and eng:
                            logger.info(
                                f"[Transcript] Progressive Turn Emitted: session_id={session_id}, speaker='{active_prog.speaker_name}', "
                                f"sequence_id={seq_num}, turn_id={active_prog.logical_turn_id}, timestamp='{received_at_str}'"
                            )
                            prog_msg = await eng.add_message(
                                speaker=active_prog.speaker_name,
                                text=active_prog.text,
                                source="teams_native",
                                allow_merge=False,
                                turn_id=active_prog.logical_turn_id,
                                is_final=False
                            )
                            sess["transcript"] = eng.get_transcript()
                            sess["has_proven_transcript"] = True
                            await broadcast_update(prog_msg, is_final=False)
                            logger.info(
                                f"[Transcript] Interim Broadcast Sent: session_id={session_id}, speaker='{active_prog.speaker_name}', "
                                f"turn_id={active_prog.logical_turn_id}, text='{active_prog.text}'"
                            )

                        readiness = compute_readiness(sess)
                        if readiness["readiness_confirmed"]:
                            sess["readiness_confirmed"] = True

                        now_ready = sess.get("readiness_confirmed", False)
                        if was_first or (now_ready and not prev_ready) or sess["caption_count"] <= 3:
                            asyncio.create_task(broadcast_update())

                        # 2. Append to interview session artifact
                        with open(captions_file_path, "a", encoding="utf-8") as f:
                            f.write(json.dumps(event_record) + "\n")

                        # 3. Append to phase2i_poc shared artifact
                        with open(poc_captions_file_path, "a", encoding="utf-8") as pf:
                            pf.write(json.dumps(event_record) + "\n")

                        # 4. Structured log output
                        lat_disp = f"{latency_ms:.1f}ms" if latency_ms is not None else "N/A"
                        logger.info(
                            f"[TEAMS_NATIVE] speaker='{raw_speaker}' text='{text}' "
                            f"seq={seq_num} detected_at='{detected_at_str}' received_at='{received_at_str}' latency={lat_disp}"
                        )

                        # 5. Broadcast to observer/benchmark subscribers on native_caption_websockets
                        for sub_ws in list(sess.get("native_caption_websockets", set())):
                            if sub_ws != websocket:
                                try:
                                    await sub_ws.send_text(json.dumps(event_record))
                                except Exception:
                                    pass

                        # 6. Feed raw caption event into NativeTurnAggregator (Production Path)
                        newly_finalized = turn_aggregator.process_raw_event(event_record)
                        await dispatch_finalized_sequences(newly_finalized)

                    except json.JSONDecodeError as jde:
                        logger.warning(f"[CopilotWS] JSON parse error on native captions payload: {jde}")
                    except Exception as ex:
                        logger.error(f"[CopilotWS] Error processing native caption event: {ex}")

        except WebSocketDisconnect:
            logger.info(f"[CopilotWS] Native captions client disconnected: {session_id}")
        finally:
            # 1. Transport cleanup only: remove this websocket from session-level socket set
            if session_id in active_sessions:
                active_sessions[session_id].get("native_caption_websockets", set()).discard(websocket)
            remaining_sockets = len(sess.get("native_caption_websockets", set()))

            # 2. Check if this is a transient reconnect or permanent session termination
            is_off = sess.get("service_off") or os.path.exists(os.path.join(Settings.DEFAULT_STORAGE_DIR, session_id, "service_off.flag"))
            rep = sess.get("final_report")
            has_final_report = bool(rep and isinstance(rep, dict) and rep.get("is_finalized") is True)
            is_finalizing = sess.get("session_state") in ("FINALIZING", "GENERATING_REPORT", "REPORT_READY") or has_final_report
            is_session_ended = is_off or sess.get("is_active") is False or is_finalizing

            if not is_session_ended:
                # Session is still active: DO NOT cancel monitor, DO NOT flush logical turn aggregator
                logger.info(
                    f"[CopilotWS] [Monitor Survived Reconnect] Native caption transport disconnected for session {session_id}; "
                    f"session monitor task remains active (remaining_sockets={remaining_sockets})"
                )
            else:
                # Genuine session termination: cancel monitor and flush final buffers
                stop_native_monitor(sess, session_id, reason=f"session_ended(is_off={is_off}, is_finalizing={is_finalizing})")

                # Flush pending sequences and turns to production transcript
                flushed_seqs = turn_aggregator.finalize_all_pending()
                await dispatch_finalized_sequences(flushed_seqs)

                final_flushed_turns = logical_aggregator.flush()
                eng = sess.get("engine")
                if eng:
                    for turn in final_flushed_turns:
                        logger.info(f"[CopilotWS] Emitting flushed production turn on session shutdown: speaker='{turn.speaker_name}', text='{turn.text}'")
                        logger.info(
                            f"[Transcript] Final Turn Replaced Interim: session_id={session_id}, speaker='{turn.speaker_name}', "
                            f"turn_id={turn.logical_turn_id}, text='{turn.text}'"
                        )
                        last_msg = await eng.add_message(
                            speaker=turn.speaker_name,
                            text=turn.text,
                            source="teams_native",
                            allow_merge=False,
                            turn_id=turn.logical_turn_id,
                            is_final=True
                        )
                        sess["transcript"] = eng.get_transcript()
                        sess["has_proven_transcript"] = True
                        await broadcast_update(last_msg, is_final=True)

                # Ensure final report generation is scheduled if session ended via service_off flag
                if (is_off or sess.get("is_active") is False) and not is_finalizing:
                    try:
                        from services.copilot.src.router import _execute_service_off_finalization
                        logger.info(f"[CopilotWS] Dispatching background finalization on session termination for {session_id}")
                        asyncio.create_task(_execute_service_off_finalization(session_id, sess, repo))
                    except Exception as fin_err:
                        logger.warning(f"[CopilotWS] Could not dispatch background finalization: {fin_err}")

            if session_id in active_sessions:
                active_sessions[session_id].get("native_caption_websockets", set()).discard(websocket)    

            await _safe_finalize_duration(repo, session_id)

    # Dashboard Subscriber Branch (Browser UI Window)
    else:
        sess["dashboard_websockets"].add(websocket)
        if ticket_claims:
            principals = sess.setdefault("dashboard_principals", {})
            principals[websocket] = {
                "user_id": ticket_claims.get("user_id"),
                "role": ticket_claims.get("effective_role"),
            }
        logger.info(f"[CopilotWS] Registered dashboard subscriber. Total active dashboards: {len(sess['dashboard_websockets'])}")
        
        # Send initial state frame to newly connected dashboard
        try:
            eng = sess["engine"]
            if not getattr(eng, "static_questions_generated", False) and eng.jd and eng.resume:
                asyncio.create_task(eng.generate_static_scenario_verification_questions())
            readiness = compute_readiness(sess)
            await websocket.send_json({
                "type": "copilot_update",
                "session_id": session_id,
                "last_message": eng.get_transcript()[-1] if eng.get_transcript() else None,
                "transcript": eng.get_transcript(),
                "intelligence": eng.get_intelligence(),
                "assistance": eng.get_assistance(),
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
                "unique_speakers": readiness["unique_speakers"],
                "unique_speakers_detected": readiness["unique_speakers_detected"],
                "first_caption_timestamp": readiness["first_caption_timestamp"],
            })
        except Exception as initial_err:
            logger.warning(f"[CopilotWS] Could not send initial state frame to dashboard: {initial_err}")

        try:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    raise WebSocketDisconnect(code=msg.get("code", 1000))
                    
                if "text" in msg:
                    try:
                        payload = json.loads(msg["text"])
                        speaker = payload.get("speaker")
                        text = payload.get("text")
                        
                        if not speaker:
                            role = payload.get("role")
                            if role == "user":
                                speaker = "Candidate"
                            elif role == "assistant":
                                speaker = "Interviewer"
                            elif role == "system":
                                speaker = "System"

                        if speaker and text:
                            engine = sess["engine"]
                            last_msg = await engine.add_message(speaker, text)
                            sess["transcript"] = engine.get_transcript()
                            await broadcast_update(last_msg)
                    except Exception as parse_err:
                        logger.error(f"[CopilotWS] Error parsing dashboard text payload: {parse_err}")
        except WebSocketDisconnect:
            logger.info(f"[CopilotWS] Dashboard subscriber disconnected: {session_id}")
        finally:
            if session_id in active_sessions:
                active_sessions[session_id].get("dashboard_websockets", set()).discard(websocket)
                active_sessions[session_id].get("dashboard_principals", {}).pop(websocket, None)
