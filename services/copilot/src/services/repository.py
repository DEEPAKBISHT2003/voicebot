import os
import uuid
import datetime
from typing import List, Dict, Any, Optional, Union
from loguru import logger
from services.copilot.src.models.copilot import CopilotSessionModel
from services.copilot.src.core.config import Settings

class CopilotRepository:
    """Manages Copilot session metadata and filesystem resources."""
    def __init__(self, directory: str = Settings.DEFAULT_STORAGE_DIR):
        self.directory = os.path.join(directory, "copilots")
        os.makedirs(self.directory, exist_ok=True)

    async def create_session(
        self, 
        jd: str, 
        resume: str, 
        custom_prompt: str,
        session_id: str = None,
        user_id: Any = None,
        organizer_email: Optional[str] = None,
        interviewer: Optional[str] = None,
        candidate_name: Optional[str] = None,
        technical_coding: Optional[Any] = None,
        technical_coding_enabled: bool = False,
    ) -> str:
        # Use provided session_id or generate a new one
        if session_id:
            sid_uuid = uuid.UUID(session_id)
        else:
            sid_uuid = uuid.uuid4()
        
        # Create session directory for local files
        session_dir = os.path.join(self.directory, str(sid_uuid))
        os.makedirs(session_dir, exist_ok=True)
        
        # Save JD file locally
        with open(os.path.join(session_dir, "jd.txt"), "w", encoding="utf-8") as f:
            f.write(jd)
            
        # Save Resume file locally
        with open(os.path.join(session_dir, "resume.txt"), "w", encoding="utf-8") as f:
            f.write(resume)
            
        # Determine technical coding status
        is_tech_enabled = bool(technical_coding_enabled)
        if not is_tech_enabled and technical_coding:
            if hasattr(technical_coding, "enabled"):
                is_tech_enabled = bool(technical_coding.enabled)
            elif isinstance(technical_coding, dict):
                is_tech_enabled = bool(technical_coding.get("enabled", False))

        # Save session metadata in database (skip if already exists)
        clean_interviewer = interviewer if interviewer and interviewer not in ("Appz Meeting Observer", "Mia", "Mia (AI)", "Appz Interviewer") else None
        existing = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
        if not existing:
            await CopilotSessionModel.create(
                session_id=sid_uuid,
                user_id=user_id,
                organizer_email=organizer_email,
                interviewer=clean_interviewer,
                candidate_name=candidate_name,
                jd=jd,
                resume=resume,
                custom_prompt=custom_prompt,
                transcript=[],
                technical_coding_enabled=is_tech_enabled,
            )
        else:
            update_data = {}
            if user_id and not getattr(existing, "user_id", None):
                update_data["user_id"] = user_id
            if organizer_email and not getattr(existing, "organizer_email", None):
                update_data["organizer_email"] = organizer_email
            if candidate_name and not getattr(existing, "candidate_name", None):
                update_data["candidate_name"] = candidate_name
            if is_tech_enabled and not getattr(existing, "technical_coding_enabled", False):
                update_data["technical_coding_enabled"] = True
            if update_data:
                await CopilotSessionModel.filter(session_id=sid_uuid).update(**update_data)

        # Idempotently initialize Technical Coding Session if enabled
        if is_tech_enabled:
            try:
                from services.copilot.src.technical_coding.session_service import TechnicalSessionService
                await TechnicalSessionService.create_or_get_technical_session(
                    copilot_session_id=sid_uuid,
                    config=technical_coding
                )
            except Exception as tech_err:
                logger.error(f"[TechnicalCoding] Failed to initialize technical coding session for {sid_uuid}: {tech_err}")

        return str(sid_uuid)

    async def save_session(self, session_id: str, data: dict) -> None:
        try:
            sid_uuid = uuid.UUID(session_id)
        except ValueError:
            from loguru import logger
            logger.warning(f"save_session: invalid UUID '{session_id}', skipping.")
            return

        update_fields = {}
        if "transcript" in data:
            update_fields["transcript"] = data["transcript"]
        if "final_report" in data:
            update_fields["final_report"] = data["final_report"]
        elif "intelligence" in data and "assistance" in data and data.get("is_finalized"):
            update_fields["final_report"] = {
                "transcript": data.get("transcript", []),
                "intelligence": data.get("intelligence", {}),
                "assistance": data.get("assistance", {})
            }
        if "meeting_started_at" in data:
            update_fields["meeting_started_at"] = data["meeting_started_at"]
        if "meeting_ended_at" in data:
            update_fields["meeting_ended_at"] = data["meeting_ended_at"]
        if "meeting_duration_seconds" in data:
            update_fields["meeting_duration_seconds"] = data["meeting_duration_seconds"]

        # Phase 2S: Persist initial_suggestions to disk cache if provided
        if "initial_suggestions" in data:
            initial_suggs = data["initial_suggestions"]
            for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
                try:
                    os.makedirs(target_dir, exist_ok=True)
                    with open(os.path.join(target_dir, "initial_suggestions.json"), "w", encoding="utf-8") as f:
                        import json
                        json.dump({
                            "session_id": str(sid_uuid),
                            "initial_suggestions": initial_suggs
                        }, f, indent=2)
                except Exception:
                    pass

        # Phase 2T: Persist dynamic_suggestions to disk cache if provided
        if "dynamic_suggestions" in data:
            dyn_suggs = data["dynamic_suggestions"]
            for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
                try:
                    os.makedirs(target_dir, exist_ok=True)
                    with open(os.path.join(target_dir, "dynamic_suggestions.json"), "w", encoding="utf-8") as f:
                        import json
                        json.dump({
                            "session_id": str(sid_uuid),
                            "dynamic_suggestions": dyn_suggs
                        }, f, indent=2)
                except Exception:
                    pass

        # Phase 2V: Persist confirmed_qa_pairs with accuracy_score to disk cache if provided
        if "confirmed_qa_pairs" in data:
            qa_pairs = data["confirmed_qa_pairs"]
            for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
                try:
                    os.makedirs(target_dir, exist_ok=True)
                    with open(os.path.join(target_dir, "confirmed_qa_pairs.json"), "w", encoding="utf-8") as f:
                        import json
                        json.dump({
                            "session_id": str(sid_uuid),
                            "confirmed_qa_pairs": qa_pairs
                        }, f, indent=2)
                except Exception:
                    pass

        # Phase 2X: Persist scenario_questions & verification_questions to disk cache if provided
        if "scenario_questions" in data and "verification_questions" in data:
            sc_q = data["scenario_questions"]
            ver_q = data["verification_questions"]
            if len(sc_q) == 5 and len(ver_q) == 5:
                for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
                    try:
                        os.makedirs(target_dir, exist_ok=True)
                        with open(os.path.join(target_dir, "static_questions.json"), "w", encoding="utf-8") as f:
                            import json
                            json.dump({
                                "session_id": str(sid_uuid),
                                "scenario_questions": sc_q,
                                "verification_questions": ver_q
                            }, f, indent=2)
                    except Exception:
                        pass

        # Phase 1: Persist compact_profile to disk cache if provided
        if "compact_profile" in data:
            c_prof = data["compact_profile"]
            for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
                try:
                    os.makedirs(target_dir, exist_ok=True)
                    with open(os.path.join(target_dir, "compact_profile.json"), "w", encoding="utf-8") as f:
                        import json
                        prof_data = c_prof if isinstance(c_prof, dict) else (c_prof.to_dict() if hasattr(c_prof, "to_dict") else vars(c_prof))
                        json.dump(prof_data, f, indent=2)
                except Exception:
                    pass

        if update_fields:
            await CopilotSessionModel.filter(session_id=sid_uuid).update(**update_fields)

    async def load_session(self, session_id: str) -> dict:
        try:
            sid_uuid = uuid.UUID(session_id)
        except ValueError:
            raise FileNotFoundError(f"Invalid session id format: '{session_id}'")
        session = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
        if not session:
            raise FileNotFoundError(f"Copilot record not found for session: {session_id}")
        is_service_off = os.path.exists(os.path.join("interviews", str(sid_uuid), "service_off.flag")) or os.path.exists(os.path.join(self.directory, str(sid_uuid), "service_off.flag"))

        # Phase 2.3.1: Check if technical coding in final_report needs refresh from background evaluation
        if session.final_report and isinstance(session.final_report, dict):
            try:
                from services.copilot.src.technical_coding.report_service import TechnicalCodingReportService
                refreshed_rep, rep_updated = await TechnicalCodingReportService.refresh_report_technical_coding(
                    session.session_id, session.final_report
                )
                if rep_updated:
                    session.final_report = refreshed_rep
                    await CopilotSessionModel.filter(session_id=sid_uuid).update(final_report=refreshed_rep)
            except Exception as tc_sync_err:
                logger.debug(f"[Repository] Notice refreshing technical coding for report {session_id}: {tc_sync_err}")

        # Phase 2S: Load persisted initial suggestions if available
        initial_suggestions = []
        for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
            p = os.path.join(target_dir, "initial_suggestions.json")
            if os.path.exists(p):
                try:
                    import json
                    with open(p, "r", encoding="utf-8") as f:
                        s_data = json.load(f)
                        if isinstance(s_data, dict):
                            initial_suggestions = s_data.get("initial_suggestions", [])
                        elif isinstance(s_data, list):
                            initial_suggestions = s_data
                    if initial_suggestions:
                        break
                except Exception:
                    pass

        if not initial_suggestions and isinstance(session.final_report, dict):
            initial_suggestions = session.final_report.get("assistance", {}).get("initial_suggestions", [])

        # Phase 2T: Load persisted dynamic suggestions if available
        dynamic_suggestions = []
        for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
            p = os.path.join(target_dir, "dynamic_suggestions.json")
            if os.path.exists(p):
                try:
                    import json
                    with open(p, "r", encoding="utf-8") as f:
                        s_data = json.load(f)
                        if isinstance(s_data, dict):
                            dynamic_suggestions = s_data.get("dynamic_suggestions", [])
                        elif isinstance(s_data, list):
                            dynamic_suggestions = s_data
                    if dynamic_suggestions:
                        break
                except Exception:
                    pass

        if not dynamic_suggestions and isinstance(session.final_report, dict):
            dynamic_suggestions = session.final_report.get("assistance", {}).get("dynamic_suggestions", [])

        # Phase 2V: Load persisted confirmed_qa_pairs if available
        confirmed_qa_pairs = []
        for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
            p = os.path.join(target_dir, "confirmed_qa_pairs.json")
            if os.path.exists(p):
                try:
                    import json
                    with open(p, "r", encoding="utf-8") as f:
                        q_data = json.load(f)
                        if isinstance(q_data, dict):
                            confirmed_qa_pairs = q_data.get("confirmed_qa_pairs", [])
                        elif isinstance(q_data, list):
                            confirmed_qa_pairs = q_data
                    if confirmed_qa_pairs:
                        break
                except Exception:
                    pass

        # Phase 2X: Load persisted static scenario and verification questions if available
        scenario_questions = []
        verification_questions = []
        for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
            p = os.path.join(target_dir, "static_questions.json")
            if os.path.exists(p):
                try:
                    import json
                    with open(p, "r", encoding="utf-8") as f:
                        sq_data = json.load(f)
                        if isinstance(sq_data, dict):
                            sc_q = sq_data.get("scenario_questions", [])
                            ver_q = sq_data.get("verification_questions", [])
                            if len(sc_q) == 5 and len(ver_q) == 5:
                                scenario_questions = sc_q
                                verification_questions = ver_q
                                break
                except Exception:
                    pass

        if (not scenario_questions or not verification_questions) and isinstance(session.final_report, dict):
            assist = session.final_report.get("assistance", {})
            sc_q = assist.get("scenario_questions") or assist.get("suggested_practical_questions", [])
            ver_q = assist.get("verification_questions", [])
            if len(sc_q) == 5:
                scenario_questions = sc_q
            if len(ver_q) == 5:
                verification_questions = ver_q

        # Phase 1: Load persisted compact_profile if available
        compact_profile = None
        for target_dir in [os.path.join("interviews", str(sid_uuid)), os.path.join(self.directory, str(sid_uuid))]:
            p = os.path.join(target_dir, "compact_profile.json")
            if os.path.exists(p):
                try:
                    import json
                    with open(p, "r", encoding="utf-8") as f:
                        compact_profile = json.load(f)
                    if compact_profile:
                        break
                except Exception:
                    pass

        if compact_profile and not initial_suggestions:
            initial_suggestions = compact_profile.get("initial_questions", [])[:2]

        if compact_profile and (not scenario_questions or not verification_questions):
            if not scenario_questions:
                scenario_questions = compact_profile.get("scenario_questions", [])[:5]
            if not verification_questions:
                verification_questions = compact_profile.get("verification_questions", [])[:5]

        return {
            "session_id": str(session.session_id),
            "timestamp": session.timestamp.isoformat() if session.timestamp else None,
            "user_id": str(session.user_id) if getattr(session, "user_id", None) else None,
            "organizer_email": getattr(session, "organizer_email", None),
            "organizer": getattr(session, "organizer_email", None),
            "interviewer": getattr(session, "interviewer", None),
            "candidate_name": getattr(session, "candidate_name", None),
            "jd": session.jd,
            "resume": session.resume,
            "custom_prompt": session.custom_prompt,
            "transcript": session.transcript,
            "final_report": session.final_report,
            "meeting_started_at": session.meeting_started_at.isoformat() if session.meeting_started_at else None,
            "meeting_ended_at": session.meeting_ended_at.isoformat() if session.meeting_ended_at else None,
            "meeting_duration_seconds": session.meeting_duration_seconds,
            "initial_suggestions": initial_suggestions,
            "dynamic_suggestions": dynamic_suggestions,
            "confirmed_qa_pairs": confirmed_qa_pairs,
            "scenario_questions": scenario_questions,
            "verification_questions": verification_questions,
            "compact_profile": compact_profile,
            "technical_coding_enabled": getattr(session, "technical_coding_enabled", False),
            "service_off": is_service_off
        }

    def _build_filtered_query(
        self,
        user_id: Optional[str] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
        search: Optional[str] = None,
    ):
        """Constructs an optimized Tortoise ORM query with RBAC and search filters for CopilotSessionModel."""
        from tortoise.expressions import Q
        query = CopilotSessionModel.all()

        if not is_admin:
            cond = Q()
            if user_id:
                cond |= Q(user_id=user_id)
            if organizer_email:
                cond |= Q(organizer_email=organizer_email)
            query = query.filter(cond)

        if search and search.strip():
            term = search.strip()
            search_cond = (
                Q(candidate_name__icontains=term) |
                Q(interviewer__icontains=term) |
                Q(organizer_email__icontains=term) |
                Q(resume__icontains=term)
            )
            try:
                val_uuid = uuid.UUID(term)
                search_cond |= Q(session_id=val_uuid)
            except ValueError:
                try:
                    from tortoise import Tortoise
                    conn = Tortoise.get_connection("default")
                    if getattr(conn.capabilities, "dialect", "") == "sqlite":
                        search_cond |= Q(session_id__icontains=term)
                except Exception:
                    pass
            query = query.filter(search_cond)

        return query

    async def count_sessions(
        self,
        user_id: Optional[str] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
        search: Optional[str] = None,
    ) -> int:
        """Database-level COUNT query with authorization and search filters applied."""
        query = self._build_filtered_query(
            user_id=user_id,
            is_admin=is_admin,
            organizer_email=organizer_email,
            search=search,
        )
        return await query.count()

    async def list_session_keys_filtered(
        self,
        user_id: Optional[str] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[dict]:
        """
        Lightweight index/key scan: selects ONLY session_id and timestamp.
        Avoids reading large text/JSON columns (resume, jd, transcript, final_report).
        Orders by timestamp descending with session_id as deterministic tie-breaker.
        """
        query = self._build_filtered_query(
            user_id=user_id,
            is_admin=is_admin,
            organizer_email=organizer_email,
            search=search,
        )
        rows = await query.order_by("-timestamp", "-session_id").values("session_id", "timestamp")
        return [
            {
                "session_id": str(r["session_id"]),
                "timestamp": r["timestamp"].isoformat() if r.get("timestamp") else None
            }
            for r in rows
        ]

    async def load_sessions_by_ids(self, session_ids: List[str]) -> Dict[str, dict]:
        """
        Loads full session records ONLY for the requested page of session IDs.
        """
        if not session_ids:
            return {}
        uuid_list = []
        for sid in session_ids:
            try:
                uuid_list.append(uuid.UUID(str(sid)))
            except ValueError:
                pass
        if not uuid_list:
            return {}
        sessions = await CopilotSessionModel.filter(session_id__in=uuid_list)
        return {
            str(s.session_id): {
                "session_id": str(s.session_id),
                "timestamp": s.timestamp.isoformat() if s.timestamp else None,
                "user_id": str(s.user_id) if getattr(s, "user_id", None) else None,
                "organizer_email": getattr(s, "organizer_email", None),
                "organizer": getattr(s, "organizer_email", None),
                "interviewer": getattr(s, "interviewer", None),
                "candidate_name": getattr(s, "candidate_name", None),
                "jd": s.jd,
                "resume": s.resume,
                "custom_prompt": s.custom_prompt,
                "transcript": s.transcript,
                "final_report": s.final_report,
                "meeting_started_at": s.meeting_started_at.isoformat() if s.meeting_started_at else None,
                "meeting_ended_at": s.meeting_ended_at.isoformat() if s.meeting_ended_at else None,
                "meeting_duration_seconds": s.meeting_duration_seconds,
            }
            for s in sessions
        }

    async def list_sessions(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        user_id: Optional[str] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[dict]:
        # Fetch session details ordered by timestamp descending and session_id tie-breaker
        query = self._build_filtered_query(
            user_id=user_id,
            is_admin=is_admin,
            organizer_email=organizer_email,
            search=search,
        )
        query = query.order_by("-timestamp", "-session_id")
        if offset and offset > 0:
            query = query.offset(offset)
        if limit is not None and limit > 0:
            query = query.limit(limit)
        sessions = await query
        return [
            {
                "session_id": str(s.session_id),
                "timestamp": s.timestamp.isoformat() if s.timestamp else None,
                "user_id": str(s.user_id) if getattr(s, "user_id", None) else None,
                "organizer_email": getattr(s, "organizer_email", None),
                "organizer": getattr(s, "organizer_email", None),
                "interviewer": getattr(s, "interviewer", None),
                "candidate_name": getattr(s, "candidate_name", None),
                "jd": s.jd,
                "resume": s.resume,
                "custom_prompt": s.custom_prompt,
                "transcript": s.transcript,
                "final_report": s.final_report,
                "meeting_started_at": s.meeting_started_at.isoformat() if s.meeting_started_at else None,
                "meeting_ended_at": s.meeting_ended_at.isoformat() if s.meeting_ended_at else None,
                "meeting_duration_seconds": s.meeting_duration_seconds,
            }
            for s in sessions
        ]

    async def record_meeting_start(
        self,
        session_id: Union[str, uuid.UUID],
        start_time: Optional[datetime.datetime] = None
    ) -> Optional[datetime.datetime]:
        """
        Record the authoritative timestamp when the bot actually enters/connects to the Teams meeting.
        Idempotent: If meeting_started_at is already set, does nothing and preserves first start time.
        """
        try:
            sid_uuid = uuid.UUID(str(session_id))
        except ValueError:
            logger.warning(f"record_meeting_start: invalid UUID '{session_id}'")
            return None

        session = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
        if not session:
            logger.warning(f"record_meeting_start: session not found '{session_id}'")
            return None

        if session.meeting_started_at is not None:
            # Idempotent: do not reset or overwrite existing start timestamp
            return session.meeting_started_at

        now = start_time or datetime.datetime.now(datetime.timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=datetime.timezone.utc)

        session.meeting_started_at = now
        await session.save(update_fields=["meeting_started_at"])
        logger.info(f"[MeetingDuration] Recorded meeting_started_at={now.isoformat()} for session={session_id}")
        return session.meeting_started_at

    async def finalize_meeting_duration(
        self,
        session_id: Union[str, uuid.UUID],
        end_time: Optional[datetime.datetime] = None
    ) -> Optional[int]:
        """
        Record the authoritative meeting end time and compute meeting_duration_seconds.
        Idempotent: If meeting_ended_at is already set, does nothing and returns existing duration.
        Handles:
          - Start before end: computes duration in seconds.
          - End without start: persists meeting_ended_at, leaves duration None, logs anomaly.
          - Negative duration: rejects negative duration (leaves None), logs warning.
        """
        try:
            sid_uuid = uuid.UUID(str(session_id))
        except ValueError:
            logger.warning(f"finalize_meeting_duration: invalid UUID '{session_id}'")
            return None

        session = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
        if not session:
            logger.warning(f"finalize_meeting_duration: session not found '{session_id}'")
            return None

        if session.meeting_ended_at is not None:
            # Idempotent: already finalized
            return session.meeting_duration_seconds

        now = end_time or datetime.datetime.now(datetime.timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=datetime.timezone.utc)

        session.meeting_ended_at = now
        update_fields = ["meeting_ended_at"]

        if session.meeting_started_at is not None:
            started_at = session.meeting_started_at
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=datetime.timezone.utc)

            delta = (now - started_at).total_seconds()
            if delta < 0:
                logger.warning(
                    f"[MeetingDuration] Anomaly: meeting_ended_at ({now.isoformat()}) < "
                    f"meeting_started_at ({started_at.isoformat()}) for session {session_id}. Negative duration rejected."
                )
                session.meeting_duration_seconds = None
            else:
                session.meeting_duration_seconds = int(delta)
                update_fields.append("meeting_duration_seconds")
                logger.info(
                    f"[MeetingDuration] Finalized meeting duration: {session.meeting_duration_seconds}s "
                    f"(start={started_at.isoformat()}, end={now.isoformat()}) for session={session_id}"
                )
        else:
            logger.warning(
                f"[MeetingDuration] Anomaly: End event recorded without meeting_started_at for session {session_id}. "
                f"Duration left NULL."
            )
            session.meeting_duration_seconds = None

        await session.save(update_fields=update_fields)
        return session.meeting_duration_seconds

    # Convenient alias
    record_meeting_end = finalize_meeting_duration
