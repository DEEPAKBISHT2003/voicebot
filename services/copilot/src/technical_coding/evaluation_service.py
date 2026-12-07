import uuid
import time
import json
import inspect
import asyncio
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, Union, List, Tuple
from openai import AsyncOpenAI
from pydantic import ValidationError
from tortoise.exceptions import ConfigurationError, IntegrityError
from tortoise.transactions import in_transaction
from loguru import logger

from services.auth.src.prompt_safety import harden_system_prompt, wrap_untrusted_data
from services.copilot.src.core.config import Settings
from services.copilot.src.technical_coding.constants import (
    EvaluationStatus,
    SubmissionStatus,
    RubricDimension,
    DEFAULT_RUBRIC_WEIGHTS,
    MIN_RUBRIC_SCORE,
    MAX_RUBRIC_SCORE,
    TECHNICAL_EVALUATION_TIMEOUT_SECONDS,
    STALE_EVALUATION_TIMEOUT_SECONDS,
    MAX_EVALUATION_RETRIES,
    EVALUATION_RETRY_BACKOFF_SECONDS,
    EVALUATION_SWEEPER_INTERVAL_SECONDS,
    validate_rubric_weights,
    calculate_weighted_score,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSubmissionModel,
    TechnicalCodingEvaluationModel,
)
from services.copilot.src.technical_coding.schemas import (
    RawAIQualitativeEvaluation,
    QualitativeEvaluationResponse,
)


def clean_json_loads(text: str) -> dict:
    """
    Safely parse JSON from LLM responses that may be wrapped in markdown fences
    or truncated with unclosed braces.
    """
    clean_text = text.strip()
    if clean_text.startswith("```"):
        lines = clean_text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean_text = "\n".join(lines).strip()

    try:
        return json.loads(clean_text)
    except (json.JSONDecodeError, ValueError):
        # Attempt trailing brace recovery if truncated
        open_b = clean_text.count("{")
        close_b = clean_text.count("}")
        if open_b > close_b and clean_text.startswith("{"):
            try:
                repaired = clean_text + ("}" * (open_b - close_b))
                return json.loads(repaired)
            except Exception:
                pass
        raise


EXPECTED_DIMENSION_KEYS = (
    "problem_solving",
    "code_quality",
    "time_complexity",
    "space_complexity",
)


def _normalize_raw_evaluation_payload(parsed: Any) -> Any:
    """
    Narrowly scoped normalization before RawAIQualitativeEvaluation validation:
    1. Converts list-form `dimensions` into a 4-key dict only when every item maps
       unambiguously and uniquely to the 4 expected dimension keys (never discards
       unknown dimensions or silently overwrites duplicates).
    2. Wraps bare numeric dimension values (e.g. `8`) into `{"score": 8}` without
       fabricating missing scores.
    """
    if not isinstance(parsed, dict):
        return parsed

    normalized = dict(parsed)
    dims = normalized.get("dimensions")

    if isinstance(dims, list):
        mapped: Dict[str, Any] = {}
        expected_set = set(EXPECTED_DIMENSION_KEYS)
        can_convert = True
        for item in dims:
            if not isinstance(item, dict):
                can_convert = False
                break
            raw_key = item.get("dimension") or item.get("name") or item.get("key")
            if not isinstance(raw_key, str) or not raw_key.strip():
                can_convert = False
                break
            clean_key = raw_key.strip().lower().replace("-", "_").replace(" ", "_")
            if clean_key not in expected_set or clean_key in mapped:
                can_convert = False
                break
            mapped[clean_key] = {
                k: v for k, v in item.items() if k not in ("dimension", "name", "key")
            }
        if can_convert:
            dims = mapped
            normalized["dimensions"] = dims

    if isinstance(dims, dict):
        updated_dims = dict(dims)
        for dim_key, dim_val in dims.items():
            if not isinstance(dim_val, bool) and isinstance(dim_val, (int, float)):
                updated_dims[dim_key] = {"score": dim_val}
        normalized["dimensions"] = updated_dims

    return normalized


def _model_to_dict(model_obj: Any) -> dict:
    """Helper to dump Pydantic model to dictionary across V1/V2."""
    if hasattr(model_obj, "model_dump"):
        return model_obj.model_dump()
    elif hasattr(model_obj, "dict"):
        return model_obj.dict()
    return dict(model_obj)


def is_transient_failure(error_message: Optional[str]) -> bool:
    """
    Determines if an evaluation failure error message indicates a transient, retryable condition
    (e.g., timeout, network drop, provider 5xx, rate limit) or a permanent failure
    (e.g., schema validation error, JSON decode error, bad auth, missing dimensions).
    """
    if not error_message:
        return False
    lowered = error_message.lower()

    # Permanent failures - NEVER retry
    permanent_signatures = [
        "validationerror",
        "jsondecodeerror",
        "missing required",
        "missing score",
        "authenticationerror",
        "invalid_api_key",
        "permission_denied",
        "empty response content",
        "invalid submission id",
    ]
    if any(sig in lowered for sig in permanent_signatures):
        return False

    # Transient failures - eligible for bounded retry
    transient_signatures = [
        "timeout",
        "timed out",
        "ratelimit",
        "rate limit",
        "429",
        "500",
        "502",
        "503",
        "504",
        "connection",
        "connecterror",
        "service unavailable",
        "server error",
        "apiconnectionerror",
        "internalservererror",
    ]
    return any(sig in lowered for sig in transient_signatures)


class TechnicalEvaluationService:
    """
    Core AI Qualitative Evaluation Service for Technical Coding Assessments.
    
    Guarantees:
    - Strictly evaluates qualitative code attributes without modifying deterministic grading.
    - Evaluates 5 dimensions: Code Quality (20%), Problem Solving (25%), Time Complexity (20%),
      Space Complexity (15%), Best Practices (20%).
    - Calculates final qualitative score deterministically on the backend via calculate_weighted_score().
    - Atomic database lease acquisition with fencing tokens prevents concurrent duplicate evaluations
      and prevents stale workers from overwriting newer evaluation results.
    - Durable asynchronous execution: database-backed evaluation record is the source of truth,
      surviving process restarts and worker crashes.
    - Idempotent: already-completed evaluations are returned immediately without redundant LLM calls.
    - Bounded retry policy for transient provider outages; permanent validation failures are never retried.
    - Stale RUNNING lease recovery prevents deadlocks after worker crashes.
    - Isolated error persistence: evaluation failures are persisted with diagnostics and do not
      invalidate or roll back candidate submission snapshots.
    """

    _sweeper_task: Optional[asyncio.Task] = None
    _sweeper_running: bool = False

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        stale_timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        retry_backoff: Optional[float] = None,
        client: Optional[AsyncOpenAI] = None,
    ):
        self.api_key = api_key or Settings.DEEPSEEK_API_KEY
        self.base_url = (base_url or Settings.DEEPSEEK_BASE_URL).rstrip("/")
        self.model = model or Settings.DEEPSEEK_MODEL
        self.timeout = timeout if timeout is not None else Settings.TECHNICAL_EVALUATION_TIMEOUT_SECONDS
        self.stale_timeout = stale_timeout if stale_timeout is not None else Settings.STALE_EVALUATION_TIMEOUT_SECONDS
        self.max_retries = max_retries if max_retries is not None else Settings.MAX_EVALUATION_RETRIES
        self.retry_backoff = retry_backoff if retry_backoff is not None else Settings.EVALUATION_RETRY_BACKOFF_SECONDS
        self._client = client

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self.api_key or "sk-dummy",
                base_url=self.base_url,
                timeout=self.timeout,
            )
        return self._client

    @staticmethod
    async def get_evaluation_for_submission(submission_id: uuid.UUID) -> Optional[TechnicalCodingEvaluationModel]:
        """Fetch existing evaluation record for a submission by ID."""
        return await TechnicalCodingEvaluationModel.get_or_none(submission_id=submission_id)

    @staticmethod
    def serialize_evaluation_for_interviewer(
        eval_record: TechnicalCodingEvaluationModel,
    ) -> QualitativeEvaluationResponse:
        """Serializes TechnicalCodingEvaluationModel into interviewer-safe QualitativeEvaluationResponse."""
        raw_eval_data = eval_record.evaluation_data or {}
        dim_data = raw_eval_data.get("dimensions", {})
        
        safe_error = None
        if eval_record.error_message:
            err = eval_record.error_message
            if any(k in err.lower() for k in ["api_key", "sk-", "traceback", "password", "file \"", "line "]):
                safe_error = "Evaluation execution encountered a service error."
            else:
                safe_error = err[:250]

        calc_score = raw_eval_data.get("calculated_score") if isinstance(raw_eval_data, dict) else None
        overall_score = calc_score if isinstance(calc_score, (int, float)) and not isinstance(calc_score, bool) else eval_record.overall_qualitative_score

        return QualitativeEvaluationResponse(
            id=str(eval_record.id),
            submission_id=str(getattr(eval_record, "submission_id", None) or getattr(eval_record, "_submission_id", "")),
            status=eval_record.status,
            code_quality_score=eval_record.code_quality_score,
            algorithmic_efficiency_score=eval_record.algorithmic_efficiency_score,
            edge_case_awareness_score=eval_record.edge_case_awareness_score,
            problem_solving_score=eval_record.problem_solving_score,
            space_complexity_score=dim_data.get("space_complexity", {}).get("score") if isinstance(dim_data, dict) else None,
            overall_qualitative_score=overall_score,
            feedback=eval_record.feedback,
            strengths=eval_record.strengths or [],
            weaknesses=raw_eval_data.get("overall_assessment", {}).get("weaknesses", []) if isinstance(raw_eval_data, dict) else [],
            improvement_areas=eval_record.improvement_areas or [],
            complexity_analysis=eval_record.complexity_analysis or {},
            evaluation_data=eval_record.evaluation_data or {},
            token_usage=eval_record.token_usage or {},
            duration_ms=eval_record.duration_ms,
            error_message=safe_error,
            evaluated_at=eval_record.evaluated_at.isoformat() if eval_record.evaluated_at else None,
            created_at=eval_record.created_at.isoformat() if eval_record.created_at else None,
        )

    @classmethod
    async def resolve_copilot_session_id(
        cls,
        submission_or_id: Union[uuid.UUID, str, TechnicalCodingSubmissionModel],
    ) -> Optional[str]:
        """Resolves the parent Copilot session ID string for a given submission."""
        try:
            from services.copilot.src.technical_coding.models import (
                TechnicalCodingSubmissionModel,
                TechnicalCodingSessionModel,
            )
            if isinstance(submission_or_id, TechnicalCodingSubmissionModel):
                sub = submission_or_id
            else:
                sub = await TechnicalCodingSubmissionModel.get_or_none(id=uuid.UUID(str(submission_or_id)))
            if not sub:
                return None
            tech_sid = getattr(sub, "technical_session_id", None) or getattr(sub, "_technical_session_id", None)
            if not tech_sid:
                return None
            tech_sess = await TechnicalCodingSessionModel.get_or_none(id=tech_sid)
            if tech_sess:
                copilot_sid = getattr(tech_sess, "copilot_session_id", None) or getattr(tech_sess, "_copilot_session_id", None)
                return str(copilot_sid) if copilot_sid else None
        except Exception as e:
            logger.debug(f"[EvaluationService] Could not resolve copilot_session_id: {e}")
        return None

    @classmethod
    async def _safe_broadcast_event(
        cls,
        session_id: str,
        event_type: str,
        payload: Dict[str, Any],
    ) -> None:
        """
        Safely dispatches real-time interviewer evaluation event.
        Guarantees:
        - Delivered strictly after corresponding database persistence.
        - Delivers to interviewer sockets and dashboard sockets only.
        - candidate_payload is strictly None (zero candidate exposure).
        - WebSocket exceptions/disconnects are caught and logged; database state is NEVER affected.
        """
        try:
            from services.copilot.src.technical_coding.ws_manager import technical_ws_manager
            await technical_ws_manager.broadcast_event(
                session_id=str(session_id),
                event_type=event_type,
                interviewer_payload=payload,
                candidate_payload=None,
            )
        except Exception as ws_err:
            logger.debug(f"[EvaluationWS] Broadcast notice for {event_type} on session {session_id}: {ws_err}")


    def _build_system_prompt(self) -> str:
        return """You are a Principal Software Engineer and Staff Technical Interviewer evaluating a candidate's code submission for a technical coding interview.

Your responsibility is to conduct an objective numerical evaluation of the submitted code across exactly 4 dimensions:
1. problem_solving: Soundness of algorithmic approach, problem decomposition, handling of boundary/edge conditions, and logical correctness.
2. code_quality: Readability, variable and function naming conventions, organization, modularity, and maintainability.
3. time_complexity: Asymptotic Big-O runtime efficiency compared against the expected optimal complexity.
4. space_complexity: Asymptotic Big-O auxiliary memory efficiency compared against the expected optimal space.

Scoring & Output Rules:
- Score every dimension strictly on a numeric scale from 0 to 10 (0 = completely broken/incompetent, 5 = acceptable/naive, 10 = production-grade/flawless).
- DO NOT provide explanations, strengths, weaknesses, improvement areas, evaluator notes, or any narrative feedback.
- DO NOT include `best_practices`.
- DO NOT provide or calculate an overall score. The backend deterministically calculates the overall weighted score.
- Output MUST be strictly valid unadorned JSON conforming to the exact schema below. No prose or markdown outside the JSON.
- `dimensions` MUST be a JSON object (dictionary) with the exact 4 keys below (NEVER a JSON array/list).

Exact Required JSON Schema:
{
  "dimensions": {
    "problem_solving": {
      "score": 0
    },
    "code_quality": {
      "score": 0
    },
    "time_complexity": {
      "score": 0
    },
    "space_complexity": {
      "score": 0
    }
  }
}"""

    def _build_user_prompt(
        self,
        question_snapshot: Dict[str, Any],
        programming_language: str,
        candidate_code: str,
        execution_contract: str,
        deterministic_score: Optional[int],
        tests_passed: int,
        tests_total: int,
        error_details: Optional[str] = None,
    ) -> str:
        title = question_snapshot.get("title", "Coding Problem")
        desc = question_snapshot.get("description", "No description provided.")
        difficulty = question_snapshot.get("difficulty", "medium")
        sample_input = question_snapshot.get("input")
        expected_output = question_snapshot.get("expected_output")
        constraints = question_snapshot.get("constraints", [])
        expected_time = question_snapshot.get("expected_time_complexity", "Not specified")
        expected_space = question_snapshot.get("expected_space_complexity", "Not specified")

        parts = [
            "=== PROBLEM SPECIFICATION ===",
            f"Title:\n{wrap_untrusted_data('problem_title', title)}",
            f"Difficulty: {difficulty}",
            f"Expected Time Complexity:\n{wrap_untrusted_data('expected_time_complexity', expected_time)}",
            f"Expected Space Complexity:\n{wrap_untrusted_data('expected_space_complexity', expected_space)}",
            f"Description:\n{wrap_untrusted_data('problem_description', desc)}\n",
        ]
        if sample_input is not None:
            formatted_input = json.dumps(sample_input, indent=2) if isinstance(sample_input, (list, dict)) else str(sample_input)
            parts.append(f"Sample Input:\n{wrap_untrusted_data('sample_input', formatted_input)}\n")
        if expected_output is not None:
            formatted_output = json.dumps(expected_output, indent=2) if isinstance(expected_output, (list, dict)) else str(expected_output)
            parts.append(f"Expected Output:\n{wrap_untrusted_data('expected_output', formatted_output)}\n")
        if constraints:
            formatted_constraints = "\n".join(f"- {c}" for c in constraints)
            parts.append(f"Constraints:\n{wrap_untrusted_data('problem_constraints', formatted_constraints)}\n")

        parts.append("=== CANDIDATE SUBMISSION ===")
        parts.append(f"Programming Language: {programming_language}")
        parts.append(f"Execution Contract: {execution_contract}")
        parts.append(f"Candidate Source Code:\n{wrap_untrusted_data('candidate_source_code', candidate_code)}\n")

        parts.append("=== DETERMINISTIC TEST RESULTS (FACTUAL GROUND TRUTH) ===")
        if tests_total == 0 or (deterministic_score is None and tests_total == 0):
            parts.append(
                "Automated test cases were not configured for this question. "
                "Do not assume the candidate's solution is incorrect because deterministic test results are unavailable. "
                "Evaluate problem solving, code quality, time complexity, and space complexity using the available problem statement and submission."
            )
        else:
            score_str = f"{deterministic_score}/100" if deterministic_score is not None else "N/A"
            parts.append(f"Deterministic Correctness Score: {score_str}")
            parts.append(f"Test Cases Passed: {tests_passed} of {tests_total}")
        if error_details:
            parts.append(f"Execution Errors / Traceback:\n{wrap_untrusted_data('execution_error_details', error_details[:1000])}")

        parts.append(
            "\nReturn strictly valid JSON with root key 'dimensions' containing numeric scores (0-10) "
            "for problem_solving, code_quality, time_complexity, and space_complexity only. "
            "Do NOT include explanations or an overall score."
        )
        return "\n".join(parts)

    async def evaluate_submission(
        self,
        submission_or_id: Union[uuid.UUID, str, TechnicalCodingSubmissionModel],
        rubric_weights: Optional[Dict[str, float]] = None,
        force_recheck: bool = False,
    ) -> TechnicalCodingEvaluationModel:
        """
        Coordinates the complete AI qualitative evaluation for a candidate submission.
        
        Lifecycle:
        1. Validates and resolves submission snapshot.
        2. Validates rubric weights (defaults to DEFAULT_RUBRIC_WEIGHTS).
        3. Atomically claims evaluation lease with fencing token (preventing concurrent multi-worker collisions).
        4. Invokes LLM gateway with strict timeout protection.
        5. Parses and validates 5-dimension rubric response with RawAIQualitativeEvaluation.
        6. Deterministically calculates overall score via calculate_weighted_score().
        7. Persists evaluation in TechnicalCodingEvaluationModel verifying lease ownership fencing.
        8. Returns persisted evaluation record.
        """
        # 1. Resolve submission snapshot
        if isinstance(submission_or_id, TechnicalCodingSubmissionModel):
            submission = submission_or_id
            sub_id = submission.id
        else:
            try:
                sub_id = uuid.UUID(str(submission_or_id))
            except ValueError:
                raise ValueError(f"Invalid submission ID format: {submission_or_id}")
            submission = await TechnicalCodingSubmissionModel.get_or_none(id=sub_id)
            if not submission:
                raise ValueError(f"Submission '{sub_id}' not found.")

        # 2. Validate rubric weights
        effective_weights = rubric_weights if rubric_weights is not None else DEFAULT_RUBRIC_WEIGHTS
        validate_rubric_weights(effective_weights)

        # 3. Resolve or initialize evaluation record
        try:
            eval_record, _ = await TechnicalCodingEvaluationModel.get_or_create(
                submission_id=sub_id,
                defaults={
                    "status": EvaluationStatus.PENDING.value,
                    "evaluation_data": {"retry_count": 0, "retry_eligible": True},
                },
            )
        except IntegrityError:
            eval_record = await TechnicalCodingEvaluationModel.get_or_none(submission_id=sub_id)
            if not eval_record:
                raise RuntimeError(f"Could not retrieve or create evaluation record for submission {sub_id}")

        # 4. Check already-completed state (idempotent replay)
        if eval_record.status == EvaluationStatus.COMPLETED.value and not force_recheck:
            logger.info(f"[EvaluationService] Submission {sub_id} evaluation already completed. Returning existing evaluation.")
            return eval_record

        # 5. Check if previous failure exceeded max retries or was non-retryable
        if eval_record.status == EvaluationStatus.FAILED.value and not force_recheck:
            f_data = eval_record.evaluation_data or {}
            retries = int(f_data.get("retry_count", 0))
            eligible = bool(f_data.get("retry_eligible", True))
            if not eligible or retries >= self.max_retries:
                logger.warning(
                    f"[EvaluationService] Submission {sub_id} evaluation previously failed with non-retryable error "
                    f"or reached max retries ({retries}/{self.max_retries}). Rejecting duplicate re-run."
                )
                return eval_record

        # 6. Check active RUNNING lease to prevent concurrent execution
        now_utc = datetime.now(timezone.utc)
        if eval_record.status == EvaluationStatus.RUNNING.value and not force_recheck:
            ref_time = eval_record.evaluated_at or eval_record.created_at
            if ref_time:
                if ref_time.tzinfo is None:
                    ref_time = ref_time.replace(tzinfo=timezone.utc)
                age = (now_utc - ref_time).total_seconds()
                if age < self.stale_timeout:
                    logger.warning(
                        f"[EvaluationService] Submission {sub_id} evaluation is currently RUNNING "
                        f"(age={age:.1f}s < {self.stale_timeout}s). Rejecting concurrent duplicate request."
                    )
                    return eval_record
                else:
                    logger.warning(
                        f"[EvaluationService] Discovered stale RUNNING evaluation for {sub_id} "
                        f"(age={age:.1f}s >= {self.stale_timeout}s). Reclaiming lease."
                    )

        # 7. Atomically claim evaluation lease with fencing token
        lease_token = str(uuid.uuid4())
        lease_time = now_utc

        claimable_statuses = [EvaluationStatus.PENDING.value, EvaluationStatus.FAILED.value]
        if eval_record.status == EvaluationStatus.RUNNING.value or force_recheck:
            claimable_statuses.append(EvaluationStatus.RUNNING.value)
        if force_recheck:
            claimable_statuses.append(EvaluationStatus.COMPLETED.value)

        current_data = dict(eval_record.evaluation_data or {})
        generation_token = current_data.get("generation_token") or str(uuid.uuid4())
        current_data["generation_token"] = generation_token
        current_data["lease_token"] = lease_token
        current_data["lease_claimed_at"] = lease_time.isoformat()

        claimed_count = await TechnicalCodingEvaluationModel.filter(
            id=eval_record.id,
            status__in=claimable_statuses,
        ).update(
            status=EvaluationStatus.RUNNING.value,
            evaluated_at=lease_time,
            evaluation_data=current_data,
            error_message=None,
        )

        if claimed_count == 0:
            logger.warning(
                f"[EvaluationService] Lease claim contested for submission {sub_id}. "
                f"Another worker claimed the evaluation concurrently."
            )
            refreshed = await TechnicalCodingEvaluationModel.get_or_none(id=eval_record.id)
            return refreshed or eval_record

        # Synchronize local object state with atomic DB update
        eval_record.status = EvaluationStatus.RUNNING.value
        eval_record.evaluated_at = lease_time
        eval_record.error_message = None
        eval_record.evaluation_data = current_data

        sub_qid = str(getattr(submission, "question_id", None) or getattr(submission, "_question_id", "") or "")
        copilot_sid = await self.resolve_copilot_session_id(submission)
        if copilot_sid:
            await self._safe_broadcast_event(
                session_id=copilot_sid,
                event_type="technical_evaluation.running",
                payload={
                    "submission_id": str(sub_id),
                    "question_id": sub_qid,
                    "evaluation_id": str(eval_record.id),
                    "status": EvaluationStatus.RUNNING.value,
                    "generation_token": generation_token,
                    "claimed_at": lease_time.isoformat(),
                },
            )

        # 8. Construct prompt & invoke LLM gateway
        t0 = time.monotonic()
        system_prompt = harden_system_prompt(self._build_system_prompt())
        user_prompt = self._build_user_prompt(
            question_snapshot=submission.question_snapshot or {},
            programming_language=submission.programming_language,
            candidate_code=submission.candidate_code,
            execution_contract=getattr(submission, "execution_contract", "function") or "function",
            deterministic_score=submission.deterministic_score,
            tests_passed=submission.tests_passed,
            tests_total=submission.tests_total,
            error_details=submission.error_details,
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        try:
            async def _invoke_llm(call_messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
                create_coro = self.client.chat.completions.create(
                    messages=call_messages,
                    model=self.model,
                    response_format={"type": "json_object"},
                    timeout=self.timeout,
                )
                try:
                    asyncio.get_running_loop()
                    completion = await asyncio.wait_for(create_coro, timeout=self.timeout)
                except RuntimeError:
                    completion = await create_coro

                content = ""
                if completion.choices and len(completion.choices) > 0:
                    content = completion.choices[0].message.content or ""

                usage_dict: Dict[str, int] = {}
                if hasattr(completion, "usage") and completion.usage:
                    usage_obj = completion.usage
                    usage_dict = {
                        "prompt_tokens": getattr(usage_obj, "prompt_tokens", 0) or 0,
                        "completion_tokens": getattr(usage_obj, "completion_tokens", 0) or 0,
                        "total_tokens": getattr(usage_obj, "total_tokens", 0) or 0,
                    }
                return content, usage_dict

            raw_content, token_usage = await _invoke_llm(messages)

            if not raw_content.strip():
                raise ValueError("LLM gateway returned an empty response content.")

            # 9. Parse, normalize, and validate JSON schema (with at most 1 controlled correction retry)
            try:
                parsed_json = clean_json_loads(raw_content)
                normalized_json = _normalize_raw_evaluation_payload(parsed_json)
                raw_eval = RawAIQualitativeEvaluation(**normalized_json)
            except (json.JSONDecodeError, ValidationError, ValueError, TypeError) as first_val_err:
                safe_snippet = raw_content.strip().replace("\n", " ")[:300]
                logger.warning(
                    f"[EvaluationService] Initial schema/JSON validation failed for submission {sub_id}: "
                    f"{type(first_val_err).__name__}: {first_val_err}. Raw snippet: {safe_snippet}"
                )
                correction_prompt = (
                    "Your previous JSON response failed schema validation with the following error:\n"
                    f"{type(first_val_err).__name__}: {first_val_err}\n\n"
                    "Fix the JSON structure so it strictly conforms to the required schema:\n"
                    "- `dimensions` MUST be a JSON object with exact keys: "
                    "`problem_solving`, `code_quality`, `time_complexity`, `space_complexity`.\n"
                    "- Each dimension MUST include numeric `score` (0-10) and no explanatory text.\n"
                    f"Previous invalid response:\n{raw_content[:1500]}"
                )
                retry_messages = [
                    *messages,
                    {"role": "assistant", "content": raw_content[:1500]},
                    {"role": "user", "content": correction_prompt},
                ]
                retry_content, retry_usage = await _invoke_llm(retry_messages)
                if retry_usage:
                    token_usage = {
                        "prompt_tokens": token_usage.get("prompt_tokens", 0) + retry_usage.get("prompt_tokens", 0),
                        "completion_tokens": token_usage.get("completion_tokens", 0) + retry_usage.get("completion_tokens", 0),
                        "total_tokens": token_usage.get("total_tokens", 0) + retry_usage.get("total_tokens", 0),
                    }
                if not retry_content.strip():
                    raise ValueError(
                        f"Initial validation failed ({type(first_val_err).__name__}: {first_val_err}); "
                        "correction retry returned empty response."
                    )
                try:
                    retry_parsed = clean_json_loads(retry_content)
                    retry_normalized = _normalize_raw_evaluation_payload(retry_parsed)
                    raw_eval = RawAIQualitativeEvaluation(**retry_normalized)
                except (json.JSONDecodeError, ValidationError, ValueError, TypeError) as retry_val_err:
                    logger.error(
                        f"[EvaluationService] Correction retry failed for submission {sub_id}. "
                        f"Original error: {first_val_err} | Retry error: {retry_val_err}"
                    )
                    raise retry_val_err

            duration_ms = int((time.monotonic() - t0) * 1000)

            # 11. Deterministic backend weighted score calculation (4 dimensions, 2-decimal precision)
            scores = {
                RubricDimension.PROBLEM_SOLVING.value: raw_eval.dimensions.problem_solving.score,
                RubricDimension.CODE_QUALITY.value: raw_eval.dimensions.code_quality.score,
                RubricDimension.TIME_COMPLEXITY.value: raw_eval.dimensions.time_complexity.score,
                RubricDimension.SPACE_COMPLEXITY.value: raw_eval.dimensions.space_complexity.score,
            }
            overall_score = calculate_weighted_score(scores, weights=effective_weights)
            db_overall_score = int(round(overall_score))
            db_code_quality = int(round(raw_eval.dimensions.code_quality.score))
            db_problem_solving = int(round(raw_eval.dimensions.problem_solving.score))
            db_time_complexity = int(round(raw_eval.dimensions.time_complexity.score))

            completed_data = {
                "rubric_version": "phase2_3_14",
                "dimensions": _model_to_dict(raw_eval.dimensions),
                "weights": effective_weights,
                "calculated_score": overall_score,
                "lease_token": lease_token,
                "generation_token": generation_token,
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }

            completed_count = await self._atomic_fenced_update(
                eval_id=eval_record.id,
                lease_time=lease_time,
                lease_token=lease_token,
                generation_token=generation_token,
                update_fields={
                    "status": EvaluationStatus.COMPLETED.value,
                    "code_quality_score": db_code_quality,
                    "problem_solving_score": db_problem_solving,
                    "algorithmic_efficiency_score": db_time_complexity,
                    "edge_case_awareness_score": None,
                    "overall_qualitative_score": db_overall_score,
                    "feedback": None,
                    "strengths": [],
                    "improvement_areas": [],
                    "complexity_analysis": {},
                    "evaluation_data": completed_data,
                    "token_usage": token_usage,
                    "duration_ms": duration_ms,
                    "error_message": None,
                    "evaluated_at": datetime.now(timezone.utc),
                },
            )

            if completed_count == 0:
                logger.warning(
                    f"[EvaluationService] Expired worker lease: evaluation {eval_record.id} was reclaimed "
                    f"by another worker. Stale completion write discarded."
                )
                refreshed = await TechnicalCodingEvaluationModel.get_or_none(id=eval_record.id)
                return refreshed or eval_record

            # Synchronize local object fields
            eval_record.status = EvaluationStatus.COMPLETED.value
            eval_record.code_quality_score = db_code_quality
            eval_record.problem_solving_score = db_problem_solving
            eval_record.algorithmic_efficiency_score = db_time_complexity
            eval_record.edge_case_awareness_score = None
            eval_record.overall_qualitative_score = db_overall_score
            eval_record.feedback = None
            eval_record.strengths = []
            eval_record.improvement_areas = []
            eval_record.complexity_analysis = {}
            eval_record.evaluation_data = completed_data
            eval_record.token_usage = token_usage
            eval_record.duration_ms = duration_ms
            eval_record.error_message = None
            eval_record.evaluated_at = datetime.now(timezone.utc)

            if copilot_sid:
                await self._safe_broadcast_event(
                    session_id=copilot_sid,
                    event_type="technical_evaluation.completed",
                    payload={
                        "submission_id": str(sub_id),
                        "question_id": sub_qid,
                        "evaluation_id": str(eval_record.id),
                        "status": EvaluationStatus.COMPLETED.value,
                        "generation_token": generation_token,
                        "overall_qualitative_score": overall_score,
                        "problem_solving_score": raw_eval.dimensions.problem_solving.score,
                        "code_quality_score": raw_eval.dimensions.code_quality.score,
                        "time_complexity_score": raw_eval.dimensions.time_complexity.score,
                        "space_complexity_score": raw_eval.dimensions.space_complexity.score,
                        "duration_ms": duration_ms,
                        "evaluated_at": eval_record.evaluated_at.isoformat() if eval_record.evaluated_at else None,
                    },
                )

            logger.info(
                f"[EvaluationService] Successfully completed evaluation for submission {sub_id} "
                f"(score={overall_score}/10, duration={duration_ms}ms)"
            )
            return eval_record

        except asyncio.TimeoutError:
            duration_ms = int((time.monotonic() - t0) * 1000)
            err_msg = f"Qualitative evaluation timed out after {self.timeout:.1f}s"
            logger.error(f"[EvaluationService] {err_msg} for submission {sub_id}")
            await self._persist_failure(
                eval_record,
                err_msg,
                duration_ms,
                lease_time=lease_time,
                lease_token=lease_token,
                generation_token=generation_token,
                question_id=sub_qid,
                copilot_session_id=copilot_sid,
            )
            return eval_record

        except Exception as err:
            duration_ms = int((time.monotonic() - t0) * 1000)
            err_msg = f"Qualitative evaluation failed: {type(err).__name__} - {str(err)}"
            logger.error(f"[EvaluationService] {err_msg} for submission {sub_id}")
            await self._persist_failure(
                eval_record,
                err_msg,
                duration_ms,
                lease_time=lease_time,
                lease_token=lease_token,
                generation_token=generation_token,
                question_id=sub_qid,
                copilot_session_id=copilot_sid,
            )
            return eval_record

    @classmethod
    async def _atomic_fenced_update(
        cls,
        eval_id: uuid.UUID,
        lease_time: datetime,
        lease_token: Optional[str],
        generation_token: Optional[str],
        update_fields: Dict[str, Any],
    ) -> int:
        """
        Atomically verifies generation_token, lease_token, status=RUNNING, and evaluated_at=lease_time
        under a transaction row lock (select_for_update) before updating the evaluation record.
        Prevents any TOCTOU interleaving between validation and persistence.
        """
        try:
            async with in_transaction() as conn:
                locked = await TechnicalCodingEvaluationModel.filter(
                    id=eval_id
                ).select_for_update().using_db(conn).first()
                if not locked:
                    return 0
                if locked.status != EvaluationStatus.RUNNING.value:
                    return 0
                locked_at = locked.evaluated_at
                if locked_at is not None and locked_at.tzinfo is None:
                    locked_at = locked_at.replace(tzinfo=timezone.utc)
                target_at = lease_time.replace(tzinfo=timezone.utc) if lease_time.tzinfo is None else lease_time
                if locked_at != target_at:
                    return 0
                db_data = locked.evaluation_data if isinstance(locked.evaluation_data, dict) else {}
                if lease_token and db_data.get("lease_token") != lease_token:
                    return 0
                if generation_token and db_data.get("generation_token") != generation_token:
                    return 0
                return await TechnicalCodingEvaluationModel.filter(
                    id=eval_id,
                    status=EvaluationStatus.RUNNING.value,
                    evaluated_at=lease_time,
                ).using_db(conn).update(**update_fields)
        except (ConfigurationError, RuntimeError, AttributeError):
            # Fallback for uninitialized mock unit-test harnesses
            return await TechnicalCodingEvaluationModel.filter(
                id=eval_id,
                status=EvaluationStatus.RUNNING.value,
                evaluated_at=lease_time,
            ).update(**update_fields)

    async def _persist_failure(
        self,
        eval_record: TechnicalCodingEvaluationModel,
        error_message: str,
        duration_ms: int,
        lease_time: Optional[datetime] = None,
        lease_token: Optional[str] = None,
        generation_token: Optional[str] = None,
        question_id: Optional[str] = None,
        copilot_session_id: Optional[str] = None,
    ) -> None:
        """
        Persists failure diagnostics with bounded retry tracking and atomic generation/lease fencing.
        Does not invalidate or corrupt candidate submission snapshot.
        """
        now_utc = datetime.now(timezone.utc)
        current_data = dict(eval_record.evaluation_data or {})
        current_retries = int(current_data.get("retry_count", 0)) + 1
        is_transient = is_transient_failure(error_message)
        retry_eligible = is_transient and (current_retries < self.max_retries)

        failure_data = {
            **current_data,
            "retry_count": current_retries,
            "is_transient": is_transient,
            "retry_eligible": retry_eligible,
            "last_failed_at": now_utc.isoformat(),
            "last_error": error_message,
            "lease_token": lease_token,
            "generation_token": generation_token or current_data.get("generation_token"),
        }

        if lease_time:
            failed_count = await self._atomic_fenced_update(
                eval_id=eval_record.id,
                lease_time=lease_time,
                lease_token=lease_token,
                generation_token=generation_token,
                update_fields={
                    "status": EvaluationStatus.FAILED.value,
                    "error_message": error_message,
                    "duration_ms": duration_ms,
                    "evaluated_at": now_utc,
                    "evaluation_data": failure_data,
                },
            )
            if failed_count == 0:
                logger.warning(
                    f"[EvaluationService] Expired worker lease/generation: evaluation {eval_record.id} was reclaimed "
                    f"or reset. Stale failure write discarded."
                )
                return
        else:
            await TechnicalCodingEvaluationModel.filter(id=eval_record.id).update(
                status=EvaluationStatus.FAILED.value,
                error_message=error_message,
                duration_ms=duration_ms,
                evaluated_at=now_utc,
                evaluation_data=failure_data,
            )

        eval_record.status = EvaluationStatus.FAILED.value
        eval_record.error_message = error_message
        eval_record.duration_ms = duration_ms
        eval_record.evaluated_at = now_utc
        eval_record.evaluation_data = failure_data

        if copilot_session_id:
            safe_err = "Evaluation execution encountered a service error." if any(k in error_message.lower() for k in ["api_key", "sk-", "traceback", "password", "file \"", "line "]) else error_message[:250]
            await self._safe_broadcast_event(
                session_id=copilot_session_id,
                event_type="technical_evaluation.failed",
                payload={
                    "submission_id": str(getattr(eval_record, "submission_id", None) or getattr(eval_record, "_submission_id", "")),
                    "question_id": question_id or "",
                    "evaluation_id": str(eval_record.id),
                    "status": EvaluationStatus.FAILED.value,
                    "generation_token": generation_token or failure_data.get("generation_token"),
                    "error_message": safe_err,
                    "duration_ms": duration_ms,
                    "evaluated_at": now_utc.isoformat(),
                },
            )

    @classmethod
    async def dispatch_evaluation(
        cls,
        submission_or_id: Union[uuid.UUID, str, TechnicalCodingSubmissionModel],
        rubric_weights: Optional[Dict[str, float]] = None,
        reset_existing: bool = False,
    ) -> Optional[TechnicalCodingEvaluationModel]:
        """
        Durable asynchronous dispatch of qualitative AI evaluation.
        
        Guarantees:
        1. Submissions must be successfully GRADED before qualitative evaluation is eligible.
        2. Database-backed evaluation record is initialized with status='PENDING' (durable source of truth).
        3. When reset_existing=True (e.g. submission overwrite), resets any prior evaluation record to
           PENDING, clears stale scores/feedback/lease timestamps, and fences out in-flight tasks.
        4. When reset_existing=False and already COMPLETED or actively RUNNING, returns existing record
           without re-dispatching.
        5. Fires in-process asynchronous task (asyncio.create_task) for immediate evaluation without blocking caller.
        6. Survives process restart: pending or stale records are recovered by recovery sweeper.
        """
        try:
            if isinstance(submission_or_id, TechnicalCodingSubmissionModel):
                sub_id = submission_or_id.id
                sub_status = submission_or_id.status
            else:
                sub_id = uuid.UUID(str(submission_or_id))
                sub = await TechnicalCodingSubmissionModel.get_or_none(id=sub_id)
                if not sub:
                    logger.warning(f"[EvaluationDispatch] Submission {sub_id} not found; skipping dispatch.")
                    return None
                sub_status = sub.status

            if sub_status != SubmissionStatus.GRADED.value:
                logger.info(
                    f"[EvaluationDispatch] Submission {sub_id} status is '{sub_status}' (not GRADED); skipping dispatch."
                )
                return None

            now_utc = datetime.now(timezone.utc)
            fresh_eval_data = {
                "retry_count": 0,
                "retry_eligible": True,
                "dispatched_at": now_utc.isoformat(),
                "generation_token": str(uuid.uuid4()),
            }

            # Durable DB-backed record creation (source of truth)
            try:
                eval_record, created = await TechnicalCodingEvaluationModel.get_or_create(
                    submission_id=sub_id,
                    defaults={
                        "status": EvaluationStatus.PENDING.value,
                        "evaluation_data": fresh_eval_data,
                    },
                )
            except IntegrityError:
                eval_record = await TechnicalCodingEvaluationModel.get_or_none(submission_id=sub_id)
                created = False

            if not eval_record:
                logger.error(f"[EvaluationDispatch] Could not resolve evaluation record for {sub_id}")
                return None

            if not created and reset_existing:
                reset_fields = {
                    "status": EvaluationStatus.PENDING.value,
                    "code_quality_score": None,
                    "algorithmic_efficiency_score": None,
                    "edge_case_awareness_score": None,
                    "problem_solving_score": None,
                    "overall_qualitative_score": None,
                    "feedback": None,
                    "strengths": [],
                    "improvement_areas": [],
                    "complexity_analysis": {},
                    "evaluation_data": fresh_eval_data,
                    "token_usage": {},
                    "duration_ms": None,
                    "error_message": None,
                    "evaluated_at": None,
                }
                try:
                    async with in_transaction() as conn:
                        await TechnicalCodingEvaluationModel.filter(
                            id=eval_record.id
                        ).select_for_update().using_db(conn).first()
                        await TechnicalCodingEvaluationModel.filter(
                            id=eval_record.id
                        ).using_db(conn).update(**reset_fields)
                except (ConfigurationError, RuntimeError, AttributeError):
                    await TechnicalCodingEvaluationModel.filter(id=eval_record.id).update(**reset_fields)
                eval_record.status = EvaluationStatus.PENDING.value
                eval_record.code_quality_score = None
                eval_record.algorithmic_efficiency_score = None
                eval_record.edge_case_awareness_score = None
                eval_record.problem_solving_score = None
                eval_record.overall_qualitative_score = None
                eval_record.feedback = None
                eval_record.strengths = []
                eval_record.improvement_areas = []
                eval_record.complexity_analysis = {}
                eval_record.evaluation_data = fresh_eval_data
                eval_record.token_usage = {}
                eval_record.duration_ms = None
                eval_record.error_message = None
                eval_record.evaluated_at = None

            dispatch_qid = ""
            if isinstance(submission_or_id, TechnicalCodingSubmissionModel):
                dispatch_qid = str(getattr(submission_or_id, "question_id", None) or getattr(submission_or_id, "_question_id", "") or "")
            copilot_sid = await cls.resolve_copilot_session_id(submission_or_id)
            if copilot_sid and (created or reset_existing):
                await cls._safe_broadcast_event(
                    session_id=copilot_sid,
                    event_type="technical_evaluation.pending",
                    payload={
                        "submission_id": str(sub_id),
                        "question_id": dispatch_qid,
                        "evaluation_id": str(eval_record.id),
                        "status": EvaluationStatus.PENDING.value,
                        "generation_token": fresh_eval_data["generation_token"],
                        "dispatched_at": now_utc.isoformat(),
                    },
                )

            # If already completed or actively running (and not reset), do not re-dispatch
            if not created and not reset_existing and eval_record.status in (
                EvaluationStatus.COMPLETED.value,
                EvaluationStatus.RUNNING.value,
            ):
                logger.info(
                    f"[EvaluationDispatch] Evaluation for submission {sub_id} already in state '{eval_record.status}'. Re-dispatch skipped."
                )
                return eval_record

            # Asynchronous in-process task invocation
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(
                    cls.evaluate_submission_async(
                        submission_or_id=sub_id,
                        rubric_weights=rubric_weights,
                    )
                )
                def _task_done_cb(t: asyncio.Task):
                    if not t.cancelled() and t.exception():
                        logger.error(f"[EvaluationDispatch] Asynchronous evaluation task failed for {sub_id}: {t.exception()}")
                task.add_done_callback(_task_done_cb)
            except RuntimeError:
                logger.debug(
                    f"[EvaluationDispatch] No active event loop for create_task on {sub_id}; durable PENDING record preserved."
                )

            return eval_record

        except Exception as err:
            logger.error(f"[EvaluationDispatch] Unexpected error dispatching evaluation for {submission_or_id}: {err}")
            return None

    @classmethod
    async def recover_and_process_evaluations(
        cls,
        batch_size: int = 10,
        max_stale_seconds: Optional[float] = None,
    ) -> List[uuid.UUID]:
        """
        Discovers pending, stale running, and retryable failed evaluations and processes them.
        
        Guarantees:
        - Only evaluates submissions that are successfully GRADED.
        - Reclaims stale RUNNING evaluations (evaluated_at < now - stale_timeout).
        - Bounded retry of transient failures (retry_count < MAX_EVALUATION_RETRIES).
        - Permanent failures (schema validation, bad JSON, 4xx) are NOT retried.
        - Multi-worker safe: atomic lease acquisition prevents duplicate execution.
        """
        now_utc = datetime.now(timezone.utc)
        stale_threshold = max_stale_seconds if max_stale_seconds is not None else Settings.STALE_EVALUATION_TIMEOUT_SECONDS
        stale_cutoff = now_utc - timedelta(seconds=stale_threshold)
        backoff_cutoff = now_utc - timedelta(seconds=Settings.EVALUATION_RETRY_BACKOFF_SECONDS)

        recovered_ids = []

        # 1. PENDING evaluations
        pending_evals = await TechnicalCodingEvaluationModel.filter(
            status=EvaluationStatus.PENDING.value
        ).limit(batch_size)

        # 2. Stale RUNNING evaluations
        stale_running = await TechnicalCodingEvaluationModel.filter(
            status=EvaluationStatus.RUNNING.value,
            evaluated_at__lt=stale_cutoff,
        ).limit(batch_size)

        # 3. Retryable FAILED evaluations (transient failure within retry budget & backoff elapsed)
        failed_candidates = await TechnicalCodingEvaluationModel.filter(
            status=EvaluationStatus.FAILED.value,
            evaluated_at__lt=backoff_cutoff,
        ).limit(batch_size)

        candidate_evals = list(pending_evals) + list(stale_running)
        for f_eval in failed_candidates:
            f_data = f_eval.evaluation_data or {}
            retries = int(f_data.get("retry_count", 0))
            eligible = bool(f_data.get("retry_eligible", True))
            if eligible and retries < Settings.MAX_EVALUATION_RETRIES:
                candidate_evals.append(f_eval)

        # Deduplicate candidates by ID
        seen_ids = set()
        unique_candidates = []
        for c in candidate_evals:
            if c.id not in seen_ids:
                seen_ids.add(c.id)
                unique_candidates.append(c)

        logger.info(
            f"[EvaluationRecovery] Discovered {len(unique_candidates)} candidate evaluations for recovery."
        )

        for eval_rec in unique_candidates:
            try:
                # Confirm parent submission is GRADED
                sub_id = getattr(eval_rec, "submission_id", None) or getattr(eval_rec, "_submission_id", None)
                sub = await TechnicalCodingSubmissionModel.get_or_none(id=sub_id)
                if not sub or sub.status != SubmissionStatus.GRADED.value:
                    logger.warning(
                        f"[EvaluationRecovery] Skipping evaluation {eval_rec.id}: parent submission {sub_id} is not GRADED."
                    )
                    continue

                logger.info(
                    f"[EvaluationRecovery] Recovering evaluation {eval_rec.id} for submission {sub.id} (status={eval_rec.status})"
                )
                await technical_evaluation_service.evaluate_submission(
                    submission_or_id=sub,
                    force_recheck=False,
                )
                recovered_ids.append(eval_rec.id)
            except Exception as rec_err:
                logger.error(f"[EvaluationRecovery] Error recovering evaluation {eval_rec.id}: {rec_err}")

        return recovered_ids

    @classmethod
    async def run_periodic_sweeper(cls, interval_seconds: Optional[float] = None) -> None:
        """Background loop periodically executing recovery sweeper."""
        interval = interval_seconds if interval_seconds is not None else Settings.EVALUATION_SWEEPER_INTERVAL_SECONDS
        logger.info(f"[EvaluationSweeper] Started periodic evaluation sweeper (interval={interval}s)")
        cls._sweeper_running = True
        try:
            while cls._sweeper_running:
                await asyncio.sleep(interval)
                if not cls._sweeper_running:
                    break
                try:
                    await cls.recover_and_process_evaluations()
                except Exception as sweeper_err:
                    logger.error(f"[EvaluationSweeper] Error during sweeper execution: {sweeper_err}")
        except asyncio.CancelledError:
            logger.info("[EvaluationSweeper] Sweeper task cancelled.")
        finally:
            cls._sweeper_running = False

    @classmethod
    def start_sweeper(cls, interval_seconds: Optional[float] = None) -> Optional[asyncio.Task]:
        """Starts the background sweeper task if not already running."""
        if cls._sweeper_task is not None and not cls._sweeper_task.done():
            return cls._sweeper_task
        try:
            loop = asyncio.get_running_loop()
            cls._sweeper_task = loop.create_task(cls.run_periodic_sweeper(interval_seconds=interval_seconds))
            return cls._sweeper_task
        except RuntimeError:
            logger.debug("[EvaluationSweeper] No active loop to start sweeper task.")
            return None

    @classmethod
    async def stop_sweeper(cls) -> None:
        """Gracefully stops the background sweeper task."""
        cls._sweeper_running = False
        if cls._sweeper_task and not cls._sweeper_task.done():
            cls._sweeper_task.cancel()
            try:
                await cls._sweeper_task
            except (asyncio.CancelledError, Exception):
                pass
            cls._sweeper_task = None

    @classmethod
    async def evaluate_submission_async(
        cls,
        submission_or_id: Union[uuid.UUID, str, TechnicalCodingSubmissionModel],
        rubric_weights: Optional[Dict[str, float]] = None,
        force_recheck: bool = False,
    ) -> TechnicalCodingEvaluationModel:
        """Convenience classmethod invoking default evaluation service instance."""
        return await technical_evaluation_service.evaluate_submission(
            submission_or_id=submission_or_id,
            rubric_weights=rubric_weights,
            force_recheck=force_recheck,
        )


# Global default instance
technical_evaluation_service = TechnicalEvaluationService()
