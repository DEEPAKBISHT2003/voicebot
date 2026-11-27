import inspect
import uuid
import secrets
import hashlib
import hmac
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, Union
from loguru import logger
from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    ProgrammingLanguage,
    DEFAULT_LANGUAGES,
    DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES,
    MIN_QUESTIONS,
    MAX_QUESTIONS,
)
from services.copilot.src.technical_coding.jd_analyzer import analyze_jd_for_coding
from services.copilot.src.technical_coding.schemas import TechnicalCodingConfig
from services.copilot.src.technical_coding.models import TechnicalCodingSessionModel
from services.copilot.src.models.copilot import CopilotSessionModel


JD_MANAGED_CONFIG_KEYS = {
    "enabled",
    "query_languages",
    "languages",
    "difficulty",
    "number_of_questions",
    "topics",
    "original_technologies",
    "non_coding_skills",
    "jd_experience_years",
    "questions_per_topic",
    "jd_derived",
}


class TechnicalSessionService:
    """
    Manages the lifecycle, configuration, and state transitions of Technical Coding Sessions.
    Guarantees strict 1:1 relationship with Copilot sessions and idempotent initialization.
    """

    @staticmethod
    async def refresh_jd_derived_config_if_needed(
        tech_session: TechnicalCodingSessionModel,
        parent_jd: Optional[str] = None,
    ) -> TechnicalCodingSessionModel:
        """
        Refreshes legacy (non-JD-derived) session configuration from the parent Copilot JD
        by merging only JD_MANAGED_CONFIG_KEYS and preserving all other keys (e.g. token metadata,
        custom keys) and all existing session artifacts.
        """
        existing_cfg = dict(tech_session.configuration or {})
        if existing_cfg.get("jd_derived"):
            return tech_session

        jd_text = parent_jd
        if jd_text is None:
            parent = await CopilotSessionModel.get_or_none(session_id=tech_session.copilot_session_id)
            if not parent:
                return tech_session
            jd_text = parent.jd

        derived = TechnicalSessionService.build_jd_derived_config(jd_text)
        derived_dict = derived.model_dump() if hasattr(derived, "model_dump") else derived.dict()
        merged = dict(existing_cfg)
        for key in JD_MANAGED_CONFIG_KEYS:
            if key in derived_dict:
                merged[key] = derived_dict[key]
        tech_session.configuration = merged
        save_res = tech_session.save(update_fields=["configuration"])
        if inspect.isawaitable(save_res):
            await save_res
        return tech_session

    @staticmethod
    def build_jd_derived_config(jd: Optional[str]) -> TechnicalCodingConfig:
        """
        Builds a TechnicalCodingConfig derived exclusively from the Job Description.
        Never reads or accepts candidate resume data.
        """
        analysis = analyze_jd_for_coding(jd)
        supported_exec_langs = {lang.value for lang in ProgrammingLanguage}
        exec_langs = [lang for lang in analysis.executable_languages if lang in supported_exec_langs]

        planned_questions = max(MIN_QUESTIONS, min(analysis.recommended_number_of_questions, MAX_QUESTIONS))
        return TechnicalCodingConfig(
            enabled=True,
            query_languages=analysis.query_languages,
            languages=exec_langs,
            difficulty=analysis.difficulty,
            number_of_questions=planned_questions,
            topics=analysis.coding_topics,
            original_technologies=analysis.original_technologies,
            non_coding_skills=analysis.non_coding_skills,
            jd_experience_years=analysis.jd_experience_years,
            questions_per_topic=analysis.questions_per_topic,
            jd_derived=True,
        )

    @staticmethod
    async def create_or_get_technical_session(
        copilot_session_id: Union[str, uuid.UUID],
        config: Optional[Union[TechnicalCodingConfig, Dict[str, Any]]] = None,
    ) -> Optional[TechnicalCodingSessionModel]:
        """
        Idempotently creates a TechnicalCodingSessionModel linked to the given Copilot session.
        If a session already exists for this copilot_session_id, returns it without creating a duplicate.
        """
        sid = uuid.UUID(str(copilot_session_id))

        # Check for existing record
        existing = await TechnicalCodingSessionModel.get_or_none(copilot_session_id=sid)
        if existing:
            await TechnicalSessionService.refresh_jd_derived_config_if_needed(existing)
            logger.info(f"[TechnicalCoding] Session already exists for copilot_session {sid}: {existing.id} (status={existing.status})")
            return existing

        # Ensure parent CopilotSessionModel exists in database
        copilot_parent = await CopilotSessionModel.get_or_none(session_id=sid)
        if not copilot_parent:
            logger.warning(f"[TechnicalCoding] Cannot create technical session: CopilotSessionModel '{sid}' not found")
            return None

        # Always derive configuration exclusively from JD (ignore any caller-supplied overrides)
        derived = TechnicalSessionService.build_jd_derived_config(copilot_parent.jd)
        config_dict = derived.model_dump() if hasattr(derived, "model_dump") else derived.dict()

        try:
            tech_session = await TechnicalCodingSessionModel.create(
                id=uuid.uuid4(),
                copilot_session=copilot_parent,
                status=TechnicalSessionStatus.CREATED.value,
                configuration=config_dict,
            )
            logger.info(f"[TechnicalCoding] Created technical coding session {tech_session.id} for copilot_session {sid}")
            return tech_session
        except Exception as e:
            # Race condition safeguard: re-check if created concurrently
            logger.debug(f"[TechnicalCoding] Notice during session creation: {e}")
            existing_after = await TechnicalCodingSessionModel.get_or_none(copilot_session_id=sid)
            if existing_after:
                return existing_after
            raise

    @staticmethod
    async def get_technical_session(
        copilot_session_id: Union[str, uuid.UUID]
    ) -> Optional[TechnicalCodingSessionModel]:
        """Retrieves the associated TechnicalCodingSessionModel for a given copilot_session_id."""
        sid = uuid.UUID(str(copilot_session_id))
        session = await TechnicalCodingSessionModel.get_or_none(copilot_session_id=sid)
        if session:
            await TechnicalSessionService.refresh_jd_derived_config_if_needed(session)
        return session

    @staticmethod
    async def is_technical_round_enabled(
        copilot_session_id: Union[str, uuid.UUID]
    ) -> bool:
        """Checks whether technical coding was enabled for this copilot session."""
        session = await TechnicalSessionService.get_technical_session(copilot_session_id)
        if not session or not session.configuration:
            return False
        return bool(session.configuration.get("enabled", False))

    @staticmethod
    def hash_candidate_token(raw_token: str) -> str:
        """Computes deterministic SHA-256 hash of a candidate access token."""
        return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()

    @staticmethod
    def generate_raw_token() -> str:
        """
        Generates a cryptographically secure, high-entropy URL-safe access token (256 bits).
        Uses Python's secrets module backed by system CSPRNG.
        """
        return secrets.token_urlsafe(32)

    @staticmethod
    async def generate_candidate_link(
        copilot_session_id: Union[str, uuid.UUID],
        duration_minutes: int = DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES,
        base_url: str = "",
    ) -> Dict[str, Any]:
        """
        Generates or regenerates a cryptographically secure, temporary candidate link.
        - Employs 256 bits of entropy.
        - Overwrites previous token hash, immediately invalidating any previously issued link.
        - Stores only the SHA-256 hash; raw token is NEVER persisted in database or logged.
        - Returned once in response for the interviewer to share.
        """
        sid = uuid.UUID(str(copilot_session_id))
        session = await TechnicalSessionService.create_or_get_technical_session(sid)
        if not session:
            raise ValueError(f"Cannot generate candidate link: Copilot session {sid} not found")

        # Duration validation: minimum 15 mins, maximum 72 hours (4320 mins), default 75
        safe_duration = max(15, min(duration_minutes, 4320))
        now_utc = datetime.now(timezone.utc)
        expires_at = now_utc + timedelta(minutes=safe_duration)

        raw_token = TechnicalSessionService.generate_raw_token()
        token_hash = TechnicalSessionService.hash_candidate_token(raw_token)

        # Update session
        session.candidate_token_hash = token_hash
        session.token_expires_at = expires_at

        # Ensure configuration dict exists and update link lifecycle state
        cfg = dict(session.configuration or {})
        cfg["token_revoked"] = False
        cfg["token_revoked_at"] = None
        cfg["token_duration_minutes"] = safe_duration
        session.configuration = cfg

        if session.status == TechnicalSessionStatus.CREATED.value:
            session.status = TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value

        await session.save()

        # Build candidate URL using URL fragment to protect against referrer and server log leakage
        clean_base = base_url.rstrip("/") if base_url else ""
        candidate_url = f"{clean_base}/candidate/technical-coding#token={raw_token}"

        logger.info(
            f"[TechnicalCoding] Generated candidate access link for session {sid} "
            f"(expires_at={expires_at.isoformat()})"
        )

        return {
            "session_id": str(sid),
            "candidate_url": candidate_url,
            "candidate_token": raw_token,
            "expires_at": expires_at.isoformat(),
            "status": "ACTIVE",
            "message": "Candidate access link generated successfully. Save or share this link now; raw token will not be shown again.",
        }

    @staticmethod
    async def get_candidate_link_status(
        copilot_session_id: Union[str, uuid.UUID]
    ) -> Dict[str, Any]:
        """
        Retrieves current candidate link status for an interviewer without exposing raw token or hash.
        """
        sid = uuid.UUID(str(copilot_session_id))
        session = await TechnicalSessionService.get_technical_session(sid)
        if not session:
            return {
                "session_id": str(sid),
                "has_link": False,
                "status": "NOT_GENERATED",
                "is_expired": False,
                "is_revoked": False,
                "expires_at": None,
                "created_at": None,
                "revoked_at": None,
            }

        cfg = session.configuration or {}
        is_revoked = bool(cfg.get("token_revoked", False))
        revoked_at = cfg.get("token_revoked_at")

        now_utc = datetime.now(timezone.utc)
        is_expired = False
        if session.token_expires_at:
            is_expired = session.token_expires_at < now_utc

        if is_revoked:
            link_status = "REVOKED"
            has_link = False
        elif not session.candidate_token_hash:
            link_status = "NOT_GENERATED"
            has_link = False
        elif is_expired:
            link_status = "EXPIRED"
            has_link = True
        else:
            link_status = "ACTIVE"
            has_link = True

        return {
            "session_id": str(sid),
            "has_link": has_link,
            "status": link_status,
            "is_expired": is_expired,
            "is_revoked": is_revoked,
            "expires_at": session.token_expires_at.isoformat() if session.token_expires_at else None,
            "created_at": session.created_at.isoformat() if session.created_at else None,
            "revoked_at": revoked_at,
        }

    @staticmethod
    async def revoke_candidate_link(
        copilot_session_id: Union[str, uuid.UUID]
    ) -> Optional[Dict[str, Any]]:
        """
        Immediately revokes an active candidate access link.
        Sets candidate_token_hash to None and marks session configuration as revoked.
        """
        sid = uuid.UUID(str(copilot_session_id))
        session = await TechnicalSessionService.get_technical_session(sid)
        if not session:
            return None

        now_utc = datetime.now(timezone.utc)
        cfg = dict(session.configuration or {})
        cfg["token_revoked"] = True
        cfg["token_revoked_at"] = now_utc.isoformat()
        session.configuration = cfg
        session.candidate_token_hash = None  # Immediately break token lookup
        await session.save()

        logger.info(f"[TechnicalCoding] Revoked candidate access link for session {sid}")

        return {
            "session_id": str(sid),
            "status": "REVOKED",
            "message": "Candidate access link revoked successfully.",
        }

    @staticmethod
    async def validate_candidate_token(
        raw_token: str
    ) -> Dict[str, Any]:
        """
        Validates a candidate access token supplied via public candidate route.
        Enforces:
        - Constant-time comparison & deterministic hash lookup
        - Session existence & technical coding enabled status
        - Expiry checking against UTC timestamp
        - Revocation status
        - Returns minimum required data without exposing secrets or interviewer credentials.
        """
        if not raw_token or not isinstance(raw_token, str):
            return {"valid": False, "status": "INVALID", "detail": "Invalid candidate access token"}

        clean_token = raw_token.strip()
        if len(clean_token) < 16:
            return {"valid": False, "status": "INVALID", "detail": "Invalid candidate access token"}

        token_hash = TechnicalSessionService.hash_candidate_token(clean_token)

        # Lookup session by hash
        session = await TechnicalCodingSessionModel.get_or_none(
            candidate_token_hash=token_hash
        ).prefetch_related("copilot_session")

        if not session or not session.candidate_token_hash:
            logger.warning("[CandidateAuth] Token validation failed: token not found or invalid")
            return {"valid": False, "status": "INVALID", "detail": "Invalid or expired candidate access link"}

        # Constant-time comparison for defense-in-depth against timing side channels
        if not hmac.compare_digest(session.candidate_token_hash, token_hash):
            logger.warning(f"[CandidateAuth] Token validation failed: digest mismatch on session {session.copilot_session_id}")
            return {"valid": False, "status": "INVALID", "detail": "Invalid or expired candidate access link"}

        # Check revocation
        cfg = session.configuration or {}
        if cfg.get("token_revoked"):
            logger.warning(f"[CandidateAuth] Token validation failed: link for session {session.copilot_session_id} is revoked")
            return {"valid": False, "status": "REVOKED", "detail": "This candidate access link has been revoked"}

        # Check expiration
        now_utc = datetime.now(timezone.utc)
        if session.token_expires_at and session.token_expires_at < now_utc:
            logger.warning(
                f"[CandidateAuth] Token validation failed: link expired at {session.token_expires_at.isoformat()} (now={now_utc.isoformat()})"
            )
            return {
                "valid": False,
                "status": "EXPIRED",
                "detail": "This candidate access link has expired",
                "expires_at": session.token_expires_at.isoformat(),
            }

        # Check session lifecycle state eligibility (reject ended or failed sessions)
        ineligible_states = {
            TechnicalSessionStatus.COMPLETED.value,
            TechnicalSessionStatus.FAILED.value,
            TechnicalSessionStatus.EXPIRED.value,
        }
        if session.status in ineligible_states:
            logger.warning(
                f"[CandidateAuth] Token validation failed: session {session.copilot_session_id} is in ineligible state '{session.status}'"
            )
            return {
                "valid": False,
                "status": "INELIGIBLE",
                "detail": "This technical coding session is no longer active",
            }

        # Check parent copilot session status and technical coding enabled
        copilot_parent = session.copilot_session
        if not copilot_parent or not getattr(copilot_parent, "technical_coding_enabled", False):
            logger.warning(f"[CandidateAuth] Token validation failed: technical coding round disabled for session {session.copilot_session_id}")
            return {
                "valid": False,
                "status": "DISABLED",
                "detail": "Technical coding round is not enabled for this interview session"
            }

        # Success - return strictly sanitized metadata for candidate entry
        logger.info(f"[CandidateAuth] Successfully validated token for session {session.copilot_session_id}")

        # Check for active published question
        sanitized_q = None
        try:
            from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
            if hasattr(session, "id") and session.id:
                published_q = await TechnicalQuestionService.get_published_question_for_session(session.id)
                if published_q:
                    from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
                    accepted_sub = await TechnicalSubmissionService.get_accepted_submission_for_question(
                        technical_session_id=session.id,
                        question_id=published_q.id,
                    )
                    sanitized_q = TechnicalQuestionService.sanitize_question_for_candidate(
                        published_q,
                        session_config=cfg,
                        accepted_submission=accepted_sub,
                    )
        except Exception as q_err:
            logger.debug(f"[CandidateAuth] Notice while fetching published question: {q_err}")
            sanitized_q = None

        return {
            "valid": True,
            "status": session.status,
            "session_id": str(session.copilot_session_id),
            "technical_session_id": str(session.id),
            "candidate_name": getattr(copilot_parent, "candidate_name", None) or "Candidate",
            "languages": cfg.get("languages") or [],
            "query_languages": cfg.get("query_languages") or [],
            "duration_minutes": cfg.get("duration_minutes", 45),
            "started_at": session.started_at.isoformat() if session.started_at else None,
            "expires_at": session.token_expires_at.isoformat() if session.token_expires_at else None,
            "question": sanitized_q,
        }


