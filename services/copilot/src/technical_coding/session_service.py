import inspect
import uuid
import secrets
import hashlib
import hmac
from datetime import datetime, timezone, timedelta
import re
from typing import Optional, Dict, Any, Union, Tuple, List
from fastapi import HTTPException
from loguru import logger
from tortoise.transactions import in_transaction
from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    ProgrammingLanguage,
    DEFAULT_LANGUAGES,
    DEFAULT_QUESTIONS_PER_TOPIC,
    DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES,
    MIN_QUESTIONS,
    MAX_QUESTIONS,
)
from services.copilot.src.technical_coding.jd_analyzer import (
    JDCodingAnalysisResult,
    _FRAMEWORK_TO_LANGUAGE,
    analyze_jd_for_coding,
    analyze_jd_for_coding_async,
)
from services.copilot.src.technical_coding.runtime_registry import runtime_registry
from services.copilot.src.technical_coding.schemas import (
    CandidateResponseFormat,
    TechnicalCodingConfig,
    TopicCategory,
    TopicDescriptor,
    TopicProvenance,
)
from services.copilot.src.technical_coding.models import TechnicalCodingSessionModel
from services.copilot.src.models.copilot import CopilotSessionModel


JD_MANAGED_CONFIG_KEYS = {
    "enabled",
    "query_languages",
    "languages",
    "difficulty",
    "number_of_questions",
    "topics",
    "jd_topics",
    "topic_details",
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

        derived = await TechnicalSessionService.build_jd_derived_config_async(jd_text)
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
    def _config_from_analysis(analysis: JDCodingAnalysisResult) -> TechnicalCodingConfig:
        """Builds a single consistent TechnicalCodingConfig from normalized JD analysis."""
        planned_questions = max(MIN_QUESTIONS, min(analysis.recommended_number_of_questions, MAX_QUESTIONS))
        return TechnicalCodingConfig(
            enabled=True,
            query_languages=list(analysis.query_languages),
            languages=list(analysis.programming_languages),
            difficulty=analysis.difficulty,
            number_of_questions=planned_questions,
            topics=list(analysis.coding_topics),
            jd_topics=list(analysis.coding_topics),
            topic_details=list(analysis.topic_details),
            original_technologies=list(analysis.original_technologies),
            non_coding_skills=list(analysis.non_coding_skills),
            jd_experience_years=analysis.jd_experience_years,
            questions_per_topic=analysis.questions_per_topic,
            jd_derived=True,
        )

    @staticmethod
    def build_jd_derived_config(jd: Optional[str]) -> TechnicalCodingConfig:
        """
        Synchronously builds a TechnicalCodingConfig derived exclusively from the Job Description.
        Never reads or accepts candidate resume data.
        """
        analysis = analyze_jd_for_coding(jd)
        return TechnicalSessionService._config_from_analysis(analysis)

    @staticmethod
    async def build_jd_derived_config_async(jd: Optional[str]) -> TechnicalCodingConfig:
        """
        Asynchronously builds a TechnicalCodingConfig using dynamic LLM JD extraction
        with deterministic normalization and fallback. Never reads candidate resume data.
        """
        analysis = await analyze_jd_for_coding_async(jd)
        return TechnicalSessionService._config_from_analysis(analysis)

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
        derived = await TechnicalSessionService.build_jd_derived_config_async(copilot_parent.jd)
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
            "runtime_languages": runtime_registry.get_integrated_runtime_languages(),
            "topic_details": cfg.get("topic_details") or [],
            "duration_minutes": cfg.get("duration_minutes", 45),
            "started_at": session.started_at.isoformat() if session.started_at else None,
            "expires_at": session.token_expires_at.isoformat() if session.token_expires_at else None,
            "question": sanitized_q,
        }

    @staticmethod
    def _slugify_topic_id(raw_topic: str) -> str:
        norm = runtime_registry.normalize_language_id(raw_topic)
        if norm in ("c++", "cpp"):
            return "cpp"
        if norm in ("c#", "csharp"):
            return "csharp"
        slug = re.sub(r"[^a-z0-9]+", "_", norm).strip("_")
        return slug[:64]

    @staticmethod
    def _build_interviewer_topic_descriptor(
        raw_topic: str,
        category: Optional[TopicCategory] = None,
        response_format: Optional[CandidateResponseFormat] = None,
        existing_languages: Optional[List[str]] = None,
    ) -> TopicDescriptor:
        clean_label = re.sub(r"\s+", " ", (raw_topic or "").strip())
        if not clean_label or len(clean_label) < 2:
            raise HTTPException(status_code=400, detail="Topic name must be at least 2 characters.")
        if any(ord(ch) < 32 for ch in clean_label):
            raise HTTPException(status_code=400, detail="Topic name contains invalid control characters.")

        norm = runtime_registry.normalize_language_id(clean_label)
        sql_aliases = {
            "sql", "xquery", "postgresql", "postgres", "mysql", "sqlite", "sqlite3",
            "mssql", "sql server", "mariadb", "pl/sql", "t-sql", "tsql", "oracle sql",
            "snowflake", "redshift", "bigquery", "kafka", "apache kafka", "spark sql",
        }
        system_design_aliases = {
            "system design", "system_design", "api design", "api_design",
            "architecture", "system architecture", "distributed systems", "microservices",
        }
        dsa_aliases = {
            "dsa", "data structures", "algorithms", "data structures and algorithms",
            "data structures & algorithms", "coding", "problem solving",
        }

        if category == TopicCategory.QUERY_GENERALIZED or norm in sql_aliases or runtime_registry.is_query_language(norm):
            return TopicDescriptor(
                id="sql",
                label="SQL",
                category=TopicCategory.QUERY_GENERALIZED,
                source=TopicProvenance.INTERVIEWER_ADDED,
                context_technologies=[clean_label] if norm != "sql" else [],
                response_format=response_format or CandidateResponseFormat.QUERY,
                editor_language="sql",
            )

        slug = TechnicalSessionService._slugify_topic_id(clean_label)
        if not slug:
            raise HTTPException(status_code=400, detail="Topic name must contain alphanumeric characters.")

        if category == TopicCategory.SYSTEM_API_DESIGN or norm in system_design_aliases:
            return TopicDescriptor(
                id=slug,
                label=clean_label,
                category=TopicCategory.SYSTEM_API_DESIGN,
                source=TopicProvenance.INTERVIEWER_ADDED,
                response_format=response_format or CandidateResponseFormat.TEXT_OR_CODE,
                editor_language=None,
            )

        if category == TopicCategory.ALGORITHM_DATA_STRUCTURE or norm in dsa_aliases:
            default_editor = (existing_languages[0] if existing_languages else "python")
            return TopicDescriptor(
                id=slug,
                label=clean_label,
                category=TopicCategory.ALGORITHM_DATA_STRUCTURE,
                source=TopicProvenance.INTERVIEWER_ADDED,
                response_format=response_format or CandidateResponseFormat.CODE,
                editor_language=default_editor,
            )

        if category == TopicCategory.DATA_CODING_DOMAIN:
            return TopicDescriptor(
                id=slug,
                label=clean_label,
                category=TopicCategory.DATA_CODING_DOMAIN,
                source=TopicProvenance.INTERVIEWER_ADDED,
                response_format=response_format or CandidateResponseFormat.TEXT_OR_CODE,
                editor_language=None,
            )

        # Known framework aliases normalize to their parent programming language while retaining context
        lower_clean = clean_label.lower()
        if category in (None, TopicCategory.PROGRAMMING_LANGUAGE) and (
            lower_clean in _FRAMEWORK_TO_LANGUAGE or lower_clean in ("react", "reactjs")
        ):
            if lower_clean in ("react", "reactjs"):
                parent_lang = "typescript" if "typescript" in (existing_languages or []) else "javascript"
            else:
                parent_lang = _FRAMEWORK_TO_LANGUAGE[lower_clean]
            cap = runtime_registry.get_capability(parent_lang)
            return TopicDescriptor(
                id=parent_lang,
                label=cap.display_label,
                category=TopicCategory.PROGRAMMING_LANGUAGE,
                source=TopicProvenance.INTERVIEWER_ADDED,
                context_technologies=[clean_label],
                response_format=response_format or CandidateResponseFormat.CODE,
                editor_language=cap.editor_language or parent_lang,
            )

        # Reject purely non-coding infra/ops tokens when category is not explicitly set
        infra_only = {
            "aws", "amazon web services", "azure", "gcp", "google cloud",
            "docker", "kubernetes", "k8s", "terraform", "ansible",
            "jenkins", "ci/cd", "github actions", "gitlab ci", "helm",
            "nginx", "prometheus", "grafana", "linux", "ec2", "s3", "eks", "aks",
        }
        if category is None and (norm in infra_only or lower_clean in infra_only):
            raise HTTPException(
                status_code=400,
                detail=f"'{clean_label}' is an infrastructure/cloud tool rather than a coding topic.",
            )

        # Multi-word non-language technical topics default to general domain unless explicitly PROGRAMMING_LANGUAGE
        if category is None and " " in clean_label and not runtime_registry.is_known_language_id(norm):
            return TopicDescriptor(
                id=slug,
                label=clean_label,
                category=TopicCategory.DATA_CODING_DOMAIN,
                source=TopicProvenance.INTERVIEWER_ADDED,
                response_format=response_format or CandidateResponseFormat.TEXT_OR_CODE,
                editor_language=None,
            )

        # Programming language (integrated runtime or Submit-only, including unfamiliar like Elixir)
        if runtime_registry.is_non_language_identifier(clean_label):
            raise HTTPException(
                status_code=400,
                detail=f"'{clean_label}' is not a standalone programming language topic.",
            )
        cap = runtime_registry.get_capability(norm)
        display = cap.display_label if runtime_registry.is_known_language_id(norm) else clean_label
        return TopicDescriptor(
            id=norm,
            label=display,
            category=TopicCategory.PROGRAMMING_LANGUAGE,
            source=TopicProvenance.INTERVIEWER_ADDED,
            response_format=response_format or CandidateResponseFormat.CODE,
            editor_language=cap.editor_language or norm,
        )

    @staticmethod
    async def add_interviewer_topic(
        copilot_session_id: Union[str, uuid.UUID],
        raw_topic: str,
        category: Optional[TopicCategory] = None,
        response_format: Optional[CandidateResponseFormat] = None,
    ) -> Tuple[TopicDescriptor, TechnicalCodingConfig]:
        """
        Atomically adds an interviewer-authored topic to an active Technical Coding Session
        under a row-level database lock (select_for_update) without modifying jd_topics.
        """
        sid = uuid.UUID(str(copilot_session_id))
        async with in_transaction() as conn:
            tech_session = await (
                TechnicalCodingSessionModel.filter(copilot_session_id=sid)
                .select_for_update()
                .using_db(conn)
                .first()
            )
            if not tech_session:
                raise HTTPException(status_code=400, detail="Technical coding round is not initialized for this session")

            ineligible = {
                TechnicalSessionStatus.COMPLETED.value,
                TechnicalSessionStatus.EXPIRED.value,
                TechnicalSessionStatus.FAILED.value,
            }
            if tech_session.status in ineligible:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot add topics after the technical coding round has ended.",
                )

            cfg = dict(tech_session.configuration or {})
            existing_topics = list(cfg.get("topics") or [])
            existing_langs = list(cfg.get("languages") or [])
            existing_query_langs = list(cfg.get("query_languages") or [])
            existing_details = list(cfg.get("topic_details") or [])

            # Preserve immutable JD-derived snapshot even on legacy sessions
            if cfg.get("jd_topics") is None:
                cfg["jd_topics"] = [
                    runtime_registry.normalize_language_id(str(t))
                    for t in existing_topics
                    if str(t).strip()
                ]

            descriptor = TechnicalSessionService._build_interviewer_topic_descriptor(
                raw_topic=raw_topic,
                category=category,
                response_format=response_format,
                existing_languages=existing_langs,
            )

            existing_ids = {
                runtime_registry.normalize_language_id(str(t))
                for t in existing_topics
                if str(t).strip()
            }
            for td in existing_details:
                if isinstance(td, dict) and td.get("id"):
                    existing_ids.add(runtime_registry.normalize_language_id(str(td["id"])))

            if descriptor.id in existing_ids:
                raise HTTPException(
                    status_code=409,
                    detail=f"Topic '{descriptor.label}' already exists in this session.",
                )

            existing_topics.append(descriptor.id)
            if descriptor.category == TopicCategory.PROGRAMMING_LANGUAGE:
                if descriptor.id not in existing_langs:
                    existing_langs.append(descriptor.id)
            elif descriptor.category == TopicCategory.QUERY_GENERALIZED:
                if descriptor.id not in existing_query_langs:
                    existing_query_langs.append(descriptor.id)

            desc_dict = descriptor.model_dump() if hasattr(descriptor, "model_dump") else descriptor.dict()
            existing_details.append(desc_dict)

            q_per_topic = int(cfg.get("questions_per_topic") or DEFAULT_QUESTIONS_PER_TOPIC)
            cfg["topics"] = existing_topics
            cfg["languages"] = existing_langs
            cfg["query_languages"] = existing_query_langs
            cfg["topic_details"] = existing_details
            cfg["number_of_questions"] = max(MIN_QUESTIONS, min(len(existing_topics) * q_per_topic, MAX_QUESTIONS))

            try:
                validated = TechnicalCodingConfig(**cfg)
            except ValueError as ve:
                raise HTTPException(status_code=400, detail=str(ve))

            tech_session.configuration = validated.model_dump() if hasattr(validated, "model_dump") else validated.dict()
            save_res = tech_session.save(update_fields=["configuration"], using_db=conn)
            if inspect.isawaitable(save_res):
                await save_res

            return descriptor, validated


