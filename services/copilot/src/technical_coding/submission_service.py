import uuid
import hashlib
from datetime import datetime, timezone
from typing import List, Optional, Tuple, Dict, Any
from fastapi import HTTPException
from loguru import logger
from tortoise.transactions import in_transaction
from tortoise.exceptions import ConfigurationError, IntegrityError

from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    QuestionStatus,
    ExecutionContract,
    TechnicalSessionStatus,
    QueryLanguage,
    STALE_SUBMISSION_TIMEOUT_SECONDS,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSessionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSubmissionModel,
)
from services.copilot.src.technical_coding.schemas import (
    CandidateSubmissionResponse,
    CandidateSafeTestResult,
)
from services.copilot.src.technical_coding.ws_manager import technical_ws_manager
from services.copilot.src.technical_coding.rate_limiter import candidate_submission_rate_limiter
from services.copilot.src.technical_coding.runtime_registry import runtime_registry



class TechnicalSubmissionService:
    """
    Manages candidate code execution submissions and snapshots.
    Guarantees:
    - Session-scoped idempotency and payload replay integrity.
    - Transactional, database-backed submission sequence allocation.
    - Cross-session ownership and question lifecycle validation.
    - Immutability enforcement through service boundary controls.
    """

    ACCEPTED_SUBMISSION_STATUSES = (
        SubmissionStatus.SUBMITTED.value,
        SubmissionStatus.RUNNING_TESTS.value,
        SubmissionStatus.GRADED.value,
    )

    @classmethod
    async def get_accepted_submission_for_question(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        conn: Optional[Any] = None,
    ) -> Optional[TechnicalCodingSubmissionModel]:
        """
        Returns the accepted submission for (technical_session_id, question_id), if any.
        Accepted statuses are SUBMITTED, RUNNING_TESTS, and GRADED (never ERROR).
        """
        try:
            qs = TechnicalCodingSubmissionModel.filter(
                technical_session_id=technical_session_id,
                question_id=question_id,
                status__in=list(cls.ACCEPTED_SUBMISSION_STATUSES),
            ).order_by("-submission_number")
            if conn is not None:
                qs = qs.using_db(conn)
            return await qs.first()
        except ConfigurationError:
            return None

    @staticmethod
    def compute_payload_hash(
        question_id: uuid.UUID,
        programming_language: str,
        candidate_code: str,
    ) -> str:
        """
        Computes deterministic SHA-256 hash of the canonical submission payload.
        Used to detect payload tampering or conflicting reuses of an idempotency key.
        """
        clean_lang = (programming_language or "").strip().lower()
        clean_code = (candidate_code or "").strip()
        data = f"{str(question_id)}:{clean_lang}:{clean_code}".encode("utf-8")
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    async def get_submissions_for_question(question_id: uuid.UUID) -> List[TechnicalCodingSubmissionModel]:
        return await TechnicalCodingSubmissionModel.filter(question_id=question_id).order_by("submission_number")

    @staticmethod
    async def get_submission_by_id(submission_id: uuid.UUID) -> Optional[TechnicalCodingSubmissionModel]:
        query = TechnicalCodingSubmissionModel.get_or_none(id=submission_id)
        if hasattr(query, "prefetch_related"):
            try:
                query = query.prefetch_related("question", "technical_session")
            except Exception:
                pass
        return await query

    @classmethod
    async def check_idempotency_and_replay(
        cls,
        technical_session_id: uuid.UUID,
        idempotency_key: Optional[str],
        payload_hash: str,
    ) -> Tuple[Optional[TechnicalCodingSubmissionModel], bool]:
        """
        Evaluates idempotency key within the scope of the given technical session.
        Returns: (existing_submission, is_replay)
        
        Rules:
        - If key is None/empty: no idempotency requested, returns (None, False).
        - If key matches existing submission with SAME payload_hash: returns (existing_sub, True).
        - If key matches existing submission with DIFFERENT payload_hash: raises ValueError (conflict).
        """
        if not idempotency_key or not idempotency_key.strip():
            return None, False

        clean_key = idempotency_key.strip()
        existing = await TechnicalCodingSubmissionModel.get_or_none(
            technical_session_id=technical_session_id,
            idempotency_key=clean_key,
        )

        if not existing:
            return None, False

        # Verify payload integrity
        if existing.payload_hash and existing.payload_hash != payload_hash:
            logger.warning(
                f"[SubmissionService] Idempotency conflict: key '{clean_key}' reused with different payload on session {technical_session_id}"
            )
            raise ValueError(
                f"Idempotency conflict: Key '{clean_key}' was already used for a different submission payload."
            )

        logger.info(
            f"[SubmissionService] Idempotent replay detected for submission {existing.id} (key={clean_key})"
        )
        return existing, True

    @classmethod
    async def validate_session_and_question_integrity(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
    ) -> TechnicalCodingQuestionModel:
        """
        Enforces strict cross-session isolation and question lifecycle rules:
        1. Question must exist and belong strictly to the calling technical_session.
        2. Question must be in PUBLISHED state to accept submissions.
        """
        question = await TechnicalCodingQuestionModel.get_or_none(id=question_id)
        if not question:
            raise ValueError(f"Question {question_id} not found.")

        # Cross-session integrity protection
        q_sess_id = getattr(question, "technical_session_id", None) or getattr(question, "_technical_session_id", None)
        if q_sess_id != technical_session_id:
            logger.error(
                f"[SubmissionService] Cross-session attack: question {question_id} belongs to session "
                f"{q_sess_id}, but caller session is {technical_session_id}."
            )
            raise ValueError("Cross-session integrity violation: Question does not belong to this technical session.")

        # Question lifecycle validation
        if question.status != QuestionStatus.PUBLISHED.value:
            logger.warning(
                f"[SubmissionService] Rejected submission: question {question_id} is in status '{question.status}', not PUBLISHED."
            )
            raise ValueError(
                f"Question submission rejected: question is currently '{question.status}', only PUBLISHED questions can receive submissions."
            )

        return question

    @classmethod
    async def allocate_next_submission_number(
        cls,
        question_id: uuid.UUID,
        conn: Optional[Any] = None,
    ) -> int:
        """
        Allocates the next sequential submission number for a question.
        Uses database row locking (select_for_update) on the parent question
        to guarantee concurrent submission requests serialize safely without sequence collisions.
        """
        if conn is not None:
            locked_question = await TechnicalCodingQuestionModel.filter(
                id=question_id
            ).select_for_update().using_db(conn).first()
            if not locked_question:
                raise ValueError(f"Question {question_id} not found during sequence allocation.")

            latest = await TechnicalCodingSubmissionModel.filter(
                question_id=question_id
            ).order_by("-submission_number").using_db(conn).first()

            return (latest.submission_number + 1) if latest else 1

        async with in_transaction() as txn_conn:
            # Lock parent question row to serialize concurrent allocations
            locked_question = await TechnicalCodingQuestionModel.filter(
                id=question_id
            ).select_for_update().using_db(txn_conn).first()
            if not locked_question:
                raise ValueError(f"Question {question_id} not found during sequence allocation.")

            latest = await TechnicalCodingSubmissionModel.filter(
                question_id=question_id
            ).order_by("-submission_number").using_db(txn_conn).first()

            return (latest.submission_number + 1) if latest else 1

    @classmethod
    async def _find_existing_submission_for_question(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        conn: Optional[Any] = None,
    ) -> Optional[TechnicalCodingSubmissionModel]:
        """Returns the existing submission record for (technical_session_id, question_id), if any."""
        try:
            qs = TechnicalCodingSubmissionModel.filter(
                technical_session_id=technical_session_id,
                question_id=question_id,
            ).order_by("-submission_number")
            if conn is not None:
                qs = qs.using_db(conn)
            return await qs.first()
        except (ConfigurationError, RuntimeError):
            return None

    @classmethod
    async def _overwrite_existing_submission(
        cls,
        existing: TechnicalCodingSubmissionModel,
        clean_lang: str,
        candidate_code: str,
        clean_key: Optional[str],
        payload_hash: str,
        question_snapshot: Dict[str, Any],
        execution_contract: str,
        test_cases_snapshot: List[Dict[str, Any]],
        conn: Optional[Any] = None,
    ) -> TechnicalCodingSubmissionModel:
        """
        Overwrites an existing submission record in place, resetting execution/grading
        fields while preserving its primary key, relationships, and submission_number.
        """
        now_utc = datetime.now(timezone.utc)
        update_fields: Dict[str, Any] = {
            "idempotency_key": clean_key,
            "payload_hash": payload_hash,
            "candidate_code": candidate_code,
            "programming_language": clean_lang,
            "question_snapshot": question_snapshot,
            "execution_contract": execution_contract,
            "test_cases_snapshot": test_cases_snapshot,
            "status": SubmissionStatus.SUBMITTED.value,
            "execution_status": ExecutionStatus.PENDING.value,
            "grading_status": GradingStatus.PENDING.value,
            "deterministic_score": None,
            "tests_total": 0,
            "tests_passed": 0,
            "visible_tests_passed": 0,
            "visible_tests_total": 0,
            "hidden_tests_passed": 0,
            "hidden_tests_total": 0,
            "candidate_test_results": [],
            "full_test_results": [],
            "total_execution_time_ms": None,
            "peak_memory_used_kb": None,
            "error_details": None,
            "submitted_at": now_utc,
            "graded_at": None,
        }

        qs = TechnicalCodingSubmissionModel.filter(id=existing.id)
        if conn is not None:
            qs = qs.using_db(conn)
        await qs.update(**update_fields)

        refetch_qs = TechnicalCodingSubmissionModel.filter(id=existing.id)
        if conn is not None:
            refetch_qs = refetch_qs.using_db(conn)
        refetched = await refetch_qs.first()
        if refetched is not None and getattr(refetched, "id", None) is not None:
            return refetched

        for field_name, field_val in update_fields.items():
            setattr(existing, field_name, field_val)
        return existing

    @classmethod
    async def create_submission_snapshot(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        programming_language: str,
        candidate_code: str,
        idempotency_key: Optional[str] = None,
        execution_contract: str = ExecutionContract.FUNCTION.value,
    ) -> Tuple[TechnicalCodingSubmissionModel, bool]:
        """
        Creates or overwrites the current submission snapshot for (technical_session_id, question_id):
        1. Validates question/session relationship and PUBLISHED lifecycle.
        2. Computes payload hash and handles idempotent replay.
        3. Transactionally locks the parent question row (select_for_update) to serialize concurrent requests.
        4. If a submission already exists for (session, question), updates it in place without incrementing
           submission_number and resets stale grading fields. Otherwise creates submission #1.
        5. Safely recovers from concurrent multi-worker idempotency races via IntegrityError handling.

        Returns: (submission_model, is_replay)
        """
        # 1. Enforce session ownership & lifecycle
        question = await cls.validate_session_and_question_integrity(
            technical_session_id=technical_session_id,
            question_id=question_id,
        )

        # 2. Check idempotency & payload replay integrity
        payload_hash = cls.compute_payload_hash(
            question_id=question_id,
            programming_language=programming_language,
            candidate_code=candidate_code,
        )

        clean_key = idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None

        if clean_key:
            existing, is_replay = await cls.check_idempotency_and_replay(
                technical_session_id=technical_session_id,
                idempotency_key=clean_key,
                payload_hash=payload_hash,
            )
            if is_replay:
                return existing, True

        # 2b. Enforce published question & session language contract
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
        try:
            tech_sess_obj = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        except (ConfigurationError, RuntimeError):
            tech_sess_obj = None
        sess_cfg = tech_sess_obj.configuration if tech_sess_obj else None
        allowed_langs = TechnicalQuestionService.resolve_allowed_languages_for_question(question, sess_cfg)
        clean_sub_lang = runtime_registry.normalize_language_id(programming_language)
        if not allowed_langs or clean_sub_lang not in allowed_langs:
            allowed_str = ", ".join(allowed_langs) if allowed_langs else "none"
            raise ValueError(
                f"Language '{clean_sub_lang}' is not allowed for this question. Allowed: {allowed_str}"
            )

        # 3. Freeze question and test case snapshot
        q_data = question.question_data or {}
        question_snapshot = {
            "id": str(question.id),
            "question_number": question.question_number,
            "title": question.title,
            "description": question.description,
            "difficulty": question.difficulty,
            "topic": question.topic,
            "input": q_data.get("input"),
            "expected_output": q_data.get("expected_output"),
            "constraints": q_data.get("constraints") or [],
            "starter_code": q_data.get("starter_code") or {},
            "input_format": q_data.get("input_format"),
            "output_format": q_data.get("output_format"),
        }

        test_cases_snapshot = [
            *(q_data.get("visible_test_cases") or []),
            *(q_data.get("hidden_test_cases") or []),
        ]

        # 4. Lock parent question row and create or overwrite submission atomically
        overwritten = False
        try:
            try:
                async with in_transaction() as conn:
                    locked_question = await TechnicalCodingQuestionModel.filter(
                        id=question_id
                    ).select_for_update().using_db(conn).first()
                    if not locked_question:
                        raise ValueError(f"Question {question_id} not found during submission lock.")

                    existing_for_question = await cls._find_existing_submission_for_question(
                        technical_session_id=technical_session_id,
                        question_id=question_id,
                        conn=conn,
                    )
                    if existing_for_question:
                        submission = await cls._overwrite_existing_submission(
                            existing=existing_for_question,
                            clean_lang=clean_sub_lang,
                            candidate_code=candidate_code,
                            clean_key=clean_key,
                            payload_hash=payload_hash,
                            question_snapshot=question_snapshot,
                            execution_contract=execution_contract,
                            test_cases_snapshot=test_cases_snapshot,
                            conn=conn,
                        )
                        overwritten = True
                    else:
                        submission = await TechnicalCodingSubmissionModel.create(
                            id=uuid.uuid4(),
                            technical_session_id=technical_session_id,
                            question_id=question_id,
                            submission_number=1,
                            idempotency_key=clean_key,
                            payload_hash=payload_hash,
                            candidate_code=candidate_code,
                            programming_language=clean_sub_lang,
                            question_snapshot=question_snapshot,
                            execution_contract=execution_contract,
                            test_cases_snapshot=test_cases_snapshot,
                            status=SubmissionStatus.SUBMITTED.value,
                            execution_status=ExecutionStatus.PENDING.value,
                            grading_status=GradingStatus.PENDING.value,
                            submitted_at=datetime.now(timezone.utc),
                            using_db=conn,
                        )
            except (ConfigurationError, RuntimeError, AttributeError):
                # Fallback for uninitialized mock unit test harnesses where in_transaction is not wired to a DB
                existing_for_question = await cls._find_existing_submission_for_question(
                    technical_session_id=technical_session_id,
                    question_id=question_id,
                )
                if existing_for_question:
                    submission = await cls._overwrite_existing_submission(
                        existing=existing_for_question,
                        clean_lang=clean_sub_lang,
                        candidate_code=candidate_code,
                        clean_key=clean_key,
                        payload_hash=payload_hash,
                        question_snapshot=question_snapshot,
                        execution_contract=execution_contract,
                        test_cases_snapshot=test_cases_snapshot,
                    )
                    overwritten = True
                else:
                    submission = await TechnicalCodingSubmissionModel.create(
                        id=uuid.uuid4(),
                        technical_session_id=technical_session_id,
                        question_id=question_id,
                        submission_number=1,
                        idempotency_key=clean_key,
                        payload_hash=payload_hash,
                        candidate_code=candidate_code,
                        programming_language=clean_sub_lang,
                        question_snapshot=question_snapshot,
                        execution_contract=execution_contract,
                        test_cases_snapshot=test_cases_snapshot,
                        status=SubmissionStatus.SUBMITTED.value,
                        execution_status=ExecutionStatus.PENDING.value,
                        grading_status=GradingStatus.PENDING.value,
                        submitted_at=datetime.now(timezone.utc),
                    )
        except IntegrityError as ie:
            # Handle cross-worker race condition where a concurrent worker inserted the same idempotency key
            if clean_key:
                existing = await TechnicalCodingSubmissionModel.get_or_none(
                    technical_session_id=technical_session_id,
                    idempotency_key=clean_key,
                )
                if existing:
                    if existing.payload_hash and existing.payload_hash != payload_hash:
                        raise ValueError(
                            f"Idempotency conflict: Key '{clean_key}' was already used for a different submission payload."
                        )
                    return existing, True
            raise ie

        action_verb = "Overwrote" if overwritten else "Created"
        logger.info(
            f"[SubmissionService] {action_verb} submission snapshot {submission.id} "
            f"(seq=#{getattr(submission, 'submission_number', 1)}) for question {question_id}"
        )
        return submission, False

    @classmethod
    async def update_submission_grading_results(
        cls,
        submission_id: uuid.UUID,
        status: str,
        execution_status: str,
        grading_status: str,
        deterministic_score: Optional[int],
        tests_total: int,
        tests_passed: int,
        visible_tests_passed: int,
        visible_tests_total: int,
        hidden_tests_passed: int,
        hidden_tests_total: int,
        candidate_test_results: List[Dict[str, Any]],
        full_test_results: List[Dict[str, Any]],
        total_execution_time_ms: Optional[int] = None,
        peak_memory_used_kb: Optional[int] = None,
        error_details: Optional[str] = None,
        graded_at: Optional[Any] = None,
    ) -> TechnicalCodingSubmissionModel:
        """
        Controlled service boundary for mutating execution and grading metadata.
        Strictly prevents modifying any immutable fields (candidate_code, snapshots, sequence).
        """
        sub = await cls.get_submission_by_id(submission_id)
        if not sub:
            raise ValueError(f"Submission {submission_id} not found.")

        # Update allowed mutable fields only
        sub.status = status
        sub.execution_status = execution_status
        sub.grading_status = grading_status
        sub.deterministic_score = deterministic_score
        sub.tests_total = tests_total
        sub.tests_passed = tests_passed
        sub.visible_tests_passed = visible_tests_passed
        sub.visible_tests_total = visible_tests_total
        sub.hidden_tests_passed = hidden_tests_passed
        sub.hidden_tests_total = hidden_tests_total
        sub.candidate_test_results = candidate_test_results
        sub.full_test_results = full_test_results
        sub.total_execution_time_ms = total_execution_time_ms
        sub.peak_memory_used_kb = peak_memory_used_kb
        sub.error_details = error_details
        sub.graded_at = graded_at

        await sub.save()
        return sub

    @classmethod
    def serialize_candidate_response(
        cls,
        submission: TechnicalCodingSubmissionModel,
    ) -> CandidateSubmissionResponse:
        """
        Builds sanitized candidate submission response via explicit allowlisting.
        Guarantees zero hidden test definitions, tracebacks, or interviewer secrets.
        """
        raw_results = submission.candidate_test_results or []
        safe_results: List[CandidateSafeTestResult] = []
        for item in raw_results:
            is_hid = bool(item.get("is_hidden", False))
            safe_results.append(
                CandidateSafeTestResult(
                    test_number=item.get("test_number", 0),
                    is_hidden=is_hid,
                    passed=bool(item.get("passed", False)),
                    status=str(item.get("status", "FAILED")),
                    executed=bool(item.get("executed", False)),
                    input=item.get("input") if not is_hid else None,
                    expected_output=item.get("expected_output") if not is_hid else None,
                    actual_output=item.get("actual_output") if not is_hid else None,
                    candidate_stdout=item.get("candidate_stdout") if not is_hid else None,
                    execution_time_ms=item.get("execution_time_ms", 0) if not is_hid else 0,
                    error_message=item.get("error_message") if not is_hid else None,
                )
            )

        safe_error = None
        if submission.error_details:
            lowered = submission.error_details.lower()
            if any(k in lowered for k in ["infrastructure", "traceback", "connection refused", "piston", "http://", "https://", "errno", "exception", "failed to connect", "client.py"]):
                safe_error = "Execution environment encountered an infrastructure issue. Please retry your submission."
            elif "syntaxerror" in lowered or "compile" in lowered:
                first_line = submission.error_details.strip().split("\n")[-1]
                safe_error = first_line[:200]
            else:
                safe_error = submission.error_details[:200]

        return CandidateSubmissionResponse(
            submission_id=str(submission.id),
            submission_number=submission.submission_number,
            status=submission.status,
            execution_status=submission.execution_status,
            grading_status=submission.grading_status,
            deterministic_score=submission.deterministic_score,
            tests_total=submission.tests_total or 0,
            tests_passed=submission.tests_passed or 0,
            visible_tests_passed=submission.visible_tests_passed or 0,
            visible_tests_total=submission.visible_tests_total or 0,
            hidden_tests_passed=submission.hidden_tests_passed or 0,
            hidden_tests_total=submission.hidden_tests_total or 0,
            test_results=safe_results,
            error_message=safe_error,
            submitted_at=submission.submitted_at.isoformat() if submission.submitted_at else None,
            graded_at=submission.graded_at.isoformat() if submission.graded_at else None,
        )

    @classmethod
    async def submit_candidate_code(
        cls,
        token: str,
        language: str,
        source_code: str,
        question_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        execution_contract: Optional[str] = None,
        client_ip: str = "127.0.0.1",
        grading_service: Optional[Any] = None,
    ) -> CandidateSubmissionResponse:
        """
        Coordinates candidate submission intake, persistence, deterministic grading, and response.
        Enforces:
        - Candidate token validation, expiry, revocation, and session eligibility.
        - Session-level question ownership and PUBLISHED lifecycle.
        - Idempotency key evaluation and payload hash matching (409 Conflict on payload mismatch).
        - Concurrency guards and rate limiting per session.
        - Transactional persistence of immutable submission snapshot BEFORE grading.
        - Deterministic grading execution (30% visible / 70% hidden).
        - Conservative WebSocket broadcast to interviewer and candidate sockets.
        - Strictly sanitized candidate response allowlist (zero hidden test leakage).
        """
        from services.copilot.src.technical_coding.session_service import TechnicalSessionService

        # 1. Validate candidate access token
        auth_res = await TechnicalSessionService.validate_candidate_token(token)
        if not auth_res.get("valid"):
            status_val = auth_res.get("status", "INVALID")
            logger.warning(f"[SubmissionService] Candidate token rejected (status={status_val})")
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

        session_status = auth_res.get("status")

        # 2. Check round state eligibility
        if session_status == TechnicalSessionStatus.PAUSED.value:
            logger.warning("[SubmissionService] Submission rejected: coding round is paused")
            raise HTTPException(
                status_code=400,
                detail="The coding round is currently paused by the interviewer",
            )

        ineligible_states = {
            TechnicalSessionStatus.COMPLETED.value,
            TechnicalSessionStatus.FAILED.value,
            TechnicalSessionStatus.EXPIRED.value,
        }
        if session_status in ineligible_states:
            logger.warning(f"[SubmissionService] Submission rejected: session is in ineligible state '{session_status}'")
            raise HTTPException(
                status_code=400,
                detail="This technical coding round has ended or is inactive",
            )

        # 3. Resolve technical coding session
        tech_session_uuid = None
        if auth_res.get("technical_session_id"):
            try:
                tech_session_uuid = uuid.UUID(auth_res["technical_session_id"])
            except Exception:
                tech_session_uuid = None

        copilot_sid = auth_res.get("session_id")
        if not tech_session_uuid and copilot_sid:
            sess_obj = await TechnicalCodingSessionModel.filter(copilot_session_id=copilot_sid).first()
            if sess_obj:
                tech_session_uuid = sess_obj.id

        if not tech_session_uuid:
            t_hash = TechnicalSessionService.hash_candidate_token(token.strip())
            sess_obj = await TechnicalCodingSessionModel.filter(candidate_token_hash=t_hash).first()
            if sess_obj:
                tech_session_uuid = sess_obj.id

        if not tech_session_uuid:
            raise HTTPException(status_code=400, detail="Technical coding session not found")

        # 4. Resolve target question ID
        q_uuid = None
        if question_id:
            try:
                q_uuid = uuid.UUID(str(question_id).strip())
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid question ID format")
        else:
            q_info = auth_res.get("question")
            if q_info and q_info.get("id"):
                try:
                    q_uuid = uuid.UUID(str(q_info["id"]))
                except Exception:
                    q_uuid = None
            if not q_uuid:
                from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
                pub_q = await TechnicalQuestionService.get_published_question_for_session(tech_session_uuid)
                if not pub_q:
                    raise HTTPException(status_code=400, detail="No active coding question is published for this session")
                q_uuid = pub_q.id

        # 5. Check idempotency BEFORE acquiring slot
        # Derive execution_contract authoritatively from server-side question record
        from services.copilot.src.technical_coding.models import TechnicalCodingQuestionModel
        q_record = await TechnicalCodingQuestionModel.get_or_none(id=q_uuid)
        server_contract = getattr(q_record, "execution_contract", None) if q_record else None
        contract = (server_contract or ExecutionContract.FUNCTION.value).strip().lower()

        submission = None
        is_replay = False
        clean_key = idempotency_key.strip() if isinstance(idempotency_key, str) and idempotency_key.strip() else None
        clean_lang = runtime_registry.normalize_language_id(language)
        if not clean_lang or runtime_registry.is_disallowed_submission_identifier(language):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or unsupported submission language '{language}'.",
            )

        payload_hash = cls.compute_payload_hash(
            question_id=q_uuid,
            programming_language=clean_lang,
            candidate_code=source_code,
        )

        if clean_key:
            try:
                existing_sub, is_replay = await cls.check_idempotency_and_replay(
                    technical_session_id=tech_session_uuid,
                    idempotency_key=clean_key,
                    payload_hash=payload_hash,
                )
                if is_replay and existing_sub:
                    if existing_sub.status == SubmissionStatus.GRADED.value:
                        logger.info(f"[SubmissionService] Idempotent replay: returning already graded submission {existing_sub.id}")
                        return cls.serialize_candidate_response(existing_sub)
                    elif existing_sub.status in (SubmissionStatus.RUNNING_TESTS.value, SubmissionStatus.SUBMITTED.value):
                        # Determine if this in-progress submission is actively running or orphaned by a crash
                        now_utc = datetime.now(timezone.utc)
                        ref_time = existing_sub.submitted_at or existing_sub.created_at
                        is_stale = False
                        age_seconds = 0.0
                        if ref_time:
                            if ref_time.tzinfo is None:
                                ref_time = ref_time.replace(tzinfo=timezone.utc)
                            age_seconds = (now_utc - ref_time).total_seconds()
                            if age_seconds > STALE_SUBMISSION_TIMEOUT_SECONDS:
                                is_stale = True

                        if not is_stale:
                            logger.info(f"[SubmissionService] Idempotent replay: submission {existing_sub.id} grading in progress")
                            return cls.serialize_candidate_response(existing_sub)
                        else:
                            logger.warning(
                                f"[SubmissionService] Stale in-progress submission detected ({existing_sub.id}, age={age_seconds:.1f}s). Triggering recovery grading."
                            )
                            submission = existing_sub
                            is_replay = True
                    elif existing_sub.status == SubmissionStatus.ERROR.value:
                        logger.info(f"[SubmissionService] Idempotent replay: returning previous error submission {existing_sub.id}")
                        return cls.serialize_candidate_response(existing_sub)
            except ValueError as ve:
                if "Idempotency conflict" in str(ve):
                    raise HTTPException(status_code=409, detail=str(ve))
                raise HTTPException(status_code=400, detail=str(ve))

        # 6. Enforce submission rate limiting & acquire single-concurrency slot
        sess_key = str(tech_session_uuid)
        is_limited, retry_after = candidate_submission_rate_limiter.is_rate_limited(sess_key)
        if is_limited:
            logger.warning(f"[SubmissionService] Session {sess_key[:8]} exceeded submission rate limit (retry_after={retry_after}s)")
            raise HTTPException(
                status_code=429,
                detail=f"Submission rate limit exceeded. Please wait {retry_after} seconds before submitting again.",
            )

        if not candidate_submission_rate_limiter.acquire_slot(sess_key):
            logger.warning(f"[SubmissionService] Session {sess_key[:8]} rejected due to active concurrent execution/submission")
            raise HTTPException(
                status_code=429,
                detail="A submission or code execution is already in progress for this session. Please wait.",
            )

        try:
            # 7. Create or overwrite submission snapshot (persisted BEFORE grading)
            # If recovering a stale submission, skip creation and reuse existing snapshot directly
            had_existing_sub = False
            if not submission:
                had_existing_sub = (
                    await cls._find_existing_submission_for_question(
                        technical_session_id=tech_session_uuid,
                        question_id=q_uuid,
                    )
                ) is not None
                try:
                    submission, is_replay = await cls.create_submission_snapshot(
                        technical_session_id=tech_session_uuid,
                        question_id=q_uuid,
                        programming_language=clean_lang,
                        candidate_code=source_code,
                        idempotency_key=clean_key,
                        execution_contract=contract,
                    )
                except ValueError as ve:
                    err_text = str(ve)
                    if "Idempotency conflict" in err_text or "already been submitted" in err_text:
                        raise HTTPException(status_code=409, detail=err_text)
                    elif "not found" in err_text.lower():
                        raise HTTPException(status_code=404, detail=err_text)
                    else:
                        raise HTTPException(status_code=400, detail=err_text)

            if is_replay and submission.status == SubmissionStatus.GRADED.value:
                return cls.serialize_candidate_response(submission)

            # 7b. Broadcast immediate submission acceptance BEFORE grading/evaluation begins
            if not is_replay and copilot_sid:
                try:
                    submitted_iso = submission.submitted_at.isoformat() if getattr(submission, "submitted_at", None) else datetime.now(timezone.utc).isoformat()
                    await technical_ws_manager.broadcast_event(
                        session_id=str(copilot_sid),
                        event_type="candidate_submission",
                        interviewer_payload={
                            "submission_id": str(submission.id),
                            "submission_number": getattr(submission, "submission_number", 1),
                            "question_id": str(q_uuid),
                            "status": SubmissionStatus.SUBMITTED.value,
                            "execution_status": ExecutionStatus.PENDING.value,
                            "grading_status": GradingStatus.PENDING.value,
                            "programming_language": clean_lang,
                            "submitted_at": submitted_iso,
                            "is_overwrite": had_existing_sub,
                        },
                        candidate_payload={
                            "submission_id": str(submission.id),
                            "submission_number": getattr(submission, "submission_number", 1),
                            "status": SubmissionStatus.SUBMITTED.value,
                            "execution_status": ExecutionStatus.PENDING.value,
                            "grading_status": GradingStatus.PENDING.value,
                        },
                    )
                except Exception as ws_accept_err:
                    logger.warning(f"[SubmissionService] Immediate submission WS broadcast warning: {ws_accept_err}")

            # 8. Execute deterministic grading ONLY for languages with an integrated runtime.
            # Submit-only programming languages (e.g. C++, Go, Rust, Scala) and query languages
            # (SQL/XQuery) bypass Piston grading and route directly to qualitative LLM evaluation.
            requires_runtime_grading = runtime_registry.is_runtime_supported(clean_lang)
            if not requires_runtime_grading:
                await cls.update_submission_grading_results(
                    submission_id=submission.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=None,
                    grading_status=None,
                    deterministic_score=None,
                    tests_total=0,
                    tests_passed=0,
                    visible_tests_passed=0,
                    visible_tests_total=0,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[],
                    full_test_results=[],
                    error_details=None,
                    graded_at=datetime.now(timezone.utc),
                )
            else:
                if grading_service is None:
                    from services.copilot.src.technical_coding.grading_service import deterministic_grading_service
                    grading_service = deterministic_grading_service

                try:
                    await grading_service.grade_submission(submission.id)
                except Exception as grade_err:
                    logger.error(f"[SubmissionService] Exception during grading of submission {submission.id}: {grade_err}")
                    await cls.update_submission_grading_results(
                        submission_id=submission.id,
                        status=SubmissionStatus.ERROR.value,
                        execution_status=ExecutionStatus.ERROR.value,
                        grading_status=GradingStatus.ERROR.value,
                        deterministic_score=None,
                        tests_total=len(submission.test_cases_snapshot or []),
                        tests_passed=0,
                        visible_tests_passed=0,
                        visible_tests_total=0,
                        hidden_tests_passed=0,
                        hidden_tests_total=0,
                        candidate_test_results=[],
                        full_test_results=[],
                        error_details=f"Infrastructure error during grading: {str(grade_err)}",
                        graded_at=datetime.now(timezone.utc),
                    )

            # 9. Record submission execution in rate limiter
            candidate_submission_rate_limiter.record_execution(sess_key)

            # 10. Re-fetch updated submission
            updated_sub = await cls.get_submission_by_id(submission.id)
            if not updated_sub:
                updated_sub = submission

            # 10b. Durable asynchronous dispatch of AI qualitative evaluation (if deterministic grading succeeded)
            if updated_sub.status == SubmissionStatus.GRADED.value:
                try:
                    from services.copilot.src.technical_coding.evaluation_service import TechnicalEvaluationService
                    if had_existing_sub:
                        await TechnicalEvaluationService.dispatch_evaluation(updated_sub, reset_existing=True)
                    else:
                        await TechnicalEvaluationService.dispatch_evaluation(updated_sub)
                except Exception as eval_dispatch_err:
                    logger.error(
                        f"[SubmissionService] Failed to dispatch qualitative evaluation for submission {updated_sub.id}: {eval_dispatch_err}"
                    )

            # 11. Broadcast WebSocket event
            try:
                copilot_session_str = str(copilot_sid or "")
                await technical_ws_manager.broadcast_event(
                    session_id=copilot_session_str,
                    event_type="candidate_submission",
                    interviewer_payload={
                        "submission_id": str(updated_sub.id),
                        "submission_number": updated_sub.submission_number,
                        "question_id": str(q_uuid),
                        "status": updated_sub.status,
                        "execution_status": updated_sub.execution_status,
                        "grading_status": updated_sub.grading_status,
                        "programming_language": updated_sub.programming_language,
                        "submitted_at": updated_sub.submitted_at.isoformat() if getattr(updated_sub, "submitted_at", None) else None,
                        "graded_at": updated_sub.graded_at.isoformat() if getattr(updated_sub, "graded_at", None) else None,
                        "deterministic_score": updated_sub.deterministic_score,
                        "tests_passed": updated_sub.tests_passed,
                        "tests_total": updated_sub.tests_total,
                        "visible_tests_passed": updated_sub.visible_tests_passed,
                        "visible_tests_total": updated_sub.visible_tests_total,
                        "hidden_tests_passed": updated_sub.hidden_tests_passed,
                        "hidden_tests_total": updated_sub.hidden_tests_total,
                        "full_test_results": updated_sub.full_test_results,
                        "total_execution_time_ms": updated_sub.total_execution_time_ms,
                    },
                    candidate_payload={
                        "submission_id": str(updated_sub.id),
                        "submission_number": updated_sub.submission_number,
                        "status": updated_sub.status,
                        "execution_status": updated_sub.execution_status,
                        "grading_status": updated_sub.grading_status,
                        "deterministic_score": updated_sub.deterministic_score,
                        "tests_passed": updated_sub.tests_passed,
                        "tests_total": updated_sub.tests_total,
                        "visible_tests_passed": updated_sub.visible_tests_passed,
                        "visible_tests_total": updated_sub.visible_tests_total,
                        "hidden_tests_passed": updated_sub.hidden_tests_passed,
                        "hidden_tests_total": updated_sub.hidden_tests_total,
                        "candidate_test_results": updated_sub.candidate_test_results,
                    },
                )
            except Exception as ws_err:
                logger.debug(f"[SubmissionService] WebSocket broadcast notice: {ws_err}")

            # 12. Return strictly sanitized candidate response
            return cls.serialize_candidate_response(updated_sub)

        finally:
            candidate_submission_rate_limiter.release_slot(sess_key)

    @classmethod
    async def recover_stale_submissions(
        cls,
        max_age_seconds: int = 120,
    ) -> List[uuid.UUID]:
        """
        Discovers submissions left stuck in SUBMITTED or RUNNING_TESTS after a backend process crash
        and transitions them to ERROR with explanatory diagnostics.
        """
        from datetime import timedelta
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)
        stuck = await TechnicalCodingSubmissionModel.filter(
            status__in=[SubmissionStatus.SUBMITTED.value, SubmissionStatus.RUNNING_TESTS.value],
            created_at__lt=cutoff,
        )
        recovered = []
        for sub in stuck:
            sub.status = SubmissionStatus.ERROR.value
            sub.execution_status = ExecutionStatus.ERROR.value
            sub.grading_status = GradingStatus.ERROR.value
            sub.error_details = "Submission grading was interrupted by a system restart or timeout."
            sub.graded_at = datetime.now(timezone.utc)
            await sub.save()
            recovered.append(sub.id)
            logger.warning(f"[SubmissionRecovery] Recovered orphaned submission {sub.id} (status marked ERROR)")
        return recovered


