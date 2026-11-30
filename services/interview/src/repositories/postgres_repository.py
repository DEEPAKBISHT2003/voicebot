import os
import uuid
import datetime
from typing import List, Optional, Any, Dict, Tuple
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

    def _build_filtered_query(
        self,
        user_id: Optional[str] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
        search: Optional[str] = None,
    ):
        """Constructs an optimized Tortoise ORM query with RBAC and search filters."""
        from tortoise.expressions import Q
        query = InterviewSessionModel.all()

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
            # Try full UUID or partial match where supported
            try:
                val_uuid = uuid.UUID(term)
                search_cond |= Q(session_id=val_uuid)
            except ValueError:
                # On SQLite, UUID is stored as text so session_id__icontains works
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
        Avoids reading large text columns (resume, jd, transcript).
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
        sessions = await InterviewSessionModel.filter(session_id__in=uuid_list)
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
                "transcript": s.transcript or []
            }
            for s in sessions
        }

    async def list_all_sessions(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        user_id: Optional[str] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[dict]:
        """Fetch sessions with RBAC ordered by timestamp descending and session_id tie-breaker."""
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
                "transcript": s.transcript or []
            }
            for s in sessions
        ]

    async def query_unified_page(
        self,
        user_id: Optional[Any] = None,
        is_admin: bool = False,
        organizer_email: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
        start_utc: Optional[datetime.datetime] = None,
        end_utc: Optional[datetime.datetime] = None,
    ) -> Tuple[int, List[dict]]:
        """
        Executes a database-level unified, deduplicated, ordered, and paginated query
        across interview_sessions and copilot_sessions using a single query execution.
        Supports full-text search, target user filtering, date boundary filtering [start_utc, end_utc),
        and offset-limit pagination.
        """
        from tortoise import Tortoise
        conn = Tortoise.get_connection("default")
        dialect = getattr(conn.capabilities, "dialect", "")

        where_clauses = []
        base_params: List[Any] = []

        if not is_admin or (user_id and str(user_id).lower() not in ("all", "all_users", "*")):
            parsed_uid = None
            if user_id:
                try:
                    parsed_uid = uuid.UUID(str(user_id))
                except Exception:
                    parsed_uid = None
            
            uid_param = parsed_uid if (dialect == "postgres" and parsed_uid) else (str(parsed_uid) if parsed_uid else user_id)
            if uid_param is not None:
                where_clauses.append(
                    "(user_id = ? OR organizer_email = ? OR session_id IN ("
                    "SELECT session_id FROM interview_participants "
                    "WHERE user_id = ? AND status = 'ACTIVE' AND revoked_at IS NULL"
                    "))"
                )
                base_params.extend([uid_param, organizer_email, uid_param])
            else:
                where_clauses.append("(user_id = ? OR organizer_email = ?)")
                base_params.extend([uid_param, organizer_email])

        if search:
            search_str = search.strip()
            pattern = f"%{search_str}%"
            where_clauses.append(
                "(CAST(session_id AS TEXT) LIKE ? OR LOWER(candidate_name) LIKE LOWER(?) OR LOWER(interviewer) LIKE LOWER(?) OR LOWER(organizer_email) LIKE LOWER(?))"
            )
            base_params.extend([pattern, pattern, pattern, pattern])

        if start_utc and end_utc:
            where_clauses.append("(COALESCE(meeting_started_at, timestamp) >= ? AND COALESCE(meeting_started_at, timestamp) < ?)")
            base_params.extend([start_utc, end_utc])

        where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        def format_sql(sql: str) -> str:
            if dialect == "postgres":
                parts = sql.split("?")
                out = []
                for i, part in enumerate(parts[:-1]):
                    out.append(part)
                    out.append(f"${i+1}")
                out.append(parts[-1])
                return "".join(out)
            return sql

        # 1. Total distinct sessions count query
        count_sql = f"""
        SELECT COUNT(*) AS total FROM (
            SELECT session_id FROM interview_sessions{where_sql}
            UNION
            SELECT session_id FROM copilot_sessions{where_sql}
        ) union_cnt;
        """
        count_params = base_params + base_params
        count_rows = await conn.execute_query_dict(format_sql(count_sql), count_params)
        total = count_rows[0]["total"] if count_rows else 0

        if total == 0 or limit <= 0:
            return total, []

        # 2. Paginated page keys query with database LIMIT and OFFSET
        page_sql = f"""
        SELECT session_id, MAX(timestamp) AS timestamp, MIN(src) AS src
        FROM (
            SELECT CAST(session_id AS TEXT) AS session_id, timestamp, 'interview' AS src
            FROM interview_sessions{where_sql}
            UNION ALL
            SELECT CAST(session_id AS TEXT) AS session_id, timestamp, 'copilot' AS src
            FROM copilot_sessions{where_sql}
        ) all_s
        GROUP BY session_id
        ORDER BY MAX(timestamp) DESC, session_id DESC
        LIMIT ? OFFSET ?;
        """
        page_params = count_params + [limit, offset]
        page_rows = await conn.execute_query_dict(format_sql(page_sql), page_params)

        formatted_keys = [
            {
                "session_id": str(r["session_id"]),
                "timestamp": str(r["timestamp"]) if r["timestamp"] else None,
                "src": r.get("src")
            }
            for r in page_rows
        ]
        return total, formatted_keys

