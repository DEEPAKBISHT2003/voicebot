import uuid
from typing import Optional, Any
from fastapi import HTTPException
from loguru import logger

from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.constants import TechnicalSessionStatus
from services.copilot.src.technical_coding.piston_client import PistonClient, piston_client
from services.copilot.src.technical_coding.execution_schemas import (
    CandidateCodeExecutionRequest,
    CodeExecutionResult,
)
from services.copilot.src.technical_coding.rate_limiter import candidate_execution_rate_limiter


class TechnicalExecutionService:
    """
    Orchestrates candidate code runs in an isolated Piston execution environment.
    Enforces candidate authorization, session lifecycle validation, concurrency guards,
    and rate limiting without exposing credentials, tokens, or candidate code.
    """

    def __init__(self, execution_client: Optional[Any] = None, judge0_client: Optional[Any] = None):
        # Support execution_client or legacy judge0_client parameter
        self.execution_client = execution_client or judge0_client or piston_client

    async def execute_code(
        self,
        request: CandidateCodeExecutionRequest,
        client_ip: str,
    ) -> CodeExecutionResult:
        """
        Coordinates candidate code execution flow.
        1. Validates candidate access token server-side.
        2. Validates session state and active status.
        3. Enforces execution concurrency (max 1 active run per session).
        4. Enforces execution rate limits.
        5. Invokes isolated remote Piston execution sandbox.
        6. Returns sanitized execution output.
        """
        req_id = str(uuid.uuid4())[:8]

        # 1. Server-side candidate token validation
        auth_res = await TechnicalSessionService.validate_candidate_token(request.token)
        if not auth_res.get("valid"):
            status_val = auth_res.get("status", "INVALID")
            logger.warning(f"[CodeExecution] Auth failed for candidate run (req={req_id}, status={status_val})")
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

        session_id = auth_res.get("session_id") or "unknown"
        session_status = auth_res.get("status")

        # 2. Server-side round-state enforcement
        if session_status == TechnicalSessionStatus.PAUSED.value:
            logger.warning(
                f"[CodeExecution] Execution rejected: session {session_id[:8]}... is currently paused"
            )
            raise HTTPException(
                status_code=400,
                detail="The coding round is currently paused by the interviewer",
            )

        if session_status in (
            TechnicalSessionStatus.COMPLETED.value,
            TechnicalSessionStatus.FAILED.value,
            TechnicalSessionStatus.EXPIRED.value,
        ):
            logger.warning(
                f"[CodeExecution] Execution rejected: session {session_id[:8]}... is in inactive state '{session_status}'"
            )
            raise HTTPException(
                status_code=400,
                detail="This technical coding round has ended or is inactive",
            )

        published_question = auth_res.get("question")
        if not published_question:
            logger.warning(
                f"[CodeExecution] Execution rejected: session {session_id[:8]}... has no active published question"
            )
            raise HTTPException(
                status_code=400,
                detail="No active coding question is published for this session",
            )

        # 2a. Enforce persisted submission lock (reject Run once question has an accepted submission)
        if published_question.get("is_submitted"):
            raise HTTPException(
                status_code=409,
                detail="This question has already been submitted and is locked.",
            )
        tech_sess_id_raw = auth_res.get("technical_session_id")
        q_id_raw = published_question.get("id")
        if tech_sess_id_raw and q_id_raw:
            try:
                from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
                accepted_sub = await TechnicalSubmissionService.get_accepted_submission_for_question(
                    technical_session_id=uuid.UUID(str(tech_sess_id_raw)),
                    question_id=uuid.UUID(str(q_id_raw)),
                )
                if accepted_sub:
                    raise HTTPException(
                        status_code=409,
                        detail="This question has already been submitted and is locked.",
                    )
            except HTTPException:
                raise
            except (ValueError, TypeError):
                pass

        # 2b. Enforce session & published question language assignment (fail-closed)
        req_lang = (request.language or "").lower().strip()
        session_allowed_langs = [str(l).lower().strip() for l in (auth_res.get("languages") or []) if str(l).strip()]
        question_allowed_langs = [
            str(l).lower().strip()
            for l in (published_question.get("supported_languages") or [])
            if str(l).strip()
        ]
        if not session_allowed_langs or req_lang not in session_allowed_langs:
            raise HTTPException(
                status_code=400,
                detail=f"Language '{req_lang}' is not enabled for this coding session.",
            )
        if not question_allowed_langs or req_lang not in question_allowed_langs:
            allowed_str = ", ".join(question_allowed_langs) if question_allowed_langs else "none"
            raise HTTPException(
                status_code=400,
                detail=f"Language '{req_lang}' is not allowed for the published question. Allowed: {allowed_str}",
            )

        # 3. Check candidate execution rate limit
        is_limited, retry_after = candidate_execution_rate_limiter.is_rate_limited(session_id)
        if is_limited:
            logger.warning(
                f"[CodeExecution] Session {session_id[:8]}... exceeded execution rate limit (retry_after={retry_after}s)"
            )
            raise HTTPException(
                status_code=429,
                detail=f"Execution rate limit exceeded. Please wait {retry_after} seconds before running code again.",
            )

        # 3. Enforce strict single-concurrency execution slot per candidate session
        acquired = candidate_execution_rate_limiter.acquire_slot(session_id)
        if not acquired:
            logger.warning(
                f"[CodeExecution] Concurrent execution rejected for session {session_id[:8]}... (already running)"
            )
            raise HTTPException(
                status_code=429,
                detail="An execution is already in progress for this session. Please wait for it to complete.",
            )

        # 4. Invoke Piston sandbox within concurrency release guard
        try:
            candidate_execution_rate_limiter.record_execution(session_id)
            result = await self.execution_client.execute_code(
                language=request.language,
                source_code=request.source_code,
                stdin=request.stdin,
                request_id=req_id,
            )
            return result
        finally:
            candidate_execution_rate_limiter.release_slot(session_id)


# Global singleton instance for application use
technical_execution_service = TechnicalExecutionService()
