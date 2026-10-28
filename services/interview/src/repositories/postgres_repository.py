import os
import uuid
from typing import List, Optional, Any
from services.interview.src.core.interfaces.repository import IInterviewRepository
from services.interview.src.models.interview import InterviewSessionModel
from services.interview.src.core.config import Settings

class PostgresInterviewRepository(IInterviewRepository):
    """Saves and loads session records from a database using Tortoise ORM."""
    def __init__(self, directory: str = Settings.DEFAULT_STORAGE_DIR):
        self.directory = directory
        os.makedirs(self.directory, exist_ok=True)

    async def create_session(
        self, 
        jd: str, 
        resume: str, 
        custom_prompt: str, 
        resume_filename: str = "resume.txt", 
        resume_base64: str = "",
        user_id: Optional[Any] = None,
        organizer_email: Optional[str] = None,
        interviewer: Optional[str] = None,
        candidate_name: Optional[str] = None,
    ) -> str:
        # Generate a unique session ID
        session_id = uuid.uuid4()
        
        # Create session directory for local audio recording
        session_dir = os.path.join(self.directory, str(session_id))
        os.makedirs(session_dir, exist_ok=True)
        
        # Save JD file locally
        with open(os.path.join(session_dir, "jd.txt"), "w", encoding="utf-8") as f:
            f.write(jd)
            
        # Save Resume file locally
        with open(os.path.join(session_dir, "resume.txt"), "w", encoding="utf-8") as f:
            f.write(resume)
            
        # Decode and save the original resume file if provided
        if resume_base64:
            try:
                import base64
                file_bytes = base64.b64decode(resume_base64)
                target_name = "resume.docx" if resume_filename.lower().endswith(".docx") else ("resume.pdf" if resume_filename.lower().endswith(".pdf") else "resume.txt")
                with open(os.path.join(session_dir, target_name), "wb") as f:
                    f.write(file_bytes)
            except Exception as e:
                from loguru import logger
                logger.error(f"Error saving raw resume file: {e}")
            
        # Save session metadata in database
        clean_interviewer = interviewer if interviewer and interviewer not in ("Appz Meeting Observer", "Mia", "Mia (AI)", "Appz Interviewer") else None
        await InterviewSessionModel.create(
            session_id=session_id,
            user_id=user_id,
            organizer_email=organizer_email,
            interviewer=clean_interviewer,
            candidate_name=candidate_name,
            jd=jd,
            resume=resume,
            custom_prompt=custom_prompt,
            transcript=[]
        )
        return str(session_id)

    async def save_session(self, session_id: str, data: dict) -> None:
        try:
            sid_uuid = uuid.UUID(session_id)
        except ValueError:
            from loguru import logger
            logger.warning(f"save_session: invalid UUID '{session_id}', skipping.")
            return
        await InterviewSessionModel.filter(session_id=sid_uuid).update(
            transcript=data.get("transcript", [])
        )

    async def load_session(self, session_id: str) -> dict:
        try:
            sid_uuid = uuid.UUID(session_id)
        except ValueError:
            raise FileNotFoundError(f"Invalid session id format: '{session_id}'")
        session = await InterviewSessionModel.get_or_none(session_id=sid_uuid)
        if not session:
            raise FileNotFoundError(f"Interview record not found for session: {session_id}")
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
            "transcript": session.transcript
        }

    async def list_sessions(self) -> List[str]:
        # Fetch all session_ids from the database
        sessions = await InterviewSessionModel.all().values_list("session_id", flat=True)
        return [str(sid) for sid in sessions]

    async def list_all_sessions(
        self,
        limit: Optional[int] = None,
        user_id: Optional[str] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
    ) -> List[dict]:
        """Fetch sessions with RBAC ordered by timestamp in a single query."""
        query = InterviewSessionModel.all()
        if not is_admin:
            from tortoise.expressions import Q
            cond = Q()
            if user_id:
                cond |= Q(user_id=user_id)
            if organizer_email:
                cond |= Q(organizer_email=organizer_email)
            query = query.filter(cond)
        query = query.order_by("-timestamp")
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
                "transcript": s.transcript or []
            }
            for s in sessions
        ]
